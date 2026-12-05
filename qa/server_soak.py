"""Load, concurrency, and crash-recovery soak harness for local_server.py.

Runs strictly against an isolated temporary DataDir inside .work/ (never touches
server_data/, examples/, or live port 8787).

Checks:
  1. 20,000-row CSV verify (preview -> execute with SHA-256 snapshot + verify cache)
     and 10,000-row XLSX summary headless execution.
  2. Batch verify of 25 files (24 valid + 1 malformed) -> isolated failure, valid ZIP, 0 temp leaks.
  3. 4-thread concurrent upload + preview + execute -> 0 SQLite locks, 0 HTTP 5xx.
  4. Mid-run restart crash recovery -> orphaned 'running' row resets to 'failed' and retries cleanly.

Run: python -X utf8 qa/server_soak.py
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as excel_app  # noqa: E402
import local_server  # noqa: E402


def _make_csv_bytes(n_rows: int, mismatch_every: int = 0) -> bytes:
    buf = io.StringIO(newline='')
    w = csv.writer(buf)
    w.writerow(['Ma', 'Lop', 'Diem'])
    for i in range(1, n_rows + 1):
        val = str((i % 10) + 1)
        if mismatch_every and i % mismatch_every == 0:
            val = '99'
        w.writerow([f'SV{i:05d}', f'A{(i % 5) + 1}', val])
    return buf.getvalue().encode('utf-8-sig')


def _make_xlsx_bytes(n_rows: int) -> bytes:
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet('Data')
    ws.append(['Ma', 'Lop', 'Diem'])
    for i in range(1, n_rows + 1):
        ws.append([f'SV{i:05d}', f'A{(i % 5) + 1}', (i % 10) + 1])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def main() -> int:
    work_dir = ROOT / '.work'
    work_dir.mkdir(exist_ok=True)
    metrics: dict[str, object] = {}

    with tempfile.TemporaryDirectory(prefix='soak-', dir=work_dir) as td:
        data_dir = Path(td) / 'srv'
        api = local_server.create_app(data_dir)
        client = TestClient(api)

        reg = client.post('/api/auth/register', json={'username': 'soak_admin', 'password': 'SoakPassword123!'})
        assert reg.status_code == 200, reg.text
        headers = {'Authorization': f"Bearer {reg.json()['token']}"}

        # 1a. 20,000-row CSV verify (measures cold preview vs cached execute)
        src_20k = _make_csv_bytes(20_000, mismatch_every=100)
        ref_20k = _make_csv_bytes(20_000, mismatch_every=0)
        t0 = time.perf_counter()
        u_src = client.post('/api/files/upload', files={'file': ('src20k.csv', src_20k, 'text/csv')}, headers=headers)
        u_ref = client.post('/api/files/upload', files={'file': ('ref20k.csv', ref_20k, 'text/csv')}, headers=headers)
        assert u_src.status_code == 200 and u_ref.status_code == 200
        t_up = time.perf_counter() - t0

        v_plan = {'action': 'verify', 'key': 'Ma', 'ref_key': 'Ma', 'selected_columns': 'Diem'}
        t1 = time.perf_counter()
        pv = client.post('/api/jobs/preview', json={
            'source_file_id': u_src.json()['id'], 'ref_file_id': u_ref.json()['id'],
            'prompt': 'soak verify 20k', 'plan': v_plan,
        }, headers=headers)
        assert pv.status_code == 200, pv.text
        t_pv = time.perf_counter() - t1

        t2 = time.perf_counter()
        ex = client.post('/api/jobs/execute', json={
            'run_id': pv.json()['run_id'], 'approval_token': pv.json()['approval_token'],
        }, headers=headers)
        assert ex.status_code == 200, ex.text
        t_ex = time.perf_counter() - t2
        st = ex.json()['stats']
        assert st['matched_rows'] == 19_800 and st['mismatch_rows'] == 200, st
        metrics['csv_20k_verify_ms'] = {
            'upload_both': round(t_up * 1000, 1),
            'preview': round(t_pv * 1000, 1),
            'execute_cached': round(t_ex * 1000, 1),
        }
        print(f"  [PASS] SOAK-01 20k-row CSV verify: preview={metrics['csv_20k_verify_ms']['preview']}ms, execute={metrics['csv_20k_verify_ms']['execute_cached']}ms (19800 matched, 200 mismatched)")

        # 1b. 10,000-row headless XLSX summary
        xlsx_10k = _make_xlsx_bytes(10_000)
        t3 = time.perf_counter()
        u_x = client.post('/api/files/upload', files={'file': ('sum10k.xlsx', xlsx_10k, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}, headers=headers)
        assert u_x.status_code == 200, u_x.text
        pv_x = client.post('/api/jobs/preview', json={
            'source_file_id': u_x.json()['id'], 'prompt': 'soak summary 10k',
            'plan': {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'},
        }, headers=headers)
        assert pv_x.status_code == 200, pv_x.text
        ex_x = client.post('/api/jobs/execute', json={
            'run_id': pv_x.json()['run_id'], 'approval_token': pv_x.json()['approval_token'],
        }, headers=headers)
        assert ex_x.status_code == 200, ex_x.text
        metrics['xlsx_10k_summary_ms'] = round((time.perf_counter() - t3) * 1000, 1)
        print(f"  [PASS] SOAK-02 10k-row headless XLSX summary end-to-end: {metrics['xlsx_10k_summary_ms']}ms")

        # 2. Batch verify 25 files (24 valid + 1 missing ref column) -> fault isolation + valid ZIP
        b_ref = client.post('/api/files/upload', files={'file': ('bref.csv', _make_csv_bytes(100), 'text/csv')}, headers=headers)
        assert b_ref.status_code == 200
        b_ids = []
        small_ok = _make_csv_bytes(100, mismatch_every=25)
        bad_schema = b'\xef\xbb\xbfMa,Khac\nSV00001,1\n'
        for i in range(24):
            r = client.post('/api/files/upload', files={'file': (f'b_{i:02d}.csv', small_ok, 'text/csv')}, headers=headers)
            assert r.status_code == 200
            b_ids.append(r.json()['id'])
        r_bad = client.post('/api/files/upload', files={'file': ('b_bad.csv', bad_schema, 'text/csv')}, headers=headers)
        assert r_bad.status_code == 200
        b_ids.append(r_bad.json()['id'])

        t4 = time.perf_counter()
        bpv = client.post('/api/jobs/batch/preview', json={
            'action': 'verify', 'file_ids': b_ids, 'ref_file_id': b_ref.json()['id'],
            'plan': {'action': 'verify', 'key': 'Ma', 'ref_key': 'Ma', 'selected_columns': 'Diem'},
            'prompt': 'soak batch 25',
        }, headers=headers)
        assert bpv.status_code == 200, bpv.text
        bex = client.post('/api/jobs/execute', json={
            'run_id': bpv.json()['run_id'], 'approval_token': bpv.json()['approval_token'],
        }, headers=headers)
        assert bex.status_code == 200, bex.text
        bst = bex.json()['stats']
        assert bst['files_processed'] == 25 and bst['succeeded'] == 24 and bst['failed'] == 1, bst
        dl_zip = client.get(f"/api/runs/{bpv.json()['run_id']}/download", headers=headers)
        assert dl_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl_zip.content), 'r') as zf:
            names = zf.namelist()
            assert 'batch_summary.json' in names and sum(n.endswith('.csv') for n in names) == 24
        metrics['batch_25_verify_ms'] = round((time.perf_counter() - t4) * 1000, 1)
        print(f"  [PASS] SOAK-03 25-file batch verify (24 OK, 1 isolated fail): {metrics['batch_25_verify_ms']}ms")

        # 3. 4-thread concurrent upload + preview + execute (0 SQLite locks, 0 5xx)
        errors: list[str] = []
        barrier = threading.Barrier(4, timeout=10.0)
        worker_csv = _make_csv_bytes(300)

        def worker(idx: int) -> None:
            c = TestClient(api)
            try:
                barrier.wait()
                for round_i in range(3):
                    up = c.post('/api/files/upload', files={'file': (f'w{idx}_{round_i}.csv', worker_csv, 'text/csv')}, headers=headers)
                    if up.status_code != 200:
                        errors.append(f'w{idx} upload {up.status_code}: {up.text}')
                        return
                    pv_w = c.post('/api/jobs/preview', json={
                        'source_file_id': up.json()['id'], 'prompt': f'w{idx} r{round_i}',
                        'plan': {'action': 'scan', 'key': 'Ma', 'selected_columns': 'Diem'},
                    }, headers=headers)
                    if pv_w.status_code != 200:
                        errors.append(f'w{idx} preview {pv_w.status_code}: {pv_w.text}')
                        return
                    ex_w = c.post('/api/jobs/execute', json={
                        'run_id': pv_w.json()['run_id'], 'approval_token': pv_w.json()['approval_token'],
                    }, headers=headers)
                    if ex_w.status_code != 200:
                        errors.append(f'w{idx} execute {ex_w.status_code}: {ex_w.text}')
                        return
            except Exception as exc:
                errors.append(f'w{idx} exc: {exc}')

        t5 = time.perf_counter()
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=30.0)
        assert not errors, errors
        metrics['concurrent_4x3_ms'] = round((time.perf_counter() - t5) * 1000, 1)
        print(f"  [PASS] SOAK-04 4-thread x 3 rounds concurrent load (12 full jobs, 0 locks/5xx): {metrics['concurrent_4x3_ms']}ms")

        # 4. Simulated crash mid-run -> restart recovers 'running' -> 'failed' -> clean retry
        pv_r = client.post('/api/jobs/preview', json={
            'source_file_id': b_ids[0], 'prompt': 'crash recovery',
            'plan': {'action': 'scan', 'key': 'Ma', 'selected_columns': 'Diem'},
        }, headers=headers)
        assert pv_r.status_code == 200
        crash_id, crash_tok = pv_r.json()['run_id'], pv_r.json()['approval_token']
        conn = sqlite3.connect(str(data_dir / 'excel_server.db'), timeout=30.0)
        conn.execute("UPDATE run_history SET status = 'running', claim_token = 'dead_claim' WHERE id = ?", (crash_id,))
        conn.commit()
        conn.close()

        api2 = local_server.create_app(data_dir)
        client2 = TestClient(api2)
        det = client2.get(f'/api/runs/{crash_id}', headers=headers)
        assert det.status_code == 200 and det.json()['status'] == 'failed'
        retry = client2.post('/api/jobs/execute', json={'run_id': crash_id, 'approval_token': crash_tok}, headers=headers)
        assert retry.status_code == 200 and retry.json()['replayed'] is False

        user_out = data_dir / 'outputs' / '1'
        tmp_leaks = [p.name for p in user_out.rglob('*') if '.tmp-' in p.name]
        assert not tmp_leaks, f'Temp leaks found: {tmp_leaks}'
        print('  [PASS] SOAK-05 crash restart recovery (running -> failed -> retry) & 0 temp leaks')

    print(json.dumps({'soak': 'PASS', 'metrics': metrics}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
