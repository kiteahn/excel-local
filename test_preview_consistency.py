"""F7 engine-consistent preview acceptance tests.

Spec: docs/F7-engine-consistent-preview.md. Verifies the C1-C5
invariants: preview and execution share one computation engine, so
stats match exactly (read-only family end-to-end; workbook family
up to the Excel bridge boundary via prepare_sheets), samples are
true prefixes of real outputs, and mutating an input after preview
kills the approval token for every family.

Run: python3 -X utf8 test_preview_consistency.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app  # noqa: E402

PASS = 0


def ok(name, cond):
    global PASS
    assert cond, f'FAIL: {name}'
    PASS += 1
    print(f'PASS {name}')


SRC = (
    'Mã,Tên,Điểm,Lớp\n'
    'SV01,An,8,A1\n'
    'SV02,Bình,7,A1\n'
    'SV03,Chi,,A2\n'
    'SV04,Dũng,9,A2\n'
)
REF = (
    'Mã,Tên,Điểm,Lớp\n'
    'SV01,An,8,A1\n'
    'SV02,Bình,6,A1\n'
    'SV05,Hà,10,A3\n'
)


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    sp = base / 's.csv'; sp.write_text(SRC, encoding='utf-8')
    rp = base / 'r.csv'; rp.write_text(REF, encoding='utf-8')
    snap = app.inspect_file(sp)
    ref = app.inspect_file(rp)
    out_dir = base / 'out'

    print('--- C5/C4 read-only family: verify ---')
    plan = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Điểm'}
    preview = app.preview_plan(snap, ref, dict(plan), output_dir=out_dir)
    report = app.execute(snap, ref, dict(plan), output_dir=out_dir, approval_token=preview['approval_token'])
    ok('C-01 verify preview stats == execute stats', preview['stats'] == report['stats'])
    body = Path(report['output']).read_text(encoding='utf-8-sig').strip().splitlines()[1:]
    sample_as_csv = [','.join(str(c) for c in row) for row in preview['sample_rows']]
    ok('C-02 verify samples are the true first report rows',
       all(body[i].replace('"', '') == sample_as_csv[i].replace('"', '') for i in range(len(sample_as_csv))))

    print('--- C5/C4 read-only family: scan ---')
    plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Điểm'}
    preview = app.preview_plan(snap, None, dict(plan), output_dir=out_dir)
    report = app.execute(snap, None, dict(plan), output_dir=out_dir, approval_token=preview['approval_token'])
    ok('C-03 scan preview stats == execute stats', preview['stats'] == report['stats'])
    body = Path(report['output']).read_text(encoding='utf-8-sig').strip().splitlines()[1:]
    ok('C-04 scan samples are the true first report rows',
       len(body) == preview['stats']['issues_total']
       and all(str(preview['sample_rows'][i][0]) == body[i].split(',')[0] for i in range(len(preview['sample_rows']))))

    print('--- C5/C4 read-only family: split ---')
    plan = {'action': 'split', 'key': 'Lớp'}
    preview = app.preview_plan(snap, None, dict(plan), output_dir=out_dir)
    report = app.execute(snap, None, dict(plan), output_dir=out_dir, approval_token=preview['approval_token'])
    ok('C-05 split preview stats == execute stats', preview['stats'] == report['stats'])
    ok('C-06 split samples match the manifest order and counts',
       [[m['value'], m['rows'], m['file']] for m in report['files'][:10]] ==
       [[s[0], s[1], s[2]] for s in preview['sample_rows']])

    print('--- C5-proxy workbook family via the shared engine ---')
    # Summary by design refuses blank value cells, so the workbook
    # family runs on a clean variant of the fixture (the blank Điểm
    # row exists for scan/verify above).
    clean_src = base / 'clean.csv'
    clean_src.write_text(SRC.replace('SV03,Chi,,A2', 'SV03,Chi,5,A2'), encoding='utf-8')
    csnap = app.inspect_file(clean_src)
    cases = [
        ('lookup', {'action': 'lookup', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': 'Điểm'}, ref, snap),
        ('summary', {'action': 'summary', 'key': 'Lớp', 'value': 'Điểm', 'agg': 'sum'}, None, csnap),
        ('summary-ext', {'action': 'summary', 'key': 'Lớp', 'value': 'Điểm', 'agg': 'max'}, None, csnap),
        ('clean', {'action': 'clean', 'key': 'Mã'}, None, snap),
        ('filter', {'action': 'filter', 'key': 'Điểm', 'value': '> 7'}, None, snap),
    ]
    for label, plan, reference, source in cases:
        preview = app.preview_plan(source, reference, dict(plan), output_dir=out_dir)
        sheets, name, stats = app.prepare_sheets(source, reference, dict(plan), 'probe')
        ok(f'C-07 {label}: preview stats == engine stats', preview['stats'] == stats)
        result = next(s for s in sheets if s["name"] == name)
        ok(f'C-08 {label}: preview sample row count matches the result sheet',
           len(preview['sample_rows']) == min(10, len(result['rows']) - 1))

    print('--- C3 input mutation kills the token ---')
    plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Điểm'}
    preview = app.preview_plan(snap, None, dict(plan), output_dir=out_dir)
    sp.write_text(SRC + 'SV99,Thêm,1,A9\n', encoding='utf-8')
    snap2 = app.inspect_file(sp)
    try:
        app.execute(snap2, None, dict(plan), output_dir=out_dir, approval_token=preview['approval_token'])
        ok('C-09 mutated source rejected at execute (scan)', False)
    except ValueError:
        ok('C-09 mutated source rejected at execute (scan)', True)
    sp.write_text(SRC, encoding='utf-8')
    snap = app.inspect_file(sp)
    plan = {'action': 'lookup', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': 'Điểm'}
    preview = app.preview_plan(snap, ref, dict(plan), output_dir=out_dir)
    rp.write_text(REF + 'SV07,Mới,5,A1\n', encoding='utf-8')
    ref2 = app.inspect_file(rp)
    try:
        app.execute(snap, ref2, dict(plan), output_dir=out_dir, approval_token=preview['approval_token'])
        ok('C-10 mutated reference rejected at execute (lookup)', False)
    except ValueError:
        ok('C-10 mutated reference rejected at execute (lookup)', True)
    rp.write_text(REF, encoding='utf-8')

    print('--- C2 invalid plans rejected identically ---')
    bad_summary = {'action': 'summary', 'key': 'Lớp', 'value': 'Điểm'}
    bad_src = base / 'bad.csv'
    bad_src.write_text('Lớp,Điểm\n,5\n', encoding='utf-8')
    bsnap = app.inspect_file(bad_src)
    for label, fn in (('preview', lambda: app.preview_plan(bsnap, None, dict(bad_summary), output_dir=out_dir)),
                      ('engine', lambda: app.prepare_sheets(bsnap, None, dict(bad_summary), 'x'))):
        try:
            fn()
            ok(f'C-11 blank group key rejected by {label}', False)
        except ValueError:
            ok(f'C-11 blank group key rejected by {label}', True)

print(f'\nAll {PASS} preview-consistency checks passed.')
