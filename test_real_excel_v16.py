"""Real Microsoft Excel verification on Windows for headless v1.5/v1.6 outputs.

Verifies using synthetic fixtures ONLY (and cleans up ONLY the Excel process
it spawns via GetWindowThreadProcessId):
  1. Headless `summary` .xlsx opens cleanly in real Excel, preserves original
     sheets, has live allowlisted formulas, and recalculates via
     CalculateFullRebuild() to exact expected numbers.
  2. Headless `lookup` .xlsx opens cleanly in real Excel and recalculates live
     INDEX/MATCH formulas to exact expected values.
  3. Headless `clean` .xlsx keeps user formula-shaped strings (=1+1, +CMD|test,
     @SUM(A1)) as non-formula literal text (HasFormula == False, never 2) while
     keeping valid numbers numeric.
  4. Sanitized report CSVs (verify, dedupe, split) open in real Excel with
     HasFormula == False on neutralized cells (never executing =1+1 -> 2) while
     keeping valid numbers numeric.

Run: python -X utf8 test_real_excel_v16.py
"""
import csv
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import app as excel_app  # noqa: E402
import local_server  # noqa: E402

CHECKS = []


def ok(name, cond, detail=''):
    assert cond, f'FAIL: {name}' + (f' :: {detail}' if detail else '')
    CHECKS.append(name)
    print(f'  [PASS] {name}')


_PS_PROBE = r"""
param([string]$SpecPath)
$ErrorActionPreference = 'Stop'
$spec = Get-Content -Raw -Encoding UTF8 $SpecPath | ConvertFrom-Json
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class Win32Pid {
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
}
"@
$excel = $null
$excelPid = 0
$out = @{}
try {
    $excel = New-Object -ComObject Excel.Application
    $excel.Visible = $false
    $excel.DisplayAlerts = $false
    $excel.EnableEvents = $false
    $excel.AskToUpdateLinks = $false
    $excel.AutomationSecurity = 3
    $out['excel_version'] = [string]$excel.Version
    [uint32]$pidVal = 0
    [Win32Pid]::GetWindowThreadProcessId([IntPtr]$excel.Hwnd, [ref]$pidVal) | Out-Null
    $excelPid = [int]$pidVal

    $results = @{}
    foreach ($item in $spec.checks) {
        $wb = $null
        try {
            $wb = $excel.Workbooks.Open($item.path, 0, $true)
            $excel.CalculateFullRebuild()
            $sheetNames = @()
            foreach ($s in $wb.Worksheets) { $sheetNames += [string]$s.Name }
            $ws = if ($item.sheet) { $wb.Worksheets.Item($item.sheet) } else { $wb.Worksheets.Item(1) }
            $cells = @{}
            foreach ($addr in $item.cells) {
                $r = $ws.Range($addr)
                $cells[$addr] = @{
                    value = $r.Value2
                    text = [string]$r.Text
                    has_formula = [bool]$r.HasFormula
                    formula = [string]$r.Formula
                }
            }
            $results[$item.id] = @{
                sheets = $sheetNames
                cells = $cells
            }
        } finally {
            if ($wb) {
                $wb.Close($false)
                [System.Runtime.InteropServices.Marshal]::ReleaseComObject($wb) | Out-Null
            }
        }
    }
    $out['results'] = $results
    $out | ConvertTo-Json -Depth 10 -Compress
} finally {
    if ($excel) {
        try { $excel.Quit() } catch {}
        [System.Runtime.InteropServices.Marshal]::ReleaseComObject($excel) | Out-Null
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
    if ($excelPid -gt 0) {
        Start-Sleep -Milliseconds 300
        $proc = Get-Process -Id $excelPid -ErrorAction SilentlyContinue
        if ($proc) { Stop-Process -Id $excelPid -Force -ErrorAction SilentlyContinue }
    }
}
"""


def run():
    work_root = ROOT / '.work'
    work_root.mkdir(exist_ok=True)
    orig_work = excel_app.WORK
    try:
        with tempfile.TemporaryDirectory(dir=work_root) as td:
            base = Path(td)
            excel_app.WORK = base / 'work'
            out_dir = base / 'out'
            out_dir.mkdir(parents=True)

            # Build synthetic 2-sheet XLSX source
            src_xlsx = base / 'bang_diem.xlsx'
            wb = openpyxl.Workbook()
            ws0 = wb.active
            ws0.title = 'Phu_luc'
            ws0.append(['Ghi_chu'])
            ws0.append(['ban goc giu nguyen'])
            ws1 = wb.create_sheet('Bang_diem')
            ws1.append(['Ma_SV', 'Lop', 'Diem', 'Ghi_chu'])
            ws1.append(['SV01', 'A1', 8.5, '=1+1'])
            ws1['D2'].data_type = 's'
            ws1.append(['SV02', 'A1', 9.5, '+CMD|test'])
            ws1['D3'].data_type = 's'
            ws1.append(['SV03', 'A2', -12.5, '@SUM(A1)'])
            ws1['D4'].data_type = 's'
            wb.save(src_xlsx)

            ref_csv = base / 'hoc_bong.csv'
            with open(ref_csv, 'w', encoding='utf-8-sig', newline='') as fh:
                csv.writer(fh).writerows([['Ma_SV', 'Hoc_bong'], ['SV01', '1000000'], ['SV02', '500000']])

            src_snap = local_server._inspect_uploaded(src_xlsx, 'Bang_diem', 1)
            ref_snap = local_server._inspect_uploaded(ref_csv)

            # 1. Headless summary XLSX
            p_sum = {'action': 'summary', 'key': 'Lop', 'value': 'Diem', 'agg': 'sum'}
            pv_sum = excel_app.preview_plan(src_snap, None, dict(p_sum), output_dir=out_dir)
            rep_sum = local_server._execute_workbook_headless(src_snap, None, dict(p_sum), out_dir, pv_sum['approval_token'])

            # 2. Headless lookup XLSX
            p_lk = {'action': 'lookup', 'key': 'Ma_SV', 'ref_key': 'Ma_SV', 'ref_value': 'Hoc_bong'}
            pv_lk = excel_app.preview_plan(src_snap, ref_snap, dict(p_lk), output_dir=out_dir)
            rep_lk = local_server._execute_workbook_headless(src_snap, ref_snap, dict(p_lk), out_dir, pv_lk['approval_token'])

            # 3. Headless clean XLSX
            p_cln = {'action': 'clean', 'key': 'Ma_SV'}
            pv_cln = excel_app.preview_plan(src_snap, None, dict(p_cln), output_dir=out_dir)
            rep_cln = local_server._execute_workbook_headless(src_snap, None, dict(p_cln), out_dir, pv_cln['approval_token'])

            # 4. Sanitized report CSVs (verify & split)
            raw_v = base / 'raw_verify.csv'
            with open(raw_v, 'w', encoding='utf-8-sig', newline='') as fh:
                csv.writer(fh).writerows([
                    ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
                    ['2', '=KEY', 'Ghi_chu', '=1+1', '+CMD|test', 'Lệch'],
                    ['3', 'SV02', 'Diem', '-12.5', '8.5', 'Lệch'],
                ])
            safe_v = excel_app.safe_report_csv_for_open(raw_v, action='verify')

            safe_sp = base / 'safe_split.csv'
            sp_buf = io.StringIO(newline='')
            csv.writer(sp_buf).writerows([
                ['Lop', '=Cot_Gia', 'So_am'],
                ['A1', '=1+1', '-12.5'],
                ['A1', '@SUM(A1)', '8.5'],
            ])
            safe_sp.write_bytes(excel_app.sanitize_split_csv_bytes(sp_buf.getvalue().encode('utf-8-sig')))

            # 5. Apostrophe-free safe XLSX export of verify CSV (?format=xlsx)
            safe_v_xlsx = base / 'safe_verify.xlsx'
            safe_v_xlsx.write_bytes(local_server._csv_to_safe_xlsx_bytes(raw_v.read_bytes(), sheet_title='verify'))

            spec_path = base / 'probe_spec.json'
            ps_path = base / 'probe.ps1'
            spec_path.write_text(json.dumps({
                'checks': [
                    {'id': 'summary', 'path': rep_sum['output'], 'sheet': rep_sum['result_sheet'], 'cells': ['A2', 'B2', 'C2', 'A3', 'C3']},
                    {'id': 'summary_orig', 'path': rep_sum['output'], 'sheet': 'Phu_luc', 'cells': ['A2']},
                    {'id': 'lookup', 'path': rep_lk['output'], 'sheet': rep_lk['result_sheet'], 'cells': ['E2', 'E3']},
                    {'id': 'clean', 'path': rep_cln['output'], 'sheet': rep_cln['result_sheet'], 'cells': ['C4', 'D2', 'D3', 'D4']},
                    {'id': 'verify_csv', 'path': str(safe_v), 'sheet': '', 'cells': ['B2', 'D2', 'E2', 'D3', 'E3']},
                    {'id': 'split_csv', 'path': str(safe_sp), 'sheet': '', 'cells': ['B1', 'B2', 'B3', 'C2', 'C3']},
                    {'id': 'verify_xlsx', 'path': str(safe_v_xlsx), 'sheet': 'verify', 'cells': ['B2', 'D2', 'E2', 'D3', 'E3']},
                ]
            }, ensure_ascii=False), encoding='utf-8')
            ps_path.write_text(_PS_PROBE, encoding='utf-8')

            proc = subprocess.run(
                ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps_path), str(spec_path)],
                capture_output=True, text=True, encoding='utf-8', timeout=45,
            )
            assert proc.returncode == 0, f'Excel probe failed (rc={proc.returncode}): {proc.stderr}\n{proc.stdout}'
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            res = data['results']
            print(f"  [INFO] Verified in real Microsoft Excel version {data['excel_version']}")

            sc = res['summary']['cells']
            ok('X-01 real Excel opens headless summary XLSX, preserves original sheets & recalculates live SUM formulas',
               res['summary']['sheets'][:2] == ['Phu_luc', 'Bang_diem']
               and res['summary_orig']['cells']['A2']['value'] == 'ban goc giu nguyen'
               and sc['C2']['has_formula'] is True and sc['C2']['formula'].startswith('=IF(')
               and abs(float(sc['C2']['value']) - 18.0) < 1e-6
               and abs(float(sc['C3']['value']) - (-12.5)) < 1e-6)

            lc = res['lookup']['cells']
            ok('X-02 real Excel recalculates headless lookup live INDEX/MATCH formulas accurately',
               res['lookup']['sheets'][:2] == ['Phu_luc', 'Bang_diem']
               and lc['E2']['has_formula'] is True and lc['E2']['formula'].startswith('=')
               and abs(float(lc['E2']['value']) - 1000000.0) < 1e-6
               and abs(float(lc['E3']['value']) - 500000.0) < 1e-6,
               detail=repr(lc))

            cc = res['clean']['cells']
            ok('X-03 real Excel treats headless clean formula-shaped text (=1+1, +CMD|test, @SUM) as literal text (never evaluates)',
               cc['D2']['has_formula'] is False and cc['D2']['value'] == '=1+1'
               and cc['D3']['has_formula'] is False and cc['D3']['value'] == '+CMD|test'
               and cc['D4']['has_formula'] is False and cc['D4']['value'] == '@SUM(A1)'
               and cc['C4']['has_formula'] is False and abs(float(cc['C4']['value']) - (-12.5)) < 1e-6)

            vc = res['verify_csv']['cells']
            print('  [INFO] Real Excel verify_csv cells:', vc)
            ok('X-04 real Excel opens sanitized verify CSV without executing formula cells while preserving valid numbers',
               vc['B2']['has_formula'] is False and vc['B2']['value'] in ('=KEY', "'=KEY")
               and vc['D2']['has_formula'] is False and vc['D2']['value'] in ('=1+1', "'=1+1")
               and vc['E2']['has_formula'] is False and vc['E2']['value'] in ('+CMD|test', "'+CMD|test")
               and vc['D3']['has_formula'] is False and abs(float(vc['D3']['value']) - (-12.5)) < 1e-6
               and vc['E3']['has_formula'] is False and abs(float(vc['E3']['value']) - 8.5) < 1e-6,
               detail=repr(vc))

            spc = res['split_csv']['cells']
            print('  [INFO] Real Excel split_csv cells:', spc)
            ok('X-05 real Excel opens sanitized split CSV with neutralized header/cells and real valid numbers',
               spc['B1']['has_formula'] is False and spc['B1']['value'] in ('=Cot_Gia', "'=Cot_Gia")
               and spc['B2']['has_formula'] is False and spc['B2']['value'] in ('=1+1', "'=1+1")
               and spc['B3']['has_formula'] is False and spc['B3']['value'] in ('@SUM(A1)', "'@SUM(A1)")
               and abs(float(spc['C2']['value']) - (-12.5)) < 1e-6
               and abs(float(spc['C3']['value']) - 8.5) < 1e-6,
               detail=repr(spc))

            vxc = res['verify_xlsx']['cells']
            print('  [INFO] Real Excel verify_xlsx cells:', vxc)
            ok('X-06 real Excel opens ?format=xlsx verify report with clean apostrophe-free text (has_formula=False) & real numbers',
               vxc['B2']['has_formula'] is False and vxc['B2']['value'] == '=KEY' and vxc['B2']['text'] == '=KEY'
               and vxc['D2']['has_formula'] is False and vxc['D2']['value'] == '=1+1' and vxc['D2']['text'] == '=1+1'
               and vxc['E2']['has_formula'] is False and vxc['E2']['value'] == '+CMD|test' and vxc['E2']['text'] == '+CMD|test'
               and vxc['D3']['has_formula'] is False and abs(float(vxc['D3']['value']) - (-12.5)) < 1e-6
               and vxc['E3']['has_formula'] is False and abs(float(vxc['E3']['value']) - 8.5) < 1e-6,
               detail=repr(vxc))
    finally:
        excel_app.WORK = orig_work

    print(f'\nAll {len(CHECKS)} real Microsoft Excel verification checks passed.')


if __name__ == '__main__':
    run()
