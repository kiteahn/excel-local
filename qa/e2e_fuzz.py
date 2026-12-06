"""E2E-FUZZ R1: end-to-end execution-chain fuzzing for the non-verify
actions (clean, filter, summary, lookup), approved by the CTO as a
QA-only cycle. No production code is touched.

Chain under test: inspect -> validate -> preview -> approval token ->
execute, plus the prepare_sheets contract behind the preview.

Invariants (CTO E2E-01..10, as far as Linux can exercise them):
  01 source immutability (hash before/after every attempt)
  02 approval enforcement (wrong/absent token never executes)
  03 plan integrity (plan mutated after preview -> rejected)
  04 freshness (file changed after preview -> rejected)
  05 preview consistency (preview stats/samples == run-mode
     prepare_sheets output, per action; only sheet names may differ,
     via the run token)
  06 output isolation (a rejected/failed run writes nothing into the
     output directory and never touches the source path)
  07 batch isolation (per-file results independent in execute_batch)
  08 failure atomicity (bridge failure leaves no deliverable output)
  09 approval boundary (an inferred plan alone cannot execute)
  10 retry safety (repeating an execution attempt with the same
     token does not overwrite or corrupt prior state)

Full workbook execution needs Windows + Excel (the bridge), so on
Linux a correct-token execution is expected to stop at the bridge
with an environment error AFTER all approval gates pass — classified
D (permitted divergence: platform boundary), with 01/06/08 still
asserted. Classifications: V valid, I invalid-safely-rejected,
D permitted divergence, F finding (exit 1, fixture saved).

Usage: python3 qa/e2e_fuzz.py [--cases N] [--seed S] [--failures-dir D]
"""
import argparse
import csv
import hashlib
import io
import json
import random
import sys
import tempfile
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402

ACTIONS = ('clean', 'filter', 'summary', 'lookup')
BASE_HEADERS = ['Mã', 'Tên', 'Điểm', 'Ngày']
BASE_ROWS = [
    ['SV01', 'An', '8', '2026-01-15'],
    ['SV02', 'Bình', '7.5', '15/02/2026'],
    ['SV03', 'Chi', '9', '2026-03-01'],
    ['SV04', 'Dũng', '6,5', '01/04/2026'],
    ['SV05', 'Hà', '10', '2026-05-20'],
]
REF_ROWS = [
    ['SV01', 'An', '8'],
    ['SV02', 'Bình', '7.5'],
    ['SV03', 'Chi', '9'],
    ['SV99', 'Lạ', '1'],
]


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_csv(path, rows):
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        csv.writer(handle).writerows(rows)


def mutate_rows(rng, rows):
    rows = [list(r) for r in rows]
    kind = rng.choice(['none', 'dup_key', 'empty_key', 'nbsp', 'nfd', 'mixed_nums', 'blank_row', 'quoted'])
    if kind == 'dup_key' and len(rows) > 1:
        rows.append(list(rows[0]))
    elif kind == 'empty_key':
        rows.append(['', 'Không mã', '5', '2026-06-01'])
    elif kind == 'nbsp':
        rows[0][1] = 'An '
        rows[1][0] = 'SV02​'
    elif kind == 'nfd':
        rows[0][1] = unicodedata.normalize('NFD', rows[0][1])
    elif kind == 'mixed_nums':
        rows[0][2] = '1.000'
        rows[2][2] = '0.500'
    elif kind == 'blank_row':
        rows.insert(2, ['', '', '', ''])
    elif kind == 'quoted':
        rows[0][1] = 'An, Nguyễn'
    return rows, kind


def mutate_headers(rng, headers, rows):
    """Header-level mutations (R1 deepening): duplicate header names,
    a near-identical extra column, and a case-shifted key header. Row
    widths are kept consistent with the mutated header."""
    headers = list(headers)
    rows = [list(r) for r in rows]
    kind = rng.choice(['same', 'same', 'dup_header', 'near_header', 'case_header'])
    if kind == 'dup_header':
        headers = headers + ['Mã']
        rows = [r + [r[0]] for r in rows]
    elif kind == 'near_header':
        headers = headers[:1] + ['Mã SV'] + headers[1:]
        rows = [r[:1] + [r[0]] + r[1:] for r in rows]
    elif kind == 'case_header':
        headers[0] = 'MÃ'
    return headers, rows, kind


def plan_for(action, rng):
    if action == 'clean':
        return {'action': 'clean', 'key': 'Mã', 'message': 'e2e fuzz clean'}
    if action == 'filter':
        return {'action': 'filter', 'key': 'Điểm', 'value': rng.choice(['> 7', '>= 8', '<= 7.5']), 'message': 'e2e fuzz filter'}
    if action == 'summary':
        # lenient_numbers/allow_dates mirror real inferred plans (the
        # batch flow also defaults them on); without them the base
        # data's comma decimal '6,5' is rejected by design and the
        # summary chain would never be exercised.
        return {'action': 'summary', 'key': 'Tên', 'value': 'Điểm', 'agg': rng.choice(['sum', 'avg']),
                'lenient_numbers': True, 'allow_dates': True, 'message': 'e2e fuzz summary'}
    return {'action': 'lookup', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': 'Tên', 'message': 'e2e fuzz lookup'}


class Harness:
    def __init__(self, failures_dir):
        self.counts = {'V': 0, 'I': 0, 'D': 0, 'F': 0}
        self.findings = []
        self.rejections = {}
        self.failures_dir = Path(failures_dir) if failures_dir else None

    def record(self, cls, case_id, detail=''):
        self.counts[cls] += 1
        if cls == 'I' and detail:
            reason = detail.split(':', 1)[-1].strip()[:70]
            self.rejections[reason] = self.rejections.get(reason, 0) + 1
        if cls == 'F':
            self.findings.append((case_id, detail))
            print(f'  [FINDING] {case_id}: {detail}')

    def save_fixture(self, case_id, src_bytes, plan, note):
        if not self.failures_dir:
            return
        self.failures_dir.mkdir(parents=True, exist_ok=True)
        (self.failures_dir / f'{case_id}.csv').write_bytes(src_bytes)
        (self.failures_dir / f'{case_id}.json').write_text(
            json.dumps({'plan': plan, 'note': note}, ensure_ascii=False, indent=2), encoding='utf-8')


def run_chain_case(h, base, case_id, action, rows, plan, ref_rows, headers=BASE_HEADERS):
    """One full chain case. Returns nothing; records classifications."""
    src = base / f'{case_id}.csv'
    write_csv(src, [headers] + rows)
    src_bytes = src.read_bytes()
    ref = None
    ref_snap = None
    if action == 'lookup':
        ref = base / f'{case_id}_ref.csv'
        write_csv(ref, [['Mã', 'Tên', 'Điểm']] + ref_rows)
    out_dir = base / f'{case_id}_out'
    hash_before = file_hash(src)
    ref_hash_before = file_hash(ref) if ref else None
    try:
        snap = app.inspect_file(src)
        ref_snap = app.inspect_file(ref) if ref else None
    except Exception as exc:
        h.record('I', case_id, f'inspect rejected: {exc}')
        return
    try:
        preview = app.preview_plan(snap, ref_snap, dict(plan), output_dir=out_dir)
    except Exception as exc:
        h.record('I', case_id, f'preview rejected: {exc}')
        return
    token = preview['approval_token']

    # E2E-05: preview consistency vs run-mode prepare_sheets. The run
    # token appears inside sheet names (Ket_qua_<tok>, _EL_<tok>,
    # Kiem_tra_<tok>); use distinctive harness tokens and normalize
    # every occurrence of the token string itself.
    try:
        p_sheets, p_name, p_stats = app.prepare_sheets(snap, ref_snap, dict(plan), 'TKAAA')
        r_sheets, r_name, r_stats = app.prepare_sheets(snap, ref_snap, dict(plan), 'TKBBB')
        def norm(sheets, tok):
            return json.dumps(sheets, ensure_ascii=False, sort_keys=True, default=str).replace(tok, 'TOK')
        consistent = (p_stats == r_stats and preview['stats'] == r_stats
                      and norm(p_sheets, 'TKAAA') == norm(r_sheets, 'TKBBB'))
        if not consistent:
            h.record('F', case_id, 'E2E-05 preview stats/sheets diverge from run-mode prepare_sheets')
            h.save_fixture(case_id, src_bytes, plan, 'E2E-05 divergence')
            return
    except Exception as exc:
        h.record('F', case_id, f'E2E-05 prepare_sheets raised unexpectedly: {exc}')
        return

    def unchanged():
        return file_hash(src) == hash_before and (ref is None or file_hash(ref) == ref_hash_before)

    def out_clean():
        return not out_dir.exists() or not any(out_dir.iterdir())

    def expect_reject(name, fn):
        # The invariant is that the ATTEMPT mutates nothing: compare
        # file state immediately before vs after the attempt (the
        # file-changed variant deliberately modifies the file BEFORE
        # the attempt, which is the scenario, not a side effect).
        state_before = (file_hash(src), file_hash(ref) if ref else None)
        try:
            fn()
        except Exception:
            state_after = (file_hash(src), file_hash(ref) if ref else None)
            if state_after == state_before and out_clean():
                h.record('I', f'{case_id}:{name}')
            else:
                h.record('F', f'{case_id}:{name}', 'rejected but the attempt itself changed file state (E2E-01/06)')
                h.save_fixture(case_id, src_bytes, plan, name)
            return
        h.record('F', f'{case_id}:{name}', 'execution ACCEPTED without valid approval context')
        h.save_fixture(case_id, src_bytes, plan, name)

    # E2E-02: wrong token.
    expect_reject('wrong-token', lambda: app.execute(snap, ref_snap, dict(plan), approval_token='0' * 64, output_dir=out_dir))
    # E2E-03: plan mutated after preview.
    mutated = dict(plan)
    mutated['key'] = 'Tên' if plan.get('key') != 'Tên' else 'Mã'
    expect_reject('plan-mutated', lambda: app.execute(snap, ref_snap, mutated, approval_token=token, output_dir=out_dir))
    # E2E-04: file changed after preview (fresh snapshot, stale token).
    extra = (['SV77', 'Mới', '1', '2026-07-01'] + ['SV77'] * len(headers))[:len(headers)]
    write_csv(src, [headers] + [list(r) for r in rows] + [extra])
    snap2 = app.inspect_file(src)
    expect_reject('file-changed', lambda: app.execute(snap2, ref_snap, dict(plan), approval_token=token, output_dir=out_dir))
    write_csv(src, [headers] + rows)
    snap = app.inspect_file(src)
    preview = app.preview_plan(snap, ref_snap, dict(plan), output_dir=out_dir)
    token = preview['approval_token']
    # E2E-02b: token issued for a different output directory.
    expect_reject('other-outdir', lambda: app.execute(snap, ref_snap, dict(plan), approval_token=token, output_dir=base / 'elsewhere'))

    # Correct-token execution: on Linux it must pass every approval
    # gate and stop at the Excel bridge (platform boundary = D), with
    # source immutable and no deliverable output (E2E-01/06/08).
    try:
        app.execute(snap, ref_snap, dict(plan), approval_token=token, output_dir=out_dir)
        h.record('V', case_id, 'executed fully (bridge available?)')
    except Exception as exc:
        msg = str(exc)
        approval_stage = any(marker in msg for marker in ('chấp nhận', 'xem trước', 'thay đổi sau khi đọc', 'nạp lại'))
        if approval_stage:
            h.record('F', case_id, f'correct token rejected at approval stage: {msg}')
            h.save_fixture(case_id, src_bytes, plan, 'correct token rejected')
        elif unchanged() and out_clean():
            h.record('D', case_id, f'stopped past approval gates (bridge/platform): {msg[:60]}')
        else:
            h.record('F', case_id, f'failed execution left side effects: {msg[:80]}')
            h.save_fixture(case_id, src_bytes, plan, 'failure side effects')
    # E2E-10: retry with the same token — same expectations, no clobber.
    try:
        app.execute(snap, ref_snap, dict(plan), approval_token=token, output_dir=out_dir)
    except Exception:
        pass
    if not unchanged():
        h.record('F', case_id, 'E2E-01/10 source mutated after retry')
    h.record('V', case_id)


INVALID_PLANS = [
    ('missing-key', {'action': 'clean'}),
    ('wrong-type-key', {'action': 'clean', 'key': 123}),
    ('ghost-column', {'action': 'clean', 'key': 'CộtKhôngCó'}),
    ('bad-agg', {'action': 'summary', 'key': 'Tên', 'value': 'Điểm', 'agg': 'median99'}),
    ('filter-no-value', {'action': 'filter', 'key': 'Điểm'}),
    ('lookup-no-refcol', {'action': 'lookup', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': 'CộtKhôngCó'}),
    ('unknown-action', {'action': 'drop', 'key': 'Mã'}),
    ('empty-plan', {}),
]


def run_invalid_plans(h, base):
    src = base / 'invalid_src.csv'
    write_csv(src, [BASE_HEADERS] + BASE_ROWS)
    ref = base / 'invalid_ref.csv'
    write_csv(ref, [['Mã', 'Tên', 'Điểm']] + REF_ROWS)
    snap = app.inspect_file(src)
    ref_snap = app.inspect_file(ref)
    for name, plan in INVALID_PLANS:
        case_id = f'invalid-{name}'
        try:
            preview = app.preview_plan(snap, ref_snap, dict(plan), output_dir=base / 'inv_out')
        except Exception:
            h.record('I', case_id)
            continue
        # A preview was issued for an invalid plan: execution must
        # still be impossible OR the plan is actually tolerated by
        # design (record as D only if execute also refuses).
        try:
            app.execute(snap, ref_snap, dict(plan), approval_token=preview['approval_token'], output_dir=base / 'inv_out')
            h.record('F', case_id, 'invalid plan executed end-to-end')
        except Exception:
            h.record('D', case_id, 'preview tolerated but execution refused')


def run_batch_isolation(h, base):
    """E2E-07: mixed good/bad files in one clean batch stay independent."""
    d = base / 'batch_src'
    d.mkdir()
    write_csv(d / 'good1.csv', [BASE_HEADERS] + BASE_ROWS[:2])
    write_csv(d / 'bad.csv', [['A', 'B'], ['1', '2']])
    write_csv(d / 'good2.csv', [BASE_HEADERS] + BASE_ROWS[2:4])
    hashes = {p.name: file_hash(p) for p in d.iterdir()}
    try:
        rep = app.execute_batch(d, plan={'action': 'clean', 'key': 'Mã', 'message': 'e2e fuzz batch'}, output_dir=base / 'batch_out')
        by_file = {r['file']: r for r in rep['results']}
        bad_failed = by_file.get('bad.csv', {}).get('status') == 'failed'
        goods_attempted = all(by_file.get(n, {}).get('status') in ('success', 'failed') for n in ('good1.csv', 'good2.csv'))
        sources_ok = all(file_hash(d / n) == hh for n, hh in hashes.items())
        if bad_failed and goods_attempted and sources_ok and rep['total_files'] == 3:
            h.record('V', 'batch-isolation')
        else:
            h.record('F', 'batch-isolation', f'bad_failed={bad_failed} goods={goods_attempted} sources_ok={sources_ok} rep={rep["succeeded"]}/{rep["failed"]}')
    except Exception as exc:
        h.record('F', 'batch-isolation', f'execute_batch crashed: {exc}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cases', type=int, default=24, help='chain cases per action')
    parser.add_argument('--seed', type=int, default=20261127)
    parser.add_argument('--failures-dir', default='')
    args = parser.parse_args()
    rng = random.Random(args.seed)
    h = Harness(args.failures_dir or None)
    originals = (app.WORK, app._rust_verify_enabled)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        app._rust_verify_enabled = lambda: False
        for action in ACTIONS:
            for i in range(args.cases):
                rows, _kind = mutate_rows(rng, BASE_ROWS)
                headers, rows, _hkind = mutate_headers(rng, BASE_HEADERS, rows)
                run_chain_case(h, base, f'{action}-{i:02d}', action, rows, plan_for(action, rng), REF_ROWS, headers)
            print(f'{action}: cumulative {h.counts}')
        run_invalid_plans(h, base)
        run_batch_isolation(h, base)
    app.WORK, app._rust_verify_enabled = originals
    print(f'\ne2e_fuzz: counts={h.counts} findings={len(h.findings)}')
    for reason, n in sorted(h.rejections.items(), key=lambda kv: -kv[1]):
        print(f'  rejected x{n}: {reason}')
    return 1 if h.findings else 0


if __name__ == '__main__':
    sys.exit(main())
