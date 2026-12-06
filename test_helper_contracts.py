"""Contract tests for the helpers split out in cycles 3-4 (CTO cycle-5 P3).

Each helper gets success, missing-input, boundary and error cases: output
types and field structure, behavior when a column or key is absent,
defaults, and error behavior. These pin the contracts that the golden
harnesses only sample; they are hermetic and platform-independent.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import ai_client
import app

CHECKS = []

def ok(name, cond):
    assert cond, name
    CHECKS.append(name); print(f'  [PASS] {name}')

def snap(headers, data, formats=None, sheet='Data'):
    return {'path': 't.xlsx', 'sheet': sheet, 'hash': 'ht', 'header_row': 1,
            'headers': headers, 'data': data,
            'metadata': {'sheets': {sheet: {'formats': formats or {}}}}}

def run():
    # ---- _lookup_dest_column ----
    ok('H-01 dest: ten cot dich duoc nhan dien',
       ai_client._lookup_dest_column('áp giá bán lên cột vr theo mã hàng', ['Mã hàng', 'VR', 'TTVR']) == 'VR')
    ok('H-02 dest: tu chung chung sau "len" khong thanh cot dich (VD-15)',
       ai_client._lookup_dest_column('áp lên bảng điểm', ['Mã', 'Điểm']) is None)
    ok('H-03 dest: khong co cum chi dich -> None',
       ai_client._lookup_dest_column('đối chiếu theo mã sv', ['Mã SV', 'Tên']) is None)

    # ---- _lookup_value_column ----
    ok('H-04 value: "lay X o file danh muc"',
       ai_client._lookup_value_column('lấy quê quán ở file danh mục', ['Mã SV', 'Quê quán']) == 'Quê quán')
    ok('H-05 value: khong nhac cot nao -> None',
       ai_client._lookup_value_column('đối chiếu hai bảng', ['Mã SV', 'Quê quán']) is None)

    # ---- _lookup_shared_key ----
    ok('H-06 key: nhac dich danh thang prefix ngan hon',
       ai_client._lookup_shared_key('đối chiếu theo mã hàng lấy giá', ['Mã', 'Mã hàng'], ['Mã hàng', 'Giá']) == ('Mã hàng', 'Mã hàng'))
    ok('H-07 key: khop ten chinh xac',
       ai_client._lookup_shared_key('ghép hai bảng lại', ['MSSV', 'Tên'], ['Tên', 'Địa chỉ']) == ('Tên', 'Tên'))
    ok('H-08 key: fallback cap cot dau tien con lai',
       ai_client._lookup_shared_key('ghép bảng', ['X'], ['Y']) == ('X', 'Y'))
    ok('H-09 key: mot ben rong -> None',
       ai_client._lookup_shared_key('ghép bảng', [], ['Y']) is None and ai_client._lookup_shared_key('ghép bảng', ['X'], []) is None)

    # ---- _prepare_summary ----
    src = snap(['Lớp', 'Tiền'], [['A1', 100], ['A1', 300], ['B2', 200], ['', 'Tổng cộng']])
    keys = app.normalized_keys(src, 0)
    stats = {'action': 'summary', 'source_rows': 4}
    headers, rows, formulas, sheet = app._prepare_summary(
        src, {'action': 'summary', 'key': 'Lớp', 'value': 'Tiền'}, [list(r) for r in src['data']], keys, stats, '_EL_t', False, None)
    ok('H-10 summary: cau truc tra ve (headers/rows/formulas/sheet phu)',
       headers == ['Nhom_chuan_hoa', 'So_dong', 'Tong'] and sheet['name'] == '_EL_t' and len(rows) == 2)
    exp = {(f['row'], f['col']): f['expected'] for f in formulas}
    ok('H-11 summary: expected doc lap dung (A1: 2 dong/400, B2: 1 dong/200)',
       exp[(2, 2)] == 2 and exp[(2, 3)] == 400.0 and exp[(3, 2)] == 1 and exp[(3, 3)] == 200.0)
    ok('H-12 summary: dong tong bi bo qua va dem vao stats',
       stats.get('total_rows_skipped') == 1 and stats.get('groups') == 2)
    stats2 = {'action': 'summary', 'source_rows': 1}
    h2, r2, f2, _s2 = app._prepare_summary(
        src, {'action': 'summary', 'key': 'Lớp', 'value': 'Tiền', 'agg': 'avg'},
        [['A1', 100], ['A1', 300]], ['a1', 'a1'], stats2, '_EL_t', False, None)
    ok('H-13 summary avg: header Trung_binh + expected la trung binh',
       h2[2] == 'Trung_binh' and {(f['row'], f['col']): f['expected'] for f in f2}[(2, 3)] == 200.0)
    try:
        app._prepare_summary(src, {'action': 'summary', 'key': 'Lớp', 'value': 'Tiền'},
                             [['', 'ghi chú thường']], [''], {'action': 'summary'}, '_EL_t', False, None)
        ok('H-14 summary: khoa trong khong phai dong tong -> ValueError', False)
    except ValueError:
        ok('H-14 summary: khoa trong khong phai dong tong -> ValueError', True)

    # ---- _prepare_filter ----
    fsrc = snap(['Tên', 'Điểm'], [['An', 8.0], ['Bình', 8.5], ['Cúc', 7.0]])
    frows = [list(r) for r in fsrc['data']]
    hd, out, _sel, idx = app._prepare_filter(fsrc, {'action': 'filter', 'key': 'Điểm', 'value': '> 8'}, frows, {'action': 'filter'}, 1)
    ok('H-15 filter: "> 8" loai gia tri dung bang 8.0 (bien)',
       [r[0] for r in out] == ['Bình'] and idx == [1])
    hd, out, sel, idx = app._prepare_filter(fsrc, {'action': 'filter', 'key': 'Điểm', 'value': '>= 8', 'selected_columns': 'Điểm'}, [list(r) for r in fsrc['data']], {'action': 'filter'}, 1)
    ok('H-16 filter: ">= 8" giu ca 8.0 + chieu cot chon',
       hd == ['Điểm'] and out == [[8.0], [8.5]] and sel == ['Điểm'])
    hd, out, _sel, idx = app._prepare_filter(fsrc, {'action': 'filter', 'key': 'Tên', 'value': 'không-có-ai'}, [list(r) for r in fsrc['data']], {'action': 'filter'}, 0)
    ok('H-17 filter: khong dong nao khop -> rows rong, headers giu nguyen',
       out == [] and hd == ['Tên', 'Điểm'])

    # ---- _prepare_clean ----
    csrc = snap(['Tên'], [['  A\u200b\u00a0B '], [123], ['Sạch']])
    crows = [list(r) for r in csrc['data']]
    cstats = {'action': 'clean'}
    chd = app._prepare_clean(csrc, crows, 0, cstats)
    ok('H-18 clean: bo ky tu an + NBSP + trim, o so nguyen ven, dem changed',
       crows[0][0] == 'A B' and crows[1][0] == 123 and crows[2][0] == 'Sạch' and cstats['changed_cells'] == 1 and chd == ['Tên'])

    # ---- _collect_formats ----
    xsrc = snap(['Tên', 'Điểm'], [['An', 8.5], ['Bình', 7.0]], formats={'B2': '#,##0.0', 'B3': 'General'})
    fmts = app._collect_formats(xsrc, 'clean', [list(r) for r in xsrc['data']])
    ok('H-19 formats: chi mang format khac General cua o so',
       fmts == [{'row': 2, 'col': 2, 'format': '#,##0.0'}])
    ok('H-20 formats: action summary -> rong',
       app._collect_formats(xsrc, 'summary', []) == [])

    print(f'\nAll {len(CHECKS)} helper contract checks passed.')

if __name__ == '__main__':
    run()
