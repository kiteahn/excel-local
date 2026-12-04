"""Integration & security tests for local_server.py (FastAPI + SQLite + Auth)."""
import json
import sqlite3
import sys
import tempfile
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

    excel_app.WORK = orig_work
    print(f'\nAll {len(CHECKS)} local-server checks passed.')


if __name__ == '__main__':
    run()
