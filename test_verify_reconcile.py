"""Verify/reconcile operation (action='verify'), added 2026-11-10.

Read-only check: every source row is matched to the reference file by key
and the chosen columns are compared cell by cell. Covers the pure core
(run_verify), plan validation, the preview/token flow and a full CSV
end-to-end run (CSV in/out needs no Excel, so it runs on Linux too).
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import csv
import hashlib
import io
import json
import tempfile
from pathlib import Path

import app
import ai_client

CHECKS = []

def ok(name, cond):
    assert cond, name
    CHECKS.append(name); print(f'  [PASS] {name}')

def snapshot(headers, rows, sheet='S1'):
    return {'headers': list(headers), 'data': [list(r) for r in rows],
            'metadata': {'sheets': {sheet: {'formats': {}}}}, 'sheet': sheet,
            'header_row': 1, 'column_offset': 0, 'hash': 'h-' + sheet, 'path': 'x.xlsx'}

def base_plan(**over):
    plan = {'action': 'verify', 'key': 'Mã SV', 'value': '', 'ref_key': 'Mã SV',
            'ref_value': '', 'message': '', 'selected_columns': 'Họ tên, Điểm'}
    plan.update(over)
    return plan

def run():
    src = snapshot(['Mã SV', 'Họ tên', 'Điểm'], [
        ['SV01', 'Nguyễn Văn An', 8],
        ['SV02', 'Trần Thị Bình', '500.000'],
        ['SV03', 'Lê Văn Cường', 7],
        ['SV04', 'Phạm Thị Dung', 9],
        ['', 'Không Khóa', 5],
        ['SV06', 'Đỗ Văn Em', 6],
    ], sheet='Goc')
    ref = snapshot(['Mã SV', 'Họ tên', 'Điểm'], [
        ['SV01', 'nguyễn văn an', 8.0],
        ['SV02', 'Trần Thị Bình', 500000],
        ['SV03', 'Lê Văn Cường', 7.5],
        ['SV06', 'Đỗ Văn Em', 6],
        ['SV06', 'Đỗ Văn Em (bản 2)', 6],
        ['SV99', 'Chỉ Có Ở Đối Chiếu', 1],
    ], sheet='DoiChieu')

    res = app.run_verify(src, ref, base_plan())
    s = res['summary']
    ok('V-01 dong khop: SV01 (hoa/thuong + 8 vs 8.0) va SV02 (500.000 vs 500000)',
       s['matched_rows'] == 2)
    ok('V-02 dong lech: SV03 diem 7 vs 7.5', s['mismatch_rows'] == 1 and s['cells_mismatch'] == 1)
    ok('V-03 thieu trong doi chieu: SV04', s['missing_rows'] == 1)
    ok('V-04 khoa trung phia doi chieu: SV06', s['duplicate_ref_rows'] == 1 and s['reference_duplicate_keys'] == 1)
    ok('V-05 khoa trong o nguon', s['blank_key_rows'] == 1)
    ok('V-06 khoa chi co o doi chieu: SV99', s['extra_ref_rows'] == 1 and res['extra_ref_keys'] == ['sv99'])
    statuses = {(i['key'], i['status']) for i in res['issues']}
    ok('V-07 issues co du cac loai trang thai',
       ('SV03', 'Lệch') in statuses and ('SV04', 'Không có trong file đối chiếu') in statuses
       and ('SV06', 'Khóa trùng trong file đối chiếu') in statuses)
    lech = next(i for i in res['issues'] if i['status'] == 'Lệch')
    ok('V-08 issue lech ghi ro hai gia tri va so dong Excel',
       lech['column'] == 'Điểm' and lech['source_value'] == '7' and lech['reference_value'] == '7.5' and lech['row'] == 4)

    # validate_plan: happy path + hard errors
    plan = app.validate_plan(base_plan(), src, ref)
    ok('V-09 validate giu nguyen cot so', plan['selected_columns'] == 'Họ tên, Điểm')
    try:
        app.validate_plan(base_plan(selected_columns='Họ tên, Cột Không Có'), src, ref)
        ok('V-10 cot khong ton tai bi chan', False)
    except ValueError:
        ok('V-10 cot khong ton tai bi chan', True)
    try:
        app.validate_plan(base_plan(), src, None)
        ok('V-11 thieu file doi chieu bi chan', False)
    except ValueError:
        ok('V-11 thieu file doi chieu bi chan', True)
    clar = app.validate_plan(base_plan(selected_columns=''), src, ref, allow_clarify=True)
    ok('V-12 chua chon cot -> clarify', clar['action'] == 'clarify')

    # Full flow on real CSV files: inspect -> preview -> execute -> CSV report
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        src_csv = td / 'goc.csv'
        ref_csv = td / 'doichieu.csv'
        with open(src_csv, 'w', encoding='utf-8', newline='') as f:
            w = csv.writer(f); w.writerow(['Mã SV', 'Họ tên', 'Điểm'])
            w.writerows([['SV01', 'Nguyễn Văn An', 8], ['SV02', 'Trần Bình', 6]])
        with open(ref_csv, 'w', encoding='utf-8', newline='') as f:
            w = csv.writer(f); w.writerow(['Mã SV', 'Họ tên', 'Điểm'])
            w.writerows([['SV01', 'Nguyễn Văn An', 8], ['SV02', 'Trần Bình', 6.5]])
        s_snap = app.inspect_file(src_csv)
        r_snap = app.inspect_file(ref_csv)
        eplan = app.validate_plan(base_plan(), s_snap, r_snap)
        preview = app.preview_plan(s_snap, r_snap, eplan, output_dir=td / 'out')
        ok('V-13 preview verify: 1 dong khop, 1 dong lech, khong cong thuc',
           preview['stats']['matched_rows'] == 1 and preview['stats']['mismatch_rows'] == 1
           and preview['formula_checks'] == 0 and len(preview['sample_rows']) == 1)
        report = app.execute(s_snap, r_snap, eplan, approval_token=preview['approval_token'], output_dir=td / 'out')
        out_csv = Path(report['output'])
        ok('V-14 execute xuat bao cao CSV + giu nguyen file goc',
           out_csv.exists() and out_csv.suffix == '.csv' and report['source_unchanged'] is True)
        text = out_csv.read_text(encoding='utf-8-sig')
        ok('V-15 bao cao ghi dong lech SV02', 'SV02' in text and 'Lệch' in text)
        try:
            app.execute(s_snap, r_snap, eplan, approval_token='sai-token', output_dir=td / 'out')
            ok('V-16 token sai bi chan', False)
        except ValueError:
            ok('V-16 token sai bi chan', True)

    # AI layer: heuristic inference + sanitize
    inferred = ai_client.infer_smart_plan(
        'Kiểm tra dữ liệu file gốc có đúng với file đối chiếu theo Mã SV không',
        ['Mã SV', 'Họ tên', 'Điểm'], ['Mã SV', 'Họ tên', 'Điểm'])
    ok('V-17 infer nhan dien verify va chon khoa + cot so',
       inferred is not None and inferred['action'] == 'verify' and inferred['key'] == 'Mã SV'
       and 'Họ tên' in inferred['selected_columns'] and 'Điểm' in inferred['selected_columns'])
    no_ref = ai_client.infer_smart_plan(
        'Kiểm chứng dữ liệu có khớp không', ['Mã SV', 'Họ tên'], [])
    ok('V-18 infer verify khong co file doi chieu -> clarify',
       no_ref is not None and no_ref['action'] == 'clarify')
    clean = ai_client.sanitize_plan(
        {'action': 'verify', 'key': 'Mã SV', 'ref_key': 'Mã SV', 'selected_columns': 'Họ tên, Điểm'},
        ['Mã SV', 'Họ tên', 'Điểm'], ['Mã SV', 'Họ tên', 'Điểm'])
    ok('V-19 sanitize giu verify + selected_columns',
       clean['action'] == 'verify' and clean['selected_columns'] == 'Họ tên, Điểm')
    lookup_still = ai_client.infer_smart_plan(
        'Đối chiếu theo Mã SV để lấy Họ tên từ danh mục',
        ['Mã SV', 'Họ tên'], ['Mã SV', 'Họ tên'])
    ok('V-20 prompt doi chieu lay gia tri van la lookup, khong bi verify nuot',
       lookup_still is not None and lookup_still['action'] == 'lookup')

    # Desktop GUI safe-open boundary for verify CSV (synthetic fixtures):
    # opens a sanitized copy under WORK/run-verify-open while leaving the
    # canonical CSV, output_sha256, and Python/Rust parity bytes untouched.
    orig_work = app.WORK
    try:
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            app.WORK = td / 'work'
            app.WORK.mkdir()

            def write_csv_rows(path, rows):
                buf = io.StringIO(newline='')
                csv.writer(buf).writerows(rows)
                path.write_bytes(buf.getvalue().encode('utf-8-sig'))

            syn_src = td / 'syn_src.csv'
            syn_ref = td / 'syn_ref.csv'
            write_csv_rows(syn_src, [
                ['Mã', 'Ghi chú', 'Số tiền'],
                ['SV01', '=1+1', '-5'],
                ['SV02', '@SUM(A1:A2)', '-500.000'],
                ['SV03', '-3+3', '+10'],
                ['SV04', '\t=1+1', '-1.234,56'],
                ['=KEY_INJ', 'ok', '100'],
            ])
            write_csv_rows(syn_ref, [
                ['Mã', 'Ghi chú', 'Số tiền'],
                ['SV01', 'an toan', '-12.5'],
                ['SV02', '+2+2', '-1,250.50'],
                ['SV03', ' =SUM(A1,B1)', '8.5'],
                ['SV04', 'binh thuong', '0.500'],
                ['@EXTRA_KEY', 'ok', '200'],
            ])
            s_snap = app.inspect_file(syn_src)
            r_snap = app.inspect_file(syn_ref)
            vplan = app.validate_plan(
                {'action': 'verify', 'key': 'Mã', 'value': '', 'ref_key': 'Mã',
                 'ref_value': '', 'message': '', 'selected_columns': 'Ghi chú, Số tiền'},
                s_snap, r_snap,
            )
            out_dir = td / 'out'
            pv = app.preview_plan(s_snap, r_snap, vplan, output_dir=out_dir)
            rep = app.execute(s_snap, r_snap, vplan, approval_token=pv['approval_token'], output_dir=out_dir)
            raw_csv = Path(rep['output'])
            raw_before = raw_csv.read_bytes()
            twin = json.loads(raw_csv.with_suffix('.json').read_text(encoding='utf-8'))

            safe_csv = app.resolve_gui_open_path(raw_csv, rep['action'])
            safe_bytes = safe_csv.read_bytes()
            safe_rows = list(csv.reader(io.StringIO(safe_bytes.decode('utf-8-sig'), newline='')))
            raw_rows = list(csv.reader(io.StringIO(raw_csv.read_bytes().decode('utf-8-sig'), newline='')))

            expected_safe_rows = [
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
            ok('V-21 desktop safe-open CSV trung hoa cong thuc va giu so hop le',
               safe_csv != raw_csv and safe_csv.parent == (app.WORK / 'run-verify-open').resolve()
               and safe_bytes.startswith(b'\xef\xbb\xbf')
               and safe_rows == expected_safe_rows)

            ok('V-22 CSV verify goc, hash va JSON twin giu nguyen byte (parity)',
               raw_csv.read_bytes() == raw_before
               and hashlib.sha256(raw_before).hexdigest() == rep['output_sha256'] == twin['output_sha256']
               and raw_rows[1][3] == '=1+1' and raw_rows[5][3] == '-3+3'
               and safe_bytes != raw_before)

            # Reuse idempotency + untouched action passthrough (split) + Windows lock fallback
            reused = app.resolve_gui_open_path(raw_csv, 'verify')
            non_verify = app.resolve_gui_open_path(raw_csv, 'split')
            orig_replace = app.os.replace
            calls = {'n': 0}

            def locked_once(src_p, dst_p):
                calls['n'] += 1
                if calls['n'] == 1:
                    raise PermissionError('simulated Excel lock')
                return orig_replace(src_p, dst_p)

            alt_dir = td / 'locked_dir'
            app.os.replace = locked_once
            try:
                locked_safe = app.safe_verify_csv_for_open(raw_csv, safe_dir=alt_dir)
            finally:
                app.os.replace = orig_replace
            ok('V-23 tai su dung ban an toan, khong dung non-verify, fallback khi Excel khoa file',
               reused == safe_csv and non_verify == raw_csv
               and locked_safe.exists()
               and locked_safe.name != safe_csv.name
               and locked_safe.name.startswith(safe_csv.stem + '_')
               and locked_safe.read_bytes() == safe_bytes
               and not list(alt_dir.glob('*.tmp')))

            # App.open_result wiring without Tk display or Excel
            had_sf = hasattr(app.os, 'startfile')
            orig_sf = getattr(app.os, 'startfile', None)
            opened = []
            app.os.startfile = lambda p: opened.append(str(p))

            class _StubMB:
                errors = []
                infos = []
                @classmethod
                def showerror(cls, title, msg): cls.errors.append((title, msg))
                @classmethod
                def showinfo(cls, title, msg): cls.infos.append((title, msg))

            try:
                AppCls = app._build_app_class(None, None, None, _StubMB)
                inst = object.__new__(AppCls)
                inst.last_output = str(raw_csv)
                inst.last_action = rep['action']
                inst.open_result()
                inst.last_action = 'split'
                inst.open_result()
            finally:
                if had_sf:
                    app.os.startfile = orig_sf
                elif hasattr(app.os, 'startfile'):
                    delattr(app.os, 'startfile')
            ok('V-24 App.open_result mo ban an toan cho verify va mo truc tiep cho non-verify',
               len(opened) == 2 and Path(opened[0]) == safe_csv and Path(opened[1]) == raw_csv
               and not _StubMB.errors and raw_csv.read_bytes() == raw_before)

            ok('V-25 app.py giu nguyen stdlib-only (khong import local_server/fastapi)',
               'local_server' not in sys.modules and 'fastapi' not in sys.modules)

            # Two verify CSVs in different folders with the SAME basename must
            # not collide or overwrite each other's safe-open copy.
            dir_a = td / 'folder_a'
            dir_b = td / 'folder_b'
            dir_a.mkdir()
            dir_b.mkdir()
            same_a = dir_a / 'same_verify.csv'
            same_b = dir_b / 'same_verify.csv'
            write_csv_rows(same_a, [
                ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
                ['2', 'A01', 'Ghi chú', '=1+1', '-5', 'Lệch'],
            ])
            write_csv_rows(same_b, [
                ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
                ['2', 'B02', 'Ghi chú', '-3+3', '-500.000', 'Lệch'],
            ])
            hash_a_before = app.file_hash(same_a)
            hash_b_before = app.file_hash(same_b)
            safe_a = app.safe_verify_csv_for_open(same_a)
            safe_a_bytes = safe_a.read_bytes()
            safe_b = app.safe_verify_csv_for_open(same_b)
            safe_a_reused = app.safe_verify_csv_for_open(dir_a / '.' / 'same_verify.csv')
            rows_a = list(csv.reader(io.StringIO(safe_a.read_bytes().decode('utf-8-sig'), newline='')))
            rows_b = list(csv.reader(io.StringIO(safe_b.read_bytes().decode('utf-8-sig'), newline='')))
            ok('V-26 hai CSV verify khac thu muc cung ten khong ghi de ban an toan cua nhau',
               safe_a != safe_b
               and safe_a_reused == safe_a
               and safe_a.read_bytes() == safe_a_bytes
               and rows_a[1] == ['2', 'A01', 'Ghi chú', "'=1+1", '-5', 'Lệch']
               and rows_b[1] == ['2', 'B02', 'Ghi chú', "'-3+3", '-500.000', 'Lệch']
               and app.file_hash(same_a) == hash_a_before
               and app.file_hash(same_b) == hash_b_before)
    finally:
        app.WORK = orig_work

    print(f'\nAll {len(CHECKS)} verify checks passed.')

if __name__ == '__main__':
    run()
