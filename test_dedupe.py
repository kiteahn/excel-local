"""F6 fuzzy dedupe acceptance tests (spec: docs/feature_f6_dedupe_spec.md,
CTO conditions C1-C5; PO override 2026-11-28 unlocked implementation).

Locks the honest behaviors the CTO required to stay visible: the
0.909 name-only false-positive candidate, the đ-fold, the numeric
column refusal, the comparison budget, and the group cap.

Run: python3 -X utf8 test_dedupe.py
"""
import csv
import hashlib
import io
import json
import math
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app  # noqa: E402
import ai_client  # noqa: E402

PASS = 0


def ok(name, cond):
    global PASS
    assert cond, f'FAIL: {name}'
    PASS += 1
    print(f'PASS {name}')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


FIXTURE = (
    'Họ tên,Ngày sinh,Lớp\n'
    'Nguyễn Văn An,2004-01-15,A1\n'
    'Nguyen Van An,2004-01-15,A1\n'
    'Trần Thị Bích,2003-05-20,A2\n'
    'Trần Thị Bichs,2003-05-20,A2\n'
    'Nguyễn Văn B,2004-02-02,A1\n'
    'Đỗ Văn Đức,2002-09-09,A3\n'
    'Do Van Duc,2002-09-09,A3\n'
    'Hoàng Văn Xa,2001-01-01,A9\n'
)

with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    src = base / 's.csv'
    src.write_text(FIXTURE, encoding='utf-8')
    snap = app.inspect_file(src)
    out_dir = base / 'out'

    def plan(**kw):
        p = {'action': 'dedupe', 'key': 'Họ tên', 'selected_columns': 'Ngày sinh',
             'threshold': 0.85, 'fold_diacritics': True}
        p.update(kw)
        return app.validate_plan(dict(p), snap, None)

    print('--- grouping behavior (fold on) ---')
    out = app.run_dedupe(snap, plan())
    groups = out['groups']
    ok('D-01 three candidate groups found', len(groups) == 3)
    by_rows = {tuple(g['rows']): g for g in groups}
    ok('D-02 diacritic pair groups as exact (fold on)',
       any(g['type'] == 'exact' and set(g['rows']) == {2, 3} for g in groups))
    ok('D-03 đ pair groups as exact 1.0 (explicit đ->d mapping)',
       any(g['type'] == 'exact' and set(g['rows']) == {7, 8} for g in groups))
    ok('D-04 typo pair groups as fuzzy', any(set(g['rows']) == {4, 5} and g['type'] == 'fuzzy' for g in groups))
    ok('D-05 different person with different birthdate stays out',
       all(6 not in g['rows'] for g in groups))
    ok('D-06 unrelated row is in no group', all(9 not in g['rows'] for g in groups))

    print('--- fold off ---')
    out = app.run_dedupe(snap, plan(fold_diacritics=False))
    ok('D-07 fold off: diacritic pair no longer exact',
       not any(g['type'] == 'exact' and set(g['rows']) == {2, 3} for g in out['groups']))

    print('--- the locked 0.909 behavior (CTO: keep visible) ---')
    ok('D-08 multiset Dice of the one-letter pair is 0.909',
       round(app._dice_multiset('nguyen van a', 'nguyen van b'), 3) == 0.909)
    p = plan(selected_columns='')
    out = app.run_dedupe(snap, p)
    ok('D-09 name-only: the different-person pair IS a candidate at 0.85',
       any(6 in g['rows'] for g in out['groups']))

    print('--- strict field validation (CTO conditions) ---')
    for label, bad in (('below floor 0.69', {'threshold': 0.69}), ('above 1.0', {'threshold': 1.01}),
                       ('string threshold', {'threshold': '0.85'}), ('NaN', {'threshold': math.nan}),
                       ('bool threshold', {'threshold': True}), ('string fold', {'fold_diacritics': 'true'}),
                       ('int fold', {'fold_diacritics': 1})):
        try:
            plan(**bad)
            ok(f'D-10 {label} rejected', False)
        except ValueError:
            ok(f'D-10 {label} rejected', True)
    ok('D-11 threshold 1.00 accepted and only exact groups remain',
       all(g['type'] == 'exact' for g in app.run_dedupe(snap, plan(threshold=1.0))['groups']))

    print('--- C1 numeric column guard ---')
    nsrc = base / 'n.csv'
    nsrc.write_text('Tên,Điểm\nAn,100\nBình,1000\nChi,99\nDũng,98\n', encoding='utf-8')
    nsnap = app.inspect_file(nsrc)
    try:
        app.run_dedupe(nsnap, app.validate_plan(
            {'action': 'dedupe', 'key': 'Điểm', 'selected_columns': ''}, nsnap, None))
        ok('D-12 numeric-majority column refused as fuzzy key', False)
    except ValueError:
        ok('D-12 numeric-majority column refused as fuzzy key', True)
    isrc = base / 'i.csv'
    isrc.write_text('Mã KH,Tên\n00123456,An\n00123457,Bình\n00999999,Chi\n', encoding='utf-8')
    isnap = app.inspect_file(isrc)
    out = app.run_dedupe(isnap, app.validate_plan(
        {'action': 'dedupe', 'key': 'Mã KH', 'selected_columns': 'Tên'}, isnap, None))
    ok('D-13 leading-zero identifier column is text, not numeric', out['summary']['groups_total'] == 0)

    print('--- conflict flag (C2) ---')
    csrc = base / 'c.csv'
    csrc.write_text('Họ tên,Lớp\nNguyễn Văn An,A1\nNguyen Van An,A2\n', encoding='utf-8')
    csnap = app.inspect_file(csrc)
    out = app.run_dedupe(csnap, app.validate_plan(
        {'action': 'dedupe', 'key': 'Họ tên', 'selected_columns': ''}, csnap, None))
    g = out['groups'][0]
    ok('D-14 differing outside column flags conflict with its name',
       g['conflict'] and g['conflicting_columns'] == ['Lớp'])

    print('--- blank rows, budget, cap (C5 + cap) ---')
    bsrc = base / 'b.csv'
    bsrc.write_text('Họ tên,Lớp\n,A1\n,A2\nNguyễn Văn An,A1\nNguyen Van An,A1\n', encoding='utf-8')
    bsnap = app.inspect_file(bsrc)
    out = app.run_dedupe(bsnap, app.validate_plan(
        {'action': 'dedupe', 'key': 'Họ tên', 'selected_columns': ''}, bsnap, None))
    ok('D-15 blank rows are counted, never grouped',
       out['summary']['blank_rows'] == 2 and len(out['groups']) == 1)
    with mock.patch.object(app, 'DEDUPE_MAX_COMPARISONS', 3):
        try:
            app.run_dedupe(snap, plan())
            ok('D-16 comparison budget aborts instead of a partial report', False)
        except ValueError:
            ok('D-16 comparison budget aborts instead of a partial report', True)
    import random as _random
    rng = _random.Random(6)
    many = ['Họ tên']
    for i in range(1001):
        token = ''.join(rng.choice('abcdefghjkmnpqrstuvwxyz') for _ in range(14))
        many.append(token)
        many.append(token)
    msrc = base / 'm.csv'
    msrc.write_text('\n'.join(many) + '\n', encoding='utf-8')
    msnap = app.inspect_file(msrc)
    out = app.run_dedupe(msnap, app.validate_plan(
        {'action': 'dedupe', 'key': 'Họ tên', 'selected_columns': ''}, msnap, None))
    ok('D-17 group cap: total counted, detail truncated with flag',
       out['summary']['groups_total'] == 1001 and out['summary']['groups_reported'] == 1000
       and out['summary']['groups_truncated'])

    print('--- preview / execute round trip ---')
    h0 = sha(src)
    p = plan()
    preview = app.preview_plan(snap, None, dict(p), output_dir=out_dir)
    ok('D-18 threshold + fold live in the preview stats (token fingerprint)',
       preview['stats']['threshold'] == 0.85 and preview['stats']['fold_diacritics'] is True)
    p2 = plan(threshold=0.95)
    preview2 = app.preview_plan(snap, None, dict(p2), output_dir=out_dir)
    ok('D-19 changing the threshold changes the approval token',
       preview2['approval_token'] != preview['approval_token'])
    try:
        app.execute(snap, None, dict(p), output_dir=out_dir, approval_token='f' * 64)
        ok('D-20 wrong token rejected', False)
    except ValueError:
        ok('D-20 wrong token rejected', True)
    rep = app.execute(snap, None, dict(p), output_dir=out_dir, approval_token=preview['approval_token'])
    ok('D-21 execute publishes CSV + JSON with group detail',
       Path(rep['output']).exists() and len(rep['groups']) == 3)
    ok('D-22 source byte-identical after dedupe execute', sha(src) == h0)
    ok('D-23 report language: analysis only, source_unchanged', rep['source_unchanged'] is True)

    print('--- sanitize + infer + templates ---')
    s = ai_client.sanitize_plan({'action': 'dedupe', 'key': 'Họ tên', 'selected_columns': 'Ngày sinh',
                                 'threshold': '0.9', 'fold_diacritics': 'yes'},
                                ['Họ tên', 'Ngày sinh', 'Lớp'], [])
    ok('D-24 sanitize coerces numeric-string threshold, drops non-bool fold',
       s['threshold'] == 0.9 and 'fold_diacritics' not in s)
    inferred = ai_client.infer_smart_plan('tìm các dòng gần giống nhau theo họ tên', ['Họ tên', 'Ngày sinh'], [])
    ok('D-25 infer routes similarity phrasing to dedupe', inferred and inferred['action'] == 'dedupe')
    scan_phrasing = ai_client.infer_smart_plan('tìm khóa trùng theo họ tên', ['Họ tên', 'Ngày sinh'], [])
    ok('D-26 exact-duplicate phrasing still belongs to scan', scan_phrasing and scan_phrasing['action'] == 'scan')
    removal = ai_client.infer_smart_plan('làm sạch dữ liệu trùng lặp theo mã', ['Mã SV', 'Họ tên'], [])
    ok('D-28 removal phrasing is never stolen by dedupe (goes to clean)',
       removal and removal['action'] == 'clean')
    app.save_template('Nghi trùng lớp', {'action': 'dedupe', 'key': 'Họ tên',
                                         'selected_columns': 'Ngày sinh', 'threshold': 0.9,
                                         'fold_diacritics': False})
    applied = app.apply_template('Nghi trùng lớp', snap)
    ok('D-27 template round-trips threshold + fold through validate',
       applied['threshold'] == 0.9 and applied['fold_diacritics'] is False)

    print('--- GUI label coverage (regression: review dialog KeyError) ---')
    ok('D-29 every plan action has a GUI label (dialog + AI proposal paths)',
       all(a in app.ACTION_LABELS for a in
           ('lookup', 'summary', 'clean', 'filter', 'verify', 'scan', 'split', 'dedupe', 'clarify')))

    print('--- safe-open CSV boundary for dedupe (header compare_cols + conflict cols + values) ---')
    def write_csv_rows(path, rows):
        buf = io.StringIO(newline='')
        csv.writer(buf).writerows(rows)
        path.write_bytes(buf.getvalue().encode('utf-8-sig'))

    dd_src = base / 'dedupe_formula_src.csv'
    write_csv_rows(dd_src, [
        ['=Họ tên', '+Ghi chú', '-Mã phụ', '=Phòng'],
        ['=Nguyễn Văn An', '+2+2', '-5', 'P1'],
        ['=Nguyen Van An', '+2+2', '-5', 'P2'],
        ['@Trần Thị Bình', ' =SUM(A1,B1)', '-500.000', 'P3'],
        ['@Tran Thi Binh', ' =SUM(A1,B1)', '-500.000', 'P3'],
        ['-3+3 Đỗ Văn Đức', '\t=1+1', 'khong so', 'P4'],
        ['-3+3 Do Van Duc', '\t=1+1', 'khong so', 'P4'],
    ])
    dd_snap = app.inspect_file(dd_src)
    dd_plan = app.validate_plan(
        {'action': 'dedupe', 'key': '=Họ tên', 'selected_columns': '+Ghi chú, -Mã phụ',
         'threshold': 0.85, 'fold_diacritics': True},
        dd_snap, None,
    )
    dd_out = base / 'dedupe_safe_out'
    dd_pv = app.preview_plan(dd_snap, None, dict(dd_plan), output_dir=dd_out)
    dd_rep = app.execute(dd_snap, None, dict(dd_plan), approval_token=dd_pv['approval_token'], output_dir=dd_out)
    raw_dd_csv = Path(dd_rep['output'])
    raw_dd_before = raw_dd_csv.read_bytes()
    dd_twin = json.loads(raw_dd_csv.with_suffix('.json').read_text(encoding='utf-8'))

    safe_dd_csv = app.resolve_gui_open_path(raw_dd_csv, dd_rep['action'])
    safe_dd_bytes = safe_dd_csv.read_bytes()
    safe_dd_rows = list(csv.reader(io.StringIO(safe_dd_bytes.decode('utf-8-sig'), newline='')))
    raw_dd_rows = list(csv.reader(io.StringIO(raw_dd_csv.read_bytes().decode('utf-8-sig'), newline='')))

    expected_safe_dd_rows = [
        ['Nhóm', 'Dòng', 'Loại', 'Điểm thấp nhất nhóm', 'Xung đột', 'Cột xung đột', "'=Họ tên", "'+Ghi chú", "'-Mã phụ"],
        ['G001', '2', 'exact', '1.0', 'Có', "'=Phòng", "'=Nguyễn Văn An", "'+2+2", '-5'],
        ['G001', '3', 'exact', '1.0', 'Có', "'=Phòng", "'=Nguyen Van An", "'+2+2", '-5'],
        ['G002', '4', 'exact', '1.0', '', '', "'@Trần Thị Bình", "' =SUM(A1,B1)", '-500.000'],
        ['G002', '5', 'exact', '1.0', '', '', "'@Tran Thi Binh", "' =SUM(A1,B1)", '-500.000'],
        ['G003', '6', 'exact', '1.0', '', '', "'-3+3 Đỗ Văn Đức", "'\t=1+1", 'khong so'],
        ['G003', '7', 'exact', '1.0', '', '', "'-3+3 Do Van Duc", "'\t=1+1", 'khong so'],
    ]
    ok('D-30 dedupe safe-open neutralizes header compare_cols, conflict_columns, and values while keeping 6 system cols + valid numbers',
       safe_dd_csv != raw_dd_csv
       and safe_dd_csv.parent == (app.WORK / 'run-dedupe-open').resolve()
       and safe_dd_bytes.startswith(b'\xef\xbb\xbf')
       and safe_dd_rows == expected_safe_dd_rows)

    ok('D-31 raw dedupe CSV, JSON twin, and output_sha256 stay byte-identical',
       raw_dd_csv.read_bytes() == raw_dd_before
       and sha(raw_dd_csv) == dd_rep['output_sha256'] == dd_twin['output_sha256']
       and raw_dd_rows[0][6:] == ['=Họ tên', '+Ghi chú', '-Mã phụ']
       and raw_dd_rows[1][5:8] == ['=Phòng', '=Nguyễn Văn An', '+2+2']
       and safe_dd_bytes != raw_dd_before)

    # Reuse idempotency + lock fallback + same-basename folder isolation + split passthrough
    reused_dd = app.resolve_gui_open_path(raw_dd_csv, 'dedupe')
    split_pass = app.resolve_gui_open_path(raw_dd_csv, 'split')
    orig_replace = app.os.replace
    lock_calls = {'n': 0}

    def locked_once(src_p, dst_p):
        lock_calls['n'] += 1
        if lock_calls['n'] == 1:
            raise PermissionError('simulated Excel lock')
        return orig_replace(src_p, dst_p)

    dd_lock_dir = base / 'dedupe_locked_dir'
    app.os.replace = locked_once
    try:
        locked_dd = app.safe_report_csv_for_open(raw_dd_csv, action='dedupe', safe_dir=dd_lock_dir)
    finally:
        app.os.replace = orig_replace
    ok('D-32 dedupe safe-open reuses path, leaves split untouched, and falls back when locked',
       reused_dd == safe_dd_csv and split_pass == raw_dd_csv
       and locked_dd.exists()
       and locked_dd.name != safe_dd_csv.name
       and locked_dd.name.startswith(safe_dd_csv.stem + '_')
       and locked_dd.read_bytes() == safe_dd_bytes
       and not list(dd_lock_dir.glob('*.tmp')))

    dd_dir_a = base / 'dd_a'
    dd_dir_b = base / 'dd_b'
    dd_dir_a.mkdir()
    dd_dir_b.mkdir()
    same_a = dd_dir_a / 'same_dedupe.csv'
    same_b = dd_dir_b / 'same_dedupe.csv'
    write_csv_rows(same_a, [
        ['Nhóm', 'Dòng', 'Loại', 'Điểm thấp nhất nhóm', 'Xung đột', 'Cột xung đột', '=ColA'],
        ['G001', '2', 'exact', '1.0', 'Có', '+DiffA', '=1+1'],
    ])
    write_csv_rows(same_b, [
        ['Nhóm', 'Dòng', 'Loại', 'Điểm thấp nhất nhóm', 'Xung đột', 'Cột xung đột', '-ColB'],
        ['G001', '2', 'exact', '1.0', '', '', '-3+3'],
    ])
    ha0, hb0 = sha(same_a), sha(same_b)
    da = app.resolve_gui_open_path(same_a, 'dedupe')
    da_bytes = da.read_bytes()
    db = app.resolve_gui_open_path(same_b, 'dedupe')
    da_reused = app.resolve_gui_open_path(dd_dir_a / '.' / 'same_dedupe.csv', 'dedupe')
    ra = list(csv.reader(io.StringIO(da.read_bytes().decode('utf-8-sig'), newline='')))
    rb = list(csv.reader(io.StringIO(db.read_bytes().decode('utf-8-sig'), newline='')))
    ok('D-33 two dedupe CSVs with same basename in different folders stay isolated',
       da != db and da_reused == da and da.read_bytes() == da_bytes
       and ra[0][6] == "'=ColA" and ra[1][5:7] == ["'+DiffA", "'=1+1"]
       and rb[0][6] == "'-ColB" and rb[1][6] == "'-3+3"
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
        inst.last_output = str(raw_dd_csv)
        inst.last_action = 'dedupe'
        inst.open_result()
        inst.last_action = 'split'
        inst.open_result()
    finally:
        if had_sf:
            app.os.startfile = orig_sf
        elif hasattr(app.os, 'startfile'):
            delattr(app.os, 'startfile')
    ok('D-34 App.open_result opens safe copy for dedupe and raw path for split',
       len(opened) == 2 and Path(opened[0]) == safe_dd_csv and Path(opened[1]) == raw_dd_csv
       and not _StubMB.errors and raw_dd_csv.read_bytes() == raw_dd_before)

print(f'\nAll {PASS} dedupe acceptance checks passed.')
