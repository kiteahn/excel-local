"""CTO M1 edge-condition tests (verdict 2026-11-27 23:19).

Covers the mandatory conditions attached to F1/F3/F4/F2a/F5:
composite-key delimiter collisions, cross-side normalization,
Unicode NFC/casefold behavior, Windows reserved filenames,
trailing dot/space trimming, output-path containment, atomic split
output on mid-write failure, and template token isolation.

Run: python3 -X utf8 test_cto_m1_edges.py
"""
import hashlib
import sys
import tempfile
import unicodedata
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app  # noqa: E402

PASS = 0


def ok(name, cond):
    global PASS
    assert cond, f'FAIL: {name}'
    PASS += 1
    print(f'PASS {name}')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()

    print('--- composite key collisions (F3 + F1 condition) ---')
    col = base / 'col.csv'
    col.write_text('A,B,V\nA ␟ B,C,1\nA,B ␟ C,2\nA,B␟C,3\nA␟B,C,4\n', encoding='utf-8')
    csnap = app.inspect_file(col)
    keys = app._composite_keys(csnap, ['A', 'B'])
    ok('E-01 all four separator-bearing tuples stay distinct', len(set(keys)) == 4 and all(keys))
    sheets, name, stats = app.prepare_sheets(csnap, None,
        {'action': 'summary', 'key': 'A, B', 'value': 'V', 'agg': 'sum'}, 'c1')
    ok('E-02 summary sees 4 groups, not a merged collision', stats['groups'] == 4)

    print('--- F1 normalization across both sides ---')
    src = base / 'n_src.csv'
    nfd_name = unicodedata.normalize('NFD', 'Nguyễn')
    src.write_text(f'Mã,Lớp,Tên\n sv01 ,a1,{nfd_name}\nSV02,,Thiếu lớp\nSV03,null,Khớp literal\n',
                   encoding='utf-8')
    ref = base / 'n_ref.csv'
    ref.write_text('Mã,Lớp,Điểm\nSV01,A1,8\nSV03,null,9\n', encoding='utf-8')
    ssnap = app.inspect_file(src)
    rsnap = app.inspect_file(ref)
    sheets, name, stats = app.prepare_sheets(ssnap, rsnap,
        {'action': 'lookup', 'key': 'Mã, Lớp', 'ref_key': 'Mã, Lớp', 'ref_value': 'Điểm'}, 'n1')
    res = next(s for s in sheets if s['name'] == 'Ket_qua_n1')
    status_col = res['rows'][0].index('Trạng thái đối chiếu')
    statuses = [r[status_col] for r in res['rows'][1:]]
    ok('E-03 trim + casefold pair matches across sides', statuses[0] == 'KHOP')
    ok('E-04 blank component is KHOA_TRONG, never matched to a literal', statuses[1] == 'KHOA_TRONG')
    ok("E-05 literal 'null' component matches 'null', not treated as blank", statuses[2] == 'KHOP')
    ok('E-06 matched values are the pair-correct ones',
       sorted(str(f['expected']) for f in res['formulas']) == ['8', '9'])

    print('--- F4 Unicode behavior ---')
    usrc = base / 'u.csv'
    nfc = 'ĐIỂM'
    nfd = unicodedata.normalize('NFD', 'điểm')
    usrc.write_text(f'Mã,Tên\n{nfc},An\n{nfd},Bình\nĐIỂM,Chi\n', encoding='utf-8')
    usnap = app.inspect_file(usrc)
    out = app.run_scan(usnap, {'action': 'scan', 'key': 'Mã', 'selected_columns': ''})
    ok('E-07 NFC/NFD/casefold variants of one key form ONE duplicate group',
       out['summary']['duplicate_groups'] == 1 and out['summary']['duplicate_rows'] == 2)
    h0 = sha(usrc)
    out_dir = base / 'uout'
    plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên'}
    preview = app.preview_plan(usnap, None, dict(plan), output_dir=out_dir)
    app.execute(usnap, None, dict(plan), output_dir=out_dir, approval_token=preview['approval_token'])
    ok('E-08 source byte-identical after a scan that found issues', sha(usrc) == h0)

    print('--- F2a filesystem safety ---')
    used = set()
    ok('E-09 reserved device names get a prefix',
       app._split_filename('CON', used) == 'nhom_CON.csv'
       and app._split_filename('nul', used) == 'nhom_nul.csv'
       and app._split_filename('COM1', used) == 'nhom_COM1.csv')
    used = set()
    ok('E-10 trailing dots/spaces trimmed like Windows would',
       app._split_filename('A1. ', used) == 'A1.csv' and app._split_filename('A2 .', used) == 'A2.csv')
    used = set()
    evil = app._split_filename('../../evil', used)
    ok('E-11 path separators cannot escape the output folder', '/' not in evil and '\\' not in evil)
    ok('E-12 filename length stays Windows-friendly', len(app._split_filename('x' * 300, set())) <= 64 + 4)

    print('--- F2a atomic output on mid-write failure ---')
    fsrc = base / 'f.csv'
    fsrc.write_text('Lớp,Tên\nA1,An\nA2,Bình\nA3,Chi\n', encoding='utf-8')
    fsnap = app.inspect_file(fsrc)
    plan = {'action': 'split', 'key': 'Lớp'}
    out_dir = base / 'fout'
    preview = app.preview_plan(fsnap, None, dict(plan), output_dir=out_dir)
    real_writer = app.csv.writer
    calls = {'n': 0}

    def flaky_writer(*a, **kw):
        calls['n'] += 1
        if calls['n'] == 2:
            raise OSError('simulated disk failure')
        return real_writer(*a, **kw)

    with mock.patch.object(app.csv, 'writer', flaky_writer):
        try:
            app.execute(fsnap, None, dict(plan), output_dir=out_dir,
                        approval_token=preview['approval_token'])
            ok('E-13 mid-write failure surfaces as an error', False)
        except OSError:
            ok('E-13 mid-write failure surfaces as an error', True)
    leftovers = [p.name for p in out_dir.iterdir()] if out_dir.exists() else []
    ok('E-14 no final folder, temp folder, or report left behind',
       leftovers == [] or all(name.endswith('.json') is False and 'split' not in name for name in leftovers))
    ok('E-15 output directory holds nothing at all after the failure', leftovers == [])

    print('--- F5 token isolation across files/sessions ---')
    app.save_template('Quét nhanh', {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên'})
    fa = base / 'fa.csv'
    fa.write_text('Mã,Tên,Điểm\nSV01,An,8\nSV01,Bình,7\n', encoding='utf-8')
    fb = base / 'fb.csv'
    fb.write_text('Mã,Tên,Điểm\nSV09,Chi,9\nSV09,Dũng,6\n', encoding='utf-8')
    snap_a = app.inspect_file(fa)
    snap_b = app.inspect_file(fb)
    plan_a = app.apply_template('Quét nhanh', snap_a)
    ok('E-16 applied template plan carries no approval token', 'approval_token' not in plan_a)
    out_dir = base / 'tout'
    prev_a = app.preview_plan(snap_a, None, dict(plan_a), output_dir=out_dir)
    plan_b = app.apply_template('Quét nhanh', snap_b)
    try:
        app.execute(snap_b, None, dict(plan_b), output_dir=out_dir,
                    approval_token=prev_a['approval_token'])
        ok("E-17 file A's token cannot execute the template on file B", False)
    except ValueError:
        ok("E-17 file A's token cannot execute the template on file B", True)
    prev_b = app.preview_plan(snap_b, None, dict(plan_b), output_dir=out_dir)
    rep = app.execute(snap_b, None, dict(plan_b), output_dir=out_dir,
                      approval_token=prev_b['approval_token'])
    ok('E-18 a fresh preview + token for file B executes normally', Path(rep['output']).exists())

    print('--- atomic CSV+JSON report publication (verify/scan/dedupe/split) ---')
    v_src = base / 'av_src.csv'
    v_ref = base / 'av_ref.csv'
    v_src.write_text('Mã,Tên,Điểm\nSV01,An,8\nSV01,An,8\nSV02,Bình,9\n', encoding='utf-8')
    v_ref.write_text('Mã,Tên,Điểm\nSV01,An,8\nSV02,Bình,7\n', encoding='utf-8')
    v_snap = app.inspect_file(v_src)
    r_snap = app.inspect_file(v_ref)

    real_write_text = Path.write_text

    def fail_report_json(self, *a, **kw):
        if '.json.tmp-' in self.name:
            raise OSError('simulated json report failure')
        return real_write_text(self, *a, **kw)

    atomic_cases = [
        ('E-19 verify JSON failure cleans orphan CSV & temp',
         v_snap, r_snap, {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Điểm'}),
        ('E-20 scan JSON failure cleans orphan CSV & temp',
         v_snap, None, {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên'}),
        ('E-21 dedupe JSON failure cleans orphan CSV & temp',
         v_snap, None, {'action': 'dedupe', 'key': 'Mã', 'selected_columns': 'Tên'}),
        ('E-22 split JSON failure cleans orphan folder & temp',
         v_snap, None, {'action': 'split', 'key': 'Mã'}),
    ]
    for label, s_arg, r_arg, p_arg in atomic_cases:
        aout = base / ('aout_' + p_arg['action'])
        prev = app.preview_plan(s_arg, r_arg, dict(p_arg), output_dir=aout)
        with mock.patch.object(Path, 'write_text', fail_report_json):
            raised = False
            try:
                app.execute(s_arg, r_arg, dict(p_arg), output_dir=aout, approval_token=prev['approval_token'])
            except OSError:
                raised = True
        leftovers = list(aout.iterdir()) if aout.exists() else []
        ok(label, raised and leftovers == [])

    # Also verify mid-write CSV failure cleans its sibling .tmp file and leaves no final CSV.
    csv_out = base / 'aout_csv_fail'
    prev_csv = app.preview_plan(v_snap, None, {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên'}, output_dir=csv_out)
    with mock.patch.object(app.csv, 'writer', side_effect=OSError('simulated csv write failure')):
        raised_csv = False
        try:
            app.execute(v_snap, None, {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên'},
                        output_dir=csv_out, approval_token=prev_csv['approval_token'])
        except OSError:
            raised_csv = True
    ok('E-23 scan CSV mid-write failure leaves output directory empty',
       raised_csv and (not csv_out.exists() or list(csv_out.iterdir()) == []))

    # E-24: selected_columns as list[str] preserves column names containing ',' or ';'
    # across validate_plan, scan, split, dedupe, dedupe_remove, verify, and filter.
    comma_hdrs = ['Mã', 'Địa chỉ, Phường', 'Ghi chú; Nội bộ', 'Điểm']
    comma_src = base / 'comma_headers.csv'
    comma_ref = base / 'comma_headers_ref.csv'
    for p, rows_c in (
        (comma_src, [
            ['A01', '12 Lê Lợi, P.1', 'Ưu tiên; gấp', '8'],
            ['A02', '12 Lê Lợi, P.1', 'Ưu tiên; gấp', '9'],
            ['A01b', '12 Lê Lợi, P.1', 'Ưu tiên; gấp', '8'],
        ]),
        (comma_ref, [
            ['A01', '12 Lê Lợi, P.1', 'Ưu tiên; gấp', '8'],
            ['A02', '12 Lê Lợi, P.1', 'Ưu tiên; gấp', '10'],
            ['A01b', '12 Lê Lợi, P.1', 'Ưu tiên; gấp', '8'],
        ]),
    ):
        with open(p, 'w', encoding='utf-8-sig', newline='') as fh:
            w = app.csv.writer(fh)
            w.writerow(comma_hdrs)
            w.writerows(rows_c)
    cs_snap = app.inspect_file(comma_src)
    cr_snap = app.inspect_file(comma_ref)
    sel_list = ['Địa chỉ, Phường', 'Ghi chú; Nội bộ']
    c_out = base / 'comma_out'
    p_scan = app.preview_plan(cs_snap, None, {'action': 'scan', 'key': 'Mã', 'selected_columns': sel_list}, output_dir=c_out)
    r_scan = app.execute(cs_snap, None, {'action': 'scan', 'key': 'Mã', 'selected_columns': sel_list}, output_dir=c_out, approval_token=p_scan['approval_token'])
    p_ver = app.preview_plan(cs_snap, cr_snap, {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': sel_list}, output_dir=c_out)
    r_ver = app.execute(cs_snap, cr_snap, {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': sel_list}, output_dir=c_out, approval_token=p_ver['approval_token'])
    p_flt = app.preview_plan(cs_snap, None, {'action': 'filter', 'key': 'Điểm', 'value': '8', 'selected_columns': sel_list}, output_dir=c_out)
    r_flt = app.execute(cs_snap, None, {'action': 'filter', 'key': 'Điểm', 'value': '8', 'selected_columns': sel_list}, output_dir=c_out, approval_token=p_flt['approval_token'])
    p_spl = app.preview_plan(cs_snap, None, {'action': 'split', 'key': 'Điểm', 'selected_columns': ['Mã', 'Địa chỉ, Phường']}, output_dir=c_out)
    r_spl = app.execute(cs_snap, None, {'action': 'split', 'key': 'Điểm', 'selected_columns': ['Mã', 'Địa chỉ, Phường']}, output_dir=c_out, approval_token=p_spl['approval_token'])
    p_dd = app.preview_plan(cs_snap, None, {'action': 'dedupe', 'key': 'Địa chỉ, Phường', 'selected_columns': ['Ghi chú; Nội bộ'], 'threshold': 0.85, 'fold_diacritics': True}, output_dir=c_out)
    dd_res = app.run_dedupe(cs_snap, p_dd['plan'])
    keep_dd = {dd_res['groups'][0]['group']: {'rows': list(dd_res['groups'][0]['rows']), 'keep': dd_res['groups'][0]['rows'][0]}}
    p_dr = app.preview_dedupe_remove(comma_src, {'action': 'dedupe_remove', 'key': 'Địa chỉ, Phường', 'selected_columns': ['Ghi chú; Nội bộ'], 'threshold': 0.85, 'fold_diacritics': True, 'keep': keep_dd}, output_dir=c_out, allow_com=False)
    r_dr = app.execute_dedupe_remove(comma_src, {'action': 'dedupe_remove', 'key': 'Địa chỉ, Phường', 'selected_columns': ['Ghi chú; Nội bộ'], 'threshold': 0.85, 'fold_diacritics': True, 'keep': keep_dd}, approval_token=p_dr['token'], output_dir=c_out, allow_com=False)
    flt_snap = app.inspect_file(Path(r_flt['output']))
    ok('E-24 selected_columns list[str] preserves comma/semicolon headers across scan/verify/filter/split/dedupe/dedupe_remove',
       isinstance(p_scan['plan']['selected_columns'], list) and p_scan['plan']['selected_columns'] == sel_list
       and r_scan['stats']['checked_columns'] == 2
       and r_ver['stats']['compared_columns'] == 2 and r_ver['stats']['matched_rows'] == 3
       and flt_snap['headers'] == sel_list
       and len(r_spl['files']) == 2
       and r_dr['rows_removed'] == 2 and r_dr['source_unchanged'] is True)

print(f'\nAll {PASS} CTO M1 edge checks passed.')
