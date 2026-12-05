"""F4 data health scan acceptance tests (spec: docs/feature_f4_scan_spec.md).

Covers run_scan counts for all five issue types, key normalization,
the issue cap, validate_plan's scan branch, sanitize resolution, the
infer heuristic (including NOT stealing verify/clean prompts), and a
full preview -> execute round trip on CSV (scan needs no Excel
bridge): wrong token rejected, right token publishes CSV + JSON
reports, and the source file stays byte-identical.

Run: python3 -X utf8 test_scan.py
"""
import csv
import hashlib
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_client  # noqa: E402
import app  # noqa: E402

PASS = 0


def ok(name, cond):
    global PASS
    assert cond, f'FAIL: {name}'
    PASS += 1
    print(f'PASS {name}')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


ROWS = (
    'Mã,Tên,Điểm,Ghi chú\n'
    'SV01,An,8,ok\n'
    'sv01 ,Bình,,x\n'          # duplicate key after normalize + blank Điểm
    'SV02,Chi,#DIV/0!,lỗi\n'   # error literal in Điểm
    ',Dũng,7,thiếu mã\n'       # blank key
    'SV03,  Hà  ,9, trắng\n'   # whitespace dirt in Tên
    'SV04,Khánh,10,ok\n'
)


def build(base):
    src = base / 'scan_src.csv'
    src.write_text(ROWS, encoding='utf-8')
    return src, app.inspect_file(src)


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    src, snap = build(base)

    print('--- run_scan counts ---')
    plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên, Điểm'}
    out = app.run_scan(snap, plan)
    s = out['summary']
    ok('S-01 duplicate group counted once (SV01/sv01 normalized)', s['duplicate_groups'] == 1)
    ok('S-02 duplicate rows counted', s['duplicate_rows'] == 1)
    ok('S-03 blank key rows counted', s['blank_key_rows'] == 1)
    ok('S-04 blank cells counted (Điểm row 2)', s['blank_cells'] == 1)
    ok('S-05 error literal cells counted (#DIV/0!)', s['error_cells'] == 1)
    ok('S-06 whitespace cells counted (  Hà  )', s['whitespace_cells'] == 1)
    ok('S-07 issues_total sums every type', s['issues_total'] == 5)
    ok('S-08 no truncation under the cap', s['issues_truncated'] is False and len(out['issues']) == 5)
    ok('S-09 issue rows are real Excel rows (header 1 -> first data row 2)',
       all(i['row'] >= 2 for i in out['issues']) and any(i['row'] == 3 and i['type'] == 'Khóa trùng' for i in out['issues']))

    print('--- run_scan without a key column ---')
    out2 = app.run_scan(snap, {'action': 'scan', 'key': '', 'selected_columns': 'Điểm'})
    ok('S-10 keyless scan skips key checks', out2['summary']['duplicate_groups'] == 0 and out2['summary']['blank_key_rows'] == 0)
    ok('S-11 keyless scan still checks cells', out2['summary']['blank_cells'] == 1 and out2['summary']['error_cells'] == 1)

    print('--- issue cap ---')
    big_rows = ['Mã,Tên'] + [f'SV{i%3:02d},' for i in range(6000)]
    big = base / 'big.csv'
    big.write_text('\n'.join(big_rows) + '\n', encoding='utf-8')
    bsnap = app.inspect_file(big)
    bout = app.run_scan(bsnap, {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên'})
    ok('S-12 stored issues capped at 5000', len(bout['issues']) == app.SCAN_ISSUE_CAP)
    ok('S-13 summary still counts everything + truncation flag',
       bout['summary']['issues_total'] > app.SCAN_ISSUE_CAP and bout['summary']['issues_truncated'] is True)

    print('--- validate_plan scan branch ---')
    v = app.validate_plan({'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên, Điểm'}, snap, None)
    ok('S-14 valid scan plan passes', v['action'] == 'scan' and v['selected_columns'] == 'Tên, Điểm')
    v = app.validate_plan({'action': 'scan', 'key': '', 'selected_columns': 'Điểm'}, snap, None)
    ok('S-15 keyless scan plan passes', v['key'] == '')
    try:
        app.validate_plan({'action': 'scan', 'key': 'KhôngCó', 'selected_columns': ''}, snap, None)
        ok('S-16 unknown key column rejected', False)
    except ValueError:
        ok('S-16 unknown key column rejected', True)
    try:
        app.validate_plan({'action': 'scan', 'key': '', 'selected_columns': 'KhôngCó'}, snap, None)
        ok('S-17 unknown checked column rejected (VD-18 rule)', False)
    except ValueError:
        ok('S-17 unknown checked column rejected (VD-18 rule)', True)
    try:
        app.validate_plan({'action': 'scan', 'key': '', 'selected_columns': ''}, snap, None)
        ok('S-18 empty scan plan rejected', False)
    except ValueError:
        ok('S-18 empty scan plan rejected', True)

    print('--- sanitize + infer ---')
    sp = ai_client.sanitize_plan({'action': 'scan', 'key': 'Mã', 'selected_columns': ['Tên', 'Điểm']},
                                 snap['headers'], [])
    ok('S-19 sanitize joins a list selected_columns (F-SAN-02 bridge)', sp['selected_columns'] == 'Tên, Điểm')
    p = ai_client.infer_smart_plan('quét dữ liệu tìm khóa trùng theo mã', snap['headers'], [])
    ok('S-20 infer routes scan phrasing to scan', p['action'] == 'scan' and p['key'] == 'Mã')
    p = ai_client.infer_smart_plan('kiểm tra chất lượng dữ liệu file này', snap['headers'], [])
    ok('S-21 infer routes quality phrasing to scan', p['action'] == 'scan')
    p = ai_client.infer_smart_plan('kiểm chứng dữ liệu có đúng với file đối chiếu theo Mã', snap['headers'], snap['headers'])
    ok('S-22 verify phrasing is NOT stolen by scan', p['action'] == 'verify')
    p = ai_client.infer_smart_plan('làm sạch dữ liệu trùng lặp theo mã', snap['headers'], [])
    ok('S-23 clean phrasing is NOT stolen by scan', p['action'] == 'clean')

    print('--- preview -> execute round trip ---')
    h0 = sha(src)
    plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên, Điểm'}
    out_dir = base / 'out'
    preview = app.preview_plan(snap, None, dict(plan), output_dir=out_dir)
    ok('S-24 preview stats carry the scan summary', preview['stats']['issues_total'] == 5)
    tok = preview['approval_token']
    try:
        app.execute(snap, None, dict(plan), output_dir=out_dir, approval_token='0' * 64)
        ok('S-25 wrong token rejected', False)
    except ValueError:
        ok('S-25 wrong token rejected', True)
    report = app.execute(snap, None, dict(plan), output_dir=out_dir, approval_token=tok)
    csv_path = Path(report['output'])
    json_path = csv_path.with_suffix('.json')
    ok('S-26 execute publishes CSV + JSON reports', csv_path.exists() and json_path.exists())
    ok('S-27 report marks the source unchanged', report['source_unchanged'] is True and sha(src) == h0)
    body = csv_path.read_text(encoding='utf-8-sig')
    ok('S-28 report CSV lists the issue types', 'Khóa trùng' in body and 'Ô lỗi Excel' in body and 'Thừa khoảng trắng' in body)
    twin = json.loads(json_path.read_text(encoding='utf-8'))
    ok('S-29 JSON twin carries the totals + sha', twin['issues_total'] == 5 and twin['output_sha256'] == app.file_hash(csv_path))

    print('--- safe-open CSV boundary for scan (synthetic formula-shaped text) ---')
    def write_csv_rows(path, rows):
        buf = io.StringIO(newline='')
        csv.writer(buf).writerows(rows)
        path.write_bytes(buf.getvalue().encode('utf-8-sig'))

    syn_src = base / 'scan_formula_src.csv'
    write_csv_rows(syn_src, [
        ['Mã', '+Ghi chú', 'Số tiền'],
        ['=1+1', 'ok', '100'],
        ['=1+1', ' =SUM(A1,B1)', '-5'],
        ['-5', 'ok', ' -500.000'],
        ['-5', '+2+2 ', '#DIV/0!'],
        ['-3+3', '\t=1+1', ''],
        ['-3+3', '@SUM(A1:A2) ', '+10'],
    ])
    syn_snap = app.inspect_file(syn_src)
    syn_plan = app.validate_plan(
        {'action': 'scan', 'key': 'Mã', 'selected_columns': '+Ghi chú, Số tiền'},
        syn_snap, None,
    )
    syn_out = base / 'scan_safe_out'
    syn_pv = app.preview_plan(syn_snap, None, dict(syn_plan), output_dir=syn_out)
    syn_rep = app.execute(syn_snap, None, dict(syn_plan), approval_token=syn_pv['approval_token'], output_dir=syn_out)
    raw_scan_csv = Path(syn_rep['output'])
    raw_scan_before = raw_scan_csv.read_bytes()
    scan_twin = json.loads(raw_scan_csv.with_suffix('.json').read_text(encoding='utf-8'))

    safe_scan_csv = app.resolve_gui_open_path(raw_scan_csv, syn_rep['action'])
    safe_scan_bytes = safe_scan_csv.read_bytes()
    safe_scan_rows = list(csv.reader(io.StringIO(safe_scan_bytes.decode('utf-8-sig'), newline='')))
    raw_scan_rows = list(csv.reader(io.StringIO(raw_scan_csv.read_bytes().decode('utf-8-sig'), newline='')))

    expected_safe_scan_rows = [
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
    ok('S-30 scan safe-open neutralizes formula-shaped column/value cells and keeps rows/numbers/errors',
       safe_scan_csv != raw_scan_csv
       and safe_scan_csv.parent == (app.WORK / 'run-scan-open').resolve()
       and safe_scan_bytes.startswith(b'\xef\xbb\xbf')
       and safe_scan_rows == expected_safe_scan_rows)

    ok('S-31 raw scan CSV, JSON twin, and output_sha256 stay byte-identical',
       raw_scan_csv.read_bytes() == raw_scan_before
       and sha(raw_scan_csv) == syn_rep['output_sha256'] == scan_twin['output_sha256']
       and raw_scan_rows[1][3] == '=1+1' and raw_scan_rows[4][1] == '+Ghi chú'
       and safe_scan_bytes != raw_scan_before)

    # Reuse idempotency + untouched split passthrough + Windows lock fallback
    reused_scan = app.resolve_gui_open_path(raw_scan_csv, 'scan')
    split_pass = app.resolve_gui_open_path(raw_scan_csv, 'split')
    orig_replace = app.os.replace
    lock_calls = {'n': 0}

    def locked_once(src_p, dst_p):
        lock_calls['n'] += 1
        if lock_calls['n'] == 1:
            raise PermissionError('simulated Excel lock')
        return orig_replace(src_p, dst_p)

    lock_dir = base / 'scan_locked_dir'
    app.os.replace = locked_once
    try:
        locked_scan = app.safe_report_csv_for_open(raw_scan_csv, action='scan', safe_dir=lock_dir)
    finally:
        app.os.replace = orig_replace
    ok('S-32 scan safe-open reuses path, leaves split untouched, and falls back when locked',
       reused_scan == safe_scan_csv and split_pass == raw_scan_csv
       and locked_scan.exists()
       and locked_scan.name != safe_scan_csv.name
       and locked_scan.name.startswith(safe_scan_csv.stem + '_')
       and locked_scan.read_bytes() == safe_scan_bytes
       and not list(lock_dir.glob('*.tmp')))

    # Same basename in two different folders must not collide or overwrite
    scan_dir_a = base / 'scan_a'
    scan_dir_b = base / 'scan_b'
    scan_dir_a.mkdir()
    scan_dir_b.mkdir()
    same_a = scan_dir_a / 'same_scan.csv'
    same_b = scan_dir_b / 'same_scan.csv'
    write_csv_rows(same_a, [
        ['Dòng', 'Cột', 'Loại vấn đề', 'Giá trị'],
        ['2', '+ColA', 'Khóa trùng', '=1+1'],
    ])
    write_csv_rows(same_b, [
        ['Dòng', 'Cột', 'Loại vấn đề', 'Giá trị'],
        ['2', '-ColB', 'Khóa trùng', '-3+3'],
    ])
    ha0, hb0 = sha(same_a), sha(same_b)
    sa = app.resolve_gui_open_path(same_a, 'scan')
    sa_bytes = sa.read_bytes()
    sb = app.resolve_gui_open_path(same_b, 'scan')
    sa_reused = app.resolve_gui_open_path(scan_dir_a / '.' / 'same_scan.csv', 'scan')
    ra = list(csv.reader(io.StringIO(sa.read_bytes().decode('utf-8-sig'), newline='')))
    rb = list(csv.reader(io.StringIO(sb.read_bytes().decode('utf-8-sig'), newline='')))
    ok('S-33 two scan CSVs with same basename in different folders stay isolated',
       sa != sb and sa_reused == sa and sa.read_bytes() == sa_bytes
       and ra[1] == ['2', "'+ColA", 'Khóa trùng', "'=1+1"]
       and rb[1] == ['2', "'-ColB", 'Khóa trùng', "'-3+3"]
       and sha(same_a) == ha0 and sha(same_b) == hb0)

    # Headless App.open_result wiring (no Tk window, no Excel launch)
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
        inst.last_output = str(raw_scan_csv)
        inst.last_action = 'scan'
        inst.open_result()
        inst.last_action = 'split'
        inst.open_result()
    finally:
        if had_sf:
            app.os.startfile = orig_sf
        elif hasattr(app.os, 'startfile'):
            delattr(app.os, 'startfile')
    ok('S-34 App.open_result opens safe copy for scan and raw path for split',
       len(opened) == 2 and Path(opened[0]) == safe_scan_csv and Path(opened[1]) == raw_scan_csv
       and not _StubMB.errors and raw_scan_csv.read_bytes() == raw_scan_before)

print(f'\nAll {PASS} scan checks passed.')
