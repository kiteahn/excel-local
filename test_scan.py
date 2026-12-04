"""F4 data health scan acceptance tests (spec: docs/feature_f4_scan_spec.md).

Covers run_scan counts for all five issue types, key normalization,
the issue cap, validate_plan's scan branch, sanitize resolution, the
infer heuristic (including NOT stealing verify/clean prompts), and a
full preview -> execute round trip on CSV (scan needs no Excel
bridge): wrong token rejected, right token publishes CSV + JSON
reports, and the source file stays byte-identical.

Run: python3 -X utf8 test_scan.py
"""
import hashlib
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

print(f'\nAll {PASS} scan checks passed.')
