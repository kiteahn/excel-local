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

        # 37. Batch near timeout (mocked _monotonic): in-flight resubmit gets 409,
        # late completion marks remaining file timed_out, replay stays idempotent with 1 output dir.
        pv_64 = client.post('/api/jobs/batch/preview', json={
            'action': 'scan', 'file_ids': [id_bf1, id_bf2], 'plan': bs_plan,
        })
        assert pv_64.status_code == 200, pv_64.text
        r64_id, r64_tok = pv_64.json()['run_id'], pv_64.json()['approval_token']
        payload_64 = {'run_id': r64_id, 'approval_token': r64_tok}
        before_64 = set(user_out_dir.iterdir())
        clock_64 = [100.0]
        entered_64 = threading.Event()
        release_64 = threading.Event()
        calls_64 = []
        t64_holder = {}
        orig_mono = local_server._monotonic
        orig_batch_to = local_server.BATCH_EXEC_TIMEOUT_SECONDS

        def slow_batch_64(*args, **kwargs):
            calls_64.append(1)
            entered_64.set()
            release_64.wait(timeout=5.0)
            clock_64[0] += 12.0  # advance past 10s batch deadline before file #2 starts
            return orig_execute(*args, **kwargs)

        def run_t64():
            c = TestClient(api)
            t64_holder['resp'] = c.post('/api/jobs/execute', json=payload_64, headers=admin_headers)

        local_server._monotonic = lambda: clock_64[0]
        local_server.BATCH_EXEC_TIMEOUT_SECONDS = 10.0
        excel_app.execute = slow_batch_64
        t64 = threading.Thread(target=run_t64)
        try:
            t64.start()
            assert entered_64.wait(timeout=5.0), 'S-64 batch worker did not enter execute'
            c_probe64 = TestClient(api)
            dup_64 = c_probe64.post('/api/jobs/execute', json=payload_64, headers=admin_headers)
            det_running_64 = c_probe64.get(f'/api/runs/{r64_id}', headers=admin_headers)
            release_64.set()
            t64.join(timeout=10.0)
        finally:
            release_64.set()
            t64.join(timeout=5.0)
            excel_app.execute = orig_execute
            local_server._monotonic = orig_mono
            local_server.BATCH_EXEC_TIMEOUT_SECONDS = orig_batch_to

        resp_64 = t64_holder.get('resp')
        det_done_64 = client.get(f'/api/runs/{r64_id}')
        replay_64 = client.post('/api/jobs/execute', json=payload_64)
        new_64 = set(user_out_dir.iterdir()) - before_64
        ok('S-64 batch near timeout blocks concurrent resubmit (409), marks file #2 timed out, replays idempotently & leaves 1 dir',
           dup_64.status_code == 409
           and det_running_64.status_code == 200 and det_running_64.json()['status'] == 'running'
           and 'approval_token' not in det_running_64.json()
           and resp_64 is not None and resp_64.status_code == 200 and resp_64.json()['replayed'] is False
           and resp_64.json()['stats'] == {'files_processed': 2, 'succeeded': 1, 'failed': 1}
           and det_done_64.json()['report']['timed_out'] is True
           and 'approval_token' not in det_done_64.json()
           and det_done_64.json()['report']['results'][0]['status'] == 'success'
           and 'Vượt thời hạn xử lý batch' in det_done_64.json()['report']['results'][1].get('error', '')
           and replay_64.status_code == 200 and replay_64.json()['replayed'] is True
           and replay_64.json()['output_path'] == resp_64.json()['output_path']
           and len(calls_64) == 1
           and len(new_64) == 1 and next(iter(new_64)).name == resp_64.json()['output_path'])

        # 38. Late-finishing stale batch job (past timeout) after restart/recovery + retry
        # CANNOT overwrite newer retry result and leaves ZERO orphan directories on disk.
        pv_65 = client.post('/api/jobs/batch/preview', json={
            'action': 'scan', 'file_ids': [id_bf1, id_bf2], 'plan': bs_plan,
        })
        assert pv_65.status_code == 200, pv_65.text
        r65_id, r65_tok = pv_65.json()['run_id'], pv_65.json()['approval_token']
        payload_65 = {'run_id': r65_id, 'approval_token': r65_tok}
        before_65 = set(user_out_dir.iterdir())
        clock_65 = [0.0]
        old_entered_65 = threading.Event()
        old_release_65 = threading.Event()
        calls_65 = []
        calls_65_lock = threading.Lock()
        t65_old_holder = {}

        def fenced_batch_65(*args, **kwargs):
            with calls_65_lock:
                calls_65.append(1)
                idx = len(calls_65)
            if idx == 1:
                old_entered_65.set()
                old_release_65.wait(timeout=5.0)
                clock_65[0] = 25.0  # stale attempt resumes past 10s batch timeout
            return orig_execute(*args, **kwargs)

        def run_old_65():
            c = TestClient(api)
            t65_old_holder['resp'] = c.post('/api/jobs/execute', json=payload_65, headers=admin_headers)

        local_server._monotonic = lambda: clock_65[0]
        local_server.BATCH_EXEC_TIMEOUT_SECONDS = 10.0
        excel_app.execute = fenced_batch_65
        t65_old = threading.Thread(target=run_old_65)
        try:
            t65_old.start()
            assert old_entered_65.wait(timeout=5.0), 'S-65 stale batch worker did not enter execute'
            api_rec_65 = local_server.create_app(data_dir)
            c_rec_65 = TestClient(api_rec_65)
            det_failed_65 = c_rec_65.get(f'/api/runs/{r65_id}', headers=admin_headers)
            det_idor_65 = c_rec_65.get(f'/api/runs/{r65_id}', headers=hdr_a)
            resp_new_65 = c_rec_65.post('/api/jobs/execute', json=payload_65, headers=admin_headers)
            old_release_65.set()
            t65_old.join(timeout=10.0)
        finally:
            old_release_65.set()
            t65_old.join(timeout=5.0)
            excel_app.execute = orig_execute
            local_server._monotonic = orig_mono
            local_server.BATCH_EXEC_TIMEOUT_SECONDS = orig_batch_to

        resp_old_65 = t65_old_holder.get('resp')
        det_final_65 = client.get(f'/api/runs/{r65_id}')
        replay_65 = client.post('/api/jobs/execute', json=payload_65)
        new_65 = set(user_out_dir.iterdir()) - before_65
        ok('S-65 stale late-finishing batch job gets 409, never overwrites newer retry result & leaves zero orphan dirs',
           det_failed_65.status_code == 200 and det_failed_65.json()['status'] == 'failed'
           and det_failed_65.json().get('approval_token') == r65_tok
           and det_idor_65.status_code == 404
           and resp_new_65.status_code == 200 and resp_new_65.json()['replayed'] is False
           and resp_new_65.json()['stats'] == {'files_processed': 2, 'succeeded': 2, 'failed': 0}
           and resp_old_65 is not None and resp_old_65.status_code == 409
           and det_final_65.json()['status'] == 'completed'
           and det_final_65.json()['stats'] == {'files_processed': 2, 'succeeded': 2, 'failed': 0}
           and det_final_65.json()['output_name'] == resp_new_65.json()['output_path']
           and replay_65.status_code == 200 and replay_65.json()['replayed'] is True
           and replay_65.json()['output_path'] == resp_new_65.json()['output_path']
           and len(new_65) == 1 and next(iter(new_65)).name == resp_new_65.json()['output_path'])

        # 39. Post-write stale worker completing OR failing while newer attempt is actively 'running'
        # is fenced off (409), cleans its own unattached output files, and leaves active attempt intact.
        pv_66 = client.post('/api/jobs/preview', json={
            'source_file_id': idem_file_id, 'prompt': 'quét fencing sau ghi đĩa', 'plan': idem_plan,
        })
        assert pv_66.status_code == 200, pv_66.text
        r66_id, r66_tok = pv_66.json()['run_id'], pv_66.json()['approval_token']
        payload_66 = {'run_id': r66_id, 'approval_token': r66_tok}
        before_66 = set(user_out_dir.iterdir())
        old_wrote_66 = threading.Event()
        old_gate_66 = threading.Event()
        new_entered_66 = threading.Event()
        new_release_66 = threading.Event()
        calls_66 = []
        calls_66_lock = threading.Lock()
        t66_old_h, t66_new_h = {}, {}

        def fenced_postwrite_66(*args, **kwargs):
            with calls_66_lock:
                calls_66.append(1)
                idx = len(calls_66)
            if idx == 1:
                rep = orig_execute(*args, **kwargs)  # writes old CSV+JSON before final DB commit
                old_wrote_66.set()
                old_gate_66.wait(timeout=5.0)
                return rep
            new_entered_66.set()
            new_release_66.wait(timeout=5.0)
            return orig_execute(*args, **kwargs)

        excel_app.execute = fenced_postwrite_66
        t66_old = threading.Thread(target=lambda: t66_old_h.__setitem__(
            'resp', TestClient(api).post('/api/jobs/execute', json=payload_66, headers=admin_headers),
        ))
        t66_new = None
        try:
            t66_old.start()
            assert old_wrote_66.wait(timeout=5.0), 'S-66 old worker did not finish writing output'
            wrote_count_66 = len(set(user_out_dir.iterdir()) - before_66)
            api_rec_66 = local_server.create_app(data_dir)
            t66_new = threading.Thread(target=lambda: t66_new_h.__setitem__(
                'resp', TestClient(api_rec_66).post('/api/jobs/execute', json=payload_66, headers=admin_headers),
            ))
            t66_new.start()
            assert new_entered_66.wait(timeout=5.0), 'S-66 new worker did not enter execute'
            old_gate_66.set()
            t66_old.join(timeout=10.0)
            after_stale_files_66 = set(user_out_dir.iterdir()) - before_66
            mid_status_66 = TestClient(api_rec_66).get(f'/api/runs/{r66_id}', headers=admin_headers).json()['status']
            new_release_66.set()
            t66_new.join(timeout=10.0)
        finally:
            old_gate_66.set()
            new_release_66.set()
            t66_old.join(timeout=5.0)
            if t66_new is not None:
                t66_new.join(timeout=5.0)
            excel_app.execute = orig_execute

        # Sub-case: stale worker raising an exception while newer attempt is 'running' cannot flip it to 'failed'
        pv_66b = client.post('/api/jobs/preview', json={
            'source_file_id': idem_file_id, 'prompt': 'quét fencing lỗi muộn', 'plan': idem_plan,
        })
        assert pv_66b.status_code == 200, pv_66b.text
        r66b_id, r66b_tok = pv_66b.json()['run_id'], pv_66b.json()['approval_token']
        payload_66b = {'run_id': r66b_id, 'approval_token': r66b_tok}
        before_66b = set(user_out_dir.iterdir())
        err_old_in, err_old_go = threading.Event(), threading.Event()
        err_new_in, err_new_go = threading.Event(), threading.Event()
        calls_66b, calls_66b_lock = [], threading.Lock()
        t66b_old_h, t66b_new_h = {}, {}

        def fenced_late_err_66b(*args, **kwargs):
            with calls_66b_lock:
                calls_66b.append(1)
                idx = len(calls_66b)
            if idx == 1:
                err_old_in.set()
                err_old_go.wait(timeout=5.0)
                raise RuntimeError('stale worker failed late')
            err_new_in.set()
            err_new_go.wait(timeout=5.0)
            return orig_execute(*args, **kwargs)

        excel_app.execute = fenced_late_err_66b
        t66b_old = threading.Thread(target=lambda: t66b_old_h.__setitem__(
            'resp', TestClient(api).post('/api/jobs/execute', json=payload_66b, headers=admin_headers),
        ))
        t66b_new = None
        try:
            t66b_old.start()
            assert err_old_in.wait(timeout=5.0)
            api_rec_66b = local_server.create_app(data_dir)
            t66b_new = threading.Thread(target=lambda: t66b_new_h.__setitem__(
                'resp', TestClient(api_rec_66b).post('/api/jobs/execute', json=payload_66b, headers=admin_headers),
            ))
            t66b_new.start()
            assert err_new_in.wait(timeout=5.0)
            err_old_go.set()
            t66b_old.join(timeout=10.0)
            mid_status_66b = TestClient(api_rec_66b).get(f'/api/runs/{r66b_id}', headers=admin_headers).json()['status']
            err_new_go.set()
            t66b_new.join(timeout=10.0)
        finally:
            err_old_go.set()
            err_new_go.set()
            t66b_old.join(timeout=5.0)
            if t66b_new is not None:
                t66b_new.join(timeout=5.0)
            excel_app.execute = orig_execute

        new_66 = set(user_out_dir.iterdir()) - before_66
        # Subtract r66b's 2 output files from new_66 because r66b ran after before_66
        new_66b = set(user_out_dir.iterdir()) - before_66b
        only_66 = new_66 - new_66b
        ok('S-66 stale post-write completion & late error both get 409, clean orphan CSV/JSON & leave active retry intact',
           wrote_count_66 == 2
           and t66_old_h.get('resp') is not None and t66_old_h['resp'].status_code == 409
           and len(after_stale_files_66) == 0 and mid_status_66 == 'running'
           and t66_new_h.get('resp') is not None and t66_new_h['resp'].status_code == 200
           and sorted(p.suffix for p in only_66) == ['.csv', '.json']
           and {p.stem for p in only_66} == {Path(t66_new_h['resp'].json()['output_path']).stem}
           and t66b_old_h.get('resp') is not None and t66b_old_h['resp'].status_code == 409
           and mid_status_66b == 'running'
           and t66b_new_h.get('resp') is not None and t66b_new_h['resp'].status_code == 200
           and sorted(p.suffix for p in new_66b) == ['.csv', '.json']
           and {p.stem for p in new_66b} == {Path(t66b_new_h['resp'].json()['output_path']).stem})

        # 40. Web UI tracks running runs via polling, disables execBtn while running, supports retry/detail & beforeunload
        ok('S-67 Web UI syncs execBtn to server running state, polls running jobs, exposes retryRun/viewRunDetail & beforeunload',
           'syncExecBtn(' in ui_html and 'runsPollTimer' in ui_html
           and 'retryRun(' in ui_html and 'viewRunDetail(' in ui_html
           and 'beforeunload' in ui_html
           and "e.code === 'TIMEOUT'" in ui_html and 'e.status === 409' in ui_html)

        # 41. Staging & post-publish output fencing when an old worker returns late:
        # (a) headless XLSX staging (.tmp-*.xlsx removed before os.replace),
        # (b) batch last-file staging (tmp_dir_b with 2 files + batch_summary.json removed before os.replace),
        # (c) post-publish split directory + .json twin cleaned at BEGIN IMMEDIATE commit.
        # 41a. Headless XLSX pre-publish staging fencing
        pv_68a = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'tổng hợp Điểm theo Lớp (staging fence)',
            'plan': {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'},
        })
        assert pv_68a.status_code == 200, pv_68a.text
        r68a_id, r68a_tok = pv_68a.json()['run_id'], pv_68a.json()['approval_token']
        payload_68a = {'run_id': r68a_id, 'approval_token': r68a_tok}
        before_68a = set(user_out_dir.iterdir())
        orig_preserve = excel_app.preserve_check
        x68_staged, x68_gate = threading.Event(), threading.Event()
        calls_68a, calls_68a_lock = [], threading.Lock()
        staged_tmp_seen_68a = []
        t68a_old_h = {}

        def fenced_preserve_68a(*args, **kwargs):
            with calls_68a_lock:
                calls_68a.append(1)
                idx = len(calls_68a)
            if idx == 1:
                staged_tmp_seen_68a.append(
                    sum(1 for p in user_out_dir.iterdir() if '.tmp-' in p.name and p.suffix == '.xlsx')
                )
                x68_staged.set()
                x68_gate.wait(timeout=5.0)
            return orig_preserve(*args, **kwargs)

        excel_app.preserve_check = fenced_preserve_68a
        t68a_old = threading.Thread(target=lambda: t68a_old_h.__setitem__(
            'resp', TestClient(api).post('/api/jobs/execute', json=payload_68a, headers=admin_headers),
        ))
        try:
            t68a_old.start()
            assert x68_staged.wait(timeout=5.0), 'S-68a headless XLSX worker did not reach staging'
            api_rec_68a = local_server.create_app(data_dir)
            resp_new_68a = TestClient(api_rec_68a).post('/api/jobs/execute', json=payload_68a, headers=admin_headers)
            x68_gate.set()
            t68a_old.join(timeout=10.0)
        finally:
            x68_gate.set()
            t68a_old.join(timeout=5.0)
            excel_app.preserve_check = orig_preserve
        new_68a = set(user_out_dir.iterdir()) - before_68a

        # 41b. Batch last-file staging fencing (both files written into tmp_dir_b, fenced right before os.replace)
        pv_68b = client.post('/api/jobs/batch/preview', json={
            'action': 'scan', 'file_ids': [id_bf1, id_bf2], 'plan': bs_plan,
        })
        assert pv_68b.status_code == 200, pv_68b.text
        r68b_id, r68b_tok = pv_68b.json()['run_id'], pv_68b.json()['approval_token']
        payload_68b = {'run_id': r68b_id, 'approval_token': r68b_tok}
        before_68b = set(user_out_dir.iterdir())
        b68_staged, b68_gate = threading.Event(), threading.Event()
        calls_68b, calls_68b_lock = [], threading.Lock()
        batch_tmp_seen_68b = []
        t68b_old_h = {}

        def fenced_batch_last_68b(*args, **kwargs):
            with calls_68b_lock:
                calls_68b.append(1)
                idx = len(calls_68b)
            if idx == 2:
                rep = orig_execute(*args, **kwargs)  # file #2 of old batch finished into tmp_dir_b
                batch_tmp_seen_68b.append(
                    sum(1 for p in user_out_dir.iterdir() if '.tmp-' in p.name and p.is_dir())
                )
                b68_staged.set()
                b68_gate.wait(timeout=5.0)
                return rep
            return orig_execute(*args, **kwargs)

        excel_app.execute = fenced_batch_last_68b
        t68b_old = threading.Thread(target=lambda: t68b_old_h.__setitem__(
            'resp', TestClient(api).post('/api/jobs/execute', json=payload_68b, headers=admin_headers),
        ))
        try:
            t68b_old.start()
            assert b68_staged.wait(timeout=5.0), 'S-68b batch worker did not finish last staged file'
            api_rec_68b = local_server.create_app(data_dir)
            resp_new_68b = TestClient(api_rec_68b).post('/api/jobs/execute', json=payload_68b, headers=admin_headers)
            b68_gate.set()
            t68b_old.join(timeout=10.0)
        finally:
            b68_gate.set()
            t68b_old.join(timeout=5.0)
            excel_app.execute = orig_execute
        new_68b = set(user_out_dir.iterdir()) - before_68b

        # 41c. Post-publish split directory + JSON twin cleanup when stale worker loses final commit
        pv_68c = client.post('/api/jobs/preview', json={
            'source_file_id': src_id, 'prompt': 'tách lớp fencing thư mục',
            'plan': {'action': 'split', 'key': 'Lớp', 'selected_columns': ''},
        })
        assert pv_68c.status_code == 200, pv_68c.text
        r68c_id, r68c_tok = pv_68c.json()['run_id'], pv_68c.json()['approval_token']
        payload_68c = {'run_id': r68c_id, 'approval_token': r68c_tok}
        before_68c = set(user_out_dir.iterdir())
        sp68_wrote, sp68_gate = threading.Event(), threading.Event()
        calls_68c, calls_68c_lock = [], threading.Lock()
        t68c_old_h = {}

        def fenced_split_68c(*args, **kwargs):
            with calls_68c_lock:
                calls_68c.append(1)
                idx = len(calls_68c)
            if idx == 1:
                rep = orig_execute(*args, **kwargs)  # publishes old split dir + .json before DB commit
                sp68_wrote.set()
                sp68_gate.wait(timeout=5.0)
                return rep
            return orig_execute(*args, **kwargs)

        excel_app.execute = fenced_split_68c
        t68c_old = threading.Thread(target=lambda: t68c_old_h.__setitem__(
            'resp', TestClient(api).post('/api/jobs/execute', json=payload_68c, headers=admin_headers),
        ))
        try:
            t68c_old.start()
            assert sp68_wrote.wait(timeout=5.0), 'S-68c split worker did not write output'
            wrote_count_68c = len(set(user_out_dir.iterdir()) - before_68c)
            api_rec_68c = local_server.create_app(data_dir)
            resp_new_68c = TestClient(api_rec_68c).post('/api/jobs/execute', json=payload_68c, headers=admin_headers)
            sp68_gate.set()
            t68c_old.join(timeout=10.0)
        finally:
            sp68_gate.set()
            t68c_old.join(timeout=5.0)
            excel_app.execute = orig_execute
        new_68c = set(user_out_dir.iterdir()) - before_68c

        ok('S-68 fencing cleans stale headless XLSX tmp, batch last-file tmp_dir & post-publish split dir+JSON without touching newer outputs',
           staged_tmp_seen_68a == [1]
           and resp_new_68a.status_code == 200 and t68a_old_h.get('resp') is not None and t68a_old_h['resp'].status_code == 409
           and sorted(p.suffix for p in new_68a) == ['.json', '.xlsx']
           and {p.stem for p in new_68a} == {Path(resp_new_68a.json()['output_path']).stem}
           and not any('.tmp-' in p.name for p in new_68a)
           and batch_tmp_seen_68b == [1]
           and resp_new_68b.status_code == 200 and t68b_old_h.get('resp') is not None and t68b_old_h['resp'].status_code == 409
           and len(new_68b) == 1 and next(iter(new_68b)).name == resp_new_68b.json()['output_path']
           and wrote_count_68c == 2
           and resp_new_68c.status_code == 200 and t68c_old_h.get('resp') is not None and t68c_old_h['resp'].status_code == 409
           and len(new_68c) == 2
           and sum(p.is_dir() for p in new_68c) == 1 and sum(p.suffix == '.json' for p in new_68c) == 1
           and {p.stem for p in new_68c} == {Path(resp_new_68c.json()['output_path']).name})

        # 42. Legacy SQLite schema upgrade (without claim_token, DELETE journal mode):
        # two concurrent workers start together via Barrier(2), then DB is reopened a 3rd time,
        # preserving existing rows, recovering legacy 'running' run, pruning expired session & allowing retry.
        legacy_dir = Path(td) / 'srv_legacy_upgrade'
        leg_up_dir = legacy_dir / 'uploads' / '1'
        leg_out_dir = legacy_dir / 'outputs' / '1'
        leg_up_dir.mkdir(parents=True, exist_ok=True)
        leg_out_dir.mkdir(parents=True, exist_ok=True)
        leg_csv = leg_up_dir / 'legacy.csv'
        leg_csv.write_bytes(_csv_bytes([['Ma', 'Ten'], ['S1', 'An'], ['S1', 'An']]))
        leg_snap = excel_app.inspect_file(leg_csv)
        leg_plan = {'action': 'scan', 'key': 'Ma', 'selected_columns': 'Ten'}
        leg_pv = excel_app.preview_plan(leg_snap, None, dict(leg_plan), output_dir=leg_out_dir)
        leg_tok = leg_pv['approval_token']
        leg_plan_json = json.dumps(
            dict(leg_plan, sheet='', header_row=1, ref_sheet='', ref_header_row=1), ensure_ascii=False,
        )
        leg_sess_tok = 'legacy_valid_session_token_abcdef012345'
        legacy_db = legacy_dir / 'excel_server.db'
        lconn = sqlite3.connect(legacy_db)
        try:
            lconn.execute('PRAGMA journal_mode=DELETE')
            lconn.executescript(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at REAL NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE uploaded_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    orig_name TEXT NOT NULL,
                    stored_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    sheets_json TEXT NOT NULL,
                    headers_json TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE run_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    action TEXT NOT NULL,
                    prompt_masked TEXT NOT NULL,
                    source_file_id INTEGER,
                    ref_file_id INTEGER,
                    plan_json TEXT NOT NULL,
                    approval_token TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stats_json TEXT NOT NULL,
                    output_path TEXT NOT NULL,
                    error TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE plan_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, name)
                );
                CREATE TABLE prompt_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    prompt_masked TEXT NOT NULL,
                    predicted_action TEXT NOT NULL,
                    corrected_action TEXT NOT NULL,
                    columns_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            lconn.execute(
                'INSERT INTO users (id, username, password_hash, role, created_at) VALUES (1, ?, ?, ?, ?)',
                ('leg_admin', local_server.hash_password('LegacyPass123!'), 'admin', '2026-12-01T00:00:00'),
            )
            lconn.execute(
                'INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, 1, ?, ?)',
                (local_server._token_hash(leg_sess_tok), time.time() + 3600, '2026-12-01T00:00:00'),
            )
            lconn.execute(
                'INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, 1, 1.0, ?)',
                (local_server._token_hash('legacy_expired_session_tok'), '2020-01-01T00:00:00'),
            )
            lconn.execute(
                'INSERT INTO uploaded_files (id, user_id, orig_name, stored_path, sha256, sheets_json, headers_json, row_count, created_at) '
                'VALUES (1, 1, ?, ?, ?, ?, ?, 2, ?)',
                ('legacy.csv', str(leg_csv), excel_app.file_hash(leg_csv), '[]', '["Ma","Ten"]', '2026-12-01T00:00:00'),
            )
            lconn.execute(
                'INSERT INTO run_history (id, user_id, action, prompt_masked, source_file_id, ref_file_id, '
                'plan_json, approval_token, status, stats_json, output_path, error, created_at) '
                'VALUES (1, 1, ?, ?, 1, NULL, ?, ?, ?, ?, ?, ?, ?)',
                ('scan', 'legacy completed', leg_plan_json, 'done_tok', 'completed', '{"issues_total":0}',
                 str(leg_out_dir / 'legacy_existing.csv'), '', '2026-12-01T00:00:00'),
            )
            lconn.execute(
                'INSERT INTO run_history (id, user_id, action, prompt_masked, source_file_id, ref_file_id, '
                'plan_json, approval_token, status, stats_json, output_path, error, created_at) '
                'VALUES (2, 1, ?, ?, 1, NULL, ?, ?, ?, ?, ?, ?, ?)',
                ('scan', 'legacy interrupted', leg_plan_json, leg_tok, 'running', '{}', '', '', '2026-12-01T00:00:01'),
            )
            lconn.execute(
                'INSERT INTO run_history (id, user_id, action, prompt_masked, source_file_id, ref_file_id, '
                'plan_json, approval_token, status, stats_json, output_path, error, created_at) '
                'VALUES (3, 1, ?, ?, 1, NULL, ?, ?, ?, ?, ?, ?, ?)',
                ('scan', 'legacy previewed', leg_plan_json, leg_tok, 'previewed', '{}', '', '', '2026-12-01T00:00:02'),
            )
            lconn.commit()
            had_claim_before = 'claim_token' in {r[1] for r in lconn.execute('PRAGMA table_info(run_history)').fetchall()}
        finally:
            lconn.close()

        boot_barrier = threading.Barrier(2, timeout=5.0)
        boot_errors = []
        boot_apps = []
        boot_lock = threading.Lock()

        def boot_legacy_worker():
            try:
                boot_barrier.wait()
                inst = local_server.create_app(legacy_dir)
                with boot_lock:
                    boot_apps.append(inst)
            except BaseException as exc:
                with boot_lock:
                    boot_errors.append(exc)

        lw1 = threading.Thread(target=boot_legacy_worker)
        lw2 = threading.Thread(target=boot_legacy_worker)
        lw1.start()
        lw2.start()
        lw1.join(timeout=15.0)
        lw2.join(timeout=15.0)
        # Reopen the upgraded DB a 3rd time to confirm migration idempotency
        api_leg3 = local_server.create_app(legacy_dir)

        lconn = sqlite3.connect(legacy_db)
        try:
            jmode_after = str(lconn.execute('PRAGMA journal_mode').fetchone()[0]).lower()
            col_names_after = [r[1] for r in lconn.execute('PRAGMA table_info(run_history)').fetchall()]
            up_col_names_after = [r[1] for r in lconn.execute('PRAGMA table_info(uploaded_files)').fetchall()]
            rows_after = {
                r[0]: (r[1], r[2], r[3], r[4])
                for r in lconn.execute('SELECT id, status, claim_token, output_path, error FROM run_history').fetchall()
            }
            sess_count_after = lconn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]
        finally:
            lconn.close()

        leg_hdr = {'Authorization': f'Bearer {leg_sess_tok}'}
        c_leg = TestClient(api_leg3)
        leg_me = c_leg.get('/api/auth/me', headers=leg_hdr)
        leg_det2 = c_leg.get('/api/runs/2', headers=leg_hdr)
        leg_retry2 = c_leg.post('/api/jobs/execute', json={'run_id': 2, 'approval_token': leg_tok}, headers=leg_hdr)
        leg_replay2 = c_leg.post('/api/jobs/execute', json={'run_id': 2, 'approval_token': leg_tok}, headers=leg_hdr)
        leg_out_files = set(leg_out_dir.iterdir())
        ok('S-69 legacy DB without claim_token upgrades cleanly under 2 concurrent boots + 3rd reopen, preserves rows & allows retry',
           had_claim_before is False
           and boot_errors == [] and len(boot_apps) == 2
           and jmode_after == 'wal'
           and col_names_after.count('claim_token') == 1
           and up_col_names_after.count('header_row') == 1
           and rows_after[1] == ('completed', '', str(leg_out_dir / 'legacy_existing.csv'), '')
           and rows_after[2] == ('failed', '', '', 'Phiên chạy bị gián đoạn khi server khởi động lại; có thể thử lại.')
           and rows_after[3] == ('previewed', '', '', '')
           and sess_count_after == 1
           and leg_me.status_code == 200 and leg_me.json()['user']['username'] == 'leg_admin'
           and leg_det2.status_code == 200 and leg_det2.json().get('approval_token') == leg_tok
           and leg_retry2.status_code == 200 and leg_retry2.json()['replayed'] is False
           and leg_replay2.status_code == 200 and leg_replay2.json()['replayed'] is True
           and leg_replay2.json()['output_path'] == leg_retry2.json()['output_path']
           and sorted(p.suffix for p in leg_out_files) == ['.csv', '.json']
           and {p.stem for p in leg_out_files} == {Path(leg_retry2.json()['output_path']).stem})

        # 42. S-70: Banner .xlsx upload auto-detects header_row, persists in /api/files,
        # works across propose/preview/execute without explicit header_row, rejects merged headers,
        # and accepts semicolon CSV with multiline + quoted HYPERLINK(",").
        import openpyxl as _opx
        wb_ban = _opx.Workbook()
        ws_ban = wb_ban.active
        ws_ban.title = 'Bao_cao'
        ws_ban.append(['BÁO CÁO TỔNG HỢP QUÝ IV'])
        ws_ban.append(['Đơn vị: Phòng Tài chính'])
        ws_ban.append(['Ma_HD', 'Phong', 'So_tien', 'Ghi_chu'])
        ws_ban.append(['0001', 'A', 1000, '=1+1'])
        ws_ban.append(['0002', 'B', -25.5, '+CMD|test'])
        ws_ban.append(['0003', 'A', 2500, 'Hợp lệ'])
        ws_ban['D4'].data_type = 's'
        ws_ban['D5'].data_type = 's'
        buf_ban = io.BytesIO()
        wb_ban.save(buf_ban)
        wb_ban.close()

        up_ban = client.post('/api/files/upload', files={'file': ('banner_report.xlsx', buf_ban.getvalue())})
        assert up_ban.status_code == 200, up_ban.text
        ban_j = up_ban.json()
        files_after_ban = {f['id']: f for f in client.get('/api/files').json()['files']}
        # Propose + preview + execute omitting header_row -> automatically uses stored header_row=3
        prop_ban = client.post('/api/ai/propose', json={
            'source_file_id': ban_j['id'], 'prompt': 'tổng hợp So_tien theo Phong',
        })
        pv_ban = client.post('/api/jobs/preview', json={
            'source_file_id': ban_j['id'],
            'plan': {'action': 'summary', 'key': 'Phong', 'value': 'So_tien', 'agg': 'sum'},
        })
        assert pv_ban.status_code == 200, pv_ban.text
        ex_ban = client.post('/api/jobs/execute', json={
            'run_id': pv_ban.json()['run_id'], 'approval_token': pv_ban.json()['approval_token'],
        })

        # Merged/empty header row with no valid table header is still cleanly rejected (400)
        wb_mrg = _opx.Workbook()
        ws_mrg = wb_mrg.active
        ws_mrg.append(['Ma', 'Ho_ten', None, 'Luong'])
        ws_mrg.append(['NV1', 'An', 'Van', 100])
        buf_mrg = io.BytesIO()
        wb_mrg.save(buf_mrg)
        wb_mrg.close()
        up_mrg = client.post('/api/files/upload', files={'file': ('merged_bad.xlsx', buf_mrg.getvalue())})

        # Semicolon CSV with multiline + quoted HYPERLINK(",") uploads cleanly
        semi_rows = ['Ma_KH;Chi_nhanh;So_tien;Ghi_chu'] + [
            f'{i:06d};CN-1;{i * 100};' + ('"dòng 1\ndòng 2"' if i == 10 else ('"=HYPERLINK(""http://x"",""click"")"' if i == 20 else f'KH {i}'))
            for i in range(1, 30)
        ]
        up_semi = client.post('/api/files/upload', files={
            'file': ('semi_ml.csv', ('\r\n'.join(semi_rows) + '\r\n').encode('utf-8-sig'), 'text/csv'),
        })
        ui_latest = anon.get('/').text
        ok('S-70 banner .xlsx upload auto-detects header_row, works without explicit header_row, rejects merged header & accepts semicolon multiline CSV',
           ban_j['header_row'] == 3 and ban_j['headers'] == ['Ma_HD', 'Phong', 'So_tien', 'Ghi_chu']
           and ban_j['row_count'] == 3
           and files_after_ban[ban_j['id']]['header_row'] == 3
           and prop_ban.status_code == 200
           and ex_ban.status_code == 200
           and up_mrg.status_code == 400
           and up_semi.status_code == 200 and up_semi.json()['headers'] == ['Ma_KH', 'Chi_nhanh', 'So_tien', 'Ghi_chu']
           and "sh.value = Number((src && src.header_row) || 1)" in ui_latest)

        # 43. S-71: End-to-end Vietnamese/Excel CSV (UTF-8 BOM + ';' + CRLF + quoted comma/CRLF
        # + decimal-comma numbers) through upload -> verify -> CSV download & ?format=xlsx.
        vn_src_bytes = (
            'Mã;Số tiền;Ghi chú\r\n'
            'SV01;1.234,56;"Hà Nội, Q1\r\nGhi chú, dòng 2"\r\n'
            'SV02;-12,5;"Đà Nẵng, miền Trung"\r\n'
            'SV03;0,75;"=HYPERLINK(""http://x"",""click"")"\r\n'
            'SV04;-1.234,56;"TP.HCM, Q3\r\nDòng 2"\r\n'
        ).encode('utf-8-sig')
        vn_ref_bytes = (
            'Mã,Số tiền,Ghi chú\n'
            'SV01,1234.56,"Hà Nội, Q1\r\nGhi chú, dòng 2"\n'
            'SV02,-12.5,"Đà Nẵng, miền Trung"\n'
            'SV03,0.76,"an toàn"\n'
            'SV04,-1234.50,"TP.HCM, Q3\r\nDòng khác"\n'
        ).encode('utf-8')
        up_vn_s = client.post('/api/files/upload', files={'file': ('vn_bom_semi.csv', vn_src_bytes, 'text/csv')})
        up_vn_r = client.post('/api/files/upload', files={'file': ('vn_ref.csv', vn_ref_bytes, 'text/csv')})
        assert up_vn_s.status_code == 200 and up_vn_r.status_code == 200, (up_vn_s.text, up_vn_r.text)
        pv_v71 = client.post('/api/jobs/preview', json={
            'source_file_id': up_vn_s.json()['id'],
            'ref_file_id': up_vn_r.json()['id'],
            'prompt': 'đối chiếu CSV tiếng Việt BOM chấm phẩy',
            'plan': {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Số tiền, Ghi chú'},
        })
        assert pv_v71.status_code == 200, pv_v71.text
        v71_id = pv_v71.json()['run_id']
        ex_v71 = client.post('/api/jobs/execute', json={
            'run_id': v71_id, 'approval_token': pv_v71.json()['approval_token'],
        })
        assert ex_v71.status_code == 200, ex_v71.text
        dl_v71_csv = client.get(f'/api/runs/{v71_id}/download')
        dl_v71_xlsx = client.get(f'/api/runs/{v71_id}/download?format=xlsx')
        assert dl_v71_csv.status_code == 200 and dl_v71_xlsx.status_code == 200
        v71_csv_rows = list(csv.reader(io.StringIO(dl_v71_csv.content.decode('utf-8-sig'), newline='')))
        with zipfile.ZipFile(io.BytesIO(dl_v71_xlsx.content), 'r') as zv71:
            v71_xml = ''.join(zv71.read(n).decode('utf-8', errors='ignore') for n in zv71.namelist() if n.startswith('xl/worksheets/'))
        wb_v71 = _opx.load_workbook(io.BytesIO(dl_v71_xlsx.content), data_only=False)
        ws_v71 = wb_v71.active
        ok('S-71 VN Excel CSV (UTF-8 BOM + ";" + quoted comma/CRLF + decimal comma) verifies & exports safely',
           up_vn_s.json()['headers'] == ['Mã', 'Số tiền', 'Ghi chú']
           and up_vn_s.json()['row_count'] == 4
           and ex_v71.json()['stats']['matched_rows'] == 2
           and ex_v71.json()['stats']['mismatch_rows'] == 2
           and ex_v71.json()['stats']['cells_mismatch'] == 4
           and dl_v71_csv.content.startswith(b'\xef\xbb\xbf')
           and v71_csv_rows[1:] == [
               ['4', 'SV03', 'Số tiền', '0,75', '0.76', 'Lệch'],
               ['4', 'SV03', 'Ghi chú', '\'=HYPERLINK("http://x","click")', 'an toàn', 'Lệch'],
               ['5', 'SV04', 'Số tiền', '-1.234,56', '-1234.50', 'Lệch'],
               ['5', 'SV04', 'Ghi chú', 'TP.HCM, Q3\r\nDòng 2', 'TP.HCM, Q3\r\nDòng khác', 'Lệch'],
           ]
           and '<f>' not in v71_xml and '<f ' not in v71_xml
           and ws_v71['D2'].value == '0,75' and ws_v71['D2'].data_type == 's'
           and ws_v71['E2'].value == 0.76 and ws_v71['E2'].data_type == 'n'
           and ws_v71['D3'].value == '=HYPERLINK("http://x","click")' and ws_v71['D3'].data_type == 's'
           and ws_v71['D4'].value == '-1.234,56' and ws_v71['D4'].data_type == 's'
           and ws_v71['E4'].value == -1234.5 and ws_v71['E4'].data_type == 'n'
           and str(ws_v71['D5'].value).replace('\r\n', '\n') == 'TP.HCM, Q3\nDòng 2',
           f"headers={up_vn_s.json().get('headers')!r} stats={ex_v71.json().get('stats')!r} rows={v71_csv_rows[1:]!r} D2={(ws_v71['D2'].value, ws_v71['D2'].data_type)!r} D5={ws_v71['D5'].value!r}")
        wb_v71.close()

        # 44. S-72: Headless unreadable .xlsx fails fast (HTTP 400) without calling
        # Excel COM bridge(), leaves no inspect-* temp dir, preserves the stored input
        # file on disk (allowing later retry), and keeps Desktop allow_com=True fallback.
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        xlsx_stored_72 = Path(conn.execute(
            'SELECT stored_path FROM uploaded_files WHERE id = ?', (xlsx_fid,)
        ).fetchone()[0])
        conn.close()
        xlsx_bytes_72 = xlsx_stored_72.read_bytes()
        uploads_before_72 = set(xlsx_stored_72.parent.iterdir())
        work_root_72 = Path(excel_app.WORK)
        inspect_dirs_before_72 = {p.name for p in work_root_72.iterdir() if p.name.startswith('inspect-')}

        pv_72 = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'tổng hợp thử lỗi headless xlsx',
            'plan': {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'},
        })
        assert pv_72.status_code == 200, pv_72.text
        r72_id, r72_tok = pv_72.json()['run_id'], pv_72.json()['approval_token']

        bridge_calls_72 = []
        orig_fast_72 = excel_app.load_xlsx_fast
        orig_bridge_72 = excel_app.bridge

        def _spy_bridge_72(job, directory, *args, **kwargs):
            bridge_calls_72.append(dict(job))
            raise AssertionError('bridge() must not be called in headless mode')

        excel_app.load_xlsx_fast = lambda *a, **kw: None
        excel_app.bridge = _spy_bridge_72
        try:
            up_fail_72 = client.post(
                '/api/files/upload',
                files={'file': ('unreadable_headless.xlsx', xlsx_bytes_72,
                                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
            )
            prop_fail_72 = client.post('/api/ai/propose', json={
                'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
                'prompt': 'tổng hợp Diem theo Lop',
            })
            pv_fail_72 = client.post('/api/jobs/preview', json={
                'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
                'prompt': 'tổng hợp khi openpyxl thất bại',
                'plan': {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'},
            })
            ex_fail_72 = client.post('/api/jobs/execute', json={
                'run_id': r72_id, 'approval_token': r72_tok,
            })
            conn = sqlite3.connect(data_dir / 'excel_server.db')
            runs_before_f6b_72 = conn.execute(
                'SELECT id, action, status, output_path, error FROM run_history ORDER BY id'
            ).fetchall()
            files_before_f6b_72 = conn.execute(
                'SELECT id, orig_name, stored_path, sha256 FROM uploaded_files ORDER BY id'
            ).fetchall()
            conn.close()
            f6b_fail_72 = client.post('/api/jobs/dedupe-remove/preview', json={
                'source_file_id': xlsx_fid, 'key': 'Ma_SV', 'keep': {},
            })
            conn = sqlite3.connect(data_dir / 'excel_server.db')
            runs_after_f6b_72 = conn.execute(
                'SELECT id, action, status, output_path, error FROM run_history ORDER BY id'
            ).fetchall()
            files_after_f6b_72 = conn.execute(
                'SELECT id, orig_name, stored_path, sha256 FROM uploaded_files ORDER BY id'
            ).fetchall()
            conn.close()
            f6b_csv_ok_72 = client.post('/api/jobs/dedupe-remove/preview', json={
                'source_file_id': f_f6b, 'key': '=Ho_ten', 'keep': {},
            })
            direct_err_72 = ''
            try:
                excel_app.inspect_file(xlsx_stored_72, sheet='Bang_diem', header_row=1, lenient=True, allow_com=False)
            except ValueError as exc:
                direct_err_72 = str(exc)
            strict_err_72 = ''
            try:
                excel_app.inspect_file(xlsx_stored_72, sheet='Bang_diem', header_row=1, lenient=False, allow_com=False)
            except ValueError as exc:
                strict_err_72 = str(exc)
            headless_bridge_calls_72 = list(bridge_calls_72)

            # Desktop default (allow_com=True) still reaches bridge() fallback when load_xlsx_fast returns None
            desktop_hit_bridge_72 = False
            try:
                excel_app.inspect_file(xlsx_stored_72, sheet='Bang_diem', header_row=1, lenient=True)
            except AssertionError:
                desktop_hit_bridge_72 = True
        finally:
            excel_app.load_xlsx_fast = orig_fast_72
            excel_app.bridge = orig_bridge_72

        uploads_after_72 = set(xlsx_stored_72.parent.iterdir())
        inspect_dirs_after_72 = {p.name for p in work_root_72.iterdir() if p.name.startswith('inspect-')}
        ex_retry_72 = client.post('/api/jobs/execute', json={
            'run_id': r72_id, 'approval_token': r72_tok,
        })
        ok('S-72 headless unreadable .xlsx & F6b non-CSV fail fast (400) without COM bridge, keep uploads/runs intact & preserve CSV/Desktop fallback',
           up_fail_72.status_code == 400 and 'Excel COM' in up_fail_72.json().get('detail', '')
           and prop_fail_72.status_code == 400 and 'Excel COM' in prop_fail_72.json().get('detail', '')
           and pv_fail_72.status_code == 400 and 'Excel COM' in pv_fail_72.json().get('detail', '')
           and ex_fail_72.status_code == 400 and 'Excel COM' in ex_fail_72.json().get('detail', '')
           and f6b_fail_72.status_code == 400 and 'CSV' in f6b_fail_72.json().get('detail', '')
           and runs_after_f6b_72 == runs_before_f6b_72
           and files_after_f6b_72 == files_before_f6b_72
           and f6b_csv_ok_72.status_code == 200 and f6b_csv_ok_72.json()['stats']['groups_total'] == 1
           and 'Excel COM' in direct_err_72 and 'Excel COM' in strict_err_72
           and headless_bridge_calls_72 == []
           and desktop_hit_bridge_72 is True and len(bridge_calls_72) == 1
           and xlsx_stored_72.exists() and xlsx_stored_72.read_bytes() == xlsx_bytes_72
           and uploads_after_72 == uploads_before_72
           and inspect_dirs_after_72 == inspect_dirs_before_72
           and ex_retry_72.status_code == 200 and ex_retry_72.json()['status'] == 'completed'
           and ex_retry_72.json()['replayed'] is False)

        # 45. S-73: F6b UI/API metadata contract — GET /api/runs & GET /api/runs/{id}
        # expose source_ext ('.csv' / '.xlsx' / '' when source file is deleted/missing,
        # never guessed), Web UI gates F6b button/actions on '.csv' with short XLSX reason
        # and no POST, while server keeps 400/404 fallback rejection intact.
        pv_xdd_73 = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'tìm nghi trùng lớp trên xlsx',
            'plan': {'action': 'dedupe', 'key': 'Lop', 'threshold': 0.85, 'fold_diacritics': True},
        })
        assert pv_xdd_73.status_code == 200, pv_xdd_73.text
        xdd_id = pv_xdd_73.json()['run_id']
        ex_xdd_73 = client.post('/api/jobs/execute', json={
            'run_id': xdd_id, 'approval_token': pv_xdd_73.json()['approval_token'],
        })
        assert ex_xdd_73.status_code == 200, ex_xdd_73.text

        # Deleted source file leaves run_history row without file metadata -> source_ext == '' (never guessed)
        tmp_dd_csv_73 = _csv_bytes([['Ten', 'Lop'], ['Nguyễn An', 'A1'], ['Nguyen An', 'A1']])
        up_tmp_dd_73 = client.post('/api/files/upload', files={'file': ('tmp_f6b_del.csv', tmp_dd_csv_73, 'text/csv')})
        assert up_tmp_dd_73.status_code == 200, up_tmp_dd_73.text
        tmp_dd_fid = up_tmp_dd_73.json()['id']
        pv_ldd_73 = client.post('/api/jobs/preview', json={
            'source_file_id': tmp_dd_fid, 'prompt': 'tìm nghi trùng tạm để xóa file',
            'plan': {'action': 'dedupe', 'key': 'Ten', 'threshold': 0.85, 'fold_diacritics': True},
        })
        assert pv_ldd_73.status_code == 200, pv_ldd_73.text
        ldd_id = pv_ldd_73.json()['run_id']
        ex_ldd_73 = client.post('/api/jobs/execute', json={
            'run_id': ldd_id, 'approval_token': pv_ldd_73.json()['approval_token'],
        })
        assert ex_ldd_73.status_code == 200, ex_ldd_73.text
        del_tmp_73 = client.delete(f'/api/files/{tmp_dd_fid}')
        assert del_tmp_73.status_code == 200, del_tmp_73.text

        runs_73 = client.get('/api/runs')
        assert runs_73.status_code == 200, runs_73.text
        runs_by_id_73 = {r['id']: r for r in runs_73.json()['runs']}
        det_csv_73 = client.get(f'/api/runs/{dd2_id}')
        det_xlsx_73 = client.get(f'/api/runs/{xdd_id}')
        det_miss_73 = client.get(f'/api/runs/{ldd_id}')
        f6b_del_fallback_73 = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': tmp_dd_fid, 'key': 'Ten', 'keep': {},
        })
        ui_73 = anon.get('/').text
        ok('S-73 F6b source_ext metadata distinguishes .csv/.xlsx/missing without guessing & Web UI gates F6b before POST',
           runs_by_id_73[dd2_id]['source_ext'] == '.csv'
           and det_csv_73.status_code == 200 and det_csv_73.json()['source_ext'] == '.csv'
           and runs_by_id_73[xdd_id]['source_ext'] == '.xlsx'
           and det_xlsx_73.status_code == 200 and det_xlsx_73.json()['source_ext'] == '.xlsx'
           and runs_by_id_73[ldd_id]['source_ext'] == ''
           and det_miss_73.status_code == 200 and det_miss_73.json()['source_ext'] == ''
           and f6b_del_fallback_73.status_code == 404
           and str(data_dir) not in runs_73.text
           and str(data_dir) not in det_xlsx_73.text
           and "const srcExt = String(r.source_ext || '').toLowerCase();" in ui_73
           and "srcExt === '.csv'" in ui_73
           and 'Loại trùng (F6b · chỉ CSV)' in ui_73
           and "if (srcExt !== '.csv')" in ui_73
           and "if (activeF6b.source_ext !== '.csv')" in ui_73)

        # 46. S-74: F6b pre-write error boundary — 404/400 on preview & execute (including
        # simulated legacy runs with NULL source_file_id, .xlsx source, or extensionless file)
        # return BEFORE any SQLite mutation, output directory mkdir, or Excel COM bridge call.
        u2_id_74 = user2.json()['user']['id']
        u2_out_dir_74 = data_dir / 'outputs' / str(u2_id_74)
        u2_out_existed_before_74 = u2_out_dir_74.exists()
        up_u2_xlsx_74 = anon.post(
            '/api/files/upload',
            files={'file': ('u2_f6b_bad.xlsx', xlsx_bytes_72,
                            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
            headers=hdr_a,
        )
        assert up_u2_xlsx_74.status_code == 200, up_u2_xlsx_74.text
        u2_xlsx_fid_74 = up_u2_xlsx_74.json()['id']

        pv_u2_404_74 = anon.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': 999999, 'key': 'Ma_SV', 'keep': {},
        }, headers=hdr_a)
        pv_u2_400_74 = anon.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': u2_xlsx_fid_74, 'key': 'Ma_SV', 'keep': {},
        }, headers=hdr_a)
        out_after_pv_74 = u2_out_dir_74.exists()

        # Simulate 3 legacy dedupe_remove runs without guessing format:
        # (a) NULL source_file_id (404), (b) .xlsx source (400), (c) extensionless file on disk (400).
        u2_noext_path_74 = data_dir / 'uploads' / str(u2_id_74) / 'legacy_noext_file'
        u2_noext_path_74.write_bytes(_csv_bytes([['Ten'], ['An'], ['An']]))
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        try:
            u2_runs_after_pv_74 = conn.execute(
                'SELECT COUNT(*) FROM run_history WHERE user_id = ?', (u2_id_74,)
            ).fetchone()[0]
            cur_f74 = conn.execute(
                'INSERT INTO uploaded_files (user_id, orig_name, stored_path, sha256, sheets_json, headers_json, row_count, created_at, header_row) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (u2_id_74, 'legacy_claims.csv', str(u2_noext_path_74), excel_app.file_hash(u2_noext_path_74),
                 '[]', '["Ten"]', 2, '2026-12-01T00:00:00', 1),
            )
            u2_noext_fid_74 = cur_f74.lastrowid
            leg_plan_74 = json.dumps({'action': 'dedupe_remove', 'key': 'Ten', 'keep': {}}, ensure_ascii=False)
            leg_ids_74 = {}
            for tag, fid_val, tok_val in (
                ('null', None, 'tok_leg_null_74'),
                ('xlsx', u2_xlsx_fid_74, 'tok_leg_xlsx_74'),
                ('noext', u2_noext_fid_74, 'tok_leg_noext_74'),
            ):
                c_r = conn.execute(
                    'INSERT INTO run_history (user_id, action, prompt_masked, source_file_id, ref_file_id, '
                    'plan_json, approval_token, status, stats_json, output_path, error, created_at) '
                    'VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)',
                    (u2_id_74, 'dedupe_remove', f'legacy {tag}', fid_val, leg_plan_74, tok_val,
                     'previewed', '{}', '', '', '2026-12-01T00:00:00'),
                )
                leg_ids_74[tag] = (c_r.lastrowid, tok_val)
            conn.commit()
        finally:
            conn.close()

        u2_runs_list_74 = {r['id']: r for r in anon.get('/api/runs', headers=hdr_a).json()['runs']}
        bridge_calls_74 = []
        orig_bridge_74 = excel_app.bridge
        excel_app.bridge = lambda *a, **kw: (bridge_calls_74.append(1), (_ for _ in ()).throw(AssertionError('no COM')))
        try:
            ex_null_74 = anon.post('/api/jobs/execute', json={
                'run_id': leg_ids_74['null'][0], 'approval_token': leg_ids_74['null'][1],
            }, headers=hdr_a)
            ex_xlsx_74 = anon.post('/api/jobs/execute', json={
                'run_id': leg_ids_74['xlsx'][0], 'approval_token': leg_ids_74['xlsx'][1],
            }, headers=hdr_a)
            ex_noext_74 = anon.post('/api/jobs/execute', json={
                'run_id': leg_ids_74['noext'][0], 'approval_token': leg_ids_74['noext'][1],
            }, headers=hdr_a)
        finally:
            excel_app.bridge = orig_bridge_74

        conn = sqlite3.connect(data_dir / 'excel_server.db')
        try:
            leg_rows_after_74 = {
                tag: conn.execute(
                    'SELECT status, error, claim_token, output_path FROM run_history WHERE id = ?',
                    (rid,),
                ).fetchone()
                for tag, (rid, _) in leg_ids_74.items()
            }
        finally:
            conn.close()

        # Fresh-user valid CSV happy path when outputs/<uid> does NOT exist yet at preview time:
        # preview issues valid approval_token without mkdir -> execute creates dir, writes CSV+JSON -> replay matches.
        u2_csv_74 = _csv_bytes([
            ['Ho_ten', 'Diem'],
            ['Nguyễn Văn An', '8.5'],
            ['Nguyen Van An', '8.5'],
            ['Trần Thị Bình', '9.0'],
        ])
        up_u2_csv_74 = anon.post(
            '/api/files/upload',
            files={'file': ('u2_valid_f6b.csv', u2_csv_74, 'text/csv')},
            headers=hdr_a,
        )
        assert up_u2_csv_74.status_code == 200, up_u2_csv_74.text
        u2_csv_fid_74 = up_u2_csv_74.json()['id']
        pv_u2_ok_74 = anon.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': u2_csv_fid_74, 'key': 'Ho_ten',
            'keep': {'G001': {'rows': [2, 3], 'keep': 2}},
            'prompt': 'loại trùng CSV chưa có thư mục output',
        }, headers=hdr_a)
        assert pv_u2_ok_74.status_code == 200, pv_u2_ok_74.text
        out_after_ok_pv_74 = u2_out_dir_74.exists()
        u2_ok_rid_74, u2_ok_tok_74 = pv_u2_ok_74.json()['run_id'], pv_u2_ok_74.json()['approval_token']
        ex_u2_ok_74 = anon.post('/api/jobs/execute', json={
            'run_id': u2_ok_rid_74, 'approval_token': u2_ok_tok_74,
        }, headers=hdr_a)
        rep_u2_ok_74 = anon.post('/api/jobs/execute', json={
            'run_id': u2_ok_rid_74, 'approval_token': u2_ok_tok_74,
        }, headers=hdr_a)
        u2_out_files_74 = set(u2_out_dir_74.iterdir()) if u2_out_dir_74.exists() else set()

        ok('S-74 F6b 404/400 pre-write checks (incl. orig_name vs stored_path) & fresh-user CSV preview->execute->replay without premature mkdir',
           u2_out_existed_before_74 is False
           and pv_u2_404_74.status_code == 404
           and pv_u2_400_74.status_code == 400 and 'CSV' in pv_u2_400_74.json().get('detail', '')
           and out_after_pv_74 is False and u2_runs_after_pv_74 == 0
           and u2_runs_list_74[leg_ids_74['null'][0]]['source_ext'] == ''
           and u2_runs_list_74[leg_ids_74['xlsx'][0]]['source_ext'] == '.xlsx'
           and u2_runs_list_74[leg_ids_74['noext'][0]]['source_ext'] == ''
           and ex_null_74.status_code == 404
           and ex_xlsx_74.status_code == 400 and 'CSV' in ex_xlsx_74.json().get('detail', '')
           and ex_noext_74.status_code == 400 and 'CSV' in ex_noext_74.json().get('detail', '')
           and all(row == ('previewed', '', '', '') for row in leg_rows_after_74.values())
           and bridge_calls_74 == []
           and out_after_ok_pv_74 is False
           and ex_u2_ok_74.status_code == 200 and ex_u2_ok_74.json()['replayed'] is False
           and ex_u2_ok_74.json()['stats']['rows_removed'] == 1
           and rep_u2_ok_74.status_code == 200 and rep_u2_ok_74.json()['replayed'] is True
           and rep_u2_ok_74.json()['output_path'] == ex_u2_ok_74.json()['output_path']
           and rep_u2_ok_74.json()['stats'] == ex_u2_ok_74.json()['stats']
           and u2_out_dir_74.exists()
           and sorted(p.suffix for p in u2_out_files_74) == ['.csv', '.json'])

        # 47. S-75: F6b concurrent execute (in-flight 409 + Barrier(2) race + replay, 1 output)
        # and mid-write failure between CSV publish and audit JSON publish: failed run cleans
        # half-published CSV, keeps output_path='', rejects download (404), and clean retry succeeds.
        # 47a. Deterministic in-flight overlap (Event) -> 409 while running, replay after completion
        pv_75a = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f_f6b, 'key': '=Ho_ten',
            'keep': {'G001': {'rows': [2, 3], 'keep': 2}},
            'prompt': 'F6b đồng thời in-flight 409',
        })
        assert pv_75a.status_code == 200, pv_75a.text
        r75a_id, r75a_tok = pv_75a.json()['run_id'], pv_75a.json()['approval_token']
        payload_75a = {'run_id': r75a_id, 'approval_token': r75a_tok}
        before_75a = set(user_out_dir.iterdir())
        entered_75a, release_75a = threading.Event(), threading.Event()
        calls_75a, t75a_h = [], {}
        orig_exec_f6b = excel_app.execute_dedupe_remove

        def slow_f6b_75a(*args, **kwargs):
            calls_75a.append(1)
            entered_75a.set()
            release_75a.wait(timeout=5.0)
            return orig_exec_f6b(*args, **kwargs)

        excel_app.execute_dedupe_remove = slow_f6b_75a
        t75a = threading.Thread(target=lambda: t75a_h.__setitem__(
            'resp', TestClient(api).post('/api/jobs/execute', json=payload_75a, headers=admin_headers),
        ))
        try:
            t75a.start()
            assert entered_75a.wait(timeout=5.0), 'S-75a F6b worker did not enter execute_dedupe_remove'
            dup_75a = TestClient(api).post('/api/jobs/execute', json=payload_75a, headers=admin_headers)
            release_75a.set()
            t75a.join(timeout=10.0)
        finally:
            release_75a.set()
            t75a.join(timeout=5.0)
            excel_app.execute_dedupe_remove = orig_exec_f6b

        resp_75a = t75a_h.get('resp')
        replay_75a = client.post('/api/jobs/execute', json=payload_75a)
        new_75a = set(user_out_dir.iterdir()) - before_75a

        # 47b. Simultaneous Barrier(2) race on same F6b run/token -> 1 engine call & 1 CSV+JSON pair
        pv_75r = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f_f6b, 'key': '=Ho_ten',
            'keep': {'G001': {'rows': [2, 3], 'keep': 2}},
            'prompt': 'F6b đồng thời Barrier(2)',
        })
        assert pv_75r.status_code == 200, pv_75r.text
        r75r_id, r75r_tok = pv_75r.json()['run_id'], pv_75r.json()['approval_token']
        payload_75r = {'run_id': r75r_id, 'approval_token': r75r_tok}
        before_75r = set(user_out_dir.iterdir())
        bar_75r = threading.Barrier(2, timeout=5.0)
        done_other_75r = threading.Event()
        calls_75r, race_75r = [], {}

        def paced_f6b_75r(*args, **kwargs):
            calls_75r.append(1)
            done_other_75r.wait(timeout=1.5)
            return orig_exec_f6b(*args, **kwargs)

        def racer_75r(slot):
            c = TestClient(api)
            bar_75r.wait()
            race_75r[slot] = c.post('/api/jobs/execute', json=payload_75r, headers=admin_headers)
            done_other_75r.set()

        excel_app.execute_dedupe_remove = paced_f6b_75r
        tr1 = threading.Thread(target=racer_75r, args=('t1',))
        tr2 = threading.Thread(target=racer_75r, args=('t2',))
        try:
            tr1.start(); tr2.start()
            tr1.join(timeout=10.0); tr2.join(timeout=10.0)
        finally:
            done_other_75r.set()
            tr1.join(timeout=5.0); tr2.join(timeout=5.0)
            excel_app.execute_dedupe_remove = orig_exec_f6b

        res_75r = [race_75r.get('t1'), race_75r.get('t2')]
        statuses_75r = sorted(r.status_code for r in res_75r if r is not None)
        winner_75r = next((r for r in res_75r if r is not None and r.status_code == 200 and not r.json().get('replayed')), None)
        new_75r = set(user_out_dir.iterdir()) - before_75r

        # 47c. Simulated write failure between CSV publish and audit JSON publish:
        # run ends 'failed' with output_path='', removes unpaired CSV, download returns 404,
        # and retry succeeds cleanly with 1 fresh CSV+JSON pair (never pointing at aborted file).
        import os as _os_75
        pv_75b = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f_f6b, 'key': '=Ho_ten',
            'keep': {'G001': {'rows': [2, 3], 'keep': 2}},
            'prompt': 'F6b lỗi ghi giữa CSV và audit JSON',
        })
        assert pv_75b.status_code == 200, pv_75b.text
        r75b_id, r75b_tok = pv_75b.json()['run_id'], pv_75b.json()['approval_token']
        payload_75b = {'run_id': r75b_id, 'approval_token': r75b_tok}
        before_75b = set(user_out_dir.iterdir())
        orig_replace_75 = _os_75.replace
        json_fail_fired_75 = [False]
        out_root_75 = str(user_out_dir.resolve())

        def fail_audit_json_once_75(src, dst, *args, **kwargs):
            if (not json_fail_fired_75[0]
                    and str(dst).endswith('.json')
                    and str(Path(dst).parent.resolve()) == out_root_75):
                json_fail_fired_75[0] = True
                raise OSError('simulated disk full on audit JSON')
            return orig_replace_75(src, dst, *args, **kwargs)

        _os_75.replace = fail_audit_json_once_75
        try:
            fail_75b = client.post('/api/jobs/execute', json=payload_75b)
        finally:
            _os_75.replace = orig_replace_75

        files_after_fail_75b = set(user_out_dir.iterdir()) - before_75b
        det_fail_75b = client.get(f'/api/runs/{r75b_id}')
        dl_fail_75b = client.get(f'/api/runs/{r75b_id}/download')
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        db_fail_75b = conn.execute(
            'SELECT status, output_path, claim_token, error FROM run_history WHERE id = ?', (r75b_id,)
        ).fetchone()
        conn.close()

        retry_75b = client.post('/api/jobs/execute', json=payload_75b)
        replay_75b = client.post('/api/jobs/execute', json=payload_75b)
        dl_ok_75b = client.get(f'/api/runs/{r75b_id}/download')
        new_75b = set(user_out_dir.iterdir()) - before_75b

        ok('S-75 F6b concurrent execute (409/replay, 1 output) & audit-JSON failure cleans unpaired CSV, stays failed/empty & retries cleanly',
           dup_75a.status_code == 409
           and resp_75a is not None and resp_75a.status_code == 200 and resp_75a.json()['replayed'] is False
           and replay_75a.status_code == 200 and replay_75a.json()['replayed'] is True
           and replay_75a.json()['output_path'] == resp_75a.json()['output_path']
           and len(calls_75a) == 1
           and sorted(p.suffix for p in new_75a) == ['.csv', '.json']
           and {p.stem for p in new_75a} == {Path(resp_75a.json()['output_path']).stem}
           and len(calls_75r) == 1 and winner_75r is not None
           and statuses_75r in ([200, 409], [200, 200])
           and (statuses_75r == [200, 409] or all(r.json()['output_path'] == winner_75r.json()['output_path'] for r in res_75r))
           and sorted(p.suffix for p in new_75r) == ['.csv', '.json']
           and {p.stem for p in new_75r} == {Path(winner_75r.json()['output_path']).stem}
           and json_fail_fired_75[0] is True
           and fail_75b.status_code == 400 and 'Không ghi được báo cáo JSON' in fail_75b.json().get('detail', '')
           and len(files_after_fail_75b) == 0
           and db_fail_75b[0] == 'failed' and db_fail_75b[1] == '' and db_fail_75b[2] == ''
           and 'Không ghi được báo cáo JSON' in db_fail_75b[3]
           and det_fail_75b.status_code == 200 and det_fail_75b.json()['status'] == 'failed'
           and det_fail_75b.json()['output_name'] == '' and det_fail_75b.json().get('approval_token') == r75b_tok
           and dl_fail_75b.status_code == 404
           and retry_75b.status_code == 200 and retry_75b.json()['replayed'] is False
           and replay_75b.status_code == 200 and replay_75b.json()['replayed'] is True
           and replay_75b.json()['output_path'] == retry_75b.json()['output_path']
           and dl_ok_75b.status_code == 200
           and sorted(p.suffix for p in new_75b) == ['.csv', '.json']
           and {p.stem for p in new_75b} == {Path(retry_75b.json()['output_path']).stem})

        # 46. Extracted static web_ui.html loads cleanly via GET / and matches module export
        ui_file = ROOT / 'web_ui.html'
        ui_resp = anon.get('/')
        ok('S-76 extracted web_ui.html exists, serves verbatim at GET / with balanced script tags',
           ui_file.is_file()
           and ui_resp.status_code == 200
           and ui_resp.text == ui_file.read_text(encoding='utf-8')
           and ui_resp.text == local_server._WEB_UI_HTML
           and ui_resp.text.count('<script>') == ui_resp.text.count('</script>') == 1)

        ok('S-77 Web UI v1.10 exposes visual plan builder, column chips, multi-file upload, PII note & F6b bulk select',
           'id="planBuilder"' in ui_resp.text
           and 'id="pbAction"' in ui_resp.text
           and 'syncPlanFromBuilder(' in ui_resp.text
           and 'syncBuilderFromPlan(' in ui_resp.text
           and 'toggleColChip(' in ui_resp.text
           and 'f6bSelectAll(' in ui_resp.text
           and 'id="fileInput" type="file" multiple' in ui_resp.text
           and 'PrivacyGuard đã che PII' in ui_resp.text)

        # 47. SHA-256 snapshot cache hits when unchanged and invalidates immediately on mutation
        cache_csv = Path(td) / 'cache_probe.csv'
        cache_csv.write_bytes(_csv_bytes([['Mã', 'Điểm'], ['SV01', '8'], ['SV02', '9']]))
        snap_c1 = local_server._inspect_uploaded(cache_csv, '', 1)
        snap_c2 = local_server._inspect_uploaded(cache_csv, '', 1)
        cache_csv.write_bytes(_csv_bytes([['Mã', 'Điểm'], ['SV01', '10'], ['SV02', '9']]))
        snap_c3 = local_server._inspect_uploaded(cache_csv, '', 1)
        ok('S-78 _inspect_uploaded SHA-256 cache hits on identical bytes and invalidates on disk mutation',
           snap_c1['hash'] == snap_c2['hash']
           and snap_c1['data'] == snap_c2['data']
           and snap_c1 is not snap_c2
           and snap_c3['hash'] != snap_c1['hash']
           and snap_c3['data'][0][1] == '10')

        # 48. S-79: GET /api/files/{id}/sample — multi-sheet header/row sampling + clamp + IDOR
        smp_p = client.get(f'/api/files/{xlsx_fid}/sample', params={'sheet': 'Phu_luc', 'header_row': 1, 'limit': 10})
        smp_b = client.get(f'/api/files/{xlsx_fid}/sample', params={'sheet': 'Bang_diem', 'header_row': 1, 'limit': 1})
        smp_big = client.get(f'/api/files/{xlsx_fid}/sample', params={'sheet': 'Bang_diem', 'limit': 999})
        smp_idor = anon.get(f'/api/files/{xlsx_fid}/sample', headers=hdr_a)
        ok('S-79 GET /api/files/{id}/sample returns per-sheet headers/rows, clamps limit, hides paths & enforces IDOR',
           smp_p.status_code == 200 and smp_p.json()['sheet'] == 'Phu_luc'
           and smp_p.json()['headers'] == ['Ghi_chu']
           and smp_b.status_code == 200 and smp_b.json()['sheet'] == 'Bang_diem'
           and smp_b.json()['headers'] == ['Ma_SV', 'Lop', 'Diem', 'Ghi_chu']
           and len(smp_b.json()['sample_rows']) == 1
           and len(smp_big.json()['sample_rows']) <= 50
           and 'stored_path' not in smp_b.json() and str(data_dir) not in smp_b.text
           and smp_idor.status_code == 404)

        # 49. S-80: Vietnamese decimal-comma + currency + date keys work E2E with Desktop-parity defaults
        vn_csv_80 = (
            '\ufeffNgay;Lop;Hoc_phi;Diem\r\n'
            '01/09/2026;A1;1.500.000 đ;8,5\r\n'
            '02/09/2026;A1;2.000.000 đ;9,0\r\n'
            '02/09/2026;A2;500.000 đ;7,5\r\n'
        ).encode('utf-8')
        up_vn_80 = client.post('/api/files/upload', files={'file': ('vn_parity.csv', vn_csv_80, 'text/csv')})
        assert up_vn_80.status_code == 200, up_vn_80.text
        pv_vn_80 = client.post('/api/jobs/preview', json={
            'source_file_id': up_vn_80.json()['id'],
            'prompt': 'tổng hợp Điểm theo Ngay kiểu VN',
            'plan': {
                'action': 'summary', 'key': 'Ngay', 'value': 'Diem', 'agg': 'sum',
                'lenient_numbers': True, 'allow_dates': True, 'clean_output': True,
            },
        })
        assert pv_vn_80.status_code == 200, pv_vn_80.text
        ex_vn_80 = client.post('/api/jobs/execute', json={
            'run_id': pv_vn_80.json()['run_id'], 'approval_token': pv_vn_80.json()['approval_token'],
        })
        assert ex_vn_80.status_code == 200, ex_vn_80.text
        dl_vn_80 = client.get(f"/api/runs/{pv_vn_80.json()['run_id']}/download")
        wb_vn_80 = openpyxl.load_workbook(io.BytesIO(dl_vn_80.content), data_only=True)
        res_name_80 = client.get(f"/api/runs/{pv_vn_80.json()['run_id']}").json()['report']['result_sheet']
        rows_vn_80 = [list(r) for r in wb_vn_80[res_name_80].iter_rows(values_only=True)]
        ok('S-80 Vietnamese decimal-comma + date keys succeed end-to-end with lenient_numbers/allow_dates/clean_output',
           str(pv_vn_80.json()['stats']['independent_total']) == '25.0'
           and dl_vn_80.status_code == 200
           and any(r[0] == '2026-09-01' and r[1] == 1 and r[2] == 8.5 for r in rows_vn_80[1:])
           and any(r[0] == '2026-09-02' and r[1] == 2 and r[2] == 16.5 for r in rows_vn_80[1:]))

        # 50. S-81: _execute_workbook_headless atomic .json.tmp publish cleans XLSX+tmp on JSON error & retries cleanly
        pv_81 = client.post('/api/jobs/preview', json={
            'source_file_id': xlsx_fid, 'sheet': 'Bang_diem', 'header_row': 1,
            'prompt': 'kiểm tra ghi nguyên tử báo cáo XLSX',
            'plan': {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum', 'lenient_numbers': True},
        })
        assert pv_81.status_code == 200, pv_81.text
        r81_id, r81_tok = pv_81.json()['run_id'], pv_81.json()['approval_token']
        before_81 = set(user_out_dir.iterdir())
        orig_wt_81 = Path.write_text
        fired_81 = [False]

        def flaky_json_81(self, *a, **kw):
            if '.tmp-' in self.name and self.suffix == '.json' and not fired_81[0]:
                fired_81[0] = True
                raise OSError('simulated headless json write error')
            return orig_wt_81(self, *a, **kw)

        Path.write_text = flaky_json_81
        try:
            fail_81 = client.post('/api/jobs/execute', json={'run_id': r81_id, 'approval_token': r81_tok})
        finally:
            Path.write_text = orig_wt_81
        after_fail_81 = set(user_out_dir.iterdir()) - before_81
        det_81 = client.get(f'/api/runs/{r81_id}')
        retry_81 = client.post('/api/jobs/execute', json={'run_id': r81_id, 'approval_token': r81_tok})
        after_retry_81 = set(user_out_dir.iterdir()) - before_81
        ok('S-81 headless XLSX JSON write uses atomic temp+replace, cleans XLSX+tmp on failure & retries cleanly',
           fired_81[0] is True
           and fail_81.status_code == 400
           and after_fail_81 == set()
           and det_81.status_code == 200 and det_81.json()['status'] == 'failed' and det_81.json()['output_name'] == ''
           and retry_81.status_code == 200 and retry_81.json()['replayed'] is False
           and sorted(p.suffix for p in after_retry_81) == ['.json', '.xlsx'])

        # 51. S-82: semantic_sheets(only_sheets=...) & preserve_check skip generated sheets yet catch original sheet tampering
        wb_orig_82 = openpyxl.Workbook()
        ws_o1 = wb_orig_82.active; ws_o1.title = 'Goc'
        ws_o1.append(['Ma', 'Val']); ws_o1.append(['A', 10])
        p_orig_82 = Path(td) / 'orig_82.xlsx'
        p_ok_82 = Path(td) / 'ok_82.xlsx'
        p_bad_82 = Path(td) / 'bad_82.xlsx'
        wb_orig_82.save(p_orig_82)
        ws_gen = wb_orig_82.create_sheet('Ket_qua_test')
        ws_gen.append(['X']); ws_gen.append([99])
        wb_orig_82.save(p_ok_82)
        wb_orig_82['Goc']['B2'] = 999
        wb_orig_82.save(p_bad_82)
        wb_orig_82.close()
        only_g_82 = excel_app.semantic_sheets(p_ok_82, only_sheets={'Goc'})
        pres_ok_82 = excel_app.preserve_check(p_orig_82, p_ok_82)
        pres_bad_82 = excel_app.preserve_check(p_orig_82, p_bad_82)
        ok('S-82 semantic_sheets(only_sheets) skips generated sheets & preserve_check catches original tampering',
           list(only_g_82.keys()) == ['Goc']
           and pres_ok_82['unchanged'] is True
           and pres_bad_82['unchanged'] is False and 'Goc!B2' in pres_bad_82['changed_addresses'])

        # 52. S-83: Web UI v2.1 exposes VN parity toggles, sample viewer, dynamic sheet sync, Flywheel correction & run filter
        ui_83 = anon.get('/').text
        ok('S-83 Web UI v2.1 exposes pbLenient/pbDates/pbCleanOut, toggleFileSample, onSheetOrHeaderChange, reuseRunPlan, runsFilterBar & correction feedback',
           'id="pbLenient"' in ui_83
           and 'id="pbDates"' in ui_83
           and 'id="pbCleanOut"' in ui_83
           and 'toggleFileSample(' in ui_83
           and 'onSheetOrHeaderChange(' in ui_83
           and 'reuseRunPlan(' in ui_83
           and 'id="runsFilterBar"' in ui_83
           and "kind: 'correction'" in ui_83)

        # 53. S-84: GET /api/runs/{id} returns populated output_preview for XLSX, CSV, Split, and Batch (empty on previewed)
        det_xlsx_84 = client.get(f"/api/runs/{pv_sum.json()['run_id']}").json()
        det_csv_84 = client.get(f"/api/runs/{pv_mj['run_id']}").json()
        det_sp_84 = client.get(f'/api/runs/{sp_run_id}').json()
        det_bv_84 = client.get(f'/api/runs/{bv_id}').json()
        pv_only_84 = client.post('/api/jobs/preview', json={
            'source_file_id': up_vn_80.json()['id'],
            'prompt': 'chỉ xem trước cho output_preview rỗng',
            'plan': {'action': 'scan', 'key': 'Lop'},
        })
        det_pv_only_84 = client.get(f"/api/runs/{pv_only_84.json()['run_id']}").json()
        ok('S-84 GET /api/runs/{id} returns in-browser output_preview for XLSX, CSV, Split & Batch without disk paths',
           len(det_xlsx_84.get('output_preview') or []) >= 2
           and det_xlsx_84['output_preview'][0][0] == 'Nhom_chuan_hoa'
           and len(det_csv_84.get('output_preview') or []) >= 4
           and len(det_sp_84.get('output_preview') or []) >= 2
           and det_sp_84['output_preview'][0] == ['Giá trị nhóm', 'File CSV', 'Số dòng']
           and len(det_bv_84.get('output_preview') or []) >= 3
           and det_bv_84['output_preview'][0] == ['STT', 'Tên file', 'Trạng thái', 'Tệp báo cáo / Lỗi']
           and det_pv_only_84.get('output_preview') == []
           and str(data_dir) not in json.dumps(det_xlsx_84))

        # 54. S-85: Composite-key F3 summary (Lop, Hoc_ky) & F1 lookup (Ma_SV, Lop) E2E
        f3_csv_85 = _csv_bytes([
            ['Ma_SV', 'Lop', 'Hoc_ky', 'Diem'],
            ['SV01', 'A1', 'HK1', '8'],
            ['SV02', 'A1', 'HK1', '9'],
            ['SV03', 'A1', 'HK2', '7'],
        ])
        f1_ref_85 = _csv_bytes([
            ['Ma_SV', 'Lop', 'Xep_loai'],
            ['SV01', 'A1', 'Gioi'],
            ['SV02', 'A1', 'Xuat_sac'],
            ['SV03', 'A1', 'Kha'],
        ])
        up_f3_85 = client.post('/api/files/upload', files={'file': ('f3_85.csv', f3_csv_85, 'text/csv')}).json()
        up_ref_85 = client.post('/api/files/upload', files={'file': ('f1_ref_85.csv', f1_ref_85, 'text/csv')}).json()
        pv_f3_85 = client.post('/api/jobs/preview', json={
            'source_file_id': up_f3_85['id'],
            'prompt': 'F3 tổng hợp đa nhóm',
            'plan': {'action': 'summary', 'key': 'Lop, Hoc_ky', 'value': 'Diem', 'agg': 'sum', 'lenient_numbers': True, 'clean_output': True},
        })
        assert pv_f3_85.status_code == 200, pv_f3_85.text
        ex_f3_85 = client.post('/api/jobs/execute', json={
            'run_id': pv_f3_85.json()['run_id'], 'approval_token': pv_f3_85.json()['approval_token'],
        })
        assert ex_f3_85.status_code == 200, ex_f3_85.text
        det_f3_85 = client.get(f"/api/runs/{pv_f3_85.json()['run_id']}").json()

        pv_f1_85 = client.post('/api/jobs/preview', json={
            'source_file_id': up_f3_85['id'], 'ref_file_id': up_ref_85['id'],
            'prompt': 'F1 đối chiếu ghép cặp',
            'plan': {'action': 'lookup', 'key': 'Ma_SV, Lop', 'ref_key': 'Ma_SV, Lop', 'ref_value': 'Xep_loai', 'clean_output': True},
        })
        assert pv_f1_85.status_code == 200, pv_f1_85.text
        ex_f1_85 = client.post('/api/jobs/execute', json={
            'run_id': pv_f1_85.json()['run_id'], 'approval_token': pv_f1_85.json()['approval_token'],
        })
        assert ex_f1_85.status_code == 200, ex_f1_85.text
        det_f1_85 = client.get(f"/api/runs/{pv_f1_85.json()['run_id']}").json()
        ok('S-85 F3 composite summary & F1 multi-key lookup execute E2E and expose output_preview',
           ex_f3_85.json()['stats']['groups'] == 2
           and str(ex_f3_85.json()['stats']['independent_total']) == '24.0'
           and len(det_f3_85['output_preview']) == 3
           and ex_f1_85.json()['stats']['matched'] == 3
           and any('Gioi' in row for row in det_f1_85['output_preview'][1:]))

        # 55. S-86: /api/ai/propose engine_mode validation, mocked Ollama local & auto fallback
        bad_mode_86 = client.post('/api/ai/propose', json={
            'source_file_id': up_f3_85['id'], 'prompt': 'tổng hợp', 'engine_mode': 'cloud_evil',
        })
        orig_req_plan_86 = local_server.ai_client.request_plan
        ollama_calls_86 = []

        def fake_ollama_ok_86(prompt, src_cols, ref_cols=(), provider=None, **kw):
            ollama_calls_86.append(provider)
            return {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'}

        local_server.ai_client.request_plan = fake_ollama_ok_86
        try:
            ol_ok_86 = client.post('/api/ai/propose', json={
                'source_file_id': up_f3_85['id'], 'prompt': 'câu mơ hồ để thử ollama', 'engine_mode': 'ollama',
            })
        finally:
            local_server.ai_client.request_plan = orig_req_plan_86

        def fake_ollama_down_86(*a, **kw):
            raise RuntimeError('Ollama offline mock')

        local_server.ai_client.request_plan = fake_ollama_down_86
        try:
            ol_err_86 = client.post('/api/ai/propose', json={
                'source_file_id': up_f3_85['id'], 'prompt': 'câu mơ hồ để thử ollama', 'engine_mode': 'ollama',
            })
            auto_fb_86 = client.post('/api/ai/propose', json={
                'source_file_id': up_f3_85['id'], 'prompt': 'câu hoàn toàn mơ hồ xyz123', 'engine_mode': 'auto',
            })
        finally:
            local_server.ai_client.request_plan = orig_req_plan_86
        ok('S-86 /api/ai/propose supports engine_mode (heuristic/auto/ollama), validates bad mode & handles offline Ollama cleanly',
           bad_mode_86.status_code == 400
           and ollama_calls_86 == ['ollama']
           and ol_ok_86.status_code == 200 and ol_ok_86.json()['engine'] == 'ollama_local'
           and ol_ok_86.json()['plan']['action'] == 'summary'
           and ol_err_86.status_code == 400 and 'Ollama' in ol_err_86.json().get('detail', '')
           and auto_fb_86.status_code == 200 and auto_fb_86.json()['engine'] == 'local_fallthrough')

        # 56. S-87: Template JSON export/import round-trip, field stripping & all-or-nothing validation
        u2_tpls_before_87 = anon.get('/api/templates', headers=hdr_a).json()['templates']
        exp_87 = client.get('/api/templates/export')
        assert exp_87.status_code == 200, exp_87.text
        bad_imp_87 = anon.post('/api/templates/import', json={
            'templates': [
                {'name': 'Hop_le_nhung_bi_rollback', 'plan': {'action': 'scan', 'key': 'Lop'}},
                {'name': 'Bad_action', 'plan': {'action': 'drop_database'}},
            ]
        }, headers=hdr_a)
        u2_tpls_mid_87 = anon.get('/api/templates', headers=hdr_a).json()['templates']
        imp_ok_87 = anon.post('/api/templates/import', json={
            'templates': [
                {
                    'name': 'Imp_F3_VN',
                    'plan': {
                        'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum',
                        'lenient_numbers': True, 'approval_token': 'rogue_tok', 'evil': 'drop',
                    },
                },
            ]
        }, headers=hdr_a)
        u2_tpls_after_87 = anon.get('/api/templates', headers=hdr_a).json()['templates']
        imp_row_87 = next((t for t in u2_tpls_after_87 if t['name'] == 'Imp_F3_VN'), None)
        ok('S-87 GET/POST /api/templates/export|import validates atomically, strips rogue keys & round-trips safely',
           exp_87.status_code == 200 and exp_87.json()['version'] == 1 and isinstance(exp_87.json()['templates'], list)
           and bad_imp_87.status_code == 400
           and len(u2_tpls_mid_87) == len(u2_tpls_before_87)
           and imp_ok_87.status_code == 200 and imp_ok_87.json()['imported'] == 1
           and imp_row_87 is not None
           and imp_row_87['plan'].get('lenient_numbers') is True
           and 'approval_token' not in imp_row_87['plan'] and 'evil' not in imp_row_87['plan'])

        # 57. S-88: Web UI v2.2 exposes F1/F3 composite keys, Ollama selector, select-all, drag-drop, template portability & output preview
        ui_88 = anon.get('/').text
        ok('S-88 Web UI v2.2 exposes pbExtraKeys, toggleKeyChip, aiEngineMode, mergeChkAll, uploadDropZone, template JSON export/import & output_preview',
           'id="pbExtraKeys"' in ui_88
           and 'toggleKeyChip(' in ui_88
           and 'id="aiEngineMode"' in ui_88
           and 'id="mergeChkAll"' in ui_88
           and 'toggleAllFiles(' in ui_88
           and 'id="uploadDropZone"' in ui_88
           and 'id="uploadAutoHeal"' in ui_88
           and 'exportTemplates(' in ui_88
           and 'importTemplatesFile(' in ui_88
           and 'd.output_preview' in ui_88)

        # 58. S-89: Opt-in auto_heal=true heals merged .xlsx headers cleanly while keeping strict default & strict CSV
        merged_real = (ROOT / 'examples' / '03_nhan_su_tien_luong_o_gop.xlsx').read_bytes()
        up_m_default = client.post('/api/files/upload', files={'file': ('03_merged.xlsx', merged_real)})
        bad_csv_heal = client.post('/api/files/upload?auto_heal=true', files={
            'file': ('bad_csv_hdr.csv', b'Ma,,Ten\n1,2,3\n', 'text/csv'),
        })
        up_m_heal = client.post('/api/files/upload?auto_heal=true', files={'file': ('03_merged.xlsx', merged_real)})
        assert up_m_heal.status_code == 200, up_m_heal.text
        mh_j = up_m_heal.json()
        mh_sample = client.get(f"/api/files/{mh_j['id']}/sample?limit=5")
        mh_prop = client.post('/api/ai/propose', json={
            'source_file_id': mh_j['id'], 'prompt': 'Làm sạch khoảng trắng cột Ghi chú hồ sơ',
        })
        assert mh_prop.status_code == 200, mh_prop.text
        mh_pv = client.post('/api/jobs/preview', json={
            'source_file_id': mh_j['id'], 'plan': mh_prop.json()['plan'],
            'prompt': 'Làm sạch khoảng trắng cột Ghi chú hồ sơ',
        })
        assert mh_pv.status_code == 200, mh_pv.text
        mh_ex = client.post('/api/jobs/execute', json={
            'run_id': mh_pv.json()['run_id'], 'approval_token': mh_pv.json()['approval_token'],
        })
        assert mh_ex.status_code == 200, mh_ex.text
        mh_det = client.get(f"/api/runs/{mh_pv.json()['run_id']}").json()
        ok('S-89 opt-in auto_heal heals real merged-header .xlsx across upload/sample/propose/preview/execute while CSV stays strict',
           up_m_default.status_code == 400
           and bad_csv_heal.status_code == 400
           and mh_j['auto_heal'] is True
           and 'Họ và tên_phụ' in mh_j['headers']
           and mh_sample.status_code == 200 and 'Họ và tên_phụ' in mh_sample.json()['headers']
           and mh_prop.json()['plan']['action'] == 'clean'
           and mh_ex.json()['stats'].get('changed_cells', 0) > 0
           and (mh_det.get('report') or {}).get('preservation', {}).get('unchanged') is True
           and len(mh_det.get('output_preview') or []) >= 2)

        # 59. S-90: selected_columns as list[str] preserves commas/semicolons over HTTP preview/execute & dedupe-remove
        semi_csv = (
            '\ufeffMa;"Địa chỉ, Phường";"Ghi chú; Nội bộ"\n'
            'A1;"12 Lê Lợi, P.1";"Ưu tiên; gấp"\n'
            'A2;"12 Lê Lợi, P.1";"Ưu tiên; gấp"\n'
        ).encode('utf-8')
        up_90 = client.post('/api/files/upload', files={'file': ('semi_comma_hdrs.csv', semi_csv, 'text/csv')})
        assert up_90.status_code == 200, up_90.text
        f90_id = up_90.json()['id']
        sel_90 = ['Địa chỉ, Phường', 'Ghi chú; Nội bộ']
        pv_90 = client.post('/api/jobs/preview', json={
            'source_file_id': f90_id,
            'plan': {'action': 'scan', 'key': 'Ma', 'selected_columns': sel_90},
            'prompt': 'Quét cột có dấu phẩy và chấm phẩy',
        })
        assert pv_90.status_code == 200, pv_90.text
        ex_90 = client.post('/api/jobs/execute', json={
            'run_id': pv_90.json()['run_id'],
            'approval_token': pv_90.json()['approval_token'],
        })
        assert ex_90.status_code == 200, ex_90.text
        pv_dd_90 = client.post('/api/jobs/preview', json={
            'source_file_id': f90_id,
            'plan': {'action': 'dedupe', 'key': 'Địa chỉ, Phường', 'selected_columns': ['Ghi chú; Nội bộ'], 'threshold': 0.85, 'fold_diacritics': True},
        })
        assert pv_dd_90.status_code == 200, pv_dd_90.text
        ex_dd_90 = client.post('/api/jobs/execute', json={
            'run_id': pv_dd_90.json()['run_id'],
            'approval_token': pv_dd_90.json()['approval_token'],
        })
        assert ex_dd_90.status_code == 200, ex_dd_90.text
        g90 = client.get(f"/api/runs/{pv_dd_90.json()['run_id']}").json()['report']['groups'][0]
        pv_dr_90 = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f90_id,
            'key': 'Địa chỉ, Phường',
            'selected_columns': ['Ghi chú; Nội bộ'],
            'threshold': 0.85,
            'fold_diacritics': True,
            'keep': {g90['group']: {'rows': g90['rows'], 'keep': g90['rows'][0]}},
        })
        assert pv_dr_90.status_code == 200, pv_dr_90.text
        ex_dr_90 = client.post('/api/jobs/execute', json={
            'run_id': pv_dr_90.json()['run_id'],
            'approval_token': pv_dr_90.json()['approval_token'],
        })
        assert ex_dr_90.status_code == 200, ex_dr_90.text
        ok('S-90 selected_columns list[str] preserves comma/semicolon headers across upload/scan/dedupe-remove and UI exposes pbSelectedCols',
           pv_90.json()['preview']['plan']['selected_columns'] == sel_90
           and ex_90.json()['stats']['checked_columns'] == 2
           and ex_dr_90.json()['stats']['rows_removed'] == 1
           and 'pbSelectedCols' in ui_88)

        # 60. S-91: Upload/list/sample report formula_cells count and UI contains cached-formula warning text
        formula_wb = (ROOT / 'examples' / 'loi-cong-thuc-mau.xlsx').read_bytes()
        up_91 = client.post('/api/files/upload', files={'file': ('loi_ct.xlsx', formula_wb)})
        assert up_91.status_code == 200, up_91.text
        f91_id = up_91.json()['id']
        files_91 = client.get('/api/files').json()['files']
        f91_entry = next((x for x in files_91 if x['id'] == f91_id), None)
        f90_entry = next((x for x in files_91 if x['id'] == f90_id), None)
        samp_91 = client.get(f'/api/files/{f91_id}/sample?limit=5').json()
        ok('S-91 formula_cells counted across upload/list/sample and UI exposes cached-formula warning',
           up_91.json()['formula_cells'] == 1
           and f91_entry is not None and f91_entry['formula_cells'] == 1
           and samp_91['formula_cells'] == 1
           and f90_entry is not None and f90_entry['formula_cells'] == 0
           and 'ô công thức (chỉ đọc giá trị đã lưu)' in ui_88)

        # 61. S-92: GET /api/runs/{id} enriches dedupe groups with bounded in-memory row_previews without mutating disk JSON
        dd92_csv = (
            '\ufeffTen;So_luong\n'
            'Nguyễn Văn An;10\n'
            'Nguyen Van An;25\n'
        ).encode('utf-8')
        up_92 = client.post('/api/files/upload', files={'file': ('dd92_preview.csv', dd92_csv, 'text/csv')})
        assert up_92.status_code == 200, up_92.text
        pv_92 = client.post('/api/jobs/preview', json={
            'source_file_id': up_92.json()['id'],
            'plan': {'action': 'dedupe', 'key': 'Ten', 'threshold': 0.85, 'fold_diacritics': True},
        })
        assert pv_92.status_code == 200, pv_92.text
        r92_id = pv_92.json()['run_id']
        ex_92 = client.post('/api/jobs/execute', json={
            'run_id': r92_id, 'approval_token': pv_92.json()['approval_token'],
        })
        assert ex_92.status_code == 200, ex_92.text
        det_92_resp = client.get(f'/api/runs/{r92_id}')
        det_92 = det_92_resp.json()
        det_92_idor = anon.get(f'/api/runs/{r92_id}', headers=hdr_a)
        conn = sqlite3.connect(data_dir / 'excel_server.db')
        out_92_path = Path(conn.execute('SELECT output_path FROM run_history WHERE id = ?', (r92_id,)).fetchone()[0])
        conn.close()
        disk_json_92 = out_92_path.with_suffix('.json').read_text(encoding='utf-8')
        previews_92 = det_92['report']['groups'][0].get('row_previews') or {}
        ok('S-92 GET /api/runs/{id} attaches in-memory row_previews for F6b radios without disk mutation or path leak',
           det_92_resp.status_code == 200
           and det_92_idor.status_code == 404
           and 'Nguyễn Văn An' in previews_92.get('2', '') and '10' in previews_92.get('2', '')
           and 'Nguyen Van An' in previews_92.get('3', '') and '25' in previews_92.get('3', '')
           and str(data_dir) not in det_92_resp.text
           and 'row_previews' not in disk_json_92
           and 'row_previews' in ui_88)

        # 62. S-93: Optional Cloud AI mode enforces /api/ai/cloud-preview PII review & approval token before request_plan
        pii_csv_93 = (
            '\ufeff012345678901;Ho_ten;Diem\n'
            'x;An;9\n'
        ).encode('utf-8')
        up_93 = client.post('/api/files/upload', files={'file': ('pii93.csv', pii_csv_93, 'text/csv')})
        assert up_93.status_code == 200, up_93.text
        f93_id = up_93.json()['id']
        prompt_93 = 'Tìm CCCD 012345678901 hoặc SĐT 0912345678 điểm cao nhất'
        orig_req_plan_93 = local_server.ai_client.request_plan
        orig_cloud_pv_93 = local_server.ai_client.cloud_preview
        cloud_calls_93 = []

        def guard_req_93(p, sc, rc=(), provider=None, **kw):
            cloud_calls_93.append((provider, p))
            return {'action': 'summary', 'key': 'Ho_ten', 'value': 'Diem', 'agg': 'max'}

        local_server.ai_client.request_plan = guard_req_93
        try:
            no_tok_93 = client.post('/api/ai/propose', json={
                'source_file_id': f93_id, 'prompt': prompt_93, 'engine_mode': 'cloud',
            })
            bad_tok_93 = client.post('/api/ai/propose', json={
                'source_file_id': f93_id, 'prompt': prompt_93, 'engine_mode': 'cloud', 'cloud_approval_token': 'bad',
            })
            cpv_idor_93 = anon.post('/api/ai/cloud-preview', json={
                'source_file_id': f93_id, 'prompt': prompt_93, 'engine_mode': 'cloud',
            }, headers=hdr_a)
            local_server.ai_client.cloud_preview = lambda p, sc, rc=(), provider=None, **kw: {
                'prompt': local_server.ai_client.PrivacyGuard.anonymize_prompt(p),
                'source_columns': local_server.ai_client.PrivacyGuard.anonymize_columns(list(sc))[0],
                'reference_columns': [],
                'providers': [],
                'provider': 'smart',
                'will_send': False,
                'reason': 'no_cloud_key',
            }
            cpv_nokey_93 = client.post('/api/ai/cloud-preview', json={
                'source_file_id': f93_id, 'prompt': prompt_93, 'engine_mode': 'cloud',
            })
            prop_nokey_93 = client.post('/api/ai/propose', json={
                'source_file_id': f93_id, 'prompt': prompt_93, 'engine_mode': 'cloud',
                'cloud_approval_token': cpv_nokey_93.json()['cloud_approval_token'],
            })
            calls_before_ok_93 = len(cloud_calls_93)

            local_server.ai_client.cloud_preview = lambda p, sc, rc=(), provider=None, **kw: {
                'prompt': local_server.ai_client.PrivacyGuard.anonymize_prompt(p),
                'source_columns': local_server.ai_client.PrivacyGuard.anonymize_columns(list(sc))[0],
                'reference_columns': [],
                'providers': ['MockGemini'],
                'provider': 'smart',
                'will_send': True,
                'reason': 'cloud',
            }
            cpv_ok_93 = client.post('/api/ai/cloud-preview', json={
                'source_file_id': f93_id, 'prompt': prompt_93, 'engine_mode': 'cloud',
            })
            cpv_j_93 = cpv_ok_93.json()
            prop_changed_93 = client.post('/api/ai/propose', json={
                'source_file_id': f93_id, 'prompt': prompt_93 + ' khác', 'engine_mode': 'cloud',
                'cloud_approval_token': cpv_j_93['cloud_approval_token'],
            })
            prop_ok_93 = client.post('/api/ai/propose', json={
                'source_file_id': f93_id, 'prompt': prompt_93, 'engine_mode': 'cloud',
                'cloud_approval_token': cpv_j_93['cloud_approval_token'],
            })
        finally:
            local_server.ai_client.request_plan = orig_req_plan_93
            local_server.ai_client.cloud_preview = orig_cloud_pv_93
        ui_93 = anon.get('/').text
        ok('S-93 cloud AI mode masks PII in /api/ai/cloud-preview, enforces approval token & zero-network before confirm',
           no_tok_93.status_code == 400 and bad_tok_93.status_code == 400
           and cpv_idor_93.status_code == 404
           and cpv_nokey_93.status_code == 200 and prop_nokey_93.status_code == 400
           and calls_before_ok_93 == 0
           and cpv_ok_93.status_code == 200
           and '012345678901' not in cpv_j_93['prompt_masked'] and '0912345678' not in cpv_j_93['prompt_masked']
           and any(c.startswith('[COT_BAO_MAT_') for c in cpv_j_93['source_columns'])
           and prop_changed_93.status_code == 400
           and prop_ok_93.status_code == 200 and prop_ok_93.json()['plan']['action'] == 'summary'
           and len(cloud_calls_93) == 1 and cloud_calls_93[0][0] == 'smart'
           and 'value="cloud"' in ui_93 and 'id="cloudPiiBox"' in ui_93 and 'confirmCloudPropose(' in ui_93)

        # S-94: F1 promote completed run output to uploaded source file & chain next run
        f94_csv = _csv_bytes([['Ma', 'Ten', 'Luong'], ['E1', 'An', '10'], ['E2', 'Binh', '20'], ['E3', 'Chi', '30']])
        f94_id = client.post('/api/files/upload', files={'file': ('emp94.csv', f94_csv, 'text/csv')}).json()['id']
        pv94 = client.post('/api/jobs/preview', json={
            'source_file_id': f94_id,
            'plan': {'action': 'filter', 'key': 'Luong', 'value': '> 15'},
            'prompt': 'Loc luong > 15',
        }).json()
        prom_unfin = client.post(f"/api/runs/{pv94['run_id']}/promote-to-file")
        ex94 = client.post('/api/jobs/execute', json={'run_id': pv94['run_id'], 'approval_token': pv94['approval_token']})
        prom_idor = anon.post(f"/api/runs/{pv94['run_id']}/promote-to-file", headers=hdr_a)
        prom_ok = client.post(f"/api/runs/{pv94['run_id']}/promote-to-file")
        pj94 = prom_ok.json()
        pv94_chain = client.post('/api/jobs/preview', json={
            'source_file_id': pj94['id'],
            'plan': {'action': 'summary', 'key': 'Ten', 'value': 'Luong', 'agg': 'sum'},
            'sheet': pj94.get('default_sheet', ''),
            'header_row': pj94.get('header_row', 1),
        }).json()
        ex94_chain = client.post('/api/jobs/execute', json={
            'run_id': pv94_chain['run_id'], 'approval_token': pv94_chain['approval_token'],
        })
        ui_94 = anon.get('/').text
        ok('S-94 promote completed run output to source file (IDOR + status guard + chained summary + UI)',
           prom_unfin.status_code == 400
           and ex94.status_code == 200
           and prom_idor.status_code == 404
           and prom_ok.status_code == 200 and pj94['row_count'] == 2
           and pj94['promoted_from_run_id'] == pv94['run_id']
           and ex94_chain.status_code == 200
           and 'promoteRunToFile(' in ui_94 and 'data-run-promote=' in ui_94)

        # S-95: F2 multi-XLSX merge on Local Server with header_row auto-detect + Nguon_tep
        import openpyxl as _oxl
        xlsx_bufs = []
        for idx95, rows95 in enumerate(([['Ma', 'Diem'], ['S1', 8], ['S2', 9]], [['Ma', 'Diem'], ['S3', 7]]), 1):
            wb95 = _oxl.Workbook()
            ws95 = wb95.active
            ws95.title = 'BaoCao'
            ws95.append(['BANG TONG HOP DIEM'])
            for rr in rows95:
                ws95.append(rr)
            bio95 = io.BytesIO()
            wb95.save(bio95)
            xlsx_bufs.append((f'bang_{idx95}.xlsx', bio95.getvalue()))
        m_ids = [
            client.post('/api/files/upload', files={'file': (nm, raw, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}).json()['id']
            for nm, raw in xlsx_bufs
        ]
        mpv = client.post('/api/jobs/merge/preview', json={'file_ids': m_ids, 'include_source_col': True})
        mpv_j = mpv.json()
        mex = client.post('/api/jobs/execute', json={'run_id': mpv_j['run_id'], 'approval_token': mpv_j['approval_token']})
        mdl = client.get(f"/api/runs/{mpv_j['run_id']}/download")
        m_rows = list(csv.reader(io.StringIO(mdl.content.decode('utf-8-sig'))))
        ok('S-95 multi-XLSX merge headless on server with auto header_row + Nguon_tep + UI toggle',
           mpv.status_code == 200 and mpv_j['preview']['schema'] == ['Ma', 'Diem', 'Nguon_tep']
           and mex.status_code == 200
           and len(m_rows) == 4 and m_rows[1][-1] == 'bang_1.xlsx' and m_rows[-1][-1] == 'bang_2.xlsx'
           and 'id="mergeSrcCol"' in ui_94)

        # S-96: F3 extended Batch actions (summary, clean, filter, lookup) headless XLSX + error isolation
        b_ok1 = client.post('/api/files/upload', files={'file': ('b_ok1.csv', _csv_bytes([['Ma', 'Tien'], ['A', '100'], ['A', '50']]), 'text/csv')}).json()['id']
        b_ok2 = client.post('/api/files/upload', files={'file': ('b_ok2.csv', _csv_bytes([['Ma', 'Tien'], ['B', '200']]), 'text/csv')}).json()['id']
        b_bad = client.post('/api/files/upload', files={'file': ('b_bad.csv', _csv_bytes([['Ma', 'Khac'], ['C', '9']]), 'text/csv')}).json()['id']
        b_ref = client.post('/api/files/upload', files={'file': ('b_ref.csv', _csv_bytes([['Ma', 'Loai'], ['A', 'VIP'], ['B', 'STD']]), 'text/csv')}).json()['id']
        bpv_sum = client.post('/api/jobs/batch/preview', json={
            'action': 'summary', 'file_ids': [b_ok1, b_bad, b_ok2],
            'plan': {'action': 'summary', 'key': 'Ma', 'value': 'Tien', 'agg': 'sum'},
        })
        bpv_sum_j = bpv_sum.json()
        bex_sum = client.post('/api/jobs/execute', json={'run_id': bpv_sum_j['run_id'], 'approval_token': bpv_sum_j['approval_token']})
        bdl_sum = client.get(f"/api/runs/{bpv_sum_j['run_id']}/download")
        with zipfile.ZipFile(io.BytesIO(bdl_sum.content)) as zf_sum:
            names_sum = zf_sum.namelist()
            bsum_meta = json.loads(zf_sum.read('batch_summary.json').decode('utf-8'))
        prom_batch = client.post(f"/api/runs/{bpv_sum_j['run_id']}/promote-to-file")
        bpv_lkp_noref = client.post('/api/jobs/batch/preview', json={
            'action': 'lookup', 'file_ids': [b_ok1, b_ok2],
            'plan': {'action': 'lookup', 'key': 'Ma', 'ref_key': 'Ma', 'ref_value': 'Loai'},
        })
        bpv_lkp = client.post('/api/jobs/batch/preview', json={
            'action': 'lookup', 'file_ids': [b_ok1, b_ok2], 'ref_file_id': b_ref,
            'plan': {'action': 'lookup', 'key': 'Ma', 'ref_key': 'Ma', 'ref_value': 'Loai'},
        }).json()
        bex_lkp = client.post('/api/jobs/execute', json={'run_id': bpv_lkp['run_id'], 'approval_token': bpv_lkp['approval_token']})
        bdl_lkp = client.get(f"/api/runs/{bpv_lkp['run_id']}/download")
        with zipfile.ZipFile(io.BytesIO(bdl_lkp.content)) as zf_lkp:
            blkp_meta = json.loads(zf_lkp.read('batch_summary.json').decode('utf-8'))
        ok('S-96 extended Batch summary/lookup produce headless XLSX ZIPs with per-file error isolation',
           bpv_sum.status_code == 200 and bex_sum.status_code == 200
           and bsum_meta['succeeded'] == 2 and bsum_meta['failed'] == 1
           and sum(1 for n in names_sum if n.endswith('.xlsx')) == 2
           and prom_batch.status_code == 400
           and bpv_lkp_noref.status_code == 400
           and bex_lkp.status_code == 200 and blkp_meta['succeeded'] == 2
           and 'id="batchActionSel"' in ui_94 and 'value="batch_summary"' in ui_94)

        # S-97: F4 Admin AI Settings GET/POST, RBAC, DPAPI key masking/error handling, temp config isolation
        orig_cfg_file = local_server.ai_client.CONFIG_FILE
        orig_dpapi_fn = local_server.ai_client.dpapi_protect
        local_server.ai_client.CONFIG_FILE = data_dir / 'ai_config_test.json'
        try:
            anon_ai = anon.get('/api/admin/ai-settings')
            user_ai = anon.get('/api/admin/ai-settings', headers=hdr_a)
            adm_get1 = client.get('/api/admin/ai-settings')
            bad_prov = client.post('/api/admin/ai-settings', json={'provider': 'evil_cloud'})
            bad_url = client.post('/api/admin/ai-settings', json={'openai_base_url': 'http://evil.example.com/v1'})
            save_basic = client.post('/api/admin/ai-settings', json={
                'provider': 'smart_local', 'vn_dot_thousands': False, 'auto_fallback': True, 'openai_model': 'gpt-4o',
            })
            local_server.ai_client.dpapi_protect = lambda plain: f'dpapi:MOCK:{plain}'
            save_key = client.post('/api/admin/ai-settings', json={'provider_keys': {'gemini': 'AIzaFakeSecret97'}})
            cfg_disk = local_server.ai_client.CONFIG_FILE.read_text(encoding='utf-8')
            adm_get2 = client.get('/api/admin/ai-settings')
            clr_key = client.post('/api/admin/ai-settings', json={'provider_keys': {'gemini': ''}})
            local_server.ai_client.dpapi_protect = lambda plain: plain  # simulate unavailable DPAPI
            fail_dpapi = client.post('/api/admin/ai-settings', json={'provider_keys': {'groq': 'gsk_fail97'}})
        finally:
            local_server.ai_client.CONFIG_FILE = orig_cfg_file
            local_server.ai_client.dpapi_protect = orig_dpapi_fn
        ui_97 = anon.get('/').text
        ok('S-97 Admin AI settings enforces RBAC, URL/provider validation, zero plaintext leak & DPAPI guard',
           anon_ai.status_code == 401 and user_ai.status_code == 403
           and adm_get1.status_code == 200 and 'provider' in adm_get1.json()
           and bad_prov.status_code == 400 and bad_url.status_code == 400
           and save_basic.status_code == 200 and save_basic.json()['provider'] == 'smart_local'
           and save_key.status_code == 200 and save_key.json()['configured_keys']['gemini'] is True
           and 'AIzaFakeSecret97' not in save_key.text and 'AIzaFakeSecret97' not in adm_get2.text
           and 'dpapi:MOCK:' in cfg_disk
           and clr_key.status_code == 200 and clr_key.json()['configured_keys']['gemini'] is False
           and fail_dpapi.status_code == 400
           and 'id="admAiProvider"' in ui_97 and 'saveAdminAiSettings()' in ui_97 and 'clearAdminAiKey(' in ui_97)

        # S-98: F5 Sort, Top-N & Multi-Filter end-to-end headless XLSX + UI Plan Builder controls
        f98_csv = _csv_bytes([
            ['Nhom', 'Loai', 'Doanh_thu'],
            ['B', 'Online', '120'],
            ['A', 'Online', '500'],
            ['C', 'Offline', '900'],
            ['D', 'Online', '300'],
            ['A', 'Online', '200'],
        ])
        f98_id = client.post('/api/files/upload', files={'file': ('topn98.csv', f98_csv, 'text/csv')}).json()['id']
        pv98_flt = client.post('/api/jobs/preview', json={
            'source_file_id': f98_id,
            'plan': {
                'action': 'filter', 'key': 'Loai', 'value': 'Online',
                'filters': [{'column': 'Doanh_thu', 'value': '>= 200'}],
                'sort_by': 'Doanh_thu', 'sort_order': 'desc', 'limit': 2,
            },
        }).json()
        ex98_flt = client.post('/api/jobs/execute', json={'run_id': pv98_flt['run_id'], 'approval_token': pv98_flt['approval_token']})
        det98_flt = client.get(f"/api/runs/{pv98_flt['run_id']}").json()
        pv98_sum = client.post('/api/jobs/preview', json={
            'source_file_id': f98_id,
            'plan': {'action': 'summary', 'key': 'Nhom', 'value': 'Doanh_thu', 'agg': 'sum', 'sort_by': 'value', 'sort_order': 'desc', 'limit': 2},
        }).json()
        ex98_sum = client.post('/api/jobs/execute', json={'run_id': pv98_sum['run_id'], 'approval_token': pv98_sum['approval_token']})
        det98_sum = client.get(f"/api/runs/{pv98_sum['run_id']}").json()
        flt_prev = det98_flt['output_preview']
        sum_prev = det98_sum['output_preview']
        ok('S-98 Sort, Top-N & Multi-Filter run headless XLSX E2E and appear in UI Plan Builder',
           ex98_flt.status_code == 200 and len(flt_prev) == 3
           and str(flt_prev[1][2]) in ('500', '500.0') and str(flt_prev[2][2]) in ('300', '300.0')
           and ex98_sum.status_code == 200 and len(sum_prev) == 3
           and sum_prev[1][0] == 'c' and sum_prev[2][0] == 'a'
           and 'id="pbSortBy"' in ui_97 and 'id="pbLimit"' in ui_97 and 'id="pbFilter2Col"' in ui_97)

        # S-99: Multi-sheet auto_heal persistence & underscore-adjacent PII masking in cloud-preview
        import openpyxl as _oxl99
        wb99 = _oxl99.Workbook()
        ws99_0 = wb99.active
        ws99_0.title = 'HuongDan'
        ws99_0.append(['Thong_tin', 'Gia_tri'])
        ws99_0.append(['Note', 'OK'])
        ws99_1 = wb99.create_sheet('DuLieu')
        ws99_1.append(['BANNER'])
        ws99_1.append(['Ma', None, 'CCCD_012345678901', 'Luong'])
        ws99_1.merge_cells('A2:B2')
        ws99_1.append(['NV1', 'X', '012345678901', 100])
        ws99_1.append(['NV2', 'Y', '098765432109', 200])
        bio99 = io.BytesIO()
        wb99.save(bio99)
        up99 = client.post('/api/files/upload?auto_heal=true', files={'file': ('multi99.xlsx', bio99.getvalue(), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')})
        f99 = up99.json()
        smp99 = client.get(f"/api/files/{f99['id']}/sample?sheet=DuLieu&header_row=2&limit=10")
        cpv99 = client.post('/api/ai/cloud-preview', json={
            'source_file_id': f99['id'], 'sheet': 'DuLieu', 'header_row': 2,
            'prompt': 'Loc CCCD_012345678901 MST_0312345678-001', 'engine_mode': 'cloud',
        })
        cpv99_j = cpv99.json()
        ok('S-99 multi-sheet auto_heal persists across clean sheet 0 and PrivacyGuard masks underscore-adjacent PII',
           up99.status_code == 200 and f99['auto_heal'] is True
           and smp99.status_code == 200 and smp99.json()['header_row'] == 2
           and smp99.json()['headers'][:2] == ['Ma', 'Ma_phụ']
           and cpv99.status_code == 200
           and '012345678901' not in json.dumps(cpv99_j) and '0312345678-001' not in json.dumps(cpv99_j))

        # S-100: Semicolon CSV sanitize/XLSX dialect preservation (dedupe_remove) + summary trailing signature skip
        semi_raw = (
            '\ufeffMa;Ten;Note\r\n'
            'K1;Nguyen An;=cmd|calc\r\n'
            'K2;Nguyen An;=cmd|calc\r\n'
            'K3;Tran Binh;OK\r\n'
        ).encode('utf-8')
        f100 = client.post('/api/files/upload', files={'file': ('semi100.csv', semi_raw, 'text/csv')}).json()['id']
        dp100_resp = client.post('/api/jobs/dedupe-remove/preview', json={
            'source_file_id': f100, 'key': 'Ten', 'keep': {'G001': {'rows': [2, 3], 'keep': 2}},
        })
        assert dp100_resp.status_code == 200, dp100_resp.text
        dp100 = dp100_resp.json()
        dx100 = client.post('/api/jobs/execute', json={'run_id': dp100['run_id'], 'approval_token': dp100['approval_token']})
        dl100_csv = client.get(f"/api/runs/{dp100['run_id']}/download").content.decode('utf-8-sig')
        dl100_rows = list(csv.reader(io.StringIO(dl100_csv)))
        semi_san_direct = excel_app.sanitize_split_csv_bytes(semi_raw).decode('utf-8-sig')
        semi_san_rows = list(csv.reader(io.StringIO(semi_san_direct), delimiter=';'))
        dl100_xlsx = client.get(f"/api/runs/{dp100['run_id']}/download?format=xlsx").content
        import openpyxl as _oxl100
        wb100 = _oxl100.load_workbook(io.BytesIO(dl100_xlsx), data_only=False)
        ws100 = wb100.active
        f100_foot = _csv_bytes([
            ['Stt', 'Khoa', 'Tien'], ['1', 'IT', '100'], ['2', 'IT', '200'], ['Người lập biểu', '', ''],
        ])
        id100_foot = client.post('/api/files/upload', files={'file': ('foot100.csv', f100_foot, 'text/csv')}).json()['id']
        pv100_f = client.post('/api/jobs/preview', json={
            'source_file_id': id100_foot, 'plan': {'action': 'summary', 'key': 'Khoa', 'value': 'Tien', 'agg': 'sum'},
        })
        ok('S-100 semicolon CSV download & XLSX preserve delimiter while neutralizing cells + summary skips signature footer',
           dx100.status_code == 200
           and len(dl100_rows) == 3 and len(dl100_rows[1]) == 3 and dl100_rows[1][2] == "'=cmd|calc"
           and len(semi_san_rows) == 4 and len(semi_san_rows[1]) == 3 and semi_san_rows[1][2] == "'=cmd|calc"
           and ws100.max_column == 3 and ws100.cell(2, 3).data_type == 's' and ws100.cell(2, 3).value == '=cmd|calc'
           and pv100_f.status_code == 200 and pv100_f.json()['stats']['independent_total'] == '300')

        # S-101: v3.1 chunked upload limit guard returns 413/400 with zero partial files left on disk
        orig_max_up = local_server.MAX_UPLOAD_BYTES
        orig_chunk_up = local_server.UPLOAD_CHUNK_BYTES
        user_up_dir_101 = data_dir / 'uploads' / '1'
        before_up_101 = set(user_up_dir_101.iterdir()) if user_up_dir_101.is_dir() else set()
        try:
            local_server.MAX_UPLOAD_BYTES = 1024
            local_server.UPLOAD_CHUNK_BYTES = 256
            big_csv_101 = b'A,B\n' + (b'1234567890,abcdefghij\n' * 120)
            r_big_101 = client.post('/api/files/upload', files={'file': ('oversize.csv', big_csv_101, 'text/csv')})
            r_empty_101 = client.post('/api/files/upload', files={'file': ('empty.csv', b'', 'text/csv')})
        finally:
            local_server.MAX_UPLOAD_BYTES = orig_max_up
            local_server.UPLOAD_CHUNK_BYTES = orig_chunk_up
        after_up_101 = set(user_up_dir_101.iterdir()) if user_up_dir_101.is_dir() else set()
        ok('S-101 chunked upload enforces MAX_UPLOAD_BYTES (413) & empty (400) with zero partial files left',
           r_big_101.status_code == 413 and r_empty_101.status_code == 400
           and after_up_101 == before_up_101)

        # S-102: v3.1 disk-streamed ZIP download cleans temp dlzip-*.zip after response + UI chaining/batch-lookup guards
        tmp_dir_102 = data_dir / 'tmp'
        dl_zip_102 = client.get(f"/api/runs/{bpv_sum_j['run_id']}/download")
        leftover_dlzips = list(tmp_dir_102.glob('dlzip-*.zip'))
        with zipfile.ZipFile(io.BytesIO(dl_zip_102.content)) as zf_102:
            znames_102 = zf_102.namelist()
        ok('S-102 streamed ZIP download serves valid archive, cleans temp dlzip-*.zip & UI fixes present',
           dl_zip_102.status_code == 200
           and 'application/zip' in dl_zip_102.headers.get('content-type', '')
           and 'batch_summary.json' in znames_102
           and not leftover_dlzips
           and "onSheetOrHeaderChange('src')" in ui_97
           and "action === 'verify' || action === 'lookup'" in ui_97)

    excel_app.WORK = orig_work
    print(f'\nAll {len(CHECKS)} local-server checks passed.')


if __name__ == '__main__':
    run()
