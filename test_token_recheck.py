"""P1-a tests: approval-token recheck without recomputing the preview.

The token stays a hash of the full preview dict (semantics unchanged —
note it binds the output directory too, so every case below previews
with the same output_dir it executes into; otherwise the case would
be vacuous). What changed: preview_plan registers a cheap fingerprint
of the token's deterministic inputs, and the execution recheck
verifies "token issued for exactly these inputs" against that
registry instead of recomputing the whole verify (~800 ms at 20k
rows) to compare a string. A registry miss falls back to the exact
legacy recomputation.

Required behaviours (CTO): changed source/reference file after
preview -> rejected; changed plan -> rejected; changed export
options -> rejected; foreign token -> rejected; correct token ->
executes, with report bytes identical to the legacy path; L-06-style
mid-read change detection untouched (test_safety_limits).
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import hashlib
import json
import tempfile
from pathlib import Path

import app

CHECKS = []


def ok(name, cond):
    assert cond, name
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def write_csv(path, rows):
    path.write_text('\n'.join(','.join(str(c) for c in r) for r in rows) + '\n', encoding='utf-8')


SRC_ROWS = [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '8'], ['SV02', 'Bình', '7']]
REF_ROWS = [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '8'], ['SV02', 'Bình', '6']]


def run():
    originals = (app.WORK, app._rust_verify_enabled)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        app._rust_verify_enabled = lambda: False
        src = base / 'src.csv'
        ref = base / 'ref.csv'
        write_csv(src, SRC_ROWS)
        write_csv(ref, REF_ROWS)
        plan = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': '',
                'selected_columns': 'Tên, Điểm', 'message': 'token test'}

        def fresh():
            return app.inspect_file(src), app.inspect_file(ref)

        def issue(out_dir, s=None, r=None, p=None, pdf=False):
            s = s if s is not None else app.inspect_file(src)
            r = r if r is not None else app.inspect_file(ref)
            return app.preview_plan(s, r, dict(p or plan), export_pdf=pdf, output_dir=out_dir)['approval_token']

        def rejects(name, fn):
            try:
                fn()
            except ValueError:
                ok(name, True)
                return
            ok(name, False)

        s_snap, r_snap = fresh()

        # TR-01: the token itself is byte-identical to the legacy formula
        # (sha256 of the preview dict without the token field).
        preview = app.preview_plan(s_snap, r_snap, dict(plan), output_dir=base / 'out1')
        token = preview['approval_token']
        legacy = dict(preview)
        legacy.pop('approval_token')
        expect = hashlib.sha256(json.dumps(legacy, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str).encode('utf-8')).hexdigest()
        ok('TR-01 token value unchanged (legacy formula)', token == expect)

        # TR-02: correct token executes via the registry fast path:
        # preview_plan is NOT recomputed during execution and run_verify
        # runs exactly once (the execution itself).
        counts = {'preview': 0, 'verify': 0}
        orig_preview, orig_verify = app.preview_plan, app.run_verify

        def counting_preview(*a, **kw):
            counts['preview'] += 1
            return orig_preview(*a, **kw)

        def counting_verify(*a, **kw):
            counts['verify'] += 1
            return orig_verify(*a, **kw)

        app.preview_plan, app.run_verify = counting_preview, counting_verify
        try:
            report = app.execute(s_snap, r_snap, dict(plan), approval_token=token, output_dir=base / 'out1')
        finally:
            app.preview_plan, app.run_verify = orig_preview, orig_verify
        ok('TR-02 fast path: execute succeeds, preview_plan NOT recomputed, verify runs once',
           counts['preview'] == 0 and counts['verify'] == 1 and Path(report['output']).exists())
        fast_bytes = Path(report['output']).read_bytes()

        # TR-03: cold registry -> legacy fallback still succeeds and the
        # report bytes are identical.
        token2 = issue(base / 'out2', s_snap, r_snap)
        app._ISSUED_PREVIEWS.clear()
        report2 = app.execute(s_snap, r_snap, dict(plan), approval_token=token2, output_dir=base / 'out2')
        ok('TR-03 cold registry: legacy fallback succeeds, report bytes identical',
           Path(report2['output']).read_bytes() == fast_bytes)

        # TR-04: source file changed after preview (re-inspected, so the
        # snapshot hash/digest moved) -> token no longer matches.
        token4 = issue(base / 'out3', s_snap, r_snap)
        write_csv(src, [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '9'], ['SV02', 'Bình', '7']])
        s2, r2 = fresh()
        rejects('TR-04 changed source file after preview rejected',
                lambda: app.execute(s2, r2, dict(plan), approval_token=token4, output_dir=base / 'out3'))
        write_csv(src, SRC_ROWS)

        # TR-05: reference file changed after preview -> rejected.
        token5 = issue(base / 'out4', s_snap, r_snap)
        write_csv(ref, [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '8'], ['SV02', 'Bình', '5']])
        s3, r3 = fresh()
        rejects('TR-05 changed reference file after preview rejected',
                lambda: app.execute(s3, r3, dict(plan), approval_token=token5, output_dir=base / 'out4'))
        write_csv(ref, REF_ROWS)

        # TR-06: file changed on disk WITHOUT re-inspect -> the
        # execution-stage hash re-check still rejects (the fast path
        # must not skip it).
        token6 = issue(base / 'out5', s_snap, r_snap)
        write_csv(src, [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '9'], ['SV02', 'Bình', '7']])
        rejects('TR-06 file changed on disk after preview rejected at hash re-check',
                lambda: app.execute(s_snap, r_snap, dict(plan), approval_token=token6, output_dir=base / 'out5'))
        write_csv(src, SRC_ROWS)

        # TR-07: plan changed after preview -> rejected.
        token7 = issue(base / 'out6', s_snap, r_snap)
        rejects('TR-07 changed plan after preview rejected',
                lambda: app.execute(s_snap, r_snap, dict(plan, selected_columns='Tên'), approval_token=token7, output_dir=base / 'out6'))

        # TR-08: export option changed -> rejected (export_pdf is one
        # of the token's inputs).
        token8 = issue(base / 'out7', s_snap, r_snap)
        rejects('TR-08 changed export_pdf after preview rejected',
                lambda: app.execute(s_snap, r_snap, dict(plan), export_pdf=True, approval_token=token8, output_dir=base / 'out7'))

        # TR-09: a token issued for different data -> rejected here.
        other_src = base / 'other.csv'
        write_csv(other_src, SRC_ROWS)
        o_snap = app.inspect_file(other_src)
        foreign = app.preview_plan(o_snap, r_snap, dict(plan), output_dir=base / 'out8')['approval_token']
        rejects('TR-09 foreign token rejected',
                lambda: app.execute(s_snap, r_snap, dict(plan), approval_token=foreign, output_dir=base / 'out8'))

        # TR-10: batch flow — after P1-a the token recheck no longer
        # recomputes (3 -> 2 run_verify per file); after P1-b the
        # execution reuses the preview's checked result inside the
        # batch (2 -> 1). Totals unchanged.
        src_dir = base / 'batch_src'
        src_dir.mkdir()
        (src_dir / 'a.csv').write_bytes(src.read_bytes())
        counts2 = {'verify': 0}

        def counting_verify2(*a, **kw):
            counts2['verify'] += 1
            return orig_verify(*a, **kw)

        app.run_verify = counting_verify2
        try:
            rep = app.execute_batch(src_dir, reference_path=ref, plan=dict(plan), output_dir=base / 'batch_out')
        finally:
            app.run_verify = orig_verify
        ok('TR-10 batch: succeeds with run_verify x1 per file (was x3 before P1-a/P1-b)',
           rep['succeeded'] == 1 and counts2['verify'] == 1
           and rep['verify_totals']['rows_matched'] == 1
           and rep['verify_totals']['rows_mismatched'] == 1)

    app.WORK, app._rust_verify_enabled = originals
    print(f'\nAll {len(CHECKS)} token-recheck checks passed.')


if __name__ == '__main__':
    run()
