"""Headless end-to-end real-data acceptance suite for local_server.py.

Exercises all 21 real/representative workbooks and CSVs in examples/ (12 root
edge-case files + 9 multi-row office workbooks in examples/real_like/) and all
52 CURATED office prompts from test_real_like_plans.py through the FastAPI
workspace server with zero Excel COM invocations and strict examples/ byte
immutability.
"""
import io
import json
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import app as excel_app  # noqa: E402
import local_server  # noqa: E402
import test_real_like_plans as q4  # noqa: E402

if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError):
        pass

CHECKS: list[str] = []


def ok(name: str, cond: bool, detail: str = '') -> None:
    assert cond, f'FAIL: {name}' + (f' :: {detail}' if detail else '')
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def _examples_hashes(examples_dir: Path) -> dict[str, str]:
    files = sorted(
        p for p in examples_dir.rglob('*')
        if p.is_file() and p.suffix.lower() in ('.xlsx', '.csv')
    )
    return {p.relative_to(examples_dir).as_posix(): excel_app.file_hash(p) for p in files}


def _plan_tuple(plan: dict | None) -> tuple[str, ...] | None:
    if plan is None:
        return None
    return tuple(plan.get(k) or '' for k in ('action', 'key', 'value', 'ref_key', 'ref_value'))


def run() -> None:
    examples_dir = ROOT / 'examples'
    hashes_before = _examples_hashes(examples_dir)
    assert len(hashes_before) == 21, f'Expected 21 files in examples/, got {len(hashes_before)}'

    work_dir = ROOT / '.work'
    work_dir.mkdir(exist_ok=True)
    orig_work = excel_app.WORK
    orig_bridge = excel_app.bridge

    def _forbid_com_bridge(*_args, **_kwargs):
        raise AssertionError('Excel COM bridge must never be called in headless real-data tests')

    excel_app.bridge = _forbid_com_bridge
    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix='realdata-srv-', dir=work_dir) as td:
            data_dir = Path(td) / 'srv'
            srv = local_server.create_app(data_dir)
            with TestClient(srv) as client:
                reg = client.post('/api/auth/register', json={
                    'username': 'realdata_tester',
                    'password': 'RealDataPassword123!',
                })
                assert reg.status_code == 200, reg.text

                # 1. Upload & sample all 21 datasets in examples/ (strict by default; ?auto_heal=true for 03_merged)
                uploaded: dict[str, dict] = {}
                for rel in hashes_before:
                    path = examples_dir / rel
                    with open(path, 'rb') as fh:
                        raw = fh.read()
                    resp = client.post('/api/files/upload', files={'file': (path.name, raw, 'application/octet-stream')})
                    if rel == '03_nhan_su_tien_luong_o_gop.xlsx':
                        ok('RD-01 merged header .xlsx rejected by default without auto_heal', resp.status_code == 400)
                        resp = client.post(
                            '/api/files/upload?auto_heal=true',
                            files={'file': (path.name, raw, 'application/octet-stream')},
                        )
                        assert resp.status_code == 200, (rel, resp.text)
                        info = resp.json()
                        assert info['auto_heal'] is True and 'Họ và tên_phụ' in info['headers']
                    else:
                        assert resp.status_code == 200, (rel, resp.text)
                        info = resp.json()
                    samp = client.get(f"/api/files/{info['id']}/sample?limit=5")
                    assert samp.status_code == 200, (rel, samp.text)
                    assert samp.json()['headers'] == info['headers']
                    uploaded[rel] = info

                ok('RD-02 all 21 real datasets uploaded and sampled headlessly (0 COM)',
                   len(uploaded) == 21
                   and uploaded['01_hoc_phi_co_banner.xlsx']['header_row'] == 5
                   and uploaded['07_danh_sach_lop_can_su_co_banner.xlsx']['header_row'] == 6
                   and uploaded['real_like/bang_luong.xlsx']['header_row'] == 3
                   and uploaded['real_like/diem_danh.xlsx']['header_row'] == 3
                   and uploaded['real_like/don_hang.xlsx']['header_row'] == 3
                   and uploaded['real_like/kho_hang.xlsx']['header_row'] == 3
                   and uploaded['real_like/sinh_vien.xlsx']['header_row'] == 4
                   and uploaded['real_like/so_quy.xlsx']['header_row'] == 3)

                def run_flow(src_rel: str, plan: dict, ref_rel: str | None = None,
                             prompt: str = '', fetch_pdf: bool = False) -> tuple[int, dict, dict]:
                    src_id = uploaded[src_rel]['id']
                    ref_id = uploaded[ref_rel]['id'] if ref_rel else None
                    pv = client.post('/api/jobs/preview', json={
                        'source_file_id': src_id, 'ref_file_id': ref_id,
                        'plan': plan, 'prompt': prompt,
                    })
                    assert pv.status_code == 200, (src_rel, plan, pv.text)
                    pv_j = pv.json()
                    ex = client.post('/api/jobs/execute', json={
                        'run_id': pv_j['run_id'], 'approval_token': pv_j['approval_token'],
                    })
                    assert ex.status_code == 200, (src_rel, plan, ex.text)
                    det = client.get(f"/api/runs/{pv_j['run_id']}").json()
                    assert det['status'] == 'completed' and det.get('output_preview'), (src_rel, det)
                    dl = client.get(f"/api/runs/{pv_j['run_id']}/download")
                    assert dl.status_code == 200 and len(dl.content) > 0
                    if fetch_pdf:
                        pdf = client.get(f"/api/runs/{pv_j['run_id']}/report.pdf")
                        assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF-')
                    return pv_j['run_id'], pv_j, det

                # 2. Root tricky datasets E2E (Scenarios 1-10)
                # S1: Banner lookup
                p1 = client.post('/api/ai/propose', json={
                    'source_file_id': uploaded['01_hoc_phi_co_banner.xlsx']['id'],
                    'ref_file_id': uploaded['01_danh_muc_sinh_vien.xlsx']['id'],
                    'prompt': 'Đối chiếu Mã sinh viên lấy Khoa chuyên ngành',
                })
                assert p1.status_code == 200 and p1.json()['plan']['action'] == 'lookup', p1.text
                _, pv1, det1 = run_flow(
                    '01_hoc_phi_co_banner.xlsx', p1.json()['plan'],
                    ref_rel='01_danh_muc_sinh_vien.xlsx',
                    prompt='Đối chiếu Mã sinh viên lấy Khoa chuyên ngành',
                    fetch_pdf=True,
                )
                ok('RD-03 banner lookup (01_hoc_phi + 01_danh_muc)',
                   pv1['stats']['matched'] == 7 and pv1['stats']['missing'] == 0
                   and det1['report']['preservation']['unchanged'] is True)

                # S2: Accounting negative numbers in parens & trailing minus
                p2 = client.post('/api/ai/propose', json={
                    'source_file_id': uploaded['02_ke_toan_chi_phi_ngan_sach.xlsx']['id'],
                    'prompt': 'Tính tổng Số tiền theo Phòng ban phát sinh',
                })
                assert p2.status_code == 200 and p2.json()['plan']['action'] == 'summary', p2.text
                _, pv2, det2 = run_flow(
                    '02_ke_toan_chi_phi_ngan_sach.xlsx', p2.json()['plan'],
                    prompt='Tính tổng Số tiền theo Phòng ban phát sinh',
                    fetch_pdf=True,
                )
                ok('RD-04 accounting parens/trailing-minus summary (02_ke_toan)',
                   pv2['stats']['groups'] == 4 and float(pv2['stats']['independent_total']) > 0
                   and det2['report']['preservation']['unchanged'] is True)

                # S3: Auto-healed merged headers clean
                p3 = client.post('/api/ai/propose', json={
                    'source_file_id': uploaded['03_nhan_su_tien_luong_o_gop.xlsx']['id'],
                    'prompt': 'Làm sạch khoảng trắng cột Ghi chú hồ sơ',
                })
                assert p3.status_code == 200 and p3.json()['plan']['action'] == 'clean', p3.text
                _, _, det3 = run_flow(
                    '03_nhan_su_tien_luong_o_gop.xlsx', p3.json()['plan'],
                    prompt='Làm sạch khoảng trắng cột Ghi chú hồ sơ',
                    fetch_pdf=True,
                )
                ok('RD-05 merged-header clean (03_nhan_su)',
                   det3['stats']['changed_cells'] > 0
                   and det3['report']['preservation']['unchanged'] is True)

                # S4: Admissions duplicate/blank/wildcard lookup anomalies (also guards empty inlineStr ThiSinh!A5)
                p4 = {'action': 'lookup', 'key': 'Mã hồ sơ', 'value': '', 'ref_key': 'Mã hồ sơ', 'ref_value': 'Ngành trúng tuyển'}
                _, pv4, det4 = run_flow(
                    '04_tuyen_sinh_khoa_trung_ngoai_le.xlsx', p4,
                    ref_rel='04_danh_muc_diem_chuan.xlsx',
                    prompt='đối chiếu tuyển sinh ngoại lệ',
                )
                import openpyxl as _opx
                wb_ws_a, wb_ws_b = _opx.Workbook(), _opx.Workbook()
                wb_ws_a.active['A1'] = ' '
                wb_ws_b.active['A1'] = ''
                p_ws_a, p_ws_b = Path(td) / 'ws_space.xlsx', Path(td) / 'ws_empty.xlsx'
                wb_ws_a.save(p_ws_a)
                wb_ws_b.save(p_ws_b)
                wb_ws_a.close()
                wb_ws_b.close()
                ok('RD-06 admissions duplicate/blank/missing flags & preserve_check inlineStr empty vs whitespace',
                   pv4['stats']['duplicate'] >= 1
                   and pv4['stats']['blank_keys'] >= 1
                   and pv4['stats']['missing'] >= 1
                   and det4['report']['preservation']['unchanged'] is True
                   and excel_app.preserve_check(p_ws_a, p_ws_b)['unchanged'] is False)

                # S5: CSV UTF-8 BOM + semicolon summary + split ZIP + dedupe ?format=xlsx
                p5 = client.post('/api/ai/propose', json={
                    'source_file_id': uploaded['05_kho_hang_xuat_ban.csv']['id'],
                    'prompt': 'Tính tổng Số lượng theo từng Kho xuất',
                })
                assert p5.status_code == 200 and p5.json()['plan']['action'] == 'summary', p5.text
                _, pv5, _ = run_flow('05_kho_hang_xuat_ban.csv', p5.json()['plan'], prompt='summary csv kho')
                r5_split, _, _ = run_flow(
                    '05_kho_hang_xuat_ban.csv',
                    {'action': 'split', 'key': 'Kho xuất', 'selected_columns': ''},
                    prompt='split csv kho',
                )
                r5_zip = client.get(f'/api/runs/{r5_split}/download')
                r5_dedupe, _, _ = run_flow(
                    '05_kho_hang_xuat_ban.csv',
                    {'action': 'dedupe', 'key': 'Tên hàng hóa', 'selected_columns': 'Kho xuất'},
                    prompt='dedupe csv kho',
                )
                r5_xlsx = client.get(f'/api/runs/{r5_dedupe}/download?format=xlsx')
                ok('RD-07 semicolon UTF-8 BOM CSV summary/split-ZIP/dedupe-XLSX (05_kho_hang)',
                   pv5['stats']['groups'] == 3 and float(pv5['stats']['independent_total']) == 142.0
                   and r5_zip.status_code == 200 and r5_zip.content[:2] == b'PK'
                   and r5_xlsx.status_code == 200 and r5_xlsx.content[:2] == b'PK')

                # S6: Vietnamese decimal comma workbook summary
                p6 = client.post('/api/ai/propose', json={
                    'source_file_id': uploaded['06_bang_diem_hoc_ky_phay_thap_phan.xlsx']['id'],
                    'prompt': 'Cộng Điểm trung bình theo Lớp học phần',
                })
                assert p6.status_code == 200 and p6.json()['plan']['action'] == 'summary', p6.text
                _, pv6, det6 = run_flow('06_bang_diem_hoc_ky_phay_thap_phan.xlsx', p6.json()['plan'], prompt='diem vn comma')
                ok('RD-08 VN decimal comma summary (06_bang_diem)',
                   pv6['stats']['groups'] == 3 and det6['report']['preservation']['unchanged'] is True)

                # S7: Class officers banner filter
                p7 = client.post('/api/ai/propose', json={
                    'source_file_id': uploaded['07_danh_sach_lop_can_su_co_banner.xlsx']['id'],
                    'prompt': 'Lọc danh sách ban cán sự',
                })
                assert p7.status_code == 200 and p7.json()['plan']['action'] == 'filter', p7.text
                _, _, det7 = run_flow(
                    '07_danh_sach_lop_can_su_co_banner.xlsx', p7.json()['plan'],
                    prompt='loc ban can su', fetch_pdf=True,
                )
                ok('RD-09 officer banner filter (07_danh_sach_lop_can_su)',
                   det7['stats']['filtered_rows'] == 6 and det7['report']['preservation']['unchanged'] is True)

                # S8: Multi-sheet preservation (ho-so-mau.xlsx) + cross-file verify (kho_hang vs danh_muc_hang)
                _, _, det8a = run_flow(
                    'ho-so-mau.xlsx',
                    {'action': 'lookup', 'key': 'Mã hồ sơ', 'value': '', 'ref_key': 'Mã hồ sơ', 'ref_value': 'Họ tên'},
                    ref_rel='danh-muc-mau.xlsx', prompt='lookup ho so',
                )
                r8_ver, pv8v, det8b = run_flow(
                    'real_like/kho_hang.xlsx',
                    {'action': 'verify', 'key': 'Mã hàng', 'ref_key': 'Mã hàng', 'selected_columns': 'Tên hàng, Nhóm hàng, Đơn giá'},
                    ref_rel='real_like/danh_muc_hang.xlsx', prompt='verify kho hang vs danh muc',
                )
                dl8v_xlsx = client.get(f'/api/runs/{r8_ver}/download?format=xlsx')
                with zipfile.ZipFile(io.BytesIO(dl8v_xlsx.content), 'r') as zv:
                    xml8v = ''.join(zv.read(n).decode('utf-8', errors='ignore') for n in zv.namelist() if n.startswith('xl/worksheets/'))
                ok('RD-10 multi-sheet preservation (ho-so-mau) & real catalog verify (?format=xlsx <f>-free)',
                   det8a['report']['preservation']['original_sheets'] == 2
                   and det8a['report']['preservation']['unchanged'] is True
                   and pv8v['stats']['source_rows'] == 101
                   and det8b['report']['source_unchanged'] is True
                   and '<f>' not in xml8v)

                # S9: Scan safely handles loi-cong-thuc-mau (stale cached <v>0</v> without COM) & catches #N/A in so_quy.xlsx
                _, pv9, _ = run_flow(
                    'loi-cong-thuc-mau.xlsx',
                    {'action': 'scan', 'key': '', 'selected_columns': 'Gia_tri'},
                    prompt='scan loi cong thuc cached',
                )
                r9_sq, pv9_sq, _ = run_flow(
                    'real_like/so_quy.xlsx',
                    {'action': 'scan', 'key': 'Số phiếu', 'selected_columns': 'Thu, Chi, Số dư'},
                    prompt='scan so quy #N/A', fetch_pdf=True,
                )
                dl9_csv = client.get(f'/api/runs/{r9_sq}/download')
                dl9_xlsx = client.get(f'/api/runs/{r9_sq}/download?format=xlsx')
                ok('RD-11 scan handles cached formula workbook safely & catches real #N/A in so_quy',
                   pv9['stats']['source_rows'] == 1 and pv9['stats']['error_cells'] == 0
                   and uploaded['loi-cong-thuc-mau.xlsx']['formula_cells'] == 1
                   and uploaded['05_kho_hang_xuat_ban.csv']['formula_cells'] == 0
                   and pv9_sq['stats']['error_cells'] == 1
                   and pv9_sq['stats']['issues_total'] == 42
                   and '#N/A' in dl9_csv.content.decode('utf-8-sig')
                   and dl9_xlsx.status_code == 200 and dl9_xlsx.content[:2] == b'PK')

                # S10: Batch scan across compatible + incompatible files verifies fault isolation + ZIP
                b_pv = client.post('/api/jobs/batch/preview', json={
                    'action': 'scan',
                    'file_ids': [
                        uploaded['real_like/kho_hang.xlsx']['id'],
                        uploaded['02_ke_toan_chi_phi_ngan_sach.xlsx']['id'],
                        uploaded['real_like/danh_muc_hang.xlsx']['id'],
                    ],
                    'plan': {'action': 'scan', 'key': 'Mã hàng', 'selected_columns': 'Tên hàng, Đơn giá'},
                    'prompt': 'batch scan real workbooks',
                })
                assert b_pv.status_code == 200, b_pv.text
                b_ex = client.post('/api/jobs/execute', json={
                    'run_id': b_pv.json()['run_id'],
                    'approval_token': b_pv.json()['approval_token'],
                })
                assert b_ex.status_code == 200, b_ex.text
                b_zip = client.get(f"/api/runs/{b_pv.json()['run_id']}/download")
                with zipfile.ZipFile(io.BytesIO(b_zip.content), 'r') as zb:
                    b_sum = json.loads(zb.read('batch_summary.json').decode('utf-8'))
                ok('RD-12 batch scan isolates mismatched schema file (2 ok, 1 failed) & returns valid ZIP',
                   b_ex.json()['stats'] == {'files_processed': 3, 'succeeded': 2, 'failed': 1}
                   and b_zip.content[:2] == b'PK'
                   and b_sum['succeeded'] == 2 and b_sum['failed'] == 1)

                # 3. Execute all 52 CURATED prompts from test_real_like_plans.py end-to-end through local_server
                rl_map = {k: f'real_like/{v}' for k, v in q4.FILES.items()}
                plan_mismatches = []
                exec_failures = []
                curated_executed = 0
                curated_refused = 0
                leading_zero_verified = False

                for case in q4.CURATED:
                    cid, src_k, ref_k, prompt, expected = case[:5]
                    src_rel = rl_map[src_k]
                    ref_rel = rl_map[ref_k] if ref_k else None
                    pr = client.post('/api/ai/propose', json={
                        'source_file_id': uploaded[src_rel]['id'],
                        'ref_file_id': uploaded[ref_rel]['id'] if ref_rel else None,
                        'prompt': prompt,
                    })
                    if pr.status_code != 200:
                        exec_failures.append((cid, 'propose', pr.status_code, pr.text))
                        continue
                    plan = pr.json()['plan']
                    got = _plan_tuple(plan)
                    if got != expected:
                        plan_mismatches.append((cid, expected, got, prompt))
                        continue
                    pv = client.post('/api/jobs/preview', json={
                        'source_file_id': uploaded[src_rel]['id'],
                        'ref_file_id': uploaded[ref_rel]['id'] if ref_rel else None,
                        'plan': plan,
                        'prompt': prompt,
                    })
                    if pv.status_code != 200:
                        exp_ref = q4.EXPECTED_REFUSALS.get(cid)
                        if exp_ref and exp_ref in pv.text:
                            curated_refused += 1
                            continue
                        exec_failures.append((cid, 'preview', pv.status_code, pv.text))
                        continue
                    pv_j = pv.json()
                    ex = client.post('/api/jobs/execute', json={
                        'run_id': pv_j['run_id'],
                        'approval_token': pv_j['approval_token'],
                    })
                    if ex.status_code != 200:
                        exp_ref = q4.EXPECTED_REFUSALS.get(cid)
                        if exp_ref and exp_ref in ex.text:
                            curated_refused += 1
                            continue
                        exec_failures.append((cid, 'execute', ex.status_code, ex.text))
                        continue
                    det = client.get(f"/api/runs/{pv_j['run_id']}").json()
                    dl = client.get(f"/api/runs/{pv_j['run_id']}/download")
                    rep = det.get('report') or {}
                    if (det.get('status') != 'completed'
                            or not det.get('output_preview')
                            or not (rep.get('preservation') or {}).get('unchanged')
                            or int(rep.get('saved_cell_checks') or 0) <= 0
                            or dl.status_code != 200 or dl.content[:2] != b'PK'):
                        exec_failures.append((cid, 'artifacts', det.get('status'), dl.status_code))
                        continue
                    if cid == 'C17':
                        flat_prev = ' '.join(str(c) for row in det['output_preview'] for c in row)
                        leading_zero_verified = 'NV0001' in flat_prev
                    curated_executed += 1

                ok('RD-13 all 52 CURATED real-like plans match 100% (incl. C23/C47) via /api/ai/propose',
                   len(plan_mismatches) == 0,
                   f'mismatches={plan_mismatches}')
                ok('RD-14 all 52 CURATED workflows execute E2E (51 completed, C40 #N/A refused as expected, NV0001 kept)',
                   len(exec_failures) == 0
                   and curated_executed == 51
                   and curated_refused == 1
                   and leading_zero_verified,
                   f'exec={curated_executed}, refused={curated_refused}, fails={exec_failures}')

            conn = sqlite3.connect(data_dir / 'excel_server.db')
            try:
                runs_done = conn.execute("SELECT COUNT(*) FROM run_history WHERE status = 'completed'").fetchone()[0]
            finally:
                conn.close()
            ok('RD-15 SQLite recorded all completed real-data runs cleanly', runs_done >= 60, f'runs_done={runs_done}')

            kho_real = examples_dir / 'real_like' / 'kho_hang.xlsx'
            raw_kho_real = kho_real.read_bytes()
            k1 = client.post('/api/files/upload', files={'file': ('kho_t1.xlsx', raw_kho_real, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}).json()['id']
            k2 = client.post('/api/files/upload', files={'file': ('kho_t2.xlsx', raw_kho_real, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}).json()['id']
            kpv = client.post('/api/jobs/merge/preview', json={'file_ids': [k1, k2], 'include_source_col': True})
            kpv_j = kpv.json()
            kex = client.post('/api/jobs/execute', json={'run_id': kpv_j['run_id'], 'approval_token': kpv_j['approval_token']})
            kprom = client.post(f"/api/runs/{kpv_j['run_id']}/promote-to-file")
            ok('RD-17 real-like multi-XLSX kho_hang merge (202 rows + Nguon_tep) & promote to file work end-to-end',
               kpv.status_code == 200 and kpv_j['stats']['total_rows'] == 202
               and kpv_j['preview']['schema'][-1] == 'Nguon_tep'
               and kex.status_code == 200
               and kprom.status_code == 200 and kprom.json()['row_count'] == 202)

        hashes_after = _examples_hashes(examples_dir)
        ok('RD-16 examples/ 21 source files remain 100% byte-identical (SHA-256)',
           hashes_before == hashes_after)
    finally:
        excel_app.bridge = orig_bridge
        excel_app.WORK = orig_work

    elapsed = round(time.perf_counter() - started, 2)
    summary = {
        'passed': len(CHECKS),
        'files_tested': 21,
        'curated_plans_matched': 52,
        'curated_executed': 51,
        'curated_refused_expected': 1,
        'seconds': elapsed,
    }
    print(f'\nAll {len(CHECKS)} headless real-data checks passed in {elapsed}s.')
    print(json.dumps(summary))


if __name__ == '__main__':
    run()
