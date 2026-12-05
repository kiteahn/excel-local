"""Integration & security tests for local_server.py (FastAPI + SQLite + Auth)."""
import csv
import hashlib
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

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import app as excel_app  # noqa: E402
import local_server  # noqa: E402

CHECKS = []


def ok(name, cond, detail=''):
    assert cond, f'FAIL: {name}' + (f' :: {detail}' if detail else '')
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def _csv_bytes(rows):
    buf = io.StringIO(newline='')
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode('utf-8-sig')


def run():
    work_dir = ROOT / '.work'
    work_dir.mkdir(exist_ok=True)
    orig_work = excel_app.WORK
    with tempfile.TemporaryDirectory(dir=work_dir) as td:
        data_dir = Path(td) / 'srv'
        api = local_server.create_app(data_dir)
        client = TestClient(api)
        anon = TestClient(api)

        # 1. Health & bootstrap status
        h = anon.get('/api/health')
        ok('S-01 health ok and no users initially', h.status_code == 200 and h.json()['has_users'] is False)
        bs = anon.get('/api/auth/bootstrap-status')
        ok('S-02 bootstrap-status reports has_users=False', bs.status_code == 200 and bs.json() == {'has_users': False})

        # 2. Unauthenticated access rejected
        for ep in ('/api/files', '/api/runs', '/api/templates', '/api/feedback', '/api/auth/me'):
            r = anon.get(ep)
            ok(f'S-03 unauthenticated {ep} rejected (401)', r.status_code == 401)

        # 3. Bootstrap first admin + reject unauthenticated registration afterwards
        reg1 = client.post('/api/auth/register', json={'username': 'admin_test', 'password': 'StrongPassword123!'})
        ok('S-04 first user bootstrapped as admin', reg1.status_code == 200 and reg1.json()['user']['role'] == 'admin')
        reg_unauth = anon.post('/api/auth/register', json={'username': 'hacker', 'password': 'StrongPassword123!'})
        ok('S-05 subsequent registration blocked without admin session', reg_unauth.status_code == 401)
        ok('S-06 /api/auth/me returns active admin', client.get('/api/auth/me').json()['user']['username'] == 'admin_test')

        # 4. Logout invalidates token + login issues new working token
        tok1 = reg1.json()['token']
        client.post('/api/auth/logout')
        ok('S-07 bearer token rejected after logout',
           anon.get('/api/auth/me', headers={'Authorization': f'Bearer {tok1}'}).status_code == 401)
        login_r = client.post('/api/auth/login', json={'username': 'admin_test', 'password': 'StrongPassword123!'})
        ok('S-08 login succeeds with valid scrypt password', login_r.status_code == 200 and 'token' in login_r.json())
        bad_login = anon.post('/api/auth/login', json={'username': 'admin_test', 'password': 'WrongPassword!'})
        ok('S-09 wrong password rejected (401)', bad_login.status_code == 401)

        # 5. Upload valid & invalid files
        bad_csv = client.post('/api/files/upload', files={'file': ('bad.csv', b'A,B\n1,2,3\n', 'text/csv')})
        ok('S-10 ragged CSV rejected on upload (400)', bad_csv.status_code == 400)

        src_bytes = 'Mã SV,Họ tên,Lớp,Điểm\nSV01,Nguyễn Văn An,A1,8\nSV02,Trần Thị Bình,A1,9\n'.encode('utf-8-sig')
        ref_bytes = 'Mã SV,Họ tên,Điểm\nSV01,Nguyễn Văn An,8\nSV02,Trần Thị Bình,9\n'.encode('utf-8-sig')
        up_src = client.post('/api/files/upload', files={'file': ('src.csv', src_bytes, 'text/csv')})
        up_ref = client.post('/api/files/upload', files={'file': ('ref.csv', ref_bytes, 'text/csv')})
        ok('S-11 valid CSV uploads succeed', up_src.status_code == 200 and up_ref.status_code == 200)
        src_id, ref_id = up_src.json()['id'], up_ref.json()['id']

        # 6. AI propose (local) + preview -> wrong token rejected -> right token executed -> download
        prop = client.post('/api/ai/propose', json={
            'source_file_id': src_id, 'ref_file_id': ref_id,
            'prompt': 'kiểm chứng theo Mã SV so sánh Điểm với SĐT 0912345678',
        })
        ok('S-12 AI propose works locally and masks PII in prompt_masked',
           prop.status_code == 200 and prop.json()['plan']['action'] == 'verify'
           and '0912345678' not in prop.json()['prompt_masked'])

        plan = prop.json()['plan']
        pv = client.post('/api/jobs/preview', json={
            'source_file_id': src_id, 'ref_file_id': ref_id, 'prompt': 'kiểm chứng', 'plan': plan,
        })
        ok('S-13 jobs/preview issues approval_token and creates run_history row',
           pv.status_code == 200 and len(pv.json()['approval_token']) == 64)
        run_id = pv.json()['run_id']
        tok = pv.json()['approval_token']

        bad_ex = client.post('/api/jobs/execute', json={'run_id': run_id, 'approval_token': '0' * 64})
        ok('S-14 jobs/execute rejects wrong approval_token (400)', bad_ex.status_code == 400)

        good_ex = client.post('/api/jobs/execute', json={'run_id': run_id, 'approval_token': tok})
        ok('S-15 jobs/execute succeeds with matching token',
           good_ex.status_code == 200 and good_ex.json()['status'] == 'completed')

        dl = client.get(f'/api/runs/{run_id}/download')
        ok('S-16 download returns verified CSV output', dl.status_code == 200 and len(dl.content) > 0)

        # 7. Split directory download as ZIP
        sp_pv = client.post('/api/jobs/preview', json={
            'source_file_id': src_id, 'prompt': 'tách file theo Lớp',
            'plan': {'action': 'split', 'key': 'Lớp', 'selected_columns': ''},
        })
        sp_ex = client.post('/api/jobs/execute', json={
            'run_id': sp_pv.json()['run_id'], 'approval_token': sp_pv.json()['approval_token'],
        })
        sp_dl = client.get(f"/api/runs/{sp_pv.json()['run_id']}/download")
        ok('S-17 split run download returns ZIP bundle',
           sp_ex.status_code == 200 and sp_dl.status_code == 200 and sp_dl.content[:2] == b'PK')

        # 8. Templates & Feedback CRUD + PII masked in SQLite
        tpl = client.post('/api/templates', json={'name': 'Scan mac dinh', 'plan': {'action': 'scan', 'key': 'Mã SV'}})
        ok('S-18 template saved in SQLite', tpl.status_code == 200)
        tpl_id = tpl.json()['id']
        fb = client.post('/api/feedback', json={
            'kind': 'correction', 'prompt': 'CCCD 079099001234 SĐT 0912345678 lọc Điểm',
            'predicted_action': 'clean', 'corrected_action': 'filter', 'columns': ['Mã SV', '0912345678'],
        })
        ok('S-19 feedback saved with PII masked',
           fb.status_code == 200 and '079099001234' not in fb.json()['prompt_masked']
           and '0912345678' not in fb.json()['prompt_masked'])

        conn = sqlite3.connect(data_dir / 'excel_server.db')
        db_fb = conn.execute('SELECT prompt_masked, columns_json FROM prompt_feedback WHERE id = ?', (fb.json()['id'],)).fetchone()
        conn.close()
        ok('S-20 raw SQLite row contains zero raw PII',
           '[CCCD_AN_DANH]' in db_fb[0] and '079099001234' not in db_fb[0] and '0912345678' not in db_fb[1])

        # 9. Multi-user isolation (IDOR protection)
        user2 = client.post('/api/auth/register', json={'username': 'staff_user', 'password': 'StaffPassword123!', 'role': 'user'})
        ok('S-21 admin creates standard user2', user2.status_code == 200 and user2.json()['user']['role'] == 'user')
        u2_login = anon.post('/api/auth/login', json={'username': 'staff_user', 'password': 'StaffPassword123!'})
        u2_headers = {'Authorization': f"Bearer {u2_login.json()['token']}"}
        ok('S-22 user2 cannot create user3 (403)',
           anon.post('/api/auth/register', json={'username': 'user3', 'password': 'StrongPassword123!'}, headers=u2_headers).status_code == 403)
        ok('S-23 user2 cannot list user1 files/runs/templates',
           anon.get('/api/files', headers=u2_headers).json()['files'] == []
           and anon.get('/api/runs', headers=u2_headers).json()['runs'] == []
           and anon.get('/api/templates', headers=u2_headers).json()['templates'] == [])
        ok('S-24 user2 cannot access or delete user1 resources (404)',
           anon.get(f'/api/runs/{run_id}/download', headers=u2_headers).status_code == 404
           and anon.delete(f'/api/templates/{tpl_id}', headers=u2_headers).status_code == 404
           and anon.post('/api/ai/propose', json={'source_file_id': src_id, 'prompt': 'scan'}, headers=u2_headers).status_code == 404)

        # 10. Verify CSV download neutralizes formula-shaped input cells while
        # preserving valid numbers and keeping the on-disk parity artifact untouched.
        neutralized_cases = [
            '=1+1', '=-5', '=HYPERLINK("http://x","y")', '@SUM(A1:A2)',
            '+2+2', '-3+3', '--5', '-(5)', '-12.34.56',
            '\t=1+1', '\r=1+1', '\n=1+1', '\t-5', ' =1+1', ' -3+3',
        ]
        preserved_cases = [
            '', '   ', 'SV01', 'Nguyễn Văn An', "'=1+1",
            '8.5', '0.500', '007', '-5', '-12.5', '-500.000',
            '-1.234,56', '-1,250.50', '+10', '-1.5e-3', ' -5',
        ]
        unit_csv = _csv_bytes([
            ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
            ['2', '=K1', '+Delta', '\r=1+1', '-1.5e-3', 'Lệch'],
        ])
        unit_out = local_server._sanitize_verify_csv_bytes(unit_csv)
        unit_rows = list(csv.reader(io.StringIO(unit_out.decode('utf-8-sig'), newline='')))
        ok('S-25 verify CSV sanitizer neutralizes formula triggers and preserves valid numbers',
           all(local_server._neutralize_csv_cell(v) == "'" + v for v in neutralized_cases)
           and all(local_server._neutralize_csv_cell(v) == v for v in preserved_cases)
           and unit_out.startswith(b'\xef\xbb\xbf')
           and unit_rows == [
               ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
               ['2', "'=K1", "'+Delta", "'\r=1+1", '-1.5e-3', 'Lệch'],
           ])

        syn_src = _csv_bytes([
            ['Mã', 'Ghi chú', 'Số tiền'],
            ['SV01', '=1+1', '-5'],
            ['SV02', '@SUM(A1:A2)', '-500.000'],
            ['SV03', '-3+3', '+10'],
            ['SV04', '\t=1+1', '-1.234,56'],
            ['=KEY_INJ', 'ok', '100'],
        ])
        syn_ref = _csv_bytes([
            ['Mã', 'Ghi chú', 'Số tiền'],
            ['SV01', 'an toan', '-12.5'],
            ['SV02', '+2+2', '-1,250.50'],
            ['SV03', ' =SUM(A1,B1)', '8.5'],
            ['SV04', 'binh thuong', '0.500'],
            ['@EXTRA_KEY', 'ok', '200'],
        ])
        up_vs = client.post('/api/files/upload', files={'file': ('syn_src.csv', syn_src, 'text/csv')})
        up_vr = client.post('/api/files/upload', files={'file': ('syn_ref.csv', syn_ref, 'text/csv')})
        v_plan = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Ghi chú, Số tiền'}
        v_pv = client.post('/api/jobs/preview', json={
            'source_file_id': up_vs.json()['id'], 'ref_file_id': up_vr.json()['id'],
            'prompt': 'kiểm chứng dữ liệu tổng hợp', 'plan': v_plan,
        })
        v_run_id = v_pv.json()['run_id']
        v_ex = client.post('/api/jobs/execute', json={
            'run_id': v_run_id, 'approval_token': v_pv.json()['approval_token'],
        })
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        disk_csv_path = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (v_run_id,)).fetchone()[0])
        conn.close()
        disk_before = disk_csv_path.read_bytes()
        twin_meta = json.loads(disk_csv_path.with_suffix('.json').read_text(encoding='utf-8'))

        v_dl = client.get(f'/api/runs/{v_run_id}/download')
        dl_rows = list(csv.reader(io.StringIO(v_dl.content.decode('utf-8-sig'), newline='')))
        disk_rows = list(csv.reader(io.StringIO(disk_csv_path.read_bytes().decode('utf-8-sig'), newline='')))

        expected_dl_rows = [
            ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
            ['2', 'SV01', 'Ghi chú', "'=1+1", 'an toan', 'Lệch'],
            ['2', 'SV01', 'Số tiền', '-5', '-12.5', 'Lệch'],
            ['3', 'SV02', 'Ghi chú', "'@SUM(A1:A2)", "'+2+2", 'Lệch'],
            ['3', 'SV02', 'Số tiền', '-500.000', '-1,250.50', 'Lệch'],
            ['4', 'SV03', 'Ghi chú', "'-3+3", "' =SUM(A1,B1)", 'Lệch'],
            ['4', 'SV03', 'Số tiền', '+10', '8.5', 'Lệch'],
            ['5', 'SV04', 'Ghi chú', "'\t=1+1", 'binh thuong', 'Lệch'],
            ['5', 'SV04', 'Số tiền', '-1.234,56', '0.500', 'Lệch'],
            ['6', "'=KEY_INJ", '', '', '', 'Không có trong file đối chiếu'],
            ['', "'@extra_key", '', '', '', 'Chỉ có trong file đối chiếu'],
        ]
        ok('S-26 verify HTTP download neutralizes formula text cells and preserves valid numbers',
           up_vs.status_code == 200 and up_vr.status_code == 200
           and v_pv.status_code == 200 and v_ex.status_code == 200
           and v_dl.status_code == 200
           and v_dl.content.startswith(b'\xef\xbb\xbf')
           and 'attachment' in v_dl.headers.get('content-disposition', '').lower()
           and dl_rows == expected_dl_rows,
           f'got={dl_rows}')

        expected_disk_rows = [
            ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
            ['2', 'SV01', 'Ghi chú', '=1+1', 'an toan', 'Lệch'],
            ['2', 'SV01', 'Số tiền', '-5', '-12.5', 'Lệch'],
            ['3', 'SV02', 'Ghi chú', '@SUM(A1:A2)', '+2+2', 'Lệch'],
            ['3', 'SV02', 'Số tiền', '-500.000', '-1,250.50', 'Lệch'],
            ['4', 'SV03', 'Ghi chú', '-3+3', ' =SUM(A1,B1)', 'Lệch'],
            ['4', 'SV03', 'Số tiền', '+10', '8.5', 'Lệch'],
            ['5', 'SV04', 'Ghi chú', '\t=1+1', 'binh thuong', 'Lệch'],
            ['5', 'SV04', 'Số tiền', '-1.234,56', '0.500', 'Lệch'],
            ['6', '=KEY_INJ', '', '', '', 'Không có trong file đối chiếu'],
            ['', '@extra_key', '', '', '', 'Chỉ có trong file đối chiếu'],
        ]
        ok('S-27 on-disk verify CSV stays byte-identical (raw parity bytes + output_sha256)',
           disk_csv_path.read_bytes() == disk_before
           and hashlib.sha256(disk_before).hexdigest() == twin_meta['output_sha256']
           and disk_rows == expected_disk_rows
           and v_dl.content != disk_before,
           f'disk={disk_rows}')

        # 11. Scan CSV HTTP download neutralizes formula-shaped column/value cells
        # while preserving row numbers, valid numbers, Excel error literals, and raw disk hash.
        scan_syn = _csv_bytes([
            ['Mã', '+Ghi chú', 'Số tiền'],
            ['=1+1', 'ok', '100'],
            ['=1+1', ' =SUM(A1,B1)', '-5'],
            ['-5', 'ok', ' -500.000'],
            ['-5', '+2+2 ', '#DIV/0!'],
            ['-3+3', '\t=1+1', ''],
            ['-3+3', '@SUM(A1:A2) ', '+10'],
        ])
        up_sc = client.post('/api/files/upload', files={'file': ('scan_syn.csv', scan_syn, 'text/csv')})
        sc_plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': '+Ghi chú, Số tiền'}
        sc_pv = client.post('/api/jobs/preview', json={
            'source_file_id': up_sc.json()['id'],
            'prompt': 'quét chất lượng dữ liệu tổng hợp', 'plan': sc_plan,
        })
        sc_run_id = sc_pv.json()['run_id']
        sc_ex = client.post('/api/jobs/execute', json={
            'run_id': sc_run_id, 'approval_token': sc_pv.json()['approval_token'],
        })
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        sc_disk_path = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (sc_run_id,)).fetchone()[0])
        conn.close()
        sc_disk_before = sc_disk_path.read_bytes()
        sc_twin = json.loads(sc_disk_path.with_suffix('.json').read_text(encoding='utf-8'))

        sc_dl = client.get(f'/api/runs/{sc_run_id}/download')
        sc_dl_rows = list(csv.reader(io.StringIO(sc_dl.content.decode('utf-8-sig'), newline='')))
        sc_disk_rows = list(csv.reader(io.StringIO(sc_disk_path.read_bytes().decode('utf-8-sig'), newline='')))

        expected_sc_dl_rows = [
            ['Dòng', 'Cột', 'Loại vấn đề', 'Giá trị'],
            ['3', 'Mã', 'Khóa trùng', "'=1+1"],
            ['5', 'Mã', 'Khóa trùng', '-5'],
            ['7', 'Mã', 'Khóa trùng', "'-3+3"],
            ['3', "'+Ghi chú", 'Thừa khoảng trắng', "' =SUM(A1,B1)"],
            ['4', 'Số tiền', 'Thừa khoảng trắng', ' -500.000'],
            ['5', "'+Ghi chú", 'Thừa khoảng trắng', "'+2+2 "],
            ['5', 'Số tiền', 'Ô lỗi Excel', '#DIV/0!'],
            ['6', "'+Ghi chú", 'Thừa khoảng trắng', "'\t=1+1"],
            ['6', 'Số tiền', 'Ô trống', ''],
            ['7', "'+Ghi chú", 'Thừa khoảng trắng', "'@SUM(A1:A2) "],
        ]
        ok('S-28 scan HTTP download neutralizes formula-shaped cells and preserves rows/numbers/errors',
           up_sc.status_code == 200 and sc_pv.status_code == 200
           and sc_ex.status_code == 200 and sc_dl.status_code == 200
           and sc_dl.content.startswith(b'\xef\xbb\xbf')
           and 'attachment' in sc_dl.headers.get('content-disposition', '').lower()
           and sc_dl_rows == expected_sc_dl_rows,
           f'got={sc_dl_rows}')

        ok('S-29 on-disk scan CSV, JSON twin, and output_sha256 stay byte-identical',
           sc_disk_path.read_bytes() == sc_disk_before
           and hashlib.sha256(sc_disk_before).hexdigest() == sc_twin['output_sha256']
           and sc_disk_rows[1] == ['3', 'Mã', 'Khóa trùng', '=1+1']
           and sc_disk_rows[4] == ['3', '+Ghi chú', 'Thừa khoảng trắng', ' =SUM(A1,B1)']
           and sc_dl.content != sc_disk_before,
           f'disk={sc_disk_rows}')

        # 12. Dedupe CSV HTTP download neutralizes header compare_cols, conflict_columns,
        # and cell values while preserving 6 system headers, valid numbers, and raw disk hash.
        dd_syn = _csv_bytes([
            ['=Họ tên', '+Ghi chú', '-Mã phụ', '=Phòng'],
            ['=Nguyễn Văn An', '+2+2', '-5', 'P1'],
            ['=Nguyen Van An', '+2+2', '-5', 'P2'],
            ['@Trần Thị Bình', ' =SUM(A1,B1)', '-500.000', 'P3'],
            ['@Tran Thi Binh', ' =SUM(A1,B1)', '-500.000', 'P3'],
            ['-3+3 Đỗ Văn Đức', '\t=1+1', 'khong so', 'P4'],
            ['-3+3 Do Van Duc', '\t=1+1', 'khong so', 'P4'],
        ])
        up_dd = client.post('/api/files/upload', files={'file': ('dd_syn.csv', dd_syn, 'text/csv')})
        dd_plan = {
            'action': 'dedupe', 'key': '=Họ tên', 'selected_columns': '+Ghi chú, -Mã phụ',
            'threshold': 0.85, 'fold_diacritics': True,
        }
        dd_pv = client.post('/api/jobs/preview', json={
            'source_file_id': up_dd.json()['id'],
            'prompt': 'tìm dòng nghi trùng dữ liệu tổng hợp', 'plan': dd_plan,
        })
        dd_run_id = dd_pv.json()['run_id']
        dd_ex = client.post('/api/jobs/execute', json={
            'run_id': dd_run_id, 'approval_token': dd_pv.json()['approval_token'],
        })
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        dd_disk_path = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (dd_run_id,)).fetchone()[0])
        conn.close()
        dd_disk_before = dd_disk_path.read_bytes()
        dd_twin = json.loads(dd_disk_path.with_suffix('.json').read_text(encoding='utf-8'))

        dd_dl = client.get(f'/api/runs/{dd_run_id}/download')
        dd_dl_rows = list(csv.reader(io.StringIO(dd_dl.content.decode('utf-8-sig'), newline='')))
        dd_disk_rows = list(csv.reader(io.StringIO(dd_disk_path.read_bytes().decode('utf-8-sig'), newline='')))

        expected_dd_dl_rows = [
            ['Nhóm', 'Dòng', 'Loại', 'Điểm thấp nhất nhóm', 'Xung đột', 'Cột xung đột', "'=Họ tên", "'+Ghi chú", "'-Mã phụ"],
            ['G001', '2', 'exact', '1.0', 'Có', "'=Phòng", "'=Nguyễn Văn An", "'+2+2", '-5'],
            ['G001', '3', 'exact', '1.0', 'Có', "'=Phòng", "'=Nguyen Van An", "'+2+2", '-5'],
            ['G002', '4', 'exact', '1.0', '', '', "'@Trần Thị Bình", "' =SUM(A1,B1)", '-500.000'],
            ['G002', '5', 'exact', '1.0', '', '', "'@Tran Thi Binh", "' =SUM(A1,B1)", '-500.000'],
            ['G003', '6', 'exact', '1.0', '', '', "'-3+3 Đỗ Văn Đức", "'\t=1+1", 'khong so'],
            ['G003', '7', 'exact', '1.0', '', '', "'-3+3 Do Van Duc", "'\t=1+1", 'khong so'],
        ]
        ok('S-30 dedupe HTTP download neutralizes header compare_cols, conflict_columns, and values while preserving system cols/numbers',
           up_dd.status_code == 200 and dd_pv.status_code == 200
           and dd_ex.status_code == 200 and dd_dl.status_code == 200
           and dd_dl.content.startswith(b'\xef\xbb\xbf')
           and 'attachment' in dd_dl.headers.get('content-disposition', '').lower()
           and dd_dl_rows == expected_dd_dl_rows,
           f'got={dd_dl_rows}')

        ok('S-31 on-disk dedupe CSV, JSON twin, and output_sha256 stay byte-identical',
           dd_disk_path.read_bytes() == dd_disk_before
           and hashlib.sha256(dd_disk_before).hexdigest() == dd_twin['output_sha256']
           and dd_disk_rows[0][6:] == ['=Họ tên', '+Ghi chú', '-Mã phụ']
           and dd_disk_rows[1][5:8] == ['=Phòng', '=Nguyễn Văn An', '+2+2']
           and dd_dl.content != dd_disk_before,
           f'disk={dd_disk_rows}')

        # 13. Atomic execute claim: replay, concurrent in-flight 409, simultaneous
        # Barrier(2) race, non-blocking DB during engine run, and retry after error.
        admin_headers = {'Authorization': f"Bearer {login_r.json()['token']}"}
        user_out_dir = data_dir / 'outputs' / str(reg1.json()['user']['id'])
        two_row_csv = _csv_bytes([['Mã', 'Tên'], ['SV01', 'An'], ['SV01', 'An']])
        up_idem = client.post('/api/files/upload', files={'file': ('idem_scan.csv', two_row_csv, 'text/csv')})
        idem_file_id = up_idem.json()['id']
        idem_plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên'}

        # 13a. Deterministic in-flight overlap (Event) + DB stays unlocked + replay returns saved output
        pv_a = client.post('/api/jobs/preview', json={
            'source_file_id': idem_file_id, 'prompt': 'quét hai dòng', 'plan': idem_plan,
        })
        run_a, tok_a = pv_a.json()['run_id'], pv_a.json()['approval_token']
        payload_a = {'run_id': run_a, 'approval_token': tok_a}
        before_a = set(user_out_dir.iterdir())

        entered_a = threading.Event()
        release_a = threading.Event()
        calls_a = []
        orig_execute = excel_app.execute

        def slow_execute_a(*args, **kwargs):
            calls_a.append(1)
            entered_a.set()
            release_a.wait(timeout=5.0)
            return orig_execute(*args, **kwargs)

        t1_holder = {}

        def run_t1():
            c1 = TestClient(api)
            t1_holder['resp'] = c1.post('/api/jobs/execute', json=payload_a, headers=admin_headers)

        excel_app.execute = slow_execute_a
        t1 = threading.Thread(target=run_t1)
        try:
            t1.start()
            ok('S-32a engine entered for atomic execute test', entered_a.wait(timeout=5.0))
            # While engine is running, SQLite is NOT locked and status is 'running'
            c_probe = TestClient(api)
            runs_mid = c_probe.get('/api/runs', headers=admin_headers)
            tpl_mid = c_probe.post('/api/templates', json={'name': 'While running', 'plan': {'action': 'scan', 'key': 'Mã'}}, headers=admin_headers)
            mid_status = next((r['status'] for r in runs_mid.json()['runs'] if r['id'] == run_a), None)
            # Second concurrent execute gets 409; wrong token gets 400; wrong owner gets 404
            dup_mid = c_probe.post('/api/jobs/execute', json=payload_a, headers=admin_headers)
            bad_tok_mid = c_probe.post('/api/jobs/execute', json={'run_id': run_a, 'approval_token': '0' * 64}, headers=admin_headers)
            idor_mid = c_probe.post('/api/jobs/execute', json=payload_a, headers=u2_headers)
            release_a.set()
            t1.join(timeout=10.0)
        finally:
            release_a.set()
            t1.join(timeout=5.0)
            excel_app.execute = orig_execute

        r1 = t1_holder.get('resp')
        replay_a = client.post('/api/jobs/execute', json=payload_a)
        bad_tok_done = client.post('/api/jobs/execute', json={'run_id': run_a, 'approval_token': '0' * 64})
        idor_done = anon.post('/api/jobs/execute', json=payload_a, headers=u2_headers)
        new_a = set(user_out_dir.iterdir()) - before_a
        ok('S-32 concurrent in-flight execute returns 409 without locking SQLite, single engine call & 1 CSV/JSON pair',
           runs_mid.status_code == 200 and mid_status == 'running' and tpl_mid.status_code == 200
           and dup_mid.status_code == 409 and bad_tok_mid.status_code == 400 and idor_mid.status_code == 404
           and r1 is not None and r1.status_code == 200 and r1.json()['status'] == 'completed'
           and r1.json()['replayed'] is False
           and len(calls_a) == 1
           and sorted(p.suffix for p in new_a) == ['.csv', '.json']
           and {p.stem for p in new_a} == {Path(r1.json()['output_path']).stem})

        ok('S-33 replay after completion returns saved output/stats without re-running engine (auth/token kept)',
           replay_a.status_code == 200 and replay_a.json()['replayed'] is True
           and replay_a.json()['output_path'] == r1.json()['output_path']
           and replay_a.json()['stats'] == r1.json()['stats']
           and bad_tok_done.status_code == 400 and idor_done.status_code == 404
           and len(calls_a) == 1
           and len(set(user_out_dir.iterdir()) - before_a) == 2)

        # 13b. True simultaneous Barrier(2) race on a fresh run -> exactly 1 engine call & 1 CSV/JSON pair
        pv_b = client.post('/api/jobs/preview', json={
            'source_file_id': idem_file_id, 'prompt': 'quét barrier hai luồng', 'plan': idem_plan,
        })
        run_b, tok_b = pv_b.json()['run_id'], pv_b.json()['approval_token']
        payload_b = {'run_id': run_b, 'approval_token': tok_b}
        before_b = set(user_out_dir.iterdir())

        start_barrier = threading.Barrier(2, timeout=5.0)
        done_other = threading.Event()
        calls_b = []
        race_results = {}

        def paced_execute_b(*args, **kwargs):
            calls_b.append(1)
            done_other.wait(timeout=1.5)
            return orig_execute(*args, **kwargs)

        def racer(slot):
            c = TestClient(api)
            start_barrier.wait()
            resp = c.post('/api/jobs/execute', json=payload_b, headers=admin_headers)
            race_results[slot] = resp
            done_other.set()

        excel_app.execute = paced_execute_b
        tb1 = threading.Thread(target=racer, args=('t1',))
        tb2 = threading.Thread(target=racer, args=('t2',))
        try:
            tb1.start(); tb2.start()
            tb1.join(timeout=10.0); tb2.join(timeout=10.0)
        finally:
            done_other.set()
            tb1.join(timeout=5.0); tb2.join(timeout=5.0)
            excel_app.execute = orig_execute

        res_list = [race_results.get('t1'), race_results.get('t2')]
        statuses_b = sorted(r.status_code for r in res_list if r is not None)
        winner_b = next((r for r in res_list if r is not None and r.status_code == 200 and not r.json().get('replayed')), None)
        new_b = set(user_out_dir.iterdir()) - before_b
        ok('S-34 simultaneous Barrier(2) race executes engine exactly once with 1 CSV/JSON pair',
           len(calls_b) == 1 and winner_b is not None
           and statuses_b in ([200, 409], [200, 200])
           and (statuses_b == [200, 409] or all(r.json()['output_path'] == winner_b.json()['output_path'] for r in res_list))
           and sorted(p.suffix for p in new_b) == ['.csv', '.json']
           and {p.stem for p in new_b} == {Path(winner_b.json()['output_path']).stem})

        # 13c. Retry after engine error succeeds cleanly once inputs remain valid (1 CSV/JSON pair total)
        pv_c = client.post('/api/jobs/preview', json={
            'source_file_id': idem_file_id, 'prompt': 'quét thử lại sau lỗi', 'plan': idem_plan,
        })
        run_c, tok_c = pv_c.json()['run_id'], pv_c.json()['approval_token']
        payload_c = {'run_id': run_c, 'approval_token': tok_c}
        before_c = set(user_out_dir.iterdir())
        calls_c = []

        def fail_once_execute(*args, **kwargs):
            calls_c.append(1)
            if len(calls_c) == 1:
                raise RuntimeError('simulated transient failure')
            return orig_execute(*args, **kwargs)

        excel_app.execute = fail_once_execute
        try:
            fail_r = client.post('/api/jobs/execute', json=payload_c)
            files_after_fail = set(user_out_dir.iterdir()) - before_c
            retry_r = client.post('/api/jobs/execute', json=payload_c)
            replay_c = client.post('/api/jobs/execute', json=payload_c)
        finally:
            excel_app.execute = orig_execute

        new_c = set(user_out_dir.iterdir()) - before_c
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        db_c = conn.execute('SELECT status, error, output_path FROM run_history WHERE id = ?', (run_c,)).fetchone()
        conn.close()
        ok('S-35 retry after error succeeds when inputs stay valid and leaves exactly 1 CSV/JSON pair',
           fail_r.status_code == 400 and 'simulated transient failure' in fail_r.json().get('detail', '')
           and len(files_after_fail) == 0
           and retry_r.status_code == 200 and retry_r.json()['status'] == 'completed' and retry_r.json()['replayed'] is False
           and replay_c.status_code == 200 and replay_c.json()['replayed'] is True
           and replay_c.json()['output_path'] == retry_r.json()['output_path']
           and len(calls_c) == 2
           and db_c[0] == 'completed' and db_c[1] == '' and Path(db_c[2]).name == retry_r.json()['output_path']
           and sorted(p.suffix for p in new_c) == ['.csv', '.json']
           and {p.stem for p in new_c} == {Path(retry_r.json()['output_path']).stem})

        ui_html = anon.get('/').text
        ok('S-36 Web UI execute button disables during in-flight request',
           'id="execBtn"' in ui_html and 'execBusy' in ui_html)

        # 14. Startup crash recovery: orphaned 'running' run resets to 'failed' (retryable) and expired sessions are pruned
        pv_d = client.post('/api/jobs/preview', json={
            'source_file_id': idem_file_id, 'prompt': 'quét phục hồi sau crash', 'plan': idem_plan,
        })
        run_d, tok_d = pv_d.json()['run_id'], pv_d.json()['approval_token']
        before_d = set(user_out_dir.iterdir())
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        conn.execute("UPDATE run_history SET status = 'running', error = '' WHERE id = ?", (run_d,))
        conn.execute(
            'INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)',
            ('expired_dummy_hash', 1, 1.0, '2000-01-01T00:00:00'),
        )
        conn.commit()
        conn.close()

        api_restarted = local_server.create_app(data_dir)
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        recovered_row = conn.execute('SELECT status, error FROM run_history WHERE id = ?', (run_d,)).fetchone()
        expired_left = conn.execute("SELECT COUNT(*) FROM sessions WHERE token_hash = 'expired_dummy_hash'").fetchone()[0]
        conn.close()
        c_restarted = TestClient(api_restarted)
        retry_d = c_restarted.post('/api/jobs/execute', json={'run_id': run_d, 'approval_token': tok_d}, headers=admin_headers)
        new_d = set(user_out_dir.iterdir()) - before_d
        ok('S-37 startup crash recovery resets orphaned running row, prunes expired session, and retry leaves 1 CSV/JSON pair',
           recovered_row == ('failed', 'Phiên chạy bị gián đoạn khi server khởi động lại; có thể thử lại.')
           and expired_left == 0
           and retry_d.status_code == 200 and retry_d.json()['status'] == 'completed' and retry_d.json()['replayed'] is False
           and sorted(p.suffix for p in new_d) == ['.csv', '.json']
           and {p.stem for p in new_d} == {Path(retry_d.json()['output_path']).stem})

        # 15. Split ZIP HTTP download neutralizes formula-shaped headers/cells while keeping numbers & raw disk files intact
        split_csv = _csv_bytes([
            ['Nhom', '=Cot_Gia', 'Ghi_chu', 'So_am'],
            ['A', '=1+1', '+CMD|test', '-12.5'],
            ['A', '@SUM(A1)', '-2+3', '-500.000'],
            ['B', '\t=1', 'binh thuong', '8.5'],
        ])
        up_sp = client.post('/api/files/upload', files={'file': ('split_inj.csv', split_csv, 'text/csv')})
        assert up_sp.status_code == 200, up_sp.text
        pv_sp = client.post('/api/jobs/preview', json={
            'source_file_id': up_sp.json()['id'],
            'prompt': 'tách theo nhóm',
            'plan': {'action': 'split', 'key': 'Nhom'},
        })
        assert pv_sp.status_code == 200, pv_sp.text
        ex_sp = client.post('/api/jobs/execute', json={
            'run_id': pv_sp.json()['run_id'], 'approval_token': pv_sp.json()['approval_token'],
        })
        assert ex_sp.status_code == 200, ex_sp.text
        sp_run_id = pv_sp.json()['run_id']
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        sp_out_dir = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (sp_run_id,)).fetchone()[0])
        conn.close()
        raw_split_files = {p.name: p.read_bytes() for p in sorted(sp_out_dir.iterdir()) if p.is_file()}
        sp_twin = json.loads(sp_out_dir.with_suffix('.json').read_text(encoding='utf-8'))

        dl_sp = client.get(f'/api/runs/{sp_run_id}/download')
        assert dl_sp.status_code == 200 and dl_sp.content[:2] == b'PK'
        with zipfile.ZipFile(io.BytesIO(dl_sp.content), 'r') as zf:
            z_names = set(zf.namelist())
            z_index = zf.read('index.json')
            z_a = list(csv.reader(io.StringIO(zf.read('A.csv').decode('utf-8-sig'), newline='')))
            z_b = list(csv.reader(io.StringIO(zf.read('B.csv').decode('utf-8-sig'), newline='')))
        raw_split_after = {p.name: p.read_bytes() for p in sorted(sp_out_dir.iterdir()) if p.is_file()}
        raw_a_rows = list(csv.reader(io.StringIO(raw_split_after['A.csv'].decode('utf-8-sig'), newline='')))
        ok('S-38 split ZIP HTTP download neutralizes formula headers/cells, keeps valid numbers & raw on-disk files untouched',
           {'index.json', 'A.csv', 'B.csv'}.issubset(z_names)
           and z_index == raw_split_files['index.json']
           and z_a[0] == ['Nhom', "'=Cot_Gia", 'Ghi_chu', 'So_am']
           and z_a[1] == ['A', "'=1+1", "'+CMD|test", '-12.5']
           and z_a[2] == ['A', "'@SUM(A1)", "'-2+3", '-500.000']
           and z_b[1] == ['B', "'\t=1", 'binh thuong', '8.5']
           and raw_split_after == raw_split_files
           and raw_a_rows[0][1] == '=Cot_Gia' and raw_a_rows[1][1] == '=1+1'
           and hashlib.sha256(raw_split_after['index.json']).hexdigest() == sp_twin['output_sha256'])

        # 16. Web UI escapes dynamic text (XSS hardening) and binds template load without inline JSON quote breakout
        ok('S-39 Web UI escapes user-controlled values and binds template load safely via applyTpl',
           'const esc =' in ui_html
           and 'esc(f.orig_name)' in ui_html
           and 'esc(r.prompt_masked)' in ui_html
           and 'esc(r.error || \'\')' in ui_html
           and 'esc(t.name)' in ui_html
           and 'applyTpl(' in ui_html
           and 'JSON.stringify(JSON.stringify' not in ui_html)

        # 17. Concurrent first-admin bootstrap allows only one admin + login brute-force throttling returns 429
        fresh_dir = Path(td) / 'srv_auth_race'
        api_race = local_server.create_app(fresh_dir)
        reg_barrier = threading.Barrier(2)
        reg_codes = []

        def boot_racer(name):
            c = TestClient(api_race)
            reg_barrier.wait()
            r = c.post('/api/auth/register', json={'username': name, 'password': 'StrongPassword123'})
            reg_codes.append((r.status_code, r.json().get('user', {}).get('role', '')))

        rt1 = threading.Thread(target=boot_racer, args=('boot_a',))
        rt2 = threading.Thread(target=boot_racer, args=('boot_b',))
        rt1.start(); rt2.start()
        rt1.join(timeout=10.0); rt2.join(timeout=10.0)
        conn = sqlite3.connect(fresh_dir / 'excel_server.db')
        boot_user_count = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        winner_name = conn.execute('SELECT username FROM users').fetchone()[0]
        conn.close()
        c_race = TestClient(api_race)
        fail_codes = [
            c_race.post('/api/auth/login', json={'username': winner_name, 'password': 'WrongPassword!'}).status_code
            for _ in range(local_server.LOGIN_MAX_FAILS)
        ]
        throttled_code = c_race.post('/api/auth/login', json={'username': winner_name, 'password': 'StrongPassword123'}).status_code
        ok('S-40 atomic concurrent bootstrap creates exactly 1 admin and login brute-force throttles with 429',
           sorted(code for code, _ in reg_codes) == [200, 401]
           and boot_user_count == 1
           and fail_codes == [401] * local_server.LOGIN_MAX_FAILS
           and throttled_code == 429)

        # 18. DELETE /api/files/{file_id} enforces ownership (IDOR) and unlinks file from disk
        up_del = client.post('/api/files/upload', files={'file': ('to_delete.csv', _csv_bytes([['A'], ['1']]), 'text/csv')})
        assert up_del.status_code == 200
        del_fid = up_del.json()['id']
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        del_disk_path = Path(conn.execute('SELECT stored_path FROM uploaded_files WHERE id = ?', (del_fid,)).fetchone()[0])
        conn.close()
        idor_del = anon.delete(f'/api/files/{del_fid}', headers=u2_headers)
        still_there = del_disk_path.exists()
        owner_del = client.delete(f'/api/files/{del_fid}')
        after_ids = [f['id'] for f in client.get('/api/files').json()['files']]
        ok('S-41 DELETE /api/files/{id} blocks other users (404) and deletes owner file from DB and disk',
           idor_del.status_code == 404 and still_there
           and owner_del.status_code == 200 and owner_del.json()['ok'] is True
           and del_fid not in after_ids and not del_disk_path.exists())

        # 19. F2b Merge API: schema checks, IDOR isolation, atomic execute/replay, and spreadsheet-safe CSV download
        m1_csv = _csv_bytes([['Ma', '=Cot_Gia', 'So_am'], ['M01', '=1+1', '-12.5'], ['M02', '+CMD|test', '-500.000']])
        m2_csv = _csv_bytes([['Ma', '=Cot_Gia', 'So_am'], ['M03', '@SUM(A1)', '8.5'], ['M04', '-2+3', '007']])
        m_bad_csv = _csv_bytes([['Ma', 'Khac_Cot'], ['M99', 'x']])
        f_m1 = client.post('/api/files/upload', files={'file': ('m1.csv', m1_csv, 'text/csv')}).json()['id']
        f_m2 = client.post('/api/files/upload', files={'file': ('m2.csv', m2_csv, 'text/csv')}).json()['id']
        f_mbad = client.post('/api/files/upload', files={'file': ('mbad.csv', m_bad_csv, 'text/csv')}).json()['id']

        bad_one = client.post('/api/jobs/merge/preview', json={'file_ids': [f_m1]})
        bad_schema = client.post('/api/jobs/merge/preview', json={'file_ids': [f_m1, f_mbad]})
        bad_idor = anon.post('/api/jobs/merge/preview', json={'file_ids': [f_m1, f_m2]}, headers=u2_headers)
        pv_m = client.post('/api/jobs/merge/preview', json={'file_ids': [f_m1, f_m2], 'prompt': 'gộp 2 file'})
        assert pv_m.status_code == 200, pv_m.text
        pv_mj = pv_m.json()
        ok('S-42 merge preview enforces >=2 files, schema match, IDOR and hides server disk paths',
           bad_one.status_code == 400 and bad_schema.status_code == 400 and bad_idor.status_code == 404
           and pv_mj['stats'] == {'files': 2, 'total_rows': 4}
           and pv_mj['preview']['schema'] == ['Ma', '=Cot_Gia', 'So_am']
           and str(data_dir) not in pv_m.text)

        before_m = set(user_out_dir.iterdir())
        ex_m = client.post('/api/jobs/execute', json={'run_id': pv_mj['run_id'], 'approval_token': pv_mj['approval_token']})
        rep_m = client.post('/api/jobs/execute', json={'run_id': pv_mj['run_id'], 'approval_token': pv_mj['approval_token']})
        assert ex_m.status_code == 200 and rep_m.status_code == 200, (ex_m.text, rep_m.text)
        new_m = set(user_out_dir.iterdir()) - before_m
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        m_out_path = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (pv_mj['run_id'],)).fetchone()[0])
        conn.close()
        raw_m_before = m_out_path.read_bytes()
        m_report_path = m_out_path.with_name(m_out_path.stem + '_report.json')
        m_report_json = json.loads(m_report_path.read_text(encoding='utf-8'))

        dl_m = client.get(f"/api/runs/{pv_mj['run_id']}/download")
        assert dl_m.status_code == 200
        dl_m_rows = list(csv.reader(io.StringIO(dl_m.content.decode('utf-8-sig'), newline='')))
        raw_m_rows = list(csv.reader(io.StringIO(m_out_path.read_bytes().decode('utf-8-sig'), newline='')))
        ok('S-43 merge atomic execute/replay creates 1 CSV+report pair, safe HTTP download & byte-identical disk CSV',
           ex_m.json()['replayed'] is False and rep_m.json()['replayed'] is True
           and rep_m.json()['output_path'] == ex_m.json()['output_path']
           and sorted(p.suffix for p in new_m) == ['.csv', '.json']
           and dl_m_rows[0] == ['Ma', "'=Cot_Gia", 'So_am']
           and dl_m_rows[1] == ['M01', "'=1+1", '-12.5']
           and dl_m_rows[2] == ['M02', "'+CMD|test", '-500.000']
           and dl_m_rows[3] == ['M03', "'@SUM(A1)", '8.5']
           and dl_m_rows[4] == ['M04', "'-2+3", '007']
           and m_out_path.read_bytes() == raw_m_before
           and raw_m_rows[0][1] == '=Cot_Gia' and raw_m_rows[1][1] == '=1+1'
           and hashlib.sha256(m_out_path.read_bytes()).hexdigest() == m_report_json['output_sha256'])

        # 20. Web UI exposes sheet/header pickers, preview renderer, file delete, and Merge tab
        ok('S-44 Web UI exposes sheet/header selectors, preview table, file delete, and Merge workflow',
           'id="srcSheet"' in ui_html and 'id="srcHeader"' in ui_html
           and 'id="previewBox"' in ui_html and 'renderPreview(' in ui_html
           and 'previewMerge(' in ui_html and 'delFile(' in ui_html)

        # 21. Run detail (GET /api/runs/{id}) + F6b controlled duplicate removal (dedupe_remove) lifecycle
        f6b_csv = _csv_bytes([
            ['=Ho_ten', 'So_am', 'Ghi_chu'],
            ['Nguyễn Văn An', '-12.5', 'giu dong nay'],
            ['Nguyen Van An', '=1+1', 'dong trung bi loai'],
            ['Trần Thị Bình', '8.5', 'khong trung'],
        ])
        f_f6b = client.post('/api/files/upload', files={'file': ('f6b.csv', f6b_csv, 'text/csv')}).json()['id']
        pv_dd2 = client.post('/api/jobs/preview', json={
            'source_file_id': f_f6b,
            'prompt': 'tìm nghi trùng cho F6b',
            'plan': {'action': 'dedupe', 'key': '=Ho_ten', 'threshold': 0.85, 'fold_diacritics': True},
        })
        assert pv_dd2.status_code == 200, pv_dd2.text
        ex_dd2 = client.post('/api/jobs/execute', json={
            'run_id': pv_dd2.json()['run_id'], 'approval_token': pv_dd2.json()['approval_token'],
        })
        assert ex_dd2.status_code == 200, ex_dd2.text
        dd2_id = pv_dd2.json()['run_id']

        det_ok = client.get(f'/api/runs/{dd2_id}')
        det_idor = anon.get(f'/api/runs/{dd2_id}', headers=u2_headers)
        assert det_ok.status_code == 200, det_ok.text
        det_j = det_ok.json()
        groups_f6b = det_j['report']['groups']
        ok('S-45 GET /api/runs/{id} returns dedupe groups without disk paths and blocks other users (404)',
           det_idor.status_code == 404
           and len(groups_f6b) == 1 and groups_f6b[0]['rows'] == [2, 3]
           and str(data_dir) not in det_ok.text)

        gid = groups_f6b[0]['group']
        bad_keep_pv = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f_f6b, 'key': '=Ho_ten', 'keep': {gid: {'rows': [2, 3], 'keep': 99}},
        })
        idor_f6b_pv = anon.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f_f6b, 'key': '=Ho_ten', 'keep': {gid: {'rows': [2, 3], 'keep': 2}},
        }, headers=u2_headers)
        pv_f6b = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f_f6b, 'key': '=Ho_ten',
            'keep': {gid: {'rows': [2, 3], 'keep': 2}}, 'prompt': 'loại dòng trùng giữ dòng 2',
        })
        assert pv_f6b.status_code == 200, pv_f6b.text
        f6b_run_id, f6b_tok = pv_f6b.json()['run_id'], pv_f6b.json()['approval_token']
        before_f6b = set(user_out_dir.iterdir())
        ex_f6b = client.post('/api/jobs/execute', json={'run_id': f6b_run_id, 'approval_token': f6b_tok})
        rep_f6b = client.post('/api/jobs/execute', json={'run_id': f6b_run_id, 'approval_token': f6b_tok})
        assert ex_f6b.status_code == 200 and rep_f6b.status_code == 200, (ex_f6b.text, rep_f6b.text)
        new_f6b = set(user_out_dir.iterdir()) - before_f6b
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        f6b_out_path = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (f6b_run_id,)).fetchone()[0])
        conn.close()
        raw_f6b_before = f6b_out_path.read_bytes()
        f6b_twin = json.loads(f6b_out_path.with_suffix('.json').read_text(encoding='utf-8'))
        dl_f6b = client.get(f'/api/runs/{f6b_run_id}/download')
        assert dl_f6b.status_code == 200
        dl_f6b_rows = list(csv.reader(io.StringIO(dl_f6b.content.decode('utf-8-sig'), newline='')))
        raw_f6b_rows = list(csv.reader(io.StringIO(f6b_out_path.read_bytes().decode('utf-8-sig'), newline='')))
        ok('S-46 F6b dedupe_remove atomic execute/replay removes chosen row, neutralizes HTTP CSV & preserves disk hash',
           bad_keep_pv.status_code == 400 and idor_f6b_pv.status_code == 404
           and ex_f6b.json()['replayed'] is False and rep_f6b.json()['replayed'] is True
           and ex_f6b.json()['stats']['rows_removed'] == 1
           and sorted(p.suffix for p in new_f6b) == ['.csv', '.json']
           and dl_f6b_rows == [
               ["'=Ho_ten", 'So_am', 'Ghi_chu'],
               ['Nguyễn Văn An', '-12.5', 'giu dong nay'],
               ['Trần Thị Bình', '8.5', 'khong trung'],
           ]
           and f6b_out_path.read_bytes() == raw_f6b_before
           and raw_f6b_rows[0][0] == '=Ho_ten'
           and hashlib.sha256(f6b_out_path.read_bytes()).hexdigest() == f6b_twin['output_sha256'])

        # 22. DELETE /api/runs/{id} enforces IDOR, blocks running (409), and removes CSV + JSON twin on disk
        del_run_idor = anon.delete(f'/api/runs/{f6b_run_id}', headers=u2_headers)
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        conn.execute("UPDATE run_history SET status = 'running' WHERE id = ?", (f6b_run_id,))
        conn.commit()
        conn.close()
        del_run_busy = client.delete(f'/api/runs/{f6b_run_id}')
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        conn.execute("UPDATE run_history SET status = 'completed' WHERE id = ?", (f6b_run_id,))
        conn.commit()
        conn.close()
        del_run_ok = client.delete(f'/api/runs/{f6b_run_id}')
        ok('S-47 DELETE /api/runs/{id} enforces IDOR (404), blocks running (409), and cleans output + JSON twin',
           del_run_idor.status_code == 404 and del_run_busy.status_code == 409
           and del_run_ok.status_code == 200
           and not f6b_out_path.exists() and not f6b_out_path.with_suffix('.json').exists()
           and client.get(f'/api/runs/{f6b_run_id}').status_code == 404)

        # 23. Workspace SQL stats (GET /api/stats) isolated per user
        st_admin = client.get('/api/stats').json()
        st_u2 = anon.get('/api/stats', headers=u2_headers).json()
        ok('S-48 GET /api/stats returns accurate per-user SQL counts isolated across users',
           st_admin['runs_completed'] >= 5 and st_admin['by_action'].get('merge', 0) >= 1
           and st_u2['runs_total'] == 0 and st_u2['files_count'] == 0)

        # 24. Self-service password change revokes all other sessions of that user
        u2_login_a = anon.post('/api/auth/login', json={'username': 'staff_user', 'password': 'StaffPassword123!'})
        u2_login_b = anon.post('/api/auth/login', json={'username': 'staff_user', 'password': 'StaffPassword123!'})
        hdr_a = {'Authorization': f"Bearer {u2_login_a.json()['token']}"}
        hdr_b = {'Authorization': f"Bearer {u2_login_b.json()['token']}"}
        bad_cur = anon.post('/api/auth/change-password', json={'current_password': 'WrongPassword', 'new_password': 'NewStaffPass999!'}, headers=hdr_a)
        bad_short = anon.post('/api/auth/change-password', json={'current_password': 'StaffPassword123!', 'new_password': 'short'}, headers=hdr_a)
        ch_ok = anon.post('/api/auth/change-password', json={'current_password': 'StaffPassword123!', 'new_password': 'NewStaffPass999!'}, headers=hdr_a)
        old_login_fail = anon.post('/api/auth/login', json={'username': 'staff_user', 'password': 'StaffPassword123!'})
        new_login_ok = anon.post('/api/auth/login', json={'username': 'staff_user', 'password': 'NewStaffPass999!'})
        ok('S-49 change-password verifies current password, updates hash, keeps caller session & revokes other sessions',
           bad_cur.status_code == 401 and bad_short.status_code == 400
           and ch_ok.status_code == 200 and ch_ok.json()['revoked_other_sessions'] >= 1
           and anon.get('/api/auth/me', headers=hdr_a).status_code == 200
           and anon.get('/api/auth/me', headers=hdr_b).status_code == 401
           and old_login_fail.status_code == 401 and new_login_ok.status_code == 200)

        # 25. Web UI v1.3 exposes workspace stats bar, F6b keeper picker, run deletion & password change
        ok('S-50 Web UI v1.3 exposes statsBar, F6b keeper picker, delRun, and changePassword',
           'id="statsBar"' in ui_html and 'openF6b(' in ui_html
           and 'previewDedupeRemove(' in ui_html and 'delRun(' in ui_html
           and 'changePassword(' in ui_html)

        # 26. Headless multi-sheet .xlsx upload & clean .xls rejection (no Excel COM spawn)
        import openpyxl

        wb_in = openpyxl.Workbook()
        ws_extra = wb_in.active
        ws_extra.title = 'Phu_luc'
        ws_extra.append(['Ghi_chu'])
        ws_extra.append(['chi la phu luc'])
        ws_main = wb_in.create_sheet('Bang_diem')
        ws_main.append(['Ma_SV', 'Lop', 'Diem', 'Ghi_chu'])
        ws_main.append(['SV01', 'A1', 8.5, '=1+1'])
        ws_main['D2'].data_type = 's'
        ws_main.append(['SV02', 'A1', 9.5, '+CMD|test'])
        ws_main.append(['SV03', 'A2', -12.5, '@SUM(A1)'])
        xlsx_buf = io.BytesIO()
        wb_in.save(xlsx_buf)

        up_xlsx = client.post(
            '/api/files/upload',
            files={'file': ('diem_nhieu_sheet.xlsx', xlsx_buf.getvalue(),
                            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
        )
        up_xls = client.post('/api/files/upload', files={'file': ('legacy.xls', b'dummy', 'application/vnd.ms-excel')})
        assert up_xlsx.status_code == 200, up_xlsx.text
        xlsx_fid = up_xlsx.json()['id']
        ok('S-51 headless .xlsx multi-sheet upload works without Excel COM and .xls is cleanly rejected (400)',
           up_xlsx.json()['sheets'] == ['Phu_luc', 'Bang_diem'] and up_xls.status_code == 400)

        # 27. Headless openpyxl execution for summary, clean, filter, lookup (zero <f> injection tags, numbers preserved)
        pv_sum = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'tổng hợp Điểm theo Lớp',
            'plan': {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'},
        })
        assert pv_sum.status_code == 200, pv_sum.text
        ex_sum = client.post('/api/jobs/execute', json={
            'run_id': pv_sum.json()['run_id'], 'approval_token': pv_sum.json()['approval_token'],
        })
        rep_sum = client.post('/api/jobs/execute', json={
            'run_id': pv_sum.json()['run_id'], 'approval_token': pv_sum.json()['approval_token'],
        })
        assert ex_sum.status_code == 200 and rep_sum.status_code == 200, (ex_sum.text, rep_sum.text)
        dl_sum = client.get(f"/api/runs/{pv_sum.json()['run_id']}/download")
        assert dl_sum.status_code == 200 and dl_sum.content[:2] == b'PK'
        sum_det = client.get(f"/api/runs/{pv_sum.json()['run_id']}").json()['report']
        sum_sheet_name = sum_det['result_sheet']
        wb_sum = openpyxl.load_workbook(io.BytesIO(dl_sum.content), data_only=True)
        wb_sum_f = openpyxl.load_workbook(io.BytesIO(dl_sum.content), data_only=False)
        sum_rows = [list(r) for r in wb_sum[sum_sheet_name].iter_rows(values_only=True)]
        sum_formula_c2 = wb_sum_f[sum_sheet_name]['C2'].value

        pv_cln = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'làm sạch bảng điểm', 'plan': {'action': 'clean', 'key': 'Ma_SV'},
        })
        assert pv_cln.status_code == 200, pv_cln.text
        ex_cln = client.post('/api/jobs/execute', json={
            'run_id': pv_cln.json()['run_id'], 'approval_token': pv_cln.json()['approval_token'],
        })
        assert ex_cln.status_code == 200, ex_cln.text
        dl_cln = client.get(f"/api/runs/{pv_cln.json()['run_id']}/download")
        cln_det = client.get(f"/api/runs/{pv_cln.json()['run_id']}").json()['report']
        with zipfile.ZipFile(io.BytesIO(dl_cln.content), 'r') as z_cln:
            all_xml = ''.join(z_cln.read(n).decode('utf-8', errors='ignore') for n in z_cln.namelist() if n.startswith('xl/worksheets/'))
        wb_cln = openpyxl.load_workbook(io.BytesIO(dl_cln.content), data_only=True)
        cln_ws = wb_cln[cln_det['result_sheet']]

        pv_flt = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'lọc lớp A1', 'plan': {'action': 'filter', 'key': 'Lop', 'value': 'A1'},
        })
        ex_flt = client.post('/api/jobs/execute', json={
            'run_id': pv_flt.json()['run_id'], 'approval_token': pv_flt.json()['approval_token'],
        })
        ref_lk_csv = _csv_bytes([['Ma_SV', 'Hoc_bong'], ['SV01', '1000000'], ['SV02', '500000']])
        ref_lk_id = client.post('/api/files/upload', files={'file': ('hb.csv', ref_lk_csv, 'text/csv')}).json()['id']
        pv_lk = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'ref_file_id': ref_lk_id, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'tra cứu học bổng theo Ma_SV',
            'plan': {'action': 'lookup', 'key': 'Ma_SV', 'ref_key': 'Ma_SV', 'ref_value': 'Hoc_bong'},
        })
        ex_lk = client.post('/api/jobs/execute', json={
            'run_id': pv_lk.json()['run_id'], 'approval_token': pv_lk.json()['approval_token'],
        })
        dl_lk = client.get(f"/api/runs/{pv_lk.json()['run_id']}/download")
        lk_det = client.get(f"/api/runs/{pv_lk.json()['run_id']}").json()['report']
        wb_lk_v = openpyxl.load_workbook(io.BytesIO(dl_lk.content), data_only=True)
        wb_lk_f = openpyxl.load_workbook(io.BytesIO(dl_lk.content), data_only=False)
        lk_ws_v = wb_lk_v[lk_det['result_sheet']]
        lk_ws_f = wb_lk_f[lk_det['result_sheet']]
        ok('S-52 headless openpyxl executes summary/clean/filter/lookup with zero <f> injection, live formulas + cached <v> & preserved sheets',
           ex_sum.json()['replayed'] is False and rep_sum.json()['replayed'] is True
           and wb_sum.sheetnames[:2] == ['Phu_luc', 'Bang_diem']
           and sum_det['preservation']['unchanged'] is True and sum_det['saved_cell_checks'] > 0
           and isinstance(sum_formula_c2, str) and sum_formula_c2.startswith('=IF(')
           and any(r[0] == 'a1' and r[1] == 2 and r[2] == 18.0 for r in sum_rows)
           and '<f>' not in all_xml
           and wb_cln.sheetnames[:2] == ['Phu_luc', 'Bang_diem']
           and cln_ws['D2'].value == '=1+1' and cln_ws['D2'].data_type == 's'
           and cln_ws['C4'].value == -12.5 and cln_ws['C4'].data_type == 'n'
           and ex_flt.status_code == 200 and ex_lk.status_code == 200
           and wb_lk_v.sheetnames[:2] == ['Phu_luc', 'Bang_diem']
           and isinstance(lk_ws_f['E2'].value, str) and lk_ws_f['E2'].value.startswith('=')
           and str(lk_ws_v['E2'].value) == '1000000')

        # 28. Batch Verify: isolated failure, atomic replay, safe ZIP download & raw disk immutability
        bv_ref = _csv_bytes([['Ma', 'Ghi_chu', 'Diem'], ['S1', 'ok', '-12.5'], ['S2', 'ok', '9']])
        bv_f1 = _csv_bytes([['Ma', 'Ghi_chu', 'Diem'], ['S1', '=1+1', '-12.5']])
        bv_f2 = _csv_bytes([['Ma', 'Ghi_chu', 'Diem'], ['S2', '+CMD|test', '8']])
        bv_bad = _csv_bytes([['Khong_co_ma', 'Diem'], ['X', '1']])
        id_bref = client.post('/api/files/upload', files={'file': ('b_ref.csv', bv_ref, 'text/csv')}).json()['id']
        id_bf1 = client.post('/api/files/upload', files={'file': ('b_f1.csv', bv_f1, 'text/csv')}).json()['id']
        id_bf2 = client.post('/api/files/upload', files={'file': ('b_f2.csv', bv_f2, 'text/csv')}).json()['id']
        id_bbad = client.post('/api/files/upload', files={'file': ('b_bad.csv', bv_bad, 'text/csv')}).json()['id']

        b_plan = {'action': 'verify', 'key': 'Ma', 'ref_key': 'Ma', 'selected_columns': 'Ghi_chu, Diem'}
        b_idor = anon.post('/api/jobs/batch/preview', json={
            'action': 'verify', 'file_ids': [id_bf1, id_bf2], 'ref_file_id': id_bref, 'plan': b_plan,
        }, headers=hdr_a)
        pv_bv = client.post('/api/jobs/batch/preview', json={
            'action': 'verify', 'file_ids': [id_bf1, id_bbad, id_bf2], 'ref_file_id': id_bref, 'plan': b_plan,
        })
        assert pv_bv.status_code == 200, pv_bv.text
        bv_id, bv_tok = pv_bv.json()['run_id'], pv_bv.json()['approval_token']
        ex_bv = client.post('/api/jobs/execute', json={'run_id': bv_id, 'approval_token': bv_tok})
        rep_bv = client.post('/api/jobs/execute', json={'run_id': bv_id, 'approval_token': bv_tok})
        assert ex_bv.status_code == 200 and rep_bv.status_code == 200, (ex_bv.text, rep_bv.text)
        det_bv = client.get(f'/api/runs/{bv_id}')
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        bv_dir = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (bv_id,)).fetchone()[0])
        conn.close()
        raw_bv_csvs = {p.name: p.read_bytes() for p in sorted(bv_dir.glob('*.csv'))}

        dl_bv = client.get(f'/api/runs/{bv_id}/download')
        assert dl_bv.status_code == 200 and dl_bv.content[:2] == b'PK'
        with zipfile.ZipFile(io.BytesIO(dl_bv.content), 'r') as z_bv:
            zb_names = set(z_bv.namelist())
            zb_summary = json.loads(z_bv.read('batch_summary.json').decode('utf-8'))
            zb_csv_text = '\n'.join(z_bv.read(n).decode('utf-8-sig') for n in sorted(zb_names) if n.endswith('.csv'))
        raw_bv_after = {p.name: p.read_bytes() for p in sorted(bv_dir.glob('*.csv'))}
        ok('S-53 batch verify isolates failing file, replays atomically, neutralizes ZIP CSVs & keeps disk CSVs raw',
           b_idor.status_code == 404
           and ex_bv.json()['replayed'] is False and rep_bv.json()['replayed'] is True
           and ex_bv.json()['stats'] == {'files_processed': 3, 'succeeded': 2, 'failed': 1}
           and str(data_dir) not in det_bv.text
           and zb_summary['succeeded'] == 2 and zb_summary['failed'] == 1
           and "'=1+1" in zb_csv_text and "'+CMD|test" in zb_csv_text
           and raw_bv_after == raw_bv_csvs
           and any(b'=1+1' in b and b"'=1+1" not in b for b in raw_bv_after.values()))

        # 29. Batch Scan over 2 files produces safe ZIP download
        bs_plan = {'action': 'scan', 'key': 'Ma', 'selected_columns': 'Ghi_chu, Diem'}
        pv_bs = client.post('/api/jobs/batch/preview', json={'action': 'scan', 'file_ids': [id_bf1, id_bf2], 'plan': bs_plan})
        assert pv_bs.status_code == 200, pv_bs.text
        ex_bs = client.post('/api/jobs/execute', json={'run_id': pv_bs.json()['run_id'], 'approval_token': pv_bs.json()['approval_token']})
        dl_bs = client.get(f"/api/runs/{pv_bs.json()['run_id']}/download")
        ok('S-54 batch scan executes cleanly over multiple files and returns ZIP archive',
           ex_bs.status_code == 200 and ex_bs.json()['stats'] == {'files_processed': 2, 'succeeded': 2, 'failed': 0}
           and dl_bs.status_code == 200 and dl_bs.content[:2] == b'PK')

        # 30. Admin user management: role-gated list/delete, self-delete blocked, session revoked on delete
        non_admin_list = anon.get('/api/admin/users', headers=hdr_a)
        admin_list = client.get('/api/admin/users')
        assert admin_list.status_code == 200, admin_list.text
        admin_me_id = client.get('/api/auth/me').json()['user']['id']
        self_del = client.delete(f'/api/admin/users/{admin_me_id}')
        tmp_u = client.post('/api/auth/register', json={'username': 'temp_emp', 'password': 'TempPassword123!', 'role': 'user'})
        tmp_uid = tmp_u.json()['user']['id']
        tmp_tok = anon.post('/api/auth/login', json={'username': 'temp_emp', 'password': 'TempPassword123!'}).json()['token']
        tmp_hdr = {'Authorization': f'Bearer {tmp_tok}'}
        del_u_ok = client.delete(f'/api/admin/users/{tmp_uid}')
        after_u_ids = [u['id'] for u in client.get('/api/admin/users').json()['users']]
        ok('S-55 admin user management enforces 403 for non-admin, blocks self-delete, and cascades deleted user sessions',
           non_admin_list.status_code == 403
           and 'password_hash' not in admin_list.text
           and self_del.status_code == 400
           and del_u_ok.status_code == 200 and tmp_uid not in after_u_ids
           and anon.get('/api/auth/me', headers=tmp_hdr).status_code == 401)

        # 31. Web UI v1.4 exposes Batch Verify/Scan triggers and Admin user list
        ok('S-56 Web UI v1.4 exposes previewBatch(scan/verify), loadAdminUsers, delUser, and adminUsers',
           "previewBatch('scan')" in ui_html and "previewBatch('verify')" in ui_html
           and 'loadAdminUsers(' in ui_html and 'delUser(' in ui_html
           and 'id="adminUsers"' in ui_html)

        # 32. Headless Unicode PDF report export (XLSX, CSV, Batch) + IDOR + zero raw disk path leak
        from pypdf import PdfReader

        pdf_sum = client.get(f"/api/runs/{pv_sum.json()['run_id']}/report.pdf")
        pdf_bv = client.get(f"/api/runs/{bv_id}/report.pdf")
        pdf_idor = anon.get(f"/api/runs/{pv_sum.json()['run_id']}/report.pdf", headers=hdr_a)
        assert pdf_sum.status_code == 200 and pdf_bv.status_code == 200
        sum_pdf_text = '\n'.join(p.extract_text() or '' for p in PdfReader(io.BytesIO(pdf_sum.content)).pages)
        bv_pdf_text = '\n'.join(p.extract_text() or '' for p in PdfReader(io.BytesIO(pdf_bv.content)).pages)
        ok('S-57 headless PDF export produces valid Unicode Vietnamese PDFs for XLSX & Batch runs without disk paths',
           pdf_idor.status_code == 404
           and pdf_sum.content.startswith(b'%PDF-') and pdf_bv.content.startswith(b'%PDF-')
           and 'Báo cáo phiên' in sum_pdf_text and '18' in sum_pdf_text
           and 'batch_verify' in bv_pdf_text and 'b_f1.csv' in bv_pdf_text
           and str(data_dir) not in sum_pdf_text and str(data_dir) not in bv_pdf_text)

        ok('S-58 Web UI v1.6 links PDF report export for completed runs',
           '/report.pdf' in ui_html)

        # 33. Safe apostrophe-free XLSX download (?format=xlsx) for CSV reports (verify/merge)
        dl_m_xlsx = client.get(f"/api/runs/{pv_mj['run_id']}/download?format=xlsx")
        assert dl_m_xlsx.status_code == 200 and dl_m_xlsx.content[:2] == b'PK'
        with zipfile.ZipFile(io.BytesIO(dl_m_xlsx.content), 'r') as z_mx:
            mx_xml = z_mx.read('xl/worksheets/sheet1.xml').decode('utf-8')
        wb_mx = openpyxl.load_workbook(io.BytesIO(dl_m_xlsx.content), data_only=True)
        ws_mx = wb_mx.active
        ok('S-59 ?format=xlsx exports CSV reports as apostrophe-free inlineStr XLSX (0 <f> tags, real numbers, leading-zero preserved, raw CSV untouched)',
           '<f>' not in mx_xml
           and ws_mx['B1'].value == '=Cot_Gia' and ws_mx['B1'].data_type == 's'
           and ws_mx['B2'].value == '=1+1' and ws_mx['B2'].data_type == 's'
           and ws_mx['B3'].value == '+CMD|test' and ws_mx['B3'].data_type == 's'
           and ws_mx['C2'].value == -12.5 and ws_mx['C2'].data_type == 'n'
           and ws_mx['C5'].value == '007' and ws_mx['C5'].data_type == 's'
           and m_out_path.read_bytes() == raw_m_before)

        ok('S-60 Web UI v1.7 links ?format=xlsx for CSV-producing runs',
           '/download?format=xlsx' in ui_html)

        # 34. ?format=xlsx enforces streaming row cap (413) cleanly
        orig_xlsx_cap = local_server.XLSX_EXPORT_MAX_ROWS
        local_server.XLSX_EXPORT_MAX_ROWS = 2
        try:
            too_many = client.get(f"/api/runs/{pv_mj['run_id']}/download?format=xlsx")
        finally:
            local_server.XLSX_EXPORT_MAX_ROWS = orig_xlsx_cap
        ok('S-61 ?format=xlsx enforces XLSX_EXPORT_MAX_ROWS with HTTP 413 instead of OOM',
           too_many.status_code == 413)

        # 35. Batch execution deadline stops cleanly and reports duration_ms
        orig_batch_to = local_server.BATCH_EXEC_TIMEOUT_SECONDS
        local_server.BATCH_EXEC_TIMEOUT_SECONDS = -1.0
        try:
            pv_bto = client.post('/api/jobs/batch/preview', json={'action': 'scan', 'file_ids': [id_bf1, id_bf2], 'plan': bs_plan})
            assert pv_bto.status_code == 200, pv_bto.text
            ex_bto = client.post('/api/jobs/execute', json={'run_id': pv_bto.json()['run_id'], 'approval_token': pv_bto.json()['approval_token']})
            det_bto = client.get(f"/api/runs/{pv_bto.json()['run_id']}").json()
        finally:
            local_server.BATCH_EXEC_TIMEOUT_SECONDS = orig_batch_to
        ok('S-62 batch execution enforces BATCH_EXEC_TIMEOUT_SECONDS cleanly and returns duration_ms',
           ex_bto.status_code == 200 and isinstance(ex_bto.json().get('duration_ms'), (int, float))
           and ex_bto.json()['stats'] == {'files_processed': 2, 'succeeded': 0, 'failed': 2}
           and all('Vượt thời hạn xử lý batch' in r.get('error', '') for r in det_bto['report']['results']))

        # 36. Non-blocking upload threadpool + Web UI AbortController timeout guard
        ok('S-63 Web UI enforces AbortController fetch timeout (timeoutMs)',
           'AbortController' in ui_html and 'timeoutMs: 120000' in ui_html and 'timeoutMs: 60000' in ui_html)

    excel_app.WORK = orig_work
    print(f'\nAll {len(CHECKS)} local-server checks passed.')


if __name__ == '__main__':
    run()
