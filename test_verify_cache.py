"""P1-b tests: verify-result cache inside one execute_batch (PB-01..10).

The cache is a pure performance detail: key = source hash + reference
hash + snapshot digest (parsed content/metadata, hence dialect) +
full plan + engine tag. It is populated/consumed only around the
Python run_verify, only after validate_plan and the file-hash
re-checks, lives for one execute_batch call, and never stores errors.
The Rust path never consults it.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import tempfile
from pathlib import Path

import app

CHECKS = []


def ok(name, cond):
    assert cond, name
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def write_csv(path, rows, delimiter=','):
    path.write_text('\n'.join(delimiter.join(str(c) for c in r) for r in rows) + '\n', encoding='utf-8')


SRC_ROWS = [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '8'], ['SV02', 'Bình', '7']]
REF_ROWS = [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '8'], ['SV02', 'Bình', '6']]
PLAN = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': '',
        'selected_columns': 'Tên, Điểm', 'message': 'cache test'}


class VerifyCounter:
    def __init__(self):
        self.calls = 0
        self.orig = app.run_verify

    def __enter__(self):
        orig = self.orig

        def counting(*a, **kw):
            self.calls += 1
            return orig(*a, **kw)

        app.run_verify = counting
        return self

    def __exit__(self, *exc):
        app.run_verify = self.orig
        return False


def run():
    originals = (app.WORK, app._rust_verify_enabled)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        app._rust_verify_enabled = lambda: False
        ref = base / 'ref.csv'
        write_csv(ref, REF_ROWS)

        def batch_dir(name, files):
            d = base / name
            d.mkdir()
            for fname, rows, delim in files:
                write_csv(d / fname, rows, delim)
            return d

        # PB-01 + PB-06: two IDENTICAL source files (one matched row,
        # one mismatched row). run_verify must run exactly ONCE for the
        # whole batch: file 1 preview computes, its execution hits,
        # file 2 preview hits. Mismatch results are complete verify
        # results and are cacheable.
        d1 = batch_dir('b1', [('a.csv', SRC_ROWS, ','), ('b.csv', SRC_ROWS, ',')])
        with VerifyCounter() as vc:
            rep = app.execute_batch(d1, reference_path=ref, plan=dict(PLAN), output_dir=base / 'o1')
        ok('PB-01 identical inputs -> cache hit (run_verify x1 for 2 files)',
           rep['succeeded'] == 2 and vc.calls == 1)
        ok('PB-06 valid mismatch result cached (totals from cache are correct)',
           rep['verify_totals']['rows_matched'] == 2 and rep['verify_totals']['rows_mismatched'] == 2)

        # PB-02: two DIFFERENT source files -> one compute per file
        # (execution hits its own preview), never a cross-file hit.
        other_rows = [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '8'], ['SV03', 'Chi', '9']]
        d2 = batch_dir('b2', [('a.csv', SRC_ROWS, ','), ('c.csv', other_rows, ',')])
        with VerifyCounter() as vc:
            rep2 = app.execute_batch(d2, reference_path=ref, plan=dict(PLAN), output_dir=base / 'o2')
        ok('PB-02 different source hash -> cache miss per file (run_verify x2)',
           rep2['succeeded'] == 2 and vc.calls == 2)

        # PB-08: a new batch never reuses the previous batch's cache.
        with VerifyCounter() as vc:
            rep3 = app.execute_batch(d1, reference_path=ref, plan=dict(PLAN), output_dir=base / 'o3')
        ok('PB-08 next batch does not reuse previous cache (run_verify x1 again)',
           rep3['succeeded'] == 2 and vc.calls == 1)

        # Key-level checks (PB-03/04/05): build real snapshots and
        # compare _verify_cache_key outputs.
        src = base / 'k_src.csv'
        write_csv(src, SRC_ROWS)
        ref_b = base / 'ref_b.csv'
        write_csv(ref_b, [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '8'], ['SV02', 'Bình', '5']])
        s_snap = app.inspect_file(src)
        r_snap = app.inspect_file(ref)
        rb_snap = app.inspect_file(ref_b)
        key_base = app._verify_cache_key(s_snap, r_snap, dict(PLAN))
        ok('PB-03 different reference hash -> different key',
           app._verify_cache_key(s_snap, rb_snap, dict(PLAN)) != key_base)

        semi = base / 'k_semi.csv'
        write_csv(semi, SRC_ROWS, ';')
        semi_snap = app.inspect_file(semi)
        ok('PB-04 different dialect (same logical rows) -> different key',
           semi_snap['data'] == s_snap['data'] and app._verify_cache_key(semi_snap, r_snap, dict(PLAN)) != key_base)
        ok('PB-05 different verify options (plan) -> different key',
           app._verify_cache_key(s_snap, r_snap, dict(PLAN, selected_columns='Tên')) != key_base)

        # PB-07: errors are never cached. A run_verify that raises on
        # its first call only: file a fails at preview, file b (same
        # content) must compute on its own and succeed — proving the
        # failure left nothing in the cache to reuse.
        orig_verify = app.run_verify
        state = {'calls': 0}

        def flaky(*a, **kw):
            state['calls'] += 1
            if state['calls'] == 1:
                raise RuntimeError('boom')
            return orig_verify(*a, **kw)

        app.run_verify = flaky
        try:
            rep4 = app.execute_batch(d1, reference_path=ref, plan=dict(PLAN), output_dir=base / 'o4')
        finally:
            app.run_verify = orig_verify
        ok('PB-07 exception not cached (first file fails, identical second file computes and succeeds)',
           rep4['succeeded'] == 1 and rep4['failed'] == 1 and state['calls'] == 2)

        # PB-09: with the Rust engine on, execution is produced by Rust
        # for every file; the Python cache is never consulted for the
        # execution (the sidecar is invoked per file).
        real_path = app._rust_core_path()
        if real_path is not None and real_path.exists():
            rust_calls = {'n': 0}
            orig_rust = app._rust_verify_report

            def counting_rust(*a, **kw):
                rust_calls['n'] += 1
                return orig_rust(*a, **kw)

            app._rust_verify_report = counting_rust
            app._rust_verify_enabled = lambda: True
            app._rust_core_path = lambda: real_path
            try:
                rep5 = app.execute_batch(d1, reference_path=ref, plan=dict(PLAN), output_dir=base / 'o5')
            finally:
                app._rust_verify_report = orig_rust
                app._rust_verify_enabled = lambda: False
            ok('PB-09 Rust engine executes per file, Python cache not used for execution',
               rep5['succeeded'] == 2 and rust_calls['n'] == 2
               and all(r.get('engine') == 'rust' for r in rep5['results']))
        else:
            ok('PB-09 Rust engine executes per file (SKIPPED: binary not built)', True)

        # PB-10: cache populated by a preview, then the file changes on
        # disk -> execution is still rejected at the hash re-check
        # before any cached result can be used.
        cache = {}
        s_snap2 = app.inspect_file(src)
        r_snap2 = app.inspect_file(ref)
        tok = app.preview_plan(s_snap2, r_snap2, dict(PLAN), output_dir=base / 'o6', _verify_cache=cache)['approval_token']
        assert len(cache) == 1
        write_csv(src, [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', '9'], ['SV02', 'Bình', '7']])
        try:
            app.execute(s_snap2, r_snap2, dict(PLAN), approval_token=tok, output_dir=base / 'o6', _verify_cache=cache)
            rejected = False
        except ValueError:
            rejected = True
        ok('PB-10 file changed between preview and execute rejected despite populated cache', rejected)
        write_csv(src, SRC_ROWS)

    app.WORK, app._rust_verify_enabled = originals
    print(f'\nAll {len(CHECKS)} verify-cache checks passed.')


if __name__ == '__main__':
    run()
