"""R1 integration tests: Batch Verify routed through the Rust sidecar.

Covers the CTO's R1 conditions: feature flag default OFF (Python behaviour
unchanged), ON routes CSV verify to Rust with identical results and report
bytes, fallback happens ONLY when the binary is missing before execution,
and every post-spawn failure (exit code, timeout, garbage output, wrong
request_id, inconsistent summary) fails the file WITHOUT falling back —
no double execution, no overwritten reports. Approval stays in Python:
a wrong token raises before the engine is ever invoked.

Rust-dependent cases skip cleanly when the sidecar binary is not built
(e.g. Python-only CI); build it with: cd rust-core && cargo build --release.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import app

CHECKS = []
REAL_BINARY = app._rust_core_path()


def ok(name, cond):
    assert cond, name
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def write_csv(path, header, rows):
    lines = [','.join(header)] + [','.join(str(c) for c in r) for r in rows]
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def make_fake(path, body):
    path.write_text('#!/usr/bin/env python3\nimport sys, json, time\n' + body, encoding='utf-8')
    path.chmod(0o755)
    if os.name == 'nt':
        cmd = path.with_suffix('.cmd')
        cmd.write_text(f'@echo off\r\n"{sys.executable}" -X utf8 "{path}" %*\r\n', encoding='utf-8')
        return cmd
    return path


def run():
    originals = (app._rust_verify_enabled, app._rust_core_path, app.RUST_VERIFY_TIMEOUT, app.WORK)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        src_dir = base / 'sources'
        src_dir.mkdir()
        ref = base / 'ref.csv'
        write_csv(ref, ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'], ['SV02', 'Bình', '7'],
            ['SV03', 'Cúc', '9'], ['SV03', 'Cúc Trùng', '9']])
        write_csv(src_dir / 'a_match.csv', ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'], ['SV02', 'Bình', '7']])
        write_csv(src_dir / 'b_mismatch.csv', ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'], ['SV02', 'Bình', '6']])
        write_csv(src_dir / 'c_mixed.csv', ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV99', 'Không Có', '5'], ['', 'Trống', '1'], ['SV03', 'Cúc', '9']])
        plan = {'action': 'verify', 'key': 'Mã SV', 'ref_key': 'Mã SV', 'ref_value': '',
                'selected_columns': 'Họ tên, Điểm', 'message': 'rust engine test'}

        def batch(out_name):
            return app.execute_batch(src_dir, reference_path=ref, plan=dict(plan), output_dir=base / out_name)

        # RE-01: flag OFF (default) — pure Python, engines labelled python.
        app._rust_verify_enabled = lambda: False
        rep_off = batch('out_off')
        ok('RE-01 flag OFF: 3/3 thanh cong, engine=python, totals dung',
           rep_off['succeeded'] == 3
           and all(r.get('engine') == 'python' for r in rep_off['results'])
           and rep_off['verify_totals']['rows_matched'] == 3
           and rep_off['verify_totals']['rows_mismatched'] == 1)
        off_bytes = {r['file']: Path(r['output']).read_bytes() for r in rep_off['results']}

        if not REAL_BINARY.exists():
            print(f'  [SKIP] Rust binary not built at {REAL_BINARY}; ON/fallback/failure cases skipped.')
            app._rust_verify_enabled, app._rust_core_path, app.RUST_VERIFY_TIMEOUT, app.WORK = originals
            print(f'\n{len(CHECKS)} rust-engine checks passed (partial, binary missing).')
            return

        # RE-02: flag ON with the real binary — identical outcomes and bytes.
        app._rust_verify_enabled = lambda: True
        app._rust_core_path = lambda: REAL_BINARY
        rep_on = batch('out_on')
        ok('RE-02 flag ON: 3/3 thanh cong, engine=rust, totals khop ban Python',
           rep_on['succeeded'] == 3
           and all(r.get('engine') == 'rust' for r in rep_on['results'])
           and rep_on['verify_totals'] == rep_off['verify_totals'])
        ok('RE-03 bao cao CSV cua Rust byte-identical voi ban Python tung file',
           all(Path(r['output']).read_bytes() == off_bytes[r['file']] for r in rep_on['results']))

        # RE-04: flag ON, binary missing -> single Python fallback per file.
        app._rust_core_path = lambda: base / 'no-such-binary'
        rep_fb = batch('out_fb')
        ok('RE-04 binary thieu: fallback Python dung 1 lan, engine=python-fallback, totals khop',
           rep_fb['succeeded'] == 3
           and all(r.get('engine') == 'python-fallback' for r in rep_fb['results'])
           and rep_fb['verify_totals'] == rep_off['verify_totals'])

        # RE-05: engine exits 1 -> files fail, NO fallback, no reports.
        fake_exit = make_fake(base / 'fake_exit.py',
                              "req = json.load(sys.stdin)\n"
                              "print(json.dumps({'protocol_version': 1, 'request_id': req.get('request_id'), 'status': 'error', 'error': {'code': 'boom', 'message': 'fake failure'}}))\n"
                              "sys.exit(1)\n")
        app._rust_core_path = lambda: fake_exit
        rep_e1 = batch('out_e1')
        ok('RE-05 engine exit 1: ca 3 file that bai, khong fallback, khong bao cao CSV',
           rep_e1['succeeded'] == 0 and rep_e1['failed'] == 3
           and all('Rust' in (r['error'] or '') for r in rep_e1['results'])
           and not list((base / 'out_e1').glob('*_verify_*.csv')))

        # RE-06: engine times out -> uncertain failure, no fallback.
        fake_sleep = make_fake(base / 'fake_sleep.py', "import os; os.close(1); os.close(2); time.sleep(5)\n")
        app._rust_core_path = lambda: fake_sleep
        app.RUST_VERIFY_TIMEOUT = 1
        started = time.time()
        rep_to = batch('out_to')
        elapsed = time.time() - started
        app.RUST_VERIFY_TIMEOUT = originals[2]
        ok('RE-06 engine timeout: that bai voi trang thai chua xac dinh, khong chay lai',
           rep_to['succeeded'] == 0 and rep_to['failed'] == 3
           and all('chưa xác định' in (r['error'] or '') for r in rep_to['results'])
           and elapsed < 12)

        # RE-07: garbage stdout -> rejected as engine error.
        fake_garbage = make_fake(base / 'fake_garbage.py', "print('hello, not json')\n")
        app._rust_core_path = lambda: fake_garbage
        rep_g = batch('out_g')
        ok('RE-07 engine tra rac: that bai, khong fallback',
           rep_g['succeeded'] == 0 and rep_g['failed'] == 3)

        # RE-08: wrong request_id echo -> rejected.
        fake_wrongid = make_fake(base / 'fake_wrongid.py',
                                 "req = json.load(sys.stdin)\n"
                                 "print(json.dumps({'protocol_version': 1, 'request_id': 'someone-else', 'status': 'ok', 'result': {}}))\n")
        app._rust_core_path = lambda: fake_wrongid
        rep_w = batch('out_w')
        ok('RE-08 request_id khong khop: tu choi ket qua, that bai',
           rep_w['succeeded'] == 0 and rep_w['failed'] == 3)

        # RE-09: well-formed but internally inconsistent summary -> rejected.
        fake_badsum = make_fake(base / 'fake_badsum.py',
                                "req = json.load(sys.stdin)\n"
                                "p = req['params']\n"
                                "summary = {'action': 'verify', 'source_rows': 2, 'reference_rows': 4, 'compared_columns': 2, 'matched_rows': 99, 'mismatch_rows': 0, 'missing_rows': 0, 'duplicate_ref_rows': 0, 'blank_key_rows': 0, 'extra_ref_rows': 0, 'reference_duplicate_keys': 0, 'cells_compared': 0, 'cells_mismatch': 0}\n"
                                "open(p['output_csv'], 'w').close()\n"
                                "print(json.dumps({'protocol_version': 1, 'request_id': req.get('request_id'), 'status': 'ok', 'result': {'summary': summary, 'issues': [], 'extra_ref_keys': [], 'output_csv': p['output_csv']}}))\n")
        app._rust_core_path = lambda: fake_badsum
        rep_b = batch('out_b')
        ok('RE-09 summary mau thuan noi tai: tu choi, that bai, khong coi la thanh cong',
           rep_b['succeeded'] == 0 and rep_b['failed'] == 3)

        # RE-10: approval is checked in Python BEFORE the engine can run.
        app._rust_core_path = lambda: REAL_BINARY
        src = app.inspect_file(src_dir / 'a_match.csv')
        ref_snap = app.inspect_file(ref)
        out_dir = base / 'out_token'
        bad = 'sai'
        try:
            app.execute(src, ref_snap, dict(plan), approval_token=bad, output_dir=out_dir)
            ok('RE-10 token sai: execute chan truoc khi goi Rust', False)
        except ValueError:
            ok('RE-10 token sai: execute chan truoc khi goi Rust, khong co bao cao nao',
               not out_dir.exists() or not list(out_dir.glob('*_verify_*.csv')))

        # RE-11: single-file execute through Rust carries engine + JSON twin.
        plan1 = dict(plan)
        prev = app.preview_plan(src, ref_snap, plan1, output_dir=base / 'out_single')
        tok = prev['approval_token']
        rep1 = app.execute(src, ref_snap, plan1, approval_token=tok, output_dir=base / 'out_single')
        twin = Path(rep1['output']).with_suffix('.json')
        ok('RE-11 execute don le qua Rust: verify_engine=rust, JSON twin day du',
           rep1.get('verify_engine') == 'rust' and twin.exists()
           and json.loads(twin.read_text(encoding='utf-8'))['verify_engine'] == 'rust')

        # RE-12: the binary itself refuses a changed source (hash guard).
        req = {'protocol_version': 1, 'request_id': 'hash-1', 'action': 'verify_csv',
               'params': {'source': str(src_dir / 'a_match.csv'), 'reference': str(ref),
                          'key': 'Mã SV', 'ref_key': 'Mã SV', 'compare_columns': ['Điểm'],
                          'output_csv': str(base / 'hash_out.csv'),
                          'source_sha256': '0' * 64, 'reference_sha256': ''}}
        proc = subprocess.run([str(REAL_BINARY)], input=json.dumps(req), capture_output=True, text=True, timeout=10)
        ok('RE-12 hash nguon sai: Rust tu choi voi code source_changed, exit 1',
           proc.returncode == 1 and json.loads(proc.stdout)['error']['code'] == 'source_changed')

        # RE-13: usage still records batch=True for Rust-routed files.
        events = [json.loads(ln) for ln in (app.WORK / 'usage-log.jsonl').read_text(encoding='utf-8').splitlines() if ln.strip()]
        rust_events = [e for e in events if e.get('action') == 'verify' and e.get('batch')]
        ok('RE-13 usage: cac lan chay batch (ke ca qua Rust) deu ghi batch=True',
           len(rust_events) >= 9 and all(e.get('batch') for e in rust_events))

    app._rust_verify_enabled, app._rust_core_path, app.RUST_VERIFY_TIMEOUT, app.WORK = originals
    print(f'\nAll {len(CHECKS)} rust-engine checks passed.')


if __name__ == '__main__':
    run()
