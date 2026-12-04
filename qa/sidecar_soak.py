"""R4.3 sidecar lifecycle soak: 1,000 sequential verify_csv calls.

The app invokes the Rust sidecar as one subprocess per execution, so
the lifecycle questions are: does latency drift over many spawns, do
child processes/FDs/memory leak on the caller side, does a killed
sidecar leave orphans, and does the sidecar exit when its parent dies
(stdin EOF) instead of lingering.

Measurements (stdlib only, Linux /proc based where applicable):
  - per-call latency, reported as p50/p95/p99 for each group of 100
    and overall; first call called out separately (cold start)
  - child/zombie processes of this harness before and after the run
  - open FD count of this harness before and after
  - harness RSS before/after; peak child RSS via RUSAGE_CHILDREN
  - kill -9 mid-request: the process must be gone, no zombie
  - parent-death: a wrapper that spawns the sidecar and exits at once;
    the sidecar must terminate on stdin EOF (no lingering processes)

Exit 1 on any failed hygiene check or any failed call. Skips (exit 0)
when the binary is not built.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import json
import os
import resource
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY = ROOT / 'rust-core' / 'target' / 'release' / 'excel-core'
CALLS = 1000
CHECKS = []


def ok(name, cond, detail=''):
    CHECKS.append((name, bool(cond)))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''))


def pct(values, q):
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


def children_of(pid):
    out = []
    proc = Path('/proc')
    if not proc.exists():
        return out
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / 'stat').read_text()
            parts = stat.rsplit(') ', 1)[1].split()
            ppid, state = int(parts[1]), parts[0]
            if ppid == pid:
                out.append((int(entry.name), state))
        except (OSError, IndexError, ValueError):
            continue
    return out


def fd_count():
    try:
        return len(os.listdir('/proc/self/fd'))
    except OSError:
        return -1


def rss_kb():
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmRSS:'):
                return int(line.split()[1])
    except OSError:
        pass
    return -1


def sidecar_pids():
    out = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if 'excel-core' in (entry / 'cmdline').read_text():
                out.append(int(entry.name))
        except OSError:
            continue
    return out


def main():
    if not BINARY.exists():
        print(f'SKIP: rust binary not built ({BINARY})')
        return 0
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        src = base / 's.csv'
        ref = base / 'r.csv'
        out_csv = base / 'o.csv'
        header = 'Mã,Tên,Điểm\n'
        src.write_text(header + ''.join(f'SV{i:03d},Sinh viên {i},{i % 11}\n' for i in range(200)), encoding='utf-8')
        ref.write_text(header + ''.join(f'SV{i:03d},Sinh viên {i},{(i + 1) % 11}\n' for i in range(200)), encoding='utf-8')
        req = {'protocol_version': 1, 'request_id': 'soak', 'action': 'verify_csv',
               'params': {'source': str(src), 'reference': str(ref), 'key': 'Mã', 'ref_key': 'Mã',
                          'compare_columns': ['Tên', 'Điểm'], 'output_csv': str(out_csv),
                          'allow_dates': False, 'vn_dot_thousands': True}}
        payload = json.dumps(req, ensure_ascii=False)

        kids_before = children_of(os.getpid())
        fds_before = fd_count()
        rss_before = rss_kb()
        fd_peak = fds_before
        rss_peak = rss_before
        lat = []
        errors = 0
        t_start = time.perf_counter()
        for i in range(CALLS):
            t0 = time.perf_counter()
            proc = subprocess.run([str(BINARY)], input=payload, capture_output=True, text=True, timeout=30)
            lat.append(time.perf_counter() - t0)
            if proc.returncode != 0:
                errors += 1
            if i % 100 == 99:  # sample caller resources at each group edge
                fd_peak = max(fd_peak, fd_count())
                rss_peak = max(rss_peak, rss_kb())
        wall = time.perf_counter() - t_start
        kids_after = children_of(os.getpid())
        fds_after = fd_count()
        rss_after = rss_kb()
        child_peak_kb = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss

        print(f'soak: {CALLS} calls in {wall:.1f}s, errors={errors}')
        print(f'  cold start (call 1): {lat[0] * 1000:.1f} ms')
        warm = lat[1:]
        print(f"  warm calls (2-{CALLS}): p50 {pct(warm, .5) * 1000:.1f} ms, p95 {pct(warm, .95) * 1000:.1f} ms, p99 {pct(warm, .99) * 1000:.1f} ms")
        print(f'  caller FDs: baseline {fds_before}, peak {fd_peak}, end {fds_after}')
        print(f'  caller RSS: baseline {rss_before} kB, peak {rss_peak} kB, end {rss_after} kB')
        for g in range(0, CALLS, 100):
            grp = lat[g:g + 100]
            print(f'  calls {g + 1:>4}-{g + len(grp):>4}: p50 {pct(grp, .5) * 1000:6.1f} ms  p95 {pct(grp, .95) * 1000:6.1f} ms  p99 {pct(grp, .99) * 1000:6.1f} ms')
        first_p50 = pct(lat[:100], .5)
        last_p50 = pct(lat[-100:], .5)
        ok('all 1000 calls succeeded', errors == 0)
        ok('no latency degradation (last-100 p50 <= 2x first-100 p50)',
           last_p50 <= 2 * first_p50, f'first {first_p50 * 1000:.1f} ms, last {last_p50 * 1000:.1f} ms')
        ok('no leftover child processes', len(kids_after) == 0, f'before={kids_before} after={kids_after}')
        ok('no zombie children', all(state != 'Z' for _, state in kids_after))
        ok('FD count stable (±2)', fds_before < 0 or abs(fds_after - fds_before) <= 2,
           f'before={fds_before} after={fds_after}')
        ok('harness RSS growth < 20 MB', rss_before < 0 or (rss_after - rss_before) < 20_000,
           f'before={rss_before} kB after={rss_after} kB; peak child RSS {child_peak_kb} kB')

        # Kill -9 mid-request: no survivor, no zombie.
        proc = subprocess.Popen([str(BINARY)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        time.sleep(0.05)
        proc.kill()
        proc.wait(timeout=10)
        time.sleep(0.2)
        ok('killed sidecar leaves no process and no zombie',
           proc.returncode == -9 and all(p != proc.pid for p, _ in children_of(os.getpid())))

        # Parent death: wrapper spawns the sidecar and exits immediately;
        # the sidecar reads stdin to EOF and must terminate on its own.
        baseline = set(sidecar_pids())
        wrapper = (
            'import subprocess, os\n'
            f"p = subprocess.Popen([{str(BINARY)!r}], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            'os._exit(0)\n'
        )
        subprocess.run([sys.executable, '-c', wrapper], timeout=30)
        deadline = time.time() + 10
        lingering = set()
        while time.time() < deadline:
            lingering = set(sidecar_pids()) - baseline
            if not lingering:
                break
            time.sleep(0.2)
        ok('sidecar exits on parent death (stdin EOF), none lingering', not lingering,
           f'lingering={lingering}')

    failed = [n for n, c in CHECKS if not c]
    print(f'sidecar_soak: {len(CHECKS) - len(failed)}/{len(CHECKS)} hygiene checks passed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
