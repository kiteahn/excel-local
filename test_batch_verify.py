"""Batch verification tests (phase: Batch cho Kiểm chứng đối chiếu).

Runs execute_batch with action='verify' over a folder of CSV sources
against one reference CSV, on the pure-Python CSV path (no Excel needed).
Covers the CTO acceptance groups: per-file isolation (a failure between
successes), reconciliation accuracy fixtures, auditable roll-up totals,
read-only guarantee via before/after hashes, and usage batch flags.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import hashlib
import json
import tempfile
from pathlib import Path

import app

CHECKS = []

def ok(name, cond):
    assert cond, name
    CHECKS.append(name); print(f'  [PASS] {name}')

def write_csv(path, header, rows):
    lines = [','.join(header)] + [','.join(str(c) for c in r) for r in rows]
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def run():
    original_work = app.WORK
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        src_dir = base / 'sources'; src_dir.mkdir()
        out_dir = base / 'out'
        ref = base / 'ref.csv'
        write_csv(ref, ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'],
            ['SV02', 'Bình', '7'],
            ['SV03', 'Cúc', '9'],
            ['SV03', 'Cúc Trùng', '9'],
        ])
        write_csv(src_dir / 'aa_broken.csv', ['x'], [])  # replaced by garbage below
        (src_dir / 'aa_broken.csv').write_bytes(b'\xff\xfe\x00garbage\x00\x01')
        write_csv(src_dir / 'a_match.csv', ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'], ['SV02', 'Bình', '7']])
        write_csv(src_dir / 'b_mismatch.csv', ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV01', 'An', '8'], ['SV02', 'Bình', '6']])
        write_csv(src_dir / 'c_mixed.csv', ['Mã SV', 'Họ tên', 'Điểm'], [
            ['SV99', 'Không Có', '5'], ['', 'Trống', '1'], ['SV03', 'Cúc', '9']])
        write_csv(src_dir / 'd_nokey.csv', ['Code', 'Họ tên', 'Điểm'], [
            ['X1', 'An', '8']])
        write_csv(src_dir / 'e_nocompare.csv', ['Mã SV', 'Họ tên'], [
            ['SV01', 'An']])

        watched = [ref] + sorted(src_dir.iterdir())
        hashes_before = {p.name: sha(p) for p in watched}

        plan = {'action': 'verify', 'key': 'Mã SV', 'ref_key': 'Mã SV', 'ref_value': '',
                'selected_columns': 'Họ tên, Điểm', 'message': 'batch verify test'}
        report = app.execute_batch(src_dir, reference_path=ref, plan=dict(plan), output_dir=out_dir)

        by_name = {r['file']: r for r in report['results']}
        ok('BV-01 batch verify: 3 thanh cong / 3 that bai, loi khong dung cac file sau',
           report['succeeded'] == 3 and report['failed'] == 3)
        ok('BV-02 thu tu co lap: file hong dau tien, cac file sau van thanh cong',
           by_name['aa_broken.csv']['status'] == 'failed' and by_name['a_match.csv']['status'] == 'success'
           and by_name['c_mixed.csv']['status'] == 'success')
        ok('BV-03 file thieu cot khoa that bai voi loi ro rang',
           by_name['d_nokey.csv']['status'] == 'failed' and 'Mã SV' in (by_name['d_nokey.csv']['error'] or ''))
        ok('BV-04 file thieu cot so that bai rieng',
           by_name['e_nocompare.csv']['status'] == 'failed' and by_name['e_nocompare.csv']['error'])
        ok('BV-05 moi file thanh cong co bao cao CSV rieng, file loi khong co output',
           all(Path(by_name[n]['output']).exists() for n in ('a_match.csv', 'b_mismatch.csv', 'c_mixed.csv'))
           and all(by_name[n]['output'] is None for n in ('aa_broken.csv', 'd_nokey.csv', 'e_nocompare.csv')))

        totals = report['verify_totals']
        ok('BV-06 tong hop verify: files_processed/succeeded/failed',
           totals['files_processed'] == 6 and totals['files_succeeded'] == 3 and totals['files_failed'] == 3)
        ok('BV-07 tong hop verify: matched=3, mismatched=1, missing=1, duplicate=1, empty=1, cells_mismatch=1',
           totals['rows_matched'] == 3 and totals['rows_mismatched'] == 1 and totals['missing_reference'] == 1
           and totals['duplicate_keys'] == 1 and totals['empty_keys'] == 1 and totals['cells_mismatch'] == 1)
        summed = {'rows_matched': 0, 'rows_mismatched': 0, 'missing_reference': 0, 'duplicate_keys': 0, 'empty_keys': 0}
        key_map = {'rows_matched': 'matched_rows', 'rows_mismatched': 'mismatch_rows', 'missing_reference': 'missing_rows',
                   'duplicate_keys': 'duplicate_ref_rows', 'empty_keys': 'blank_key_rows'}
        for r in report['results']:
            if r['status'] == 'success':
                for tk, sk in key_map.items():
                    summed[tk] += (r.get('stats') or {}).get(sk, 0)
        ok('BV-08 so lieu tong khop tong hop chi tiet tung file',
           all(totals[k] == v for k, v in summed.items()))

        saved = json.loads(Path(report['report_file']).read_text(encoding='utf-8'))
        ok('BV-09 JSON tong tren dia co verify_totals + thong tin doi chieu',
           saved['verify_totals'] == totals and saved['verify_key'] == 'Mã SV' and saved['reference_file'].endswith('ref.csv'))

        ok('BV-10 chi doc: hash moi file nguon + file doi chieu khong doi',
           all(sha(p) == hashes_before[p.name] for p in watched))

        events = [json.loads(ln) for ln in (app.WORK / 'usage-log.jsonl').read_text(encoding='utf-8').splitlines() if ln.strip()]
        verify_events = [e for e in events if e.get('action') == 'verify']
        ok('BV-11 usage: 3 su kien verify, tat ca batch=True va success',
           len(verify_events) == 3 and all(e.get('batch') and e.get('status') == 'success' for e in verify_events))

        # Second batch: plan written with case-variant column names must
        # still resolve (validate_plan canonicalizes both sides equally).
        src2 = base / 'sources2'; src2.mkdir()
        write_csv(src2 / 'only.csv', ['Mã SV', 'Họ tên', 'Điểm'], [['SV01', 'An', '8']])
        plan2 = dict(plan, selected_columns='họ tên, điểm')
        report2 = app.execute_batch(src2, reference_path=ref, plan=plan2, output_dir=base / 'out2')
        ok('BV-12 ten cot trong plan khac hoa/thuong van anh xa dung hai phia',
           report2['succeeded'] == 1 and report2['verify_totals']['rows_matched'] == 1)

        # Batch without a reference file must be rejected up front.
        try:
            app.execute_batch(src2, reference_path=None, plan=dict(plan), output_dir=base / 'out3')
            ok('BV-13 verify batch khong co file doi chieu -> ValueError', False)
        except ValueError:
            ok('BV-13 verify batch khong co file doi chieu -> ValueError', True)

    app.WORK = original_work
    print(f'\nAll {len(CHECKS)} batch verify checks passed.')

if __name__ == '__main__':
    run()
