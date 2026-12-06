"""F3 advanced summary acceptance tests (spec: docs/feature_f3_summary_spec.md).

Multi-column group-by, extra value columns, count/min/max, sanitize
bridges, and backward compatibility of the legacy single-key path.

Run: python3 -X utf8 test_summary_ext.py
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


ROWS = (
    'Lớp,Khoa,Điểm,Học phí\n'
    'A1,CNTT,8,100\n'
    'A1,CNTT,6,300\n'
    'A1,KT,9,200\n'
    'A2,CNTT,7,150\n'
)


def result_sheet(sheets, token):
    return next(s for s in sheets if s['name'] == 'Ket_qua_' + token)


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    src_path = base / 's.csv'
    src_path.write_text(ROWS, encoding='utf-8')
    snap = app.inspect_file(src_path)

    print('--- multi-column group-by ---')
    sheets, name, stats = app.prepare_sheets(snap, None,
        {'action': 'summary', 'key': 'Lớp, Khoa', 'value': 'Điểm', 'agg': 'sum'}, 't1')
    res = result_sheet(sheets, 't1')
    keys_shown = [r[0] for r in res['rows'][1:]]
    ok('T-01 three composite groups', len(keys_shown) == 3 and stats['groups'] == 3)
    ok('T-02 composite key uses the U+241F separator', any(' ␟ ' in k for k in keys_shown))
    sums = {f['row']: f['expected'] for f in res['formulas'] if f['col'] == 3}
    ok('T-03 per-group sums are right (14/9/7)', sorted(sums.values()) == [7.0, 9.0, 14.0])
    counts = {f['row']: f['expected'] for f in res['formulas'] if f['col'] == 2}
    ok('T-04 per-group counts are right (2/1/1)', sorted(counts.values()) == [1, 1, 2])
    ok('T-05 sum formulas target the helper blocks with SUM',
       all('SUM(' in f['formula'] for f in res['formulas'] if f['col'] == 3))

    print('--- multiple value columns ---')
    sheets, name, stats = app.prepare_sheets(snap, None,
        {'action': 'summary', 'key': 'Lớp, Khoa', 'value': 'Điểm', 'selected_columns': 'Học phí', 'agg': 'sum'}, 't2')
    res = result_sheet(sheets, 't2')
    ok('T-06 headers carry both aggregated columns',
       res['rows'][0] == ['Nhom_chuan_hoa', 'So_dong', 'Tong_Điểm', 'Tong_Học phí'])
    hp = {f['row']: f['expected'] for f in res['formulas'] if f['col'] == 4}
    ok('T-07 second value column sums are right (400/200/150)', sorted(hp.values()) == [150.0, 200.0, 400.0])

    print('--- count / min / max ---')
    sheets, name, stats = app.prepare_sheets(snap, None,
        {'action': 'summary', 'key': 'Lớp', 'value': '', 'agg': 'count'}, 't3')
    res = result_sheet(sheets, 't3')
    ok('T-08 count needs no value column', res['rows'][0] == ['Nhom_chuan_hoa', 'So_dong'] and stats['agg'] == 'count')
    ok('T-09 count expectations right (A1=3, A2=1)', sorted(f['expected'] for f in res['formulas']) == [1, 3])
    sheets, name, stats = app.prepare_sheets(snap, None,
        {'action': 'summary', 'key': 'Lớp, Khoa', 'value': 'Điểm', 'agg': 'min'}, 't4')
    res = result_sheet(sheets, 't4')
    ok('T-10 min expectations right (6/9/7)', sorted(f['expected'] for f in res['formulas'] if f['col'] == 3) == [6.0, 7.0, 9.0])
    ok('T-11 min formulas use MIN', all('MIN(' in f['formula'] for f in res['formulas'] if f['col'] == 3))
    sheets, name, stats = app.prepare_sheets(snap, None,
        {'action': 'summary', 'key': 'Lớp', 'value': 'Điểm', 'agg': 'max'}, 't5')
    res = result_sheet(sheets, 't5')
    ok('T-12 max expectations right (9/7)', sorted(f['expected'] for f in res['formulas'] if f['col'] == 3) == [7.0, 9.0])

    print('--- validation edges ---')
    try:
        app.prepare_sheets(snap, None, {'action': 'summary', 'key': 'Lớp', 'value': 'Điểm', 'agg': 'median'}, 't6')
        ok('T-13 median still rejected', False)
    except ValueError:
        ok('T-13 median still rejected', True)
    try:
        app.validate_plan({'action': 'summary', 'key': 'Lớp, KhôngCó', 'value': 'Điểm'}, snap, None)
        ok('T-14 unknown second group column rejected', False)
    except ValueError:
        ok('T-14 unknown second group column rejected', True)
    try:
        app.validate_plan({'action': 'summary', 'key': 'Lớp, Khoa', 'value': 'Điểm', 'selected_columns': 'KhôngCó'}, snap, None)
        ok('T-15 unknown extra value column rejected', False)
    except ValueError:
        ok('T-15 unknown extra value column rejected', True)
    v = app.validate_plan({'action': 'summary', 'key': 'lớp, KHOA', 'value': 'Điểm'}, snap, None)
    ok('T-16 group columns fuzzy-resolve per part', v['key'] == 'Lớp, Khoa')

    print('--- sanitize bridges ---')
    sp = ai_client.sanitize_plan({'action': 'summary', 'key': 'Lớp, Khoa', 'value': 'Điểm', 'agg': 'min',
                                  'selected_columns': ['Học phí']}, snap['headers'], [])
    ok('T-17 sanitize keeps agg=min (no longer collapsed to sum)', sp['agg'] == 'min')
    ok('T-18 sanitize resolves the multi-key parts + extra columns',
       sp['key'] == 'Lớp, Khoa' and sp['selected_columns'] == 'Học phí')
    sp = ai_client.sanitize_plan({'action': 'summary', 'key': 'Lớp', 'value': 'Điểm', 'agg': 'median'}, snap['headers'], [])
    ok('T-19 unknown agg still collapses to sum in sanitize', sp['agg'] == 'sum')

    print('--- legacy path unchanged ---')
    sheets, name, stats = app.prepare_sheets(snap, None,
        {'action': 'summary', 'key': 'Lớp', 'value': 'Điểm', 'agg': 'sum'}, 'tok')
    res = result_sheet(sheets, 'tok')
    sum_f = [f for f in res['formulas'] if f['col'] == 3]
    ok('T-20 legacy sums right (23/7)', sorted(f['expected'] for f in sum_f) == [7.0, 23.0])
    ok('T-21 legacy formula shape kept (COUNT + SUM over helper column B)',
       all('COUNT(' in f['formula'] for f in res['formulas'] if f['col'] == 2)
       and all("SUM('_EL_tok'!$B$" in f['formula'] for f in sum_f))
    ok('T-22 legacy headers kept', res['rows'][0] == ['Nhom_chuan_hoa', 'So_dong', 'Tong'])

for agg_k in ('sum', 'avg', 'count', 'min', 'max'):
    lbl = app.AGG_TO_LABEL.get(agg_k)
    ok(f'T-23 GUI agg roundtrip {agg_k}', lbl and app.LABEL_TO_AGG.get(lbl) == agg_k)

print(f'\nAll {PASS} summary-ext checks passed.')
