"""F2a split acceptance tests (spec: docs/feature_f2_split_spec.md).

Grouping by the normalized split column, Windows-safe filenames,
the 200-group cap, validation, sanitize/infer routing, and a full
preview -> execute round trip: per-group CSVs + index.json whose row
counts sum back to the source, source file byte-identical.

Run: python3 -X utf8 test_split.py
"""
import hashlib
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

print(f'\nAll {PASS} split checks passed.')
