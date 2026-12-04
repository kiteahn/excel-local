"""F1 multi-key lookup acceptance tests (spec: docs/feature_f1_lookup_spec.md).

The fixture is built so a SINGLE key is ambiguous in the reference
(the same Mã appears with two different Lớp), while the key PAIR is
unique — the exact situation multi-key lookup exists for.

Run: python3 -X utf8 test_lookup_multi.py
"""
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


SRC = (
    'Mã,Lớp,Tên\n'
    'SV01,A1,An\n'
    'SV01,A2,Bình\n'
    'SV02,A1,Chi\n'
    'SV03,A9,Dũng\n'
    ',A1,Không mã\n'
    'SV04,,Thiếu lớp\n'
)
REF = (
    'Mã,Lớp,Điểm\n'
    'SV01,A1,8\n'
    'SV01,A2,9\n'
    'SV02,A1,7\n'
    'SV05,A1,10\n'
    'SV05,A1,6\n'
)


def result_sheet(sheets, token):
    return next(s for s in sheets if s['name'] == 'Ket_qua_' + token)


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    sp = base / 'src.csv'; sp.write_text(SRC, encoding='utf-8')
    rp = base / 'ref.csv'; rp.write_text(REF, encoding='utf-8')
    snap = app.inspect_file(sp)
    ref = app.inspect_file(rp)

    print('--- multi-key matching ---')
    plan = {'action': 'lookup', 'key': 'Mã, Lớp', 'ref_key': 'Mã, Lớp', 'ref_value': 'Điểm'}
    sheets, name, stats = app.prepare_sheets(snap, ref, dict(plan), 'm1')
    res = result_sheet(sheets, 'm1')
    status_col = res['rows'][0].index('Trạng thái đối chiếu')
    statuses = [r[status_col] for r in res['rows'][1:]]
    ok('L-01 pair-matched rows are KHOP', statuses[:3] == ['KHOP', 'KHOP', 'KHOP'])
    ok('L-02 unknown pair is KHONG_TIM_THAY', statuses[3] == 'KHONG_TIM_THAY')
    ok('L-03 blank key part is KHOA_TRONG', statuses[4] == 'KHOA_TRONG' and statuses[5] == 'KHOA_TRONG')
    expected = sorted(str(f['expected']) for f in res['formulas'])
    ok('L-04 values come from the RIGHT pair (8/9/7, not single-key guesses)', expected == ['7', '8', '9'])
    ok('L-05 stats count pairs correctly', stats['matched'] == 3 and stats['missing'] == 3 and stats['duplicate'] == 0)

    print('--- duplicate composite in reference ---')
    plan2 = {'action': 'lookup', 'key': 'Mã, Lớp', 'ref_key': 'Mã, Lớp', 'ref_value': 'Điểm'}
    src2 = base / 'src2.csv'
    src2.write_text('Mã,Lớp,Tên\nSV05,A1,Hà\n', encoding='utf-8')
    snap2 = app.inspect_file(src2)
    sheets, name, stats = app.prepare_sheets(snap2, ref, dict(plan2), 'm2')
    res = result_sheet(sheets, 'm2')
    status_col = res['rows'][0].index('Trạng thái đối chiếu')
    ok('L-06 duplicated composite key is KHOA_TRUNG', res['rows'][1][status_col] == 'KHOA_TRUNG' and stats['duplicate'] == 1)

    print('--- single key on the same fixture stays ambiguous (contrast) ---')
    sheets, name, stats = app.prepare_sheets(snap, ref,
        {'action': 'lookup', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': 'Điểm'}, 'm3')
    ok('L-07 single-key lookup reports duplicates the pair resolves', stats['duplicate'] >= 2)

    print('--- validation ---')
    try:
        app.validate_plan({'action': 'lookup', 'key': 'Mã, Lớp', 'ref_key': 'Mã', 'ref_value': 'Điểm'}, snap, ref)
        ok('L-08 mismatched key counts rejected', False)
    except ValueError:
        ok('L-08 mismatched key counts rejected', True)
    try:
        app.validate_plan({'action': 'lookup', 'key': 'Mã, KhôngCó', 'ref_key': 'Mã, Lớp', 'ref_value': 'Điểm'}, snap, ref)
        ok('L-09 unknown source key part rejected', False)
    except ValueError:
        ok('L-09 unknown source key part rejected', True)
    try:
        app.validate_plan({'action': 'lookup', 'key': 'Mã, Lớp', 'ref_key': 'Mã, KhôngCó', 'ref_value': 'Điểm'}, snap, ref)
        ok('L-10 unknown reference key part rejected', False)
    except ValueError:
        ok('L-10 unknown reference key part rejected', True)
    v = app.validate_plan({'action': 'lookup', 'key': 'mã, LỚP', 'ref_key': 'Mã, Lớp', 'ref_value': 'Điểm'}, snap, ref)
    ok('L-11 key parts fuzzy-resolve per side', v['key'] == 'Mã, Lớp' and v['ref_key'] == 'Mã, Lớp')

    print('--- sanitize ---')
    sp2 = ai_client.sanitize_plan({'action': 'lookup', 'key': 'mã, lớp', 'ref_key': 'mã, lớp', 'ref_value': 'điểm'},
                                  snap['headers'], ref['headers'])
    ok('L-12 sanitize resolves key/ref_key/ref_value per part',
       sp2['key'] == 'Mã, Lớp' and sp2['ref_key'] == 'Mã, Lớp' and sp2['ref_value'] == 'Điểm')

print(f'\nAll {PASS} lookup-multi checks passed.')
