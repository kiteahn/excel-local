"""R4.4 equal-conditions benchmark: Python vs Rust verify, two tiers.

Tier 1 - CORE (pure processing; does NOT represent app performance):
  Python components, timed separately on the same bytes:
    parse        = app._load_csv_full on both files (decode + sniff +
                   csv parse + load limits - the app's real parse path)
    verify+render= app.run_verify on pre-inspected snapshots + rendering
                   the report CSV in memory exactly as _execute_impl does
  Rust: one verify_csv subprocess call with the sniffed dialects (the
  integrated F1 shape). The call includes spawn + IPC + parse + verify
  + report write to disk; a "pure" estimate subtracts the measured
  spawn+IPC baseline (median call on a 2-row fixture) and is labelled
  an estimate. Rust report writing stays inside its number, which
  favours Python in this tier.

Tier 2 - END-TO-END (what the user actually pays):
  app.execute_batch on a one-file folder, flag OFF (Python) vs flag ON
  (Rust), including internal inspect, validation, hashing, verify and
  report CSV + JSON writes. The standalone inspect cost (the preview
  both paths share) is also timed separately as a breakdown line.

Protocol: fixtures are deterministic (seed 42, ~10% mismatched cells),
2,000 and 20,000 rows. Output equivalence (summary + report bytes) is
verified BEFORE any timing is accepted. Warm-up: 5 runs per config,
declared here and discarded. Warm runs: 100 per config. Cold runs: 5
per E2E config, each in a fresh interpreter process (so the number
includes interpreter start + imports for both engines alike), via
--cold-one. Raw timings are written to bench_r44_raw.json next to this
file. Peak RSS: harness VmHWM for in-process Python configs, child
ru_maxrss for sidecar configs.

Numbers come from a shared, throttled Linux VM: they support relative
comparison on this machine, not absolute product claims.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import csv
import io
import json
import os
import platform
import random
import resource
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'rust-core'))
import app  # noqa: E402
import equivalence as eq  # noqa: E402

BINARY = eq.BINARY
WARMUP = 5
RUNS = 100
SIZES = (2000, 20000)
RAW = {'meta': {}, 'configs': {}}


def pct(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))]


def stats(values):
    return {'n': len(values), 'p50': pct(values, .5), 'p95': pct(values, .95),
            'p99': pct(values, .99), 'min': min(values), 'max': max(values)}


def timed(fn, runs=RUNS, warmup=WARMUP):
    for _ in range(warmup):
        fn()
    values = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        values.append(time.perf_counter() - t0)
    return values


def write_fixture(base, rows):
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
                diem = (diem + 3) % 11
            f.write(f'SV{i:06d},Sinh viên {i},{diem},L{i % 40}\n')
    return src, ref


PLAN = {'key': 'Mã SV', 'ref_key': 'Mã SV', 'selected_columns': 'Họ tên, Điểm, Lớp', 'allow_dates': False}
BATCH_PLAN = {'action': 'verify', 'key': 'Mã SV', 'ref_key': 'Mã SV', 'ref_value': '',
              'selected_columns': 'Họ tên, Điểm, Lớp', 'message': 'benchmark r4.4'}


def render_report(checked):
    buf = io.StringIO(newline='')
    writer = csv.writer(buf)
    writer.writerow(['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'])
    for issue in checked['issues']:
        writer.writerow([issue['row'], issue['key'], issue['column'], issue['source_value'], issue['reference_value'], issue['status']])
    for key in checked['extra_ref_keys']:
        writer.writerow(['', key, '', '', '', 'Chỉ có trong file đối chiếu'])
    return buf.getvalue()


def rust_call(src, ref, out, dialects=None):
    kw = {}
    if dialects:
        kw = {'source_dialect': dialects[0], 'reference_dialect': dialects[1]}
    proc = eq.rust_run(src, ref, PLAN, out, **kw)
    assert proc.returncode == 0, proc.stdout[:300]
    return json.loads(proc.stdout)


def vmhwm_kb():
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmHWM:'):
                return int(line.split()[1])
    except OSError:
        pass
    return -1


def run_configs(base):
    # Spawn+IPC baseline: median full call on a 2-row fixture.
    tiny_src, tiny_ref = write_fixture(base, 2)
    tiny_dialects = (app.inspect_file(tiny_src)['dialect'], app.inspect_file(tiny_ref)['dialect'])
    base_times = []
    for _ in range(50):
        t0 = time.perf_counter()
        rust_call(tiny_src, tiny_ref, base / 'tiny_out.csv', tiny_dialects)
        base_times.append(time.perf_counter() - t0)
    overhead = pct(base_times, .5)
    RAW['configs']['spawn_ipc_baseline_2row'] = {'times': base_times, **stats(base_times)}
    print(f'spawn+IPC baseline (2-row call, median of 50): {overhead * 1000:.2f} ms')

    for rows in SIZES:
        src, ref = write_fixture(base, rows)
        snap_src = app.inspect_file(src)
        snap_ref = app.inspect_file(ref)
        dialects = (snap_src['dialect'], snap_ref['dialect'])

        # Equivalence gate before timing.
        checked, py_bytes = eq.python_expected(src, ref, PLAN)
        resp = rust_call(src, ref, base / f'gate_{rows}.csv', dialects)
        rs_bytes = (base / f'gate_{rows}.csv').read_bytes()
        assert resp['result']['summary'] == checked['summary'] and rs_bytes == py_bytes, f'equivalence gate failed at {rows}'
        print(f'\n=== fixture {rows} rows - equivalence gate PASS ===')

        # Tier 1: Python parse.
        t = timed(lambda: (app._load_csv_full(src), app._load_csv_full(ref)))
        RAW['configs'][f'py_parse_{rows}'] = {'times': t, **stats(t)}
        print(f"  py parse          p50 {pct(t, .5) * 1000:8.1f} ms  p95 {pct(t, .95) * 1000:8.1f}  p99 {pct(t, .99) * 1000:8.1f}")

        # Tier 1: Python verify + report render.
        def py_verify():
            c = app.run_verify(snap_src, snap_ref, dict(PLAN))
            render_report(c)
        t = timed(py_verify)
        RAW['configs'][f'py_verify_render_{rows}'] = {'times': t, **stats(t)}
        print(f"  py verify+render  p50 {pct(t, .5) * 1000:8.1f} ms  p95 {pct(t, .95) * 1000:8.1f}  p99 {pct(t, .99) * 1000:8.1f}")

        # Tier 1: Rust full call (spawn+IPC inside) + pure estimate.
        t = timed(lambda: rust_call(src, ref, base / f'rs_{rows}.csv', dialects))
        RAW['configs'][f'rs_call_{rows}'] = {'times': t, **stats(t)}
        pure = [max(0.0, v - overhead) for v in t]
        RAW['configs'][f'rs_core_est_{rows}'] = {'times': pure, **stats(pure)}
        print(f"  rs call (full)    p50 {pct(t, .5) * 1000:8.1f} ms  p95 {pct(t, .95) * 1000:8.1f}  p99 {pct(t, .99) * 1000:8.1f}")
        print(f"  rs core (est.)    p50 {pct(pure, .5) * 1000:8.1f} ms  (call minus spawn+IPC baseline)")

        # Breakdown: standalone inspect (shared preview cost).
        t = timed(lambda: (app.inspect_file(src), app.inspect_file(ref)))
        RAW['configs'][f'inspect_both_{rows}'] = {'times': t, **stats(t)}
        print(f"  inspect both      p50 {pct(t, .5) * 1000:8.1f} ms  p95 {pct(t, .95) * 1000:8.1f}  p99 {pct(t, .99) * 1000:8.1f}")

        # Tier 2: E2E via execute_batch, one-file folder.
        src_dir = base / f'batch_{rows}'
        src_dir.mkdir(exist_ok=True)
        (src_dir / src.name).write_bytes(src.read_bytes())
        originals = (app._rust_verify_enabled, app._rust_core_path)
        try:
            app._rust_verify_enabled = lambda: False
            t = timed(lambda: app.execute_batch(src_dir, reference_path=ref, plan=dict(BATCH_PLAN), output_dir=base / f'e2e_py_{rows}'))
            RAW['configs'][f'e2e_python_{rows}'] = {'times': t, **stats(t)}
            print(f"  E2E python        p50 {pct(t, .5) * 1000:8.1f} ms  p95 {pct(t, .95) * 1000:8.1f}  p99 {pct(t, .99) * 1000:8.1f}")
            app._rust_verify_enabled = lambda: True
            app._rust_core_path = lambda: BINARY
            t = timed(lambda: app.execute_batch(src_dir, reference_path=ref, plan=dict(BATCH_PLAN), output_dir=base / f'e2e_rs_{rows}'))
            RAW['configs'][f'e2e_rust_{rows}'] = {'times': t, **stats(t)}
            print(f"  E2E rust          p50 {pct(t, .5) * 1000:8.1f} ms  p95 {pct(t, .95) * 1000:8.1f}  p99 {pct(t, .99) * 1000:8.1f}")
        finally:
            app._rust_verify_enabled, app._rust_core_path = originals
    RAW['meta']['harness_vmhwm_kb'] = vmhwm_kb()
    RAW['meta']['child_peak_rss_kb'] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss


def cold_one(rows, engine):
    """One E2E execution in this fresh process; prints seconds."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        src, ref = write_fixture(base, rows)
        src_dir = base / 'batch'
        src_dir.mkdir()
        (src_dir / src.name).write_bytes(src.read_bytes())
        if engine == 'rust':
            app._rust_verify_enabled = lambda: True
            app._rust_core_path = lambda: BINARY
        t0 = time.perf_counter()
        app.execute_batch(src_dir, reference_path=ref, plan=dict(BATCH_PLAN), output_dir=base / 'out')
        print(f'{time.perf_counter() - t0:.4f}')


def main():
    if len(sys.argv) > 1 and sys.argv[1] == '--cold-one':
        cold_one(int(sys.argv[2]), sys.argv[3])
        return 0
    if not BINARY.exists():
        print(f'SKIP: rust binary not built ({BINARY})')
        return 0
    RAW['meta'] = {'platform': platform.platform(), 'python': sys.version.split()[0],
                   'cpu_count': len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else None,
                   'warmup': WARMUP, 'runs': RUNS, 'sizes': SIZES}
    try:
        RAW['meta']['rustc'] = subprocess.run(['rustc', '--version'], capture_output=True, text=True).stdout.strip()
    except OSError:
        RAW['meta']['rustc'] = 'unknown'
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        run_configs(base)
        # Cold E2E: 5 fresh-interpreter runs per size/engine. 'times' is
        # the full process wall (interpreter + imports + one E2E run);
        # 'internal_times' is the execute_batch call alone inside it.
        for rows in SIZES:
            for engine in ('python', 'rust'):
                vals, internal = [], []
                for _ in range(5):
                    t0 = time.perf_counter()
                    out = subprocess.run([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--cold-one', str(rows), engine],
                                         capture_output=True, text=True, timeout=600)
                    vals.append(time.perf_counter() - t0)
                    internal.append(float(out.stdout.strip().splitlines()[-1]))
                RAW['configs'][f'cold_e2e_{engine}_{rows}'] = {'times': vals, 'internal_times': internal, **stats(vals)}
                print(f'  cold E2E {engine} {rows}: process wall median {pct(vals, .5):.3f} s, execute inside {pct(internal, .5):.3f} s')
    out_path = Path(__file__).resolve().parent / 'bench_r44_raw.json'
    out_path.write_text(json.dumps(RAW, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'\nraw timings written to {out_path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
