"""Regression tests for the CRLF delimiter-sniffing bug (R4.1).

Found by differential fuzzing (qa/diff_fuzz.py, seed 20261127): valid
semicolon CSVs written with CRLF line endings — exactly what Excel on
Windows exports — whose cells contain many commas (Vietnamese decimal
commas like 1.234,56) made csv.Sniffer fail on the raw sample, so
load_csv fell back to the comma dialect and rejected the file as
ragged. The fix normalises line endings in the sniff SAMPLE only.

Covers the CTO acceptance list: CRLF regression, decimal-comma values
preserved, commas inside cells, LF parity, CR-only files, quoted and
multiline fields, NBSP/zero-width preservation at parse level, the
8192-char sample boundary, and an end-to-end verify with a
hand-computed oracle summary.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import tempfile
from pathlib import Path

import app

CHECKS = []


def ok(name, cond):
    assert cond, name
    CHECKS.append(name)
    print(f'  [PASS] {name}')


HEADER = ['Mã', 'Họ tên', 'Số tiền', 'Ghi chú']
ROWS = [
    ['SV01', 'Nguyễn Văn A', '1.234,56', 'a,b'],
    ['SV02', 'Trần Thị B', '500.000', 'x;y'],
    ['SV03', 'Lê Văn C', '0.500', 'Đào\u00a0Hoa'],
    ['SV04', 'Phạm D', '2.000,75', 'Ký\u200bHiệu'],
]


def render(rows, eol, delimiter=';'):
    lines = [delimiter.join(HEADER)]
    for row in rows:
        cells = [f'"{c}"' if delimiter in c else c for c in row]
        lines.append(delimiter.join(cells))
    return (eol.join(lines) + eol).encode('utf-8')


def run():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 1) CRLF semicolon file (the bug): inspects, headers and cells exact.
        crlf = base / 'crlf.csv'
        crlf.write_bytes(render(ROWS, '\r\n'))
        snap = app.inspect_file(crlf)
        ok('CRLF ";" file inspects successfully', snap['headers'] == HEADER)
        ok('parsed cells equal the written values exactly',
           snap['data'] == ROWS)
        ok('decimal comma value preserved verbatim', snap['data'][0][2] == '1.234,56')
        ok('NBSP and zero-width characters preserved at parse level',
           snap['data'][2][3] == 'Đào\u00a0Hoa' and snap['data'][3][3] == 'Ký\u200bHiệu')

        # 2) LF twin parses identically (no regression).
        lf = base / 'lf.csv'
        lf.write_bytes(render(ROWS, '\n'))
        ok('LF twin parses identically', app.inspect_file(lf)['data'] == ROWS)

        # 3) CR-only line endings get their own check.
        cr = base / 'cr.csv'
        cr.write_bytes(render(ROWS, '\r'))
        ok('CR-only ";" file inspects with exact cells',
           app.inspect_file(cr)['data'] == ROWS)

        # 4) Quoted multiline field keeps its embedded CRLF as content.
        multi = base / 'multi.csv'
        multi.write_bytes(('Mã;Ghi chú\r\nSV01;"dòng một\r\ndòng hai"\r\nSV02;thường\r\n').encode('utf-8'))
        msnap = app.inspect_file(multi)
        ok('quoted multiline field survives as one cell',
           msnap['data'][0][1] == 'dòng một\r\ndòng hai' and len(msnap['data']) == 2)

        # 5) End-to-end verify on the CRLF fixture vs a hand-computed oracle:
        # one amount differs (SV02), everything else reconciles.
        ref_rows = [list(r) for r in ROWS]
        ref_rows[1][2] = '499.999'
        ref = base / 'ref.csv'
        ref.write_bytes(render(ref_rows, '\r\n'))
        checked = app.run_verify(snap, app.inspect_file(ref),
                                 {'key': 'Mã', 'ref_key': 'Mã',
                                  'selected_columns': 'Họ tên, Số tiền, Ghi chú',
                                  'allow_dates': False})
        s = checked['summary']
        ok('verify oracle: totals', s['source_rows'] == 4 and s['reference_rows'] == 4)
        ok('verify oracle: exactly one mismatched row/cell',
           s['mismatch_rows'] == 1 and s['cells_mismatch'] == 1 and s['matched_rows'] == 3)

        # 6) Sample boundary: discriminating structure late in the sample
        # (long first data cell, ~7.9k chars) still detects ';'.
        long_cell = 'x' * 7900
        near = base / 'near_boundary.csv'
        near.write_bytes(('Mã;Ghi chú;Số tiền\r\n'
                          f'SV01;{long_cell};1.234,56\r\n'
                          'SV02;ngắn;2,5\r\n').encode('utf-8'))
        nsnap = app.inspect_file(near)
        ok('near-boundary sample still detects ";"',
           nsnap['headers'] == ['Mã', 'Ghi chú', 'Số tiền'] and nsnap['data'][0][2] == '1.234,56')

        # 7) Beyond the sample: a comma-only banner longer than 8192 chars
        # hides the ';' header. Locked behaviour: the app must FAIL SAFE
        # (ragged error), never silently mis-parse with the wrong dialect.
        banner = ','.join(['banner'] * 1500)  # ~10.5k chars, commas only
        beyond = base / 'beyond_boundary.csv'
        beyond.write_bytes((banner + '\r\n' + render(ROWS, '\r\n').decode('utf-8')).encode('utf-8'))
        try:
            app.inspect_file(beyond)
            raised = False
        except ValueError:
            raised = True
        ok('beyond-boundary input fails safe instead of mis-parsing', raised)

        # 8) Semicolon CSV with quoted multiline fields + doubled-quote formula text
        # containing commas (where csv.Sniffer mis-detects ',' from "","" inside quotes)
        # still detects ';' cleanly.
        semi_ml = base / 'semi_multiline_hyperlink.csv'
        ml_lines = ['Ma_KH;Chi_nhanh;So_tien;Ghi_chu']
        for i in range(1, 130):
            if i % 25 == 0:
                note = f'"Đơn hàng dòng {i}\nGhi chú chi nhánh CN-1"'
            elif i % 12 == 0:
                note = '"=HYPERLINK(""http://x"",""click"")"'
            else:
                note = f'Khách hàng {i}'
            ml_lines.append(f'{i:06d};CN-{(i % 4) + 1};{i * 1000};{note}')
        semi_ml.write_bytes(('\r\n'.join(ml_lines) + '\r\n').encode('utf-8-sig'))
        ml_snap = app.inspect_file(semi_ml)
        ok('semicolon CSV with multiline + quoted HYPERLINK(",") detects ";"',
           ml_snap['headers'] == ['Ma_KH', 'Chi_nhanh', 'So_tien', 'Ghi_chu']
           and ml_snap['dialect']['delimiter'] == ';'
           and ml_snap['data'][24][3] == 'Đơn hàng dòng 25\nGhi chú chi nhánh CN-1'
           and ml_snap['data'][11][3] == '=HYPERLINK("http://x","click")')

        # 9) Combined Vietnamese/Excel CSV: UTF-8 BOM + ';' + CRLF + quoted fields
        # containing commas and embedded CRLF + decimal-comma numbers reconciled
        # against a standard comma/dot reference without losing BOM or verbatim text.
        vn_bom = base / 'vn_excel_bom_semi.csv'
        vn_bom.write_bytes((
            'Mã;Số tiền;Ghi chú\r\n'
            'SV01;1.234,56;"Hà Nội, Q1\r\nGhi chú, dòng 2"\r\n'
            'SV02;-12,5;"Đà Nẵng, miền Trung"\r\n'
            'SV03;0,75;"TP.HCM, Q3"\r\n'
        ).encode('utf-8-sig'))
        vn_ref = base / 'vn_excel_ref_comma.csv'
        vn_ref.write_bytes((
            'Mã,Số tiền,Ghi chú\n'
            'SV01,1234.56,"Hà Nội, Q1\r\nGhi chú, dòng 2"\n'
            'SV02,-12.5,"Đà Nẵng, miền Trung"\n'
            'SV03,0.76,"TP.HCM, Q3"\n'
        ).encode('utf-8'))
        vn_snap = app.inspect_file(vn_bom)
        vn_chk = app.run_verify(vn_snap, app.inspect_file(vn_ref), {
            'key': 'Mã', 'ref_key': 'Mã',
            'selected_columns': 'Số tiền, Ghi chú', 'allow_dates': False,
        })
        ok('UTF-8 BOM + ";" + quoted comma/CRLF + decimal-comma parses & verifies accurately',
           vn_snap['headers'] == ['Mã', 'Số tiền', 'Ghi chú']
           and not vn_snap['headers'][0].startswith('\ufeff')
           and vn_snap['dialect']['delimiter'] == ';'
           and vn_snap['data'][0] == ['SV01', '1.234,56', 'Hà Nội, Q1\r\nGhi chú, dòng 2']
           and vn_snap['data'][1] == ['SV02', '-12,5', 'Đà Nẵng, miền Trung']
           and vn_chk['summary']['matched_rows'] == 2
           and vn_chk['summary']['mismatch_rows'] == 1
           and vn_chk['issues'][0]['source_value'] == '0,75'
           and vn_chk['issues'][0]['reference_value'] == '0.76')

        # 10) >8192-char UTF-8 BOM ';' CSV whose 8192-char sniff boundary lands inside
        # a quoted 3-line multiline field (leaving an unclosed quote in probe) still detects ';'.
        vn_big = base / 'vn_excel_bom_8192_multiline.csv'
        big_lines = ['Mã;Số tiền;Ghi chú']
        for i in range(1, 33):
            big_lines.append(
                f'SV{i:02d};1.234,56;"Địa chỉ: Q1, TP.HCM ' + ('a' * 40)
                + '\r\nGhi chú: =HYPERLINK(""http://x"",""y"") ' + ('b' * 180)
                + '\r\nDòng 3"'
            )
        big_text = '\r\n'.join(big_lines) + '\r\n'
        vn_big.write_bytes(big_text.encode('utf-8-sig'))
        big_snap = app.inspect_file(vn_big)
        ok('>8192-char UTF-8 BOM ";" CSV cut mid-quoted-multiline still detects ";"',
           len(big_text) > 8192
           and big_snap['headers'] == ['Mã', 'Số tiền', 'Ghi chú']
           and big_snap['dialect']['delimiter'] == ';'
           and len(big_snap['data']) == 32
           and big_snap['data'][0][1] == '1.234,56'
           and '=HYPERLINK("http://x","y")' in big_snap['data'][31][2])

    print(f'\nAll {len(CHECKS)} CSV delimiter checks passed.')


if __name__ == '__main__':
    run()
