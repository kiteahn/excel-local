"""F2a split acceptance tests (spec: docs/feature_f2_split_spec.md).

Grouping by the normalized split column, Windows-safe filenames,
the 200-group cap, validation, sanitize/infer routing, and a full
preview -> execute round trip: per-group CSVs + index.json whose row
counts sum back to the source, source file byte-identical.

Run: python3 -X utf8 test_split.py
"""
import csv
import hashlib
import io
import json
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


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


ROWS = (
    'Lớp,Tên,Điểm\n'
    'A1,An,8\n'
    'a1 ,Bình,7\n'        # same group as A1 after normalization
    'A2,Chi,9\n'
    'A/B:C,Dũng,6\n'      # forbidden filename characters
    ',Hà,5\n'             # blank group
    'A2,Khánh,10\n'
)


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    src = base / 's.csv'
    src.write_text(ROWS, encoding='utf-8')
    snap = app.inspect_file(src)

    print('--- grouping + filenames ---')
    planned = app.plan_split_groups(snap, {'action': 'split', 'key': 'Lớp'})
    s = planned['summary']
    ok('P-01 four groups (A1 merged by normalization)', s['groups'] == 4)
    ok('P-02 group counts right', s['group_counts'] == {'A1': 2, 'A2': 2, 'A/B:C': 1, '(trống)': 1})
    names = [g['filename'] for g in planned['groups']]
    ok('P-03 forbidden characters sanitized', 'A_B_C.csv' in names)
    ok('P-04 blank group file named trong.csv', 'trong.csv' in names)
    ok('P-05 filenames unique', len(set(n.lower() for n in names)) == len(names))

    print('--- collision + cap ---')
    col = base / 'col.csv'
    col.write_text('Lớp,Tên\nX/Y,An\nX?Y,Bình\n', encoding='utf-8')
    csnap = app.inspect_file(col)
    cplanned = app.plan_split_groups(csnap, {'action': 'split', 'key': 'Lớp'})
    cnames = [g['filename'] for g in cplanned['groups']]
    ok('P-06 sanitized collisions get suffixes', cnames == ['X_Y.csv', 'X_Y_2.csv'])
    big = base / 'big.csv'
    big.write_text('Lớp,Tên\n' + ''.join(f'G{i:03d},SV{i}\n' for i in range(201)), encoding='utf-8')
    bsnap = app.inspect_file(big)
    try:
        app.plan_split_groups(bsnap, {'action': 'split', 'key': 'Lớp'})
        ok('P-07 group cap enforced at 200', False)
    except ValueError:
        ok('P-07 group cap enforced at 200', True)

    print('--- validation ---')
    try:
        app.validate_plan({'action': 'split', 'key': ''}, snap, None)
        ok('P-08 missing split column rejected', False)
    except ValueError:
        ok('P-08 missing split column rejected', True)
    try:
        app.validate_plan({'action': 'split', 'key': 'KhôngCó'}, snap, None)
        ok('P-09 unknown split column rejected', False)
    except ValueError:
        ok('P-09 unknown split column rejected', True)
    try:
        app.validate_plan({'action': 'split', 'key': 'Lớp', 'selected_columns': 'KhôngCó'}, snap, None)
        ok('P-10 unknown output column rejected', False)
    except ValueError:
        ok('P-10 unknown output column rejected', True)
    v = app.validate_plan({'action': 'split', 'key': 'lớp', 'selected_columns': 'Tên'}, snap, None)
    ok('P-11 valid split plan resolves', v['key'] == 'Lớp' and v['selected_columns'] == 'Tên')

    print('--- sanitize + infer ---')
    sp = ai_client.sanitize_plan({'action': 'split', 'key': 'Lớp', 'selected_columns': ['Tên', 'Điểm']},
                                 snap['headers'], [])
    ok('P-12 sanitize joins list selected_columns', sp['selected_columns'] == 'Tên, Điểm')
    p = ai_client.infer_smart_plan('tách file theo lớp cho tôi', snap['headers'], [])
    ok('P-13 infer routes split phrasing', p['action'] == 'split' and p['key'] == 'Lớp')
    p = ai_client.infer_smart_plan('lọc ra những sinh viên có điểm trên 8', snap['headers'], [])
    ok('P-14 filter phrasing is NOT stolen', p['action'] == 'filter')
    p = ai_client.infer_smart_plan('kiểm chứng dữ liệu có đúng với file đối chiếu theo Lớp', snap['headers'], snap['headers'])
    ok('P-15 verify phrasing is NOT stolen', p['action'] == 'verify')

    print('--- preview -> execute round trip ---')
    h0 = sha(src)
    plan = {'action': 'split', 'key': 'Lớp'}
    out_dir = base / 'out'
    preview = app.preview_plan(snap, None, dict(plan), output_dir=out_dir)
    ok('P-16 preview stats carry group counts', preview['stats']['groups'] == 4)
    tok = preview['approval_token']
    try:
        app.execute(snap, None, dict(plan), output_dir=out_dir, approval_token='0' * 64)
        ok('P-17 wrong token rejected', False)
    except ValueError:
        ok('P-17 wrong token rejected', True)
    report = app.execute(snap, None, dict(plan), output_dir=out_dir, approval_token=tok)
    subdir = Path(report['output'])
    csvs = sorted(p.name for p in subdir.glob('*.csv'))
    ok('P-18 one CSV per group + no extras', csvs == ['A1.csv', 'A2.csv', 'A_B_C.csv', 'trong.csv'])
    index = json.loads((subdir / 'index.json').read_text(encoding='utf-8'))
    total = 0
    for entry in index['files']:
        lines = (subdir / entry['file']).read_text(encoding='utf-8-sig').strip().splitlines()
        total += len(lines) - 1
        assert len(lines) - 1 == entry['rows'], f"manifest mismatch for {entry['file']}"
    ok('P-19 manifest matches files and rows sum to the source', total == 6)
    ok('P-20 report twin written + source unchanged',
       (out_dir / (subdir.name + '.json')).exists() and report['source_unchanged'] is True and sha(src) == h0)
    a1 = (subdir / 'A1.csv').read_text(encoding='utf-8-sig')
    ok('P-21 group file holds both normalized members', 'An' in a1 and 'Bình' in a1)

    print('--- Desktop GUI safe-open boundary for split folders ---')
    inj_src = base / 'split_inj.csv'
    with open(inj_src, 'w', encoding='utf-8-sig', newline='') as fh:
        csv.writer(fh).writerows([
            ['Lớp', '=Cot_Gia', 'Ghi_chu', 'So_am'],
            ['A1', '=1+1', '+CMD|test', '-12.5'],
            ['A1', '@SUM(A1)', '-2+3', '-500.000'],
            ['A2', '\t=1', 'binh thuong', '8.5'],
        ])
    inj_snap = app.inspect_file(inj_src)
    inj_out = base / 'inj_out'
    inj_pv = app.preview_plan(inj_snap, None, {'action': 'split', 'key': 'Lớp'}, output_dir=inj_out)
    inj_rep = app.execute(inj_snap, None, {'action': 'split', 'key': 'Lớp'}, output_dir=inj_out, approval_token=inj_pv['approval_token'])
    raw_sp_dir = Path(inj_rep['output'])
    raw_snap_bytes = {p.name: p.read_bytes() for p in sorted(raw_sp_dir.iterdir()) if p.is_file()}
    orig_work = app.WORK
    app.WORK = base / 'work_split_safe'
    try:
        safe_sp_dir = app.resolve_gui_open_path(raw_sp_dir, 'split')
        safe_sp_reused = app.resolve_gui_open_path(raw_sp_dir, 'split')
        sa1 = list(csv.reader(io.StringIO((safe_sp_dir / 'A1.csv').read_bytes().decode('utf-8-sig'), newline='')))
        sa2 = list(csv.reader(io.StringIO((safe_sp_dir / 'A2.csv').read_bytes().decode('utf-8-sig'), newline='')))
        ok('P-22 split safe-open neutralizes formula headers/cells, keeps numbers, index.json & raw dir untouched',
           safe_sp_dir != raw_sp_dir and safe_sp_reused == safe_sp_dir
           and sa1[0] == ['Lớp', "'=Cot_Gia", 'Ghi_chu', 'So_am']
           and sa1[1] == ['A1', "'=1+1", "'+CMD|test", '-12.5']
           and sa1[2] == ['A1', "'@SUM(A1)", "'-2+3", '-500.000']
           and sa2[1] == ['A2', "'\t=1", 'binh thuong', '8.5']
           and (safe_sp_dir / 'index.json').read_bytes() == raw_snap_bytes['index.json']
           and {p.name: p.read_bytes() for p in sorted(raw_sp_dir.iterdir()) if p.is_file()} == raw_snap_bytes
           and sha(raw_sp_dir / 'index.json') == inj_rep['output_sha256'])

        # Same-basename split folders in different parent directories must stay isolated
        sp_a = base / 'sp_a' / 'same_split'
        sp_b = base / 'sp_b' / 'same_split'
        sp_a.mkdir(parents=True)
        sp_b.mkdir(parents=True)
        for folder, val in ((sp_a, '=1+1'), (sp_b, '-9+9')):
            with open(folder / 'G.csv', 'w', encoding='utf-8-sig', newline='') as fh:
                csv.writer(fh).writerows([['Lớp', 'Val'], ['G', val]])
        out_a = app.resolve_gui_open_path(sp_a, 'split')
        out_b = app.resolve_gui_open_path(sp_b, 'split')
        ok('P-23 two split folders with same basename stay isolated',
           out_a != out_b
           and "'=1+1" in (out_a / 'G.csv').read_text(encoding='utf-8-sig')
           and "'-9+9" in (out_b / 'G.csv').read_text(encoding='utf-8-sig'))

        # Windows lock fallback inside safe_split_dir_for_open
        orig_replace = app.os.replace
        def fail_replace(_s, _d):
            raise PermissionError('simulated lock')
        app.os.replace = fail_replace
        try:
            locked_dir = app.safe_split_dir_for_open(raw_sp_dir, safe_dir=base / 'locked_split_root')
        finally:
            app.os.replace = orig_replace
        ok('P-24 split safe-open falls back to sibling folder when file is locked',
           locked_dir.is_dir() and locked_dir.name != safe_sp_dir.name
           and (locked_dir / 'A1.csv').read_bytes() == (safe_sp_dir / 'A1.csv').read_bytes())

        # Headless App.open_result wiring for split folder
        had_sf = hasattr(app.os, 'startfile')
        orig_sf = getattr(app.os, 'startfile', None)
        opened = []
        app.os.startfile = lambda p: opened.append(str(p))
        class _StubMB:
            errors = []
            infos = []
            @classmethod
            def showerror(cls, t, m): cls.errors.append((t, m))
            @classmethod
            def showinfo(cls, t, m): cls.infos.append((t, m))
        try:
            AppCls = app._build_app_class(None, None, None, _StubMB)
            inst = object.__new__(AppCls)
            inst.last_output = str(raw_sp_dir)
            inst.last_action = 'split'
            inst.open_result()
        finally:
            if had_sf:
                app.os.startfile = orig_sf
            elif hasattr(app.os, 'startfile'):
                delattr(app.os, 'startfile')
        ok('P-25 App.open_result opens safe mirror folder for split and leaves raw folder untouched',
           len(opened) == 1 and Path(opened[0]) == safe_sp_dir and not _StubMB.errors)
    finally:
        app.WORK = orig_work

print(f'\nAll {PASS} split checks passed.')
