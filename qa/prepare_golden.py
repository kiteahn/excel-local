"""Golden harness for the prepare_sheets refactor (P3): captures
(sheets, name, stats) for a battery of plans across all four actions.
Run before and after the refactor; the dumps must be identical."""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass
import json
sys.path.insert(0, '.')
import app

def snap(path, sheet, headers, data, formats=None):
    return {'path': path, 'sheet': sheet, 'hash': 'h-' + path, 'header_row': 1,
            'headers': headers, 'data': data,
            'metadata': {'sheets': {sheet: {'formats': formats or {}}}}}

SRC = snap('src.xlsx', 'Data', ['STT', 'Mã hồ sơ', 'Họ tên', 'Lớp', 'Điểm', 'Học phí'],
           [[1, '00123', 'Nguyễn  An', 'A1', 8.5, '500.000'],
            [2, '00124', 'Trần Bình', 'A1', 6.0, '750.000'],
            [3, '00999', 'Lê Cúc', 'B2', 9.25, '1.250.500'],
            [4, '', 'Không Mã', 'B2', 4.0, '100.000'],
            [5, '00125', 'Phạm Dũng', 'A1', 8.0, '200.000']],
           formats={'E3': '#,##0.00', 'F2': '#,##0'})
REF = snap('ref.xlsx', 'Danh_muc', ['Mã hồ sơ', 'Họ tên', 'Quê quán'],
           [['00123', 'Nguyễn An', 'Huế'], ['00124', 'Trần Bình', 'Huế'], ['00124', 'Trần Cúc', 'Lào Cai']])
CLEAN_SRC = snap('c.xlsx', 'Data', ['Tên', 'Số'],
                 [['  Nguyễn\u200b Văn\u00a0A ', '1'], ['Bình thường', '2'], ['  ', '3']])
SUM_SRC = snap('s.xlsx', 'Data', ['Lớp', 'Tiền'],
               [['A1', '500.000'], ['A1', '250.000'], ['B2', '100.000'], ['', 'Tổng cộng']])

CASES = [
    ('lookup-clean', SRC, REF, {'action': 'lookup', 'key': 'Mã hồ sơ', 'ref_key': 'Mã hồ sơ', 'ref_value': 'Họ tên', 'clean_output': True}),
    ('lookup-legacy', SRC, REF, {'action': 'lookup', 'key': 'Mã hồ sơ', 'ref_key': 'Mã hồ sơ', 'ref_value': 'Họ tên', 'clean_output': False}),
    ('summary-sum', SRC, None, {'action': 'summary', 'key': 'Lớp', 'value': 'Điểm'}),
    ('summary-avg-lenient', SUM_SRC, None, {'action': 'summary', 'key': 'Lớp', 'value': 'Tiền', 'agg': 'avg', 'lenient_numbers': True}),
    ('summary-sum-lenient', SUM_SRC, None, {'action': 'summary', 'key': 'Lớp', 'value': 'Tiền', 'lenient_numbers': True}),
    ('filter-numeric', SRC, None, {'action': 'filter', 'key': 'Điểm', 'value': '> 8'}),
    ('filter-keyword', SRC, None, {'action': 'filter', 'key': 'Lớp', 'value': 'a1, b2'}),
    ('filter-notempty', SRC, None, {'action': 'filter', 'key': 'Mã hồ sơ', 'value': '*'}),
    ('filter-selected', SRC, None, {'action': 'filter', 'key': 'Điểm', 'value': '>= 6', 'selected_columns': 'Họ tên, Điểm'}),
    ('filter-none', SRC, None, {'action': 'filter', 'key': 'Lớp', 'value': 'ZZZ'}),
    ('clean', CLEAN_SRC, None, {'action': 'clean', 'key': 'Tên'}),
]

def main():
    out = []
    for label, src, ref, plan in CASES:
        try:
            sheets, name, stats = app.prepare_sheets(src, ref, plan, 'tok')
            out.append({'case': label, 'name': name, 'stats': stats, 'sheets': sheets})
        except Exception as exc:
            out.append({'case': label, 'error': f'{type(exc).__name__}: {exc}'})
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1, sort_keys=True, default=str)
    print()

if __name__ == '__main__':
    main()
