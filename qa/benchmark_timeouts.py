"""End-to-end Windows latency & Peak Working Set benchmark for Excel Local Lazy.

Measures every real processing stage on synthetic fixtures (written under
D:/Excel_update/.work) so timeout budgets, concurrency risks, and optimization
priorities are grounded in observed numbers rather than guesses.

Run: python -X utf8 qa/benchmark_timeouts.py
"""
import csv
import ctypes
import io
import json
import sys
import tempfile
import time
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ai_client  # noqa: E402
import app as excel_app  # noqa: E402
import local_server  # noqa: E402


def rss_mb() -> float:
    class _PMC(ctypes.Structure):
        _fields_ = [
            ('cb', ctypes.c_uint32), ('PageFaultCount', ctypes.c_uint32),
            ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
        ]

    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
    if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return round(pmc.WorkingSetSize / (1024 * 1024), 1)
    return 0.0


def peak_rss_mb() -> float:
    class _PMC(ctypes.Structure):
        _fields_ = [
            ('cb', ctypes.c_uint32), ('PageFaultCount', ctypes.c_uint32),
            ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
        ]

    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
    if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return round(pmc.PeakWorkingSetSize / (1024 * 1024), 1)
    return 0.0


def bench(name, fn):
    r0 = rss_mb()
    t0 = time.perf_counter()
    res = fn()
    dt = time.perf_counter() - t0
    r1 = rss_mb()
    pk = peak_rss_mb()
    row = {'stage': name, 'seconds': round(dt, 4), 'rss_before_mb': r0, 'rss_after_mb': r1, 'peak_rss_mb': pk}
    print(f'{name:44s} | {dt:7.3f}s | rss {r0:5.1f} -> {r1:5.1f} MB (peak {pk:5.1f} MB)')
    return row, res


def write_csv(path: Path, n_rows: int, mismatch_every: int = 0):
    with open(path, 'w', encoding='utf-8-sig', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['Ma_SV', 'Ho_ten', 'Lop', 'Diem', 'Ghi_chu'])
        for i in range(n_rows):
            diem = (i % 10) + (0.5 if (mismatch_every and i % mismatch_every == 0) else 0)
            note = '=1+1' if i % 250 == 0 else f'ghi chu {i}'
            w.writerow([f'SV{i:05d}', f'Nguyen Van An {i % 400}', f'A{i % 50:02d}', diem, note])


def write_xlsx(path: Path, n_rows: int):
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet('Bang_diem')
    ws.append(['Ma_SV', 'Ho_ten', 'Lop', 'Diem', 'Ghi_chu'])
    for i in range(n_rows):
        ws.append([f'SV{i:05d}', f'Nguyen Van An {i % 400}', f'A{i % 50:02d}', float(i % 10), f'ghi chu {i}'])
    wb.save(path)


def main():
    work_root = ROOT / '.work'
    work_root.mkdir(exist_ok=True)
    orig_work = excel_app.WORK
    records = []
    try:
        with tempfile.TemporaryDirectory(dir=work_root) as td:
            base = Path(td)
            excel_app.WORK = base / 'work'
            out_dir = base / 'out'
            out_dir.mkdir(parents=True)

            csv_2k = base / 'src_2k.csv'
            csv_20k = base / 'src_20k.csv'
            ref_20k = base / 'ref_20k.csv'
            xlsx_5k = base / 'src_5k.xlsx'
            xlsx_20k = base / 'src_20k.xlsx'
            write_csv(csv_2k, 2_000)
            write_csv(csv_20k, 20_000, mismatch_every=20)
            write_csv(ref_20k, 20_000)
            write_xlsx(xlsx_5k, 5_000)
            write_xlsx(xlsx_20k, 20_000)

            # 1. Inspect (CSV & XLSX fast loader)
            rec, snap_2k = bench('inspect_file CSV 2k', lambda: excel_app.inspect_file(csv_2k))
            records.append(rec)
            rec, snap_20k = bench('inspect_file CSV 20k (per-file cap)', lambda: excel_app.inspect_file(csv_20k))
            records.append(rec)
            rec, snap_ref_20k = bench('inspect_file ref CSV 20k', lambda: excel_app.inspect_file(ref_20k))
            records.append(rec)
            rec, snap_x5k = bench('inspect_file XLSX 5k (openpyxl)', lambda: local_server._inspect_uploaded(xlsx_5k, 'Bang_diem', 1))
            records.append(rec)
            rec, snap_x20k = bench('inspect_file XLSX 20k (openpyxl)', lambda: local_server._inspect_uploaded(xlsx_20k, 'Bang_diem', 1))
            records.append(rec)

            # 2. Local AI Router (Pass 1 + Pass 2 NN/kNN/RF)
            cols = ['Ma_SV', 'Ho_ten', 'Lop', 'Diem', 'Ghi_chu']
            rec, _ = bench('AI infer Pass-1 (100 prompts)', lambda: [ai_client.infer_smart_plan('tổng hợp Điểm theo Lớp', cols, []) for _ in range(100)])
            records.append(rec)
            rec, _ = bench('AI infer Pass-2 NN/dialect (20 prompts)', lambda: [ai_client.infer_smart_plan('file ni có chi sai không rứa', cols, []) for _ in range(20)])
            records.append(rec)
            rec, _ = bench('AI infer Pass-2 MLP (20 prompts)', lambda: [ai_client.infer_smart_plan('tong hop diem theo lop giup minh', cols, []) for _ in range(20)])
            records.append(rec)

            # 3. Verify 20k (Python vs Rust sidecar)
            v_plan = {'action': 'verify', 'key': 'Ma_SV', 'ref_key': 'Ma_SV', 'selected_columns': 'Diem, Ghi_chu'}
            rec, pv_v = bench('verify preview 20k (Python)', lambda: excel_app.preview_plan(snap_20k, snap_ref_20k, dict(v_plan), output_dir=out_dir))
            records.append(rec)
            rec, rep_v_py = bench('verify execute 20k (Python)', lambda: excel_app.execute(snap_20k, snap_ref_20k, dict(v_plan), output_dir=out_dir, approval_token=pv_v['approval_token']))
            records.append(rec)

            orig_use_rust = excel_app._rust_verify_enabled
            excel_app._rust_verify_enabled = lambda: True
            try:
                pv_vr = excel_app.preview_plan(snap_20k, snap_ref_20k, dict(v_plan), output_dir=out_dir)
                rec, rep_v_rs = bench('verify execute 20k (Rust sidecar)', lambda: excel_app.execute(snap_20k, snap_ref_20k, dict(v_plan), output_dir=out_dir, approval_token=pv_vr['approval_token']))
                records.append(rec)
            finally:
                excel_app._rust_verify_enabled = orig_use_rust

            # 4. Scan 20k
            sc_plan = {'action': 'scan', 'key': 'Ma_SV', 'selected_columns': 'Ho_ten, Lop, Diem, Ghi_chu'}
            pv_sc = excel_app.preview_plan(snap_20k, None, dict(sc_plan), output_dir=out_dir)
            rec, rep_sc = bench('scan execute 20k', lambda: excel_app.execute(snap_20k, None, dict(sc_plan), output_dir=out_dir, approval_token=pv_sc['approval_token']))
            records.append(rec)

            # 5. Split 20k -> 50 groups + safe ZIP in-memory
            sp_plan = {'action': 'split', 'key': 'Lop'}
            pv_sp = excel_app.preview_plan(snap_20k, None, dict(sp_plan), output_dir=out_dir)
            rec, rep_sp = bench('split execute 20k -> 50 CSVs', lambda: excel_app.execute(snap_20k, None, dict(sp_plan), output_dir=out_dir, approval_token=pv_sp['approval_token']))
            records.append(rec)
            sp_dir = Path(rep_sp['output'])
            def zip_split():
                import zipfile
                b = io.BytesIO()
                with zipfile.ZipFile(b, 'w', zipfile.ZIP_DEFLATED) as zf:
                    for p in sorted(sp_dir.rglob('*')):
                        if p.is_file():
                            d = p.read_bytes()
                            if p.suffix.lower() == '.csv':
                                d = excel_app.sanitize_split_csv_bytes(d)
                            zf.writestr(p.relative_to(sp_dir).as_posix(), d)
                return len(b.getvalue())
            rec, _ = bench('split HTTP safe ZIP 20k (in-memory)', zip_split)
            records.append(rec)

            # 6. Dedupe O(N^2) scaling (1k, 2k, 3k rows -> ~500k, 2M, 4.5M pairs near 5M cap!)
            for n_dd in (1_000, 2_000, 3_000):
                dd_csv = base / f'dd_{n_dd}.csv'
                with open(dd_csv, 'w', encoding='utf-8-sig', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(['Ten', 'Lop'])
                    for i in range(n_dd):
                        w.writerow([f'Nguyen Van {i:04d} An', f'A{i % 20}'])
                s_dd = excel_app.inspect_file(dd_csv)
                dd_plan = {'action': 'dedupe', 'key': 'Ten', 'threshold': 0.85, 'fold_diacritics': True}
                rec, _ = bench(f'dedupe {n_dd} rows (~{n_dd*(n_dd-1)//2:,} pairs)', lambda s=s_dd: excel_app.run_dedupe(s, dict(dd_plan)))
                records.append(rec)

            # 7. Headless XLSX (_execute_workbook_headless: live formulas + cached <v> + verify_saved_result + preserve_check)
            sum_plan = {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'}
            pv_sx5 = excel_app.preview_plan(snap_x5k, None, dict(sum_plan), output_dir=out_dir)
            rec, rep_sx5 = bench('headless XLSX summary 5k (+preserve+verify)', lambda: local_server._execute_workbook_headless(snap_x5k, None, dict(sum_plan), out_dir, pv_sx5['approval_token']))
            records.append(rec)

            pv_sx20 = excel_app.preview_plan(snap_x20k, None, dict(sum_plan), output_dir=out_dir)
            rec, rep_sx20 = bench('headless XLSX summary 20k (+preserve+verify)', lambda: local_server._execute_workbook_headless(snap_x20k, None, dict(sum_plan), out_dir, pv_sx20['approval_token']))
            records.append(rec)

            cln_plan = {'action': 'clean', 'key': 'Ma_SV'}
            pv_cx5 = excel_app.preview_plan(snap_x5k, None, dict(cln_plan), output_dir=out_dir)
            rec, _ = bench('headless XLSX clean 5k (+preserve+verify)', lambda: local_server._execute_workbook_headless(snap_x5k, None, dict(cln_plan), out_dir, pv_cx5['approval_token']))
            records.append(rec)

            lk_plan = {'action': 'lookup', 'key': 'Ma_SV', 'ref_key': 'Ma_SV', 'ref_value': 'Diem'}
            pv_lk2 = excel_app.preview_plan(snap_2k, snap_ref_20k, dict(lk_plan), output_dir=out_dir)
            rec, _ = bench('headless XLSX lookup 2k x 20k ref', lambda: local_server._execute_workbook_headless(snap_2k, snap_ref_20k, dict(lk_plan), out_dir, pv_lk2['approval_token']))
            records.append(rec)

            # 8. ?format=xlsx conversion on CSV reports (2k verify, 20k CSV, 50k merged CSV)
            rec, _ = bench('?format=xlsx verify CSV (1k issues)', lambda: local_server._csv_to_safe_xlsx_bytes(Path(rep_v_py['output']).read_bytes(), 'verify'))
            records.append(rec)
            rec, _ = bench('?format=xlsx 20k-row CSV -> XLSX', lambda: local_server._csv_to_safe_xlsx_bytes(csv_20k.read_bytes(), 'merge'))
            records.append(rec)

            # 9. Headless PDF report export
            fake_row = {
                'id': 99, 'action': 'summary', 'prompt_masked': 'tổng hợp Điểm theo Lớp',
                'status': 'completed', 'stats_json': json.dumps(rep_sx20['stats']),
                'created_at': '2026-12-05T11:30:00',
            }
            rec, _ = bench('headless PDF report (from 20k XLSX)', lambda: local_server._build_run_report_pdf(fake_row, rep_sx20, Path(rep_sx20['output'])))
            records.append(rec)

            # 10. Merge 10 x 20k = 200k rows
            m_files = [csv_20k] * 10
            rec, pv_m = bench('merge preview 200k rows (10 x 20k)', lambda: excel_app.preview_merge(m_files, output_dir=out_dir))
            records.append(rec)
            rec, rep_m = bench('merge execute 200k rows (10 x 20k)', lambda: excel_app.execute_merge(pv_m['manifest'], pv_m['approval_token'], output_dir=out_dir))
            records.append(rec)

    finally:
        excel_app.WORK = orig_work

    out_json = work_root / 'benchmark_timeouts_latest.json'
    out_json.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'\nSaved raw measurements to {out_json}')


if __name__ == '__main__':
    main()
