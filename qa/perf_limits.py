"""Performance check at the CTO-approved limits (Linux evidence;
Windows peak memory remains an M3 item).

- merge: 10 files x 20.000 rows = 200.000 rows (MERGE_MAX_TOTAL_ROWS)
- scan: one 20.000-row file (the app's per-file cap)
- split: one 20.000-row file into ~200 groups (SPLIT_MAX_GROUPS)

Run: python3 -X utf8 qa/perf_limits.py
"""
try:
    import resource
except ImportError:
    resource = None
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402


def rss_mb():
    if resource is not None:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    # Windows fallback using stdlib ctypes K32GetProcessMemoryInfo (PeakWorkingSetSize).
    import ctypes

    class _PMC(ctypes.Structure):
        _fields_ = [
            ('cb', ctypes.c_uint32),
            ('PageFaultCount', ctypes.c_uint32),
            ('PeakWorkingSetSize', ctypes.c_size_t),
            ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
            ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t),
            ('PeakPagefileUsage', ctypes.c_size_t),
        ]

    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
    if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return pmc.PeakWorkingSetSize / (1024 * 1024)
    return 0.0


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    out = base / 'out'

    files = []
    for fi in range(10):
        p = base / f'big{fi}.csv'
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write('Mã,Tên,Điểm,Lớp,Trường,Ghi chú\n')
            for i in range(20_000):
                fh.write(f'SV{fi}{i:05d},Học sinh {i},{i % 11},A{i % 200},THPT Số {fi},ghi chú dòng {i}\n')
        files.append(p)
    print(f'fixtures ready, rss={rss_mb():.0f} MB')

    t0 = time.perf_counter()
    preview = app.preview_merge(files, output_dir=out)
    t1 = time.perf_counter()
    result = app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
    t2 = time.perf_counter()
    print(f'MERGE 200k rows: preview {t1 - t0:.2f}s, execute {t2 - t1:.2f}s, '
          f'total_rows={result["stats"]["total_rows"]}, peak rss={rss_mb():.0f} MB')

    snap = app.inspect_file(files[0])
    t0 = time.perf_counter()
    scan = app.run_scan(snap, {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Điểm, Lớp'})
    t1 = time.perf_counter()
    print(f'SCAN 20k rows: {t1 - t0:.2f}s, issues={scan["summary"]["issues_total"]}, peak rss={rss_mb():.0f} MB')

    t0 = time.perf_counter()
    preview = app.preview_plan(snap, None, {'action': 'split', 'key': 'Lớp'}, output_dir=out)
    rep = app.execute(snap, None, {'action': 'split', 'key': 'Lớp'},
                      output_dir=out, approval_token=preview['approval_token'])
    t1 = time.perf_counter()
    print(f'SPLIT 20k rows -> {len(rep["files"])} groups: {t1 - t0:.2f}s, peak rss={rss_mb():.0f} MB')
