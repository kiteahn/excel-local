"""Workstream B — Windows follow-up checks W-B01/W-B02/W-B03.

CTO verdict 27/11/2026: the three INCONCLUSIVE items of the Linux
audit become mandatory Windows validation. This harness runs the
app's REAL flow (inspect -> preview -> execute through the Excel COM
bridge) and re-reads the produced workbook with an independent reader
(openpyxl). Evidence only: it never patches the bridge.

Run on Windows with Excel installed:
    python -X utf8 qa\\windows_wb_checks.py
Writes qa/windows_wb_checks_results.json. Exit code 1 only when
W-B01 finds a live formula created from source data (CTO: stop CSV ->
workbook acceptance in that case) or when the harness itself cannot
run; W-B02/W-B03 are evidence recordings.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402

RESULTS = []
FORMULA_STRINGS = ['=1+1', '@SUM(A1:A2)', '+2+2', '-3+3']


def record(check, verdict, evidence):
    RESULTS.append({'check': check, 'verdict': verdict, 'evidence': evidence})
    print(f'[{verdict}] {check} — {evidence}')


def find_output(out_dir):
    files = sorted(Path(out_dir).glob('*.xlsx'), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def wb01(base):
    src = base / 'wb01_injection.csv'
    lines = ['Mã,Ghi chú', 'SV00,Văn bản thường'] + [f'SV{i:02d},{s}' for i, s in enumerate(FORMULA_STRINGS, 1)]
    src.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    snap = app.inspect_file(src)
    plan = {'action': 'clean', 'key': 'Mã', 'value': '', 'ref_key': '', 'ref_value': '',
            'message': '', 'selected_columns': ''}
    out_dir = base / 'wb01_out'
    out_dir.mkdir()
    preview = app.preview_plan(snap, None, dict(plan), output_dir=out_dir)
    tok = preview['approval_token']
    app.execute(snap, None, dict(plan), output_dir=out_dir, approval_token=tok)
    out_file = find_output(out_dir)
    if out_file is None:
        record('W-B01', 'ERROR', 'execute produced no .xlsx output')
        return False
    import openpyxl
    wb = openpyxl.load_workbook(str(out_file), data_only=False)
    ws = wb.active
    found = {}
    for row in ws.iter_rows():
        for cell in row:
            if isinstance(cell.value, str):
                for s in FORMULA_STRINGS:
                    if cell.value.strip() == s or (s.startswith('@') and cell.value.strip() == '=' + s[1:]):
                        found[s] = {'coordinate': cell.coordinate, 'data_type': cell.data_type, 'stored': cell.value}
    wb.close()
    live = {s: f for s, f in found.items() if f['data_type'] == 'f'}
    if live:
        record('W-B01', 'FAIL-FORMULA-INJECTION',
               f'source strings became LIVE formulas in {out_file.name}: {json.dumps(live, ensure_ascii=False)} — CTO rule: stop CSV->workbook acceptance, open a finding with this reproduction')
        return False
    record('W-B01', 'PASS',
           f'all formula-shaped strings stored as literal text in {out_file.name}: {json.dumps(found, ensure_ascii=False)}')
    return True


def make_cached_fixture(path):
    """Create an xlsx whose formula cell HAS a cached value, using
    Excel itself through PowerShell COM (openpyxl cannot write caches)."""
    ps = (
        "$xl = New-Object -ComObject Excel.Application; $xl.Visible = $false; "
        "$wb = $xl.Workbooks.Add(); $ws = $wb.Worksheets.Item(1); "
        "$ws.Cells.Item(1,1) = 'Ma'; $ws.Cells.Item(1,2) = 'Diem'; "
        "$ws.Cells.Item(2,1) = 'SV01'; $ws.Cells.Item(2,2) = 3; "
        "$ws.Cells.Item(3,1) = 'SV02'; $ws.Cells.Item(3,2) = 4; "
        "$ws.Cells.Item(4,1) = 'Tong'; $ws.Cells.Item(4,2).Formula = '=SUM(B2:B3)'; "
        f"$wb.SaveAs('{path}', 51); $wb.Close(); $xl.Quit()"
    )
    subprocess.run(['powershell', '-NoProfile', '-Command', ps], check=True, timeout=120)


def wb02(base):
    import openpyxl
    # (a) formula WITHOUT cached value (openpyxl-written)
    nocache = base / 'wb02_nocache.xlsx'
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['Ma', 'Diem'])
    ws.append(['SV01', 3])
    ws.append(['SV02', 4])
    ws.append(['Tong', '=SUM(B2:B3)'])
    wb.save(nocache)
    # (b) formula WITH cached value (Excel-written)
    cached = base / 'wb02_cached.xlsx'
    make_cached_fixture(cached)
    wbv = openpyxl.load_workbook(str(cached), data_only=False)
    expr = wbv.active['B4'].value
    wbv.close()
    wbv = openpyxl.load_workbook(str(cached), data_only=True)
    cache_val = wbv.active['B4'].value
    wbv.close()
    for label, path in (('no-cache', nocache), ('with-cache', cached)):
        try:
            bridge_val = app.inspect_file(path)['rows'][3][1]
        except Exception as exc:
            bridge_val = f'{type(exc).__name__}: {str(exc)[:80]}'
        try:
            lenient_val = app.inspect_file(path, lenient=True)['rows'][3][1]
        except Exception as exc:
            lenient_val = f'{type(exc).__name__}: {str(exc)[:80]}'
        record('W-B02', 'RECORDED',
               f'{label}: formula={expr if label == "with-cache" else "=SUM(B2:B3)"!r} cached={cache_val if label == "with-cache" else None!r} '
               f'bridge(default) value={bridge_val!r} lenient value={lenient_val!r}')


def wb03(base):
    import datetime
    import openpyxl
    path = base / 'wb03_formats.xlsx'
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['Ma', 'Ty le', 'Ngay', 'So', 'Loi'])
    ws.append(['SV01', 0.5, datetime.date(2026, 1, 15), 1234.5, None])
    ws['B2'].number_format = '0%'
    ws['D2'].number_format = '#,##0.00'
    ws['E2'] = '#DIV/0!'
    ws['E2'].data_type = 'e'
    wb.save(path)
    for mode, kwargs in (('default(bridge)', {}), ('lenient', {'lenient': True})):
        try:
            row = app.inspect_file(path, **kwargs)['rows'][0]
            record('W-B03', 'RECORDED', f'{mode}: app sees Ty le={row[1]!r} Ngay={row[2]!r} So={row[3]!r} Loi={row[4]!r}')
        except Exception as exc:
            record('W-B03', 'RECORDED', f'{mode}: {type(exc).__name__}: {str(exc)[:80]}')
    # verify semantics: percent-formatted 0.5 against text references
    src = app.inspect_file(path, lenient=True)
    for ref_text in ('50%', '0.5', '0,5'):
        ref = base / f'wb03_ref_{ref_text.replace("%", "pct").replace(",", "_")}.csv'
        ref.write_text(f'Ma,Ty le\nSV01,{ref_text}\n', encoding='utf-8')
        rsnap = app.inspect_file(ref)
        plan = {'action': 'verify', 'key': 'Ma', 'ref_key': 'Ma', 'selected_columns': 'Ty le'}
        totals = app.run_verify(src, rsnap, plan)
        record('W-B03', 'RECORDED',
               f'verify percent-cell 0.5 (lenient source) vs reference text {ref_text!r}: totals={totals}')


def main():
    if sys.platform != 'win32':
        print('W-B checks require Windows + Excel (the COM bridge). Refusing to fake a result on this platform.')
        return 2
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        ok = wb01(base)
        wb02(base)
        wb03(base)
    out = Path(__file__).with_name('windows_wb_checks_results.json')
    out.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'W-B results written to {out}')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
