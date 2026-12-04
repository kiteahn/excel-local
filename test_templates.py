"""F5 plan templates acceptance tests (spec: docs/feature_f5_templates_spec.md).

Whitelist storage (no row data, no approval token), validation of
names/plans, corrupt-store resilience, delete/apply semantics, and a
full reuse round trip: template saved from file A executes on file B
through the normal preview -> token flow, and refuses file C whose
columns do not fit.

Run: python3 -X utf8 test_templates.py
"""
import json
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


with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'

    print('--- save / load / whitelist ---')
    plan = {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên, Điểm',
            'message': 'Quét lớp', 'approval_token': 'deadbeef', 'evil_field': 'x',
            'nested': {'a': 1}}
    rec = app.save_template('Quét lớp học', plan)
    ok('M-01 save returns the record with the plan', rec['plan']['action'] == 'scan' and rec['action'] == 'scan')
    store = app.load_templates()
    ok('M-02 template persists to disk', 'Quét lớp học' in store)
    saved = store['Quét lớp học']['plan']
    ok('M-03 whitelisted fields kept', saved['key'] == 'Mã' and saved['selected_columns'] == 'Tên, Điểm')
    ok('M-04 approval token and unknown fields stripped',
       'approval_token' not in saved and 'evil_field' not in saved and 'nested' not in saved)
    raw = (app.WORK / 'plan-templates.json').read_text(encoding='utf-8')
    ok('M-05 store file holds no row data or tokens', 'deadbeef' not in raw and 'SV01' not in raw)
    ok('M-06 list names sorted', app.list_template_names() == ['Quét lớp học'])

    print('--- refusals ---')
    for bad_name, label in (('', 'empty'), ('   ', 'blank'), ('x' * 81, 'too long')):
        try:
            app.save_template(bad_name, plan)
            ok(f'M-07 name refused ({label})', False)
        except ValueError:
            ok(f'M-07 name refused ({label})', True)
    try:
        app.save_template('Hỏi lại', {'action': 'clarify', 'message': '?'})
        ok('M-08 clarify plan refused', False)
    except ValueError:
        ok('M-08 clarify plan refused', True)
    try:
        app.save_template('X', 'not-a-dict')
        ok('M-09 non-dict plan refused', False)
    except ValueError:
        ok('M-09 non-dict plan refused', True)

    print('--- corrupt store resilience ---')
    (app.WORK / 'plan-templates.json').write_text('{broken json', encoding='utf-8')
    ok('M-10 corrupt store reads as empty', app.load_templates() == {})
    app.save_template('Sau hỏng', {'action': 'split', 'key': 'Lớp'})
    ok('M-11 save rewrites a corrupt store', app.list_template_names() == ['Sau hỏng'])

    print('--- delete + unknown apply ---')
    ok('M-12 delete existing returns True', app.delete_template('Sau hỏng') is True)
    ok('M-13 delete missing returns False', app.delete_template('Sau hỏng') is False)
    dummy_src = base / 'd.csv'
    dummy_src.write_text('Mã,Tên,Điểm\nSV01,An,8\n', encoding='utf-8')
    dsnap = app.inspect_file(dummy_src)
    try:
        app.apply_template('Không có', dsnap)
        ok('M-14 unknown template raises KeyError', False)
    except KeyError:
        ok('M-14 unknown template raises KeyError', True)

    print('--- reuse round trip across files ---')
    app.save_template('Quét lớp học', {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Tên, Điểm'})
    file_b = base / 'b.csv'
    file_b.write_text('Mã,Tên,Điểm\nSV01,An,8\nSV01,Bình,\n', encoding='utf-8')
    bsnap = app.inspect_file(file_b)
    plan_b = app.apply_template('Quét lớp học', bsnap)
    ok('M-15 apply returns a validated plan for file B', plan_b['action'] == 'scan' and plan_b['key'] == 'Mã')
    out_dir = base / 'out'
    preview = app.preview_plan(bsnap, None, dict(plan_b), output_dir=out_dir)
    report = app.execute(bsnap, None, dict(plan_b), output_dir=out_dir,
                         approval_token=preview['approval_token'])
    ok('M-16 template executes on file B through the normal token flow',
       report['issues_total'] == 2 and Path(report['output']).exists())
    file_c = base / 'c.csv'
    file_c.write_text('Mã,Tên\nSV01,An\n', encoding='utf-8')
    csnap = app.inspect_file(file_c)
    try:
        app.apply_template('Quét lớp học', csnap)
        ok('M-17 template refuses a file missing its columns', False)
    except ValueError:
        ok('M-17 template refuses a file missing its columns', True)

print(f'\nAll {PASS} template checks passed.')
