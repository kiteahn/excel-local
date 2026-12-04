"""R4.3 failure-injection at the APP level: timeout, crash, recovery.

The soak harness (qa/sidecar_soak.py) covers process hygiene of raw
sidecar calls. This file covers what the CTO asked at the application
layer: a hanging or crashing engine must fail the affected files
(never turn into a successful verify, never write a report, never fall
back to a second execution), the parent must not hang, no orphan
processes may remain, and the NEXT execution with a healthy engine
must work normally again (the architecture is stateless per call, so
recovery is simply "the next subprocess starts clean").

Skips the Rust-dependent parts when the real binary is not built; the
fake-engine cases always run.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import os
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
    path.write_text('#!/usr/bin/env python3\nimport sys, json, time, os\n' + body, encoding='utf-8')
    path.chmod(0o755)
    return path


def leftover_fake_processes(marker):
    hits = []
    proc = Path('/proc')
    if not proc.exists():
        return hits
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if marker in (entry / 'cmdline').read_text(errors='ignore'):
                hits.append(int(entry.name))
        except OSError:
            continue
    return hits


def run():
    originals = (app._rust_verify_enabled, app._rust_core_path, app.RUST_VERIFY_TIMEOUT, app.WORK)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        src_dir = base / 'sources'
        src_dir.mkdir()
        ref = base / 'ref.csv'
        write_csv(ref, ['Mã', 'Tên', 'Điểm'], [['SV01', 'An', '8'], ['SV02', 'Bình', '7']])
        write_csv(src_dir / 'a.csv', ['Mã', 'Tên', 'Điểm'], [['SV01', 'An', '8'], ['SV02', 'Bình', '6']])
        plan = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': '',
                'selected_columns': 'Tên, Điểm', 'message': 'recovery test'}
        app._rust_verify_enabled = lambda: True

        def batch(name):
            return app.execute_batch(src_dir, reference_path=ref, plan=dict(plan), output_dir=base / name)

        # SR-01: engine hangs -> per-file failure within the timeout,
        # parent not hung, no report, no fallback success.
        hang = make_fake(base / 'fake_hang_marker.py', 'time.sleep(60)\n')
        app._rust_core_path = lambda: hang
        app.RUST_VERIFY_TIMEOUT = 2
        t0 = time.time()
        rep = batch('out_hang')
        elapsed = time.time() - t0
        ok('SR-01 timeout: file failed (not succeeded), bounded time, no report file',
           rep['succeeded'] == 0 and rep['failed'] == 1 and elapsed < 20
           and not list((base / 'out_hang').glob('*.csv')))
        time.sleep(0.3)
        ok('SR-02 timeout: no orphan fake process remains',
           leftover_fake_processes('fake_hang_marker') == [])

        # SR-03: engine crashes mid-work (abort, partial garbage stdout).
        crash = make_fake(base / 'fake_crash_marker.py',
                          "sys.stdout.write('partial junk')\nsys.stdout.flush()\nos.abort()\n")
        app._rust_core_path = lambda: crash
        app.RUST_VERIFY_TIMEOUT = 30
        rep = batch('out_crash')
        ok('SR-03 crash: file failed, no report, failure not masked as success',
           rep['succeeded'] == 0 and rep['failed'] == 1
           and not list((base / 'out_crash').glob('*.csv')))

        if not REAL_BINARY.exists():
            print(f'  [SKIP] Rust binary not built at {REAL_BINARY}; recovery-with-real-engine cases skipped.')
            app._rust_verify_enabled, app._rust_core_path, app.RUST_VERIFY_TIMEOUT, app.WORK = originals
            print(f'\n{len(CHECKS)} recovery checks passed (partial, binary missing).')
            return

        # SR-04: the NEXT execution with the healthy engine works —
        # recovery after both failure modes, results fully correct.
        app._rust_core_path = lambda: REAL_BINARY
        rep = batch('out_recovered')
        ok('SR-04 recovery: next execution via healthy Rust engine succeeds correctly',
           rep['succeeded'] == 1 and rep['results'][0].get('engine') == 'rust'
           and rep['verify_totals']['rows_matched'] == 1
           and rep['verify_totals']['rows_mismatched'] == 1)

    app._rust_verify_enabled, app._rust_core_path, app.RUST_VERIFY_TIMEOUT, app.WORK = originals
    print(f'\nAll {len(CHECKS)} sidecar recovery checks passed.')


if __name__ == '__main__':
    run()
