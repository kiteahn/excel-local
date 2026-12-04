"""R3 benchmark: Python vs Rust sidecar on identical fixtures (Linux).

Honest end-to-end numbers: the Rust figures INCLUDE process spawn and
JSON protocol cost, because that is what the application would pay.
Fixtures are deterministic (seeded) and sized inside the app's own load
limits. This script changes nothing; it only measures.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import json
import random
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qa'))
import ai_client  # noqa: E402
import app  # noqa: E402
import lookup_golden  # noqa: E402

BINARY = ROOT / 'rust-core' / 'target' / 'release' / 'excel-core'


def bench(fn, repeats):
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t0)
    return statistics.median(times), min(times)


def rust_call(req):
    proc = subprocess.run([str(BINARY)], input=json.dumps(req, ensure_ascii=False),
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout[:200]
    return json.loads(proc.stdout)


def write_verify_fixture(base, rows):
    rnd = random.Random(42)
    src = base / f'src_{rows}.csv'
    ref = base / f'ref_{rows}.csv'
    with open(ref, 'w', encoding='utf-8') as f:
        f.write('Mã SV,Họ tên,Điểm,Lớp\n')
        for i in range(rows):
            f.write(f'SV{i:06d},Sinh viên {i},{rnd.randint(0, 10)},L{i % 40}\n')
    with open(src, 'w', encoding='utf-8') as f:
        f.write('Mã SV,Họ tên,Điểm,Lớp\n')
        for i in range(rows):
            diem = rnd.randint(0, 10)
            if i % 10 == 0:
                diem = (diem + 3) % 11  # ~10% mismatches
            f.write(f'SV{i:06d},Sinh viên {i},{diem},L{i % 40}\n')
    return src, ref


def main():
    print(f'binary: {BINARY} (exists={BINARY.exists()})')
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        # ---- verify: Python run_verify vs Rust verify_csv end-to-end ----
        for rows in (2000, 20000):
            src, ref = write_verify_fixture(base, rows)
            src_snap = app.inspect_file(src)
            ref_snap = app.inspect_file(ref)
            plan = {'key': 'Mã SV', 'ref_key': 'Mã SV', 'selected_columns': 'Họ tên, Điểm, Lớp',
                    'allow_dates': False}
            py_med, py_min = bench(lambda: app.run_verify(src_snap, ref_snap, plan), 5)
            out_csv = base / f'out_{rows}.csv'
            req = {'protocol_version': 1, 'request_id': 'bench', 'action': 'verify_csv',
                   'params': {'source': str(src), 'reference': str(ref), 'key': 'Mã SV',
                              'ref_key': 'Mã SV', 'compare_columns': ['Họ tên', 'Điểm', 'Lớp'],
                              'output_csv': str(out_csv), 'allow_dates': False,
                              'vn_dot_thousands': True}}
            rs_med, rs_min = bench(lambda: rust_call(req), 5)
            print(f'verify {rows:>6} rows: python median {py_med * 1000:8.1f} ms (min {py_min * 1000:8.1f}) | '
                  f'rust e2e median {rs_med * 1000:8.1f} ms (min {rs_min * 1000:8.1f}) | speedup x{py_med / rs_med:.1f}')

        # ---- sidecar spawn overhead (trivial infer request) ----
        trivial = {'protocol_version': 1, 'request_id': 'bench', 'action': 'infer_plan',
                   'params': {'prompt': 'xin chào', 'source_columns': [], 'reference_columns': []}}
        sp_med, _ = bench(lambda: rust_call(trivial), 30)
        print(f'sidecar spawn + protocol round-trip: median {sp_med * 1000:.2f} ms per call')

        # ---- infer: in-process Python vs per-call Rust over the golden set ----
        cases = [(p, list(s), list(r)) for (p, s, r) in lookup_golden.CASES]
        t0 = time.perf_counter()
        for p, s, r in cases:
            ai_client._infer_smart_plan_python(p, s, r)
        py_total = time.perf_counter() - t0
        t0 = time.perf_counter()
        for p, s, r in cases:
            rust_call({'protocol_version': 1, 'request_id': 'bench', 'action': 'infer_plan',
                       'params': {'prompt': p, 'source_columns': s, 'reference_columns': r}})
        rs_total = time.perf_counter() - t0
        n = len(cases)
        print(f'infer {n} golden cases: python in-process {py_total * 1000:.1f} ms total '
              f'({py_total / n * 1000:.3f} ms/call) | rust per-call subprocess {rs_total * 1000:.1f} ms total '
              f'({rs_total / n * 1000:.2f} ms/call, spawn-dominated)')


if __name__ == '__main__':
    main()
