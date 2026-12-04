"""R0 equivalence harness: Python run_verify vs the Rust excel-core binary.

For every fixture case both engines reconcile the same CSV pair and the
harness compares, byte-for-byte and value-for-value:
  - the business summary dict,
  - the issues list and extra reference keys,
  - the report CSV bytes (BOM, CRLF, quoting included),
  - input files unchanged (SHA-256 before/after).
Protocol behaviour (bad JSON, unknown action, missing file/column, exit
codes, stdout purity) is checked separately at the end.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import csv
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app  # noqa: E402

BINARY = Path(__file__).resolve().parent / 'target' / 'release' / ('excel-core.exe' if os.name == 'nt' else 'excel-core')
RESULTS = []


def check(name, cond, detail=''):
    RESULTS.append((name, bool(cond)))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f' — {detail}' if detail and not cond else ''))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_csv(path, header, rows, encoding='utf-8', delimiter=','):
    with open(path, 'w', encoding=encoding, newline='') as fh:
        w = csv.writer(fh, delimiter=delimiter)
        w.writerow(header)
        w.writerows(rows)


def python_expected(src_path, ref_path, plan):
    source = app.inspect_file(src_path)
    reference = app.inspect_file(ref_path)
    checked = app.run_verify(source, reference, dict(plan))
    buf = Path(tempfile.mktemp(suffix='.csv'))
    with open(buf, 'w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'])
        for issue in checked['issues']:
            writer.writerow([issue['row'], issue['key'], issue['column'], issue['source_value'], issue['reference_value'], issue['status']])
        for key in checked['extra_ref_keys']:
            writer.writerow(['', key, '', '', '', 'Chỉ có trong file đối chiếu'])
    data = buf.read_bytes()
    buf.unlink()
    return checked, data


def rust_run(src_path, ref_path, plan, out_path, vn_dot=True, source_dialect=None, reference_dialect=None):
    compare = [c.strip() for c in str(plan.get('selected_columns', '')).split(',') if c.strip()]
    params = {
        'source': str(src_path), 'reference': str(ref_path),
        'key': plan['key'], 'ref_key': plan['ref_key'],
        'compare_columns': compare, 'output_csv': str(out_path),
        'allow_dates': bool(plan.get('allow_dates', False)),
        'vn_dot_thousands': vn_dot,
    }
    # Dialect params are only added when given, so the default call shape
    # stays byte-identical to the pre-F1 protocol (backward-compat proof).
    if source_dialect is not None:
        params['source_dialect'] = source_dialect
    if reference_dialect is not None:
        params['reference_dialect'] = reference_dialect
    req = {
        'protocol_version': 1, 'request_id': 'eq-1', 'action': 'verify_csv',
        'params': params,
    }
    proc = subprocess.run([str(BINARY)], input=json.dumps(req), capture_output=True, text=True, timeout=15)
    return proc


def run_case(name, src_path, ref_path, plan, vn_dot=True):
    print(f'Case {name}:')
    before = {p: sha(p) for p in (src_path, ref_path)}
    checked, expected_bytes = python_expected(src_path, ref_path, plan)
    out_path = Path(tempfile.mktemp(suffix='.csv'))
    proc = rust_run(src_path, ref_path, plan, out_path, vn_dot=vn_dot)
    ok_status = proc.returncode == 0
    check(f'{name}: rust exit 0', ok_status, proc.stdout[:200] + proc.stderr[:200])
    if not ok_status:
        return
    lines = proc.stdout.strip().splitlines()
    check(f'{name}: stdout is exactly one JSON line', len(lines) == 1)
    resp = json.loads(lines[0])
    result = resp['result']
    check(f'{name}: summary identical', result['summary'] == checked['summary'],
          f"rust={result['summary']} python={checked['summary']}")
    check(f'{name}: issues identical', result['issues'] == checked['issues'],
          f"rust={result['issues']} python={checked['issues']}")
    check(f'{name}: extra_ref_keys identical', result['extra_ref_keys'] == checked['extra_ref_keys'])
    check(f'{name}: report CSV byte-identical', out_path.read_bytes() == expected_bytes)
    check(f'{name}: inputs unchanged', all(sha(p) == h for p, h in before.items()))
    out_path.unlink()


def main():
    if not BINARY.exists():
        print(f'Binary not built: {BINARY}')
        return 1
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()

        # Case 1: the batch-verify fixture set as a single pair.
        ref = base / 'ref.csv'
        write_csv(ref, ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'], ['SV02', 'Bình', '7'],
            ['SV03', 'Cúc', '9'], ['SV03', 'Cúc Trùng', '9'], ['SV04', 'Dung', '6']])
        src = base / 'src.csv'
        write_csv(src, ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'], ['SV02', 'Bình', '6'],
            ['SV99', 'Không Có', '5'], ['', 'Trống', '1'], ['SV03', 'Cúc', '9']])
        plan = {'action': 'verify', 'key': 'Mã SV', 'ref_key': 'Mã SV',
                'selected_columns': 'Họ tên, Điểm'}
        run_case('basic', src, ref, plan)

        # Case 2: Unicode — NFD vs NFC, casefold edges, NBSP, zero-width.
        nfd = lambda s: unicodedata.normalize('NFD', s)
        ref2 = base / 'ref2.csv'
        write_csv(ref2, ['Mã', 'Tên'], [
            ['SV01', 'Nguyễn Văn An'], ['STRASSE', 'Straße'], ['ΟΣ', 'Sigma'], ['SV02', 'An']])
        src2 = base / 'src2.csv'
        write_csv(src2, ['Mã', 'Tên'], [
            ['sv01 ', nfd('Nguyễn Văn An')], ['strasse', 'STRASSE'],
            ['οσ', 'sigma'], ['SV02\u00a0', 'An\u200b']])
        run_case('unicode', src2, ref2, {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã',
                                         'selected_columns': 'Tên'})

        # Case 3: lenient number equivalence.
        ref3 = base / 'ref3.csv'
        write_csv(ref3, ['Mã', 'Số tiền'], [
            ['A1', '500000'], ['A2', '0.5'], ['A3', '1.5'],
            ['A4', '-1000'], ['A5', '1000000'], ['A6', '750']])
        src3 = base / 'src3.csv'
        write_csv(src3, ['Mã', 'Số tiền'], [
            ['A1', '500.000'], ['A2', '0.500'], ['A3', '1,5'],
            ['A4', '(1.000)'], ['A5', '1.000.000'], ['A6', '751']])
        plan3 = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Số tiền'}
        run_case('numbers-vndot-on', src3, ref3, plan3, vn_dot=True)

        # Case 3b: same pair with vn_dot_thousands off (Python side patched).
        original = app._vn_dot_thousands
        app._vn_dot_thousands = lambda: False
        try:
            run_case('numbers-vndot-off', src3, ref3, plan3, vn_dot=False)
        finally:
            app._vn_dot_thousands = original

        # Case 4: semicolon-delimited pair.
        ref4 = base / 'ref4.csv'
        write_csv(ref4, ['Mã', 'Điểm'], [['S1', '8'], ['S2', '7']], delimiter=';')
        src4 = base / 'src4.csv'
        write_csv(src4, ['Mã', 'Điểm'], [['S1', '8'], ['S2', '6']], delimiter=';')
        run_case('semicolon', src4, ref4, {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã',
                                           'selected_columns': 'Điểm'})

        # Case 5: UTF-16 with BOM.
        ref5 = base / 'ref5.csv'
        write_csv(ref5, ['Mã', 'Tên'], [['S1', 'Đào']], encoding='utf-16')
        src5 = base / 'src5.csv'
        write_csv(src5, ['Mã', 'Tên'], [['S1', 'Đào'], ['S2', 'Mận']], encoding='utf-16')
        run_case('utf16', src5, ref5, {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã',
                                       'selected_columns': 'Tên'})

        # Case 6: quoted fields — commas, doubled quotes, embedded newline.
        ref6 = base / 'ref6.csv'
        write_csv(ref6, ['Mã', 'Ghi chú'], [
            ['S1', 'tốt, rất tốt'], ['S2', 'nói "hay"'], ['S3', 'dòng 1\ndòng 2']])
        src6 = base / 'src6.csv'
        write_csv(src6, ['Mã', 'Ghi chú'], [
            ['S1', 'tốt, rất tốt'], ['S2', 'nói "hay"'], ['S3', 'dòng 1\ndòng khác']])
        run_case('quoted', src6, ref6, {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã',
                                        'selected_columns': 'Ghi chú'})

        # Case 7: allow_dates — DMY vs ISO in keys and compared cells.
        ref7 = base / 'ref7.csv'
        write_csv(ref7, ['Ngày', 'Số'], [['2024-02-01', '10'], ['2024-03-05', '20']])
        src7 = base / 'src7.csv'
        write_csv(src7, ['Ngày', 'Số'], [['01/02/2024', '10'], ['05/03/2024', '21']])
        run_case('dates', src7, ref7, {'action': 'verify', 'key': 'Ngày', 'ref_key': 'Ngày',
                                       'selected_columns': 'Số', 'allow_dates': True})

        # Case 8: ragged source must be rejected by both engines.
        print('Case ragged:')
        bad = base / 'bad.csv'
        bad.write_text('Mã,Tên\nS1,An,extra\n', encoding='utf-8')
        py_rejected = False
        try:
            app.inspect_file(bad)
        except ValueError:
            py_rejected = True
        proc = rust_run(bad, ref, plan, base / 'o.csv')
        check('ragged: python rejects, rust rejects with exit 1',
              py_rejected and proc.returncode == 1 and json.loads(proc.stdout)['status'] == 'error')

        # Protocol checks.
        print('Protocol:')
        p = subprocess.run([str(BINARY)], input='not json', capture_output=True, text=True, timeout=10)
        check('protocol: garbage stdin -> exit 2 + structured error',
              p.returncode == 2 and json.loads(p.stdout)['error']['code'] == 'bad_request')
        p = subprocess.run([str(BINARY)], input=json.dumps({'protocol_version': 1, 'request_id': 'x', 'action': 'nope', 'params': {}}),
                           capture_output=True, text=True, timeout=10)
        check('protocol: unknown action -> exit 2', p.returncode == 2 and json.loads(p.stdout)['error']['code'] == 'unknown_action')
        p = subprocess.run([str(BINARY)], input=json.dumps({'protocol_version': 99, 'request_id': 'x', 'action': 'verify_csv', 'params': {}}),
                           capture_output=True, text=True, timeout=10)
        check('protocol: wrong version -> exit 2', p.returncode == 2)
        proc = rust_run(base / 'missing.csv', ref, plan, base / 'o.csv')
        check('protocol: missing file -> exit 1 io_error',
              proc.returncode == 1 and json.loads(proc.stdout)['error']['code'] == 'io_error')
        bad_plan = dict(plan, key='Không Có Cột Này')
        proc = rust_run(src, ref, bad_plan, base / 'o.csv')
        check('protocol: missing column -> exit 1 missing_column',
              proc.returncode == 1 and json.loads(proc.stdout)['error']['code'] == 'missing_column')

    failed = [n for n, okk in RESULTS if not okk]
    print(f'\n{len(RESULTS) - len(failed)}/{len(RESULTS)} equivalence checks passed.')
    if failed:
        print('FAILED:', *failed, sep='\n  ')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
