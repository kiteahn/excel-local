"""F6 fuzzy dedupe acceptance tests (spec: docs/feature_f6_dedupe_spec.md,
CTO conditions C1-C5; PO override 2026-11-28 unlocked implementation).

Locks the honest behaviors the CTO required to stay visible: the
0.909 name-only false-positive candidate, the đ-fold, the numeric
column refusal, the comparison budget, and the group cap.

Run: python3 -X utf8 test_dedupe.py
"""
import hashlib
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

print(f'\nAll {PASS} dedupe acceptance checks passed.')
