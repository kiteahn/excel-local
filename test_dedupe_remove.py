# -*- coding: utf-8 -*-
"""F6b controlled duplicate removal (CTO design §7): keeper-map
validation, token freshness, keep-all for unresolved groups,
atomic publish, independent verification, source immutability,
bulk keep-first, truncation boundary."""
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app  # noqa: E402

CHECKS = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(('PASS' if cond else 'FAIL'), name)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


TMP = Path(tempfile.mkdtemp())
SRC = TMP / 'nguon.csv'
# File rows: 1 header; 2-3 exact dup (folded), 4-5 fuzzy pair,
# 6-7 another pair (left unresolved in most tests), 8 singleton.
SRC.write_text(
    'Mã SV,Họ tên,Điểm\n'
    'SV01,Nguyễn Văn An,8\n'
    'SV02,Nguyen Van An,8\n'
    'SV03,Trần Thị Bích,7\n'
    'SV04,Trần Thị Bichs,7\n'
    'SV05,Phạm Hồng Sơn,9\n'
    'SV05,Phạm Hồng Sen,9\n'
    'SV07,Lê Minh Tuấn,6\n', encoding='utf-8')
BASE = {'action': 'dedupe_remove', 'key': 'Mã SV', 'selected_columns': 'Họ tên',
        'threshold': 0.85, 'fold_diacritics': True}
snap = app.inspect_file(SRC)
analysis = app.run_dedupe(snap, app.validate_plan(
    {'action': 'dedupe', 'key': 'Mã SV', 'selected_columns': 'Họ tên'}, snap, None))
GROUPS = {g['group']: g for g in analysis['groups']}
check('R-00 fixture has 3 groups', len(GROUPS) == 3)
by_rows = {tuple(g['rows']): gid for gid, g in GROUPS.items()}
G_EXACT = by_rows[(2, 3)]
G_FUZZY = by_rows[(4, 5)]
G_OPEN = by_rows[(6, 7)]

# R-01: validate accepts a well-formed keep map binding rows+keeper.
plan = dict(BASE, keep={G_EXACT: {'rows': [2, 3], 'keep': 2},
                        G_FUZZY: {'rows': [4, 5], 'keep': 5}})
validated = app.validate_plan(dict(plan), snap, None)
check('R-01 validate ok', validated['action'] == 'dedupe_remove' and validated['keep'][G_EXACT]['keep'] == 2)

# R-02: malformed keep maps are refused at validate time.
for bad, label in [({G_EXACT: {'rows': [2, 3], 'keep': 9}}, 'keeper outside group'),
                   ({G_EXACT: {'keep': 2}}, 'missing rows'),
                   ('not-a-dict', 'keep not a dict')]:
    try:
        app.validate_plan(dict(BASE, keep=bad), snap, None)
        check(f'R-02 refuse {label}', False)
    except (ValueError, TypeError, KeyError):
        check(f'R-02 refuse {label}', True)

# R-03: preview counts separate resolved/unresolved/removals.
preview = app.preview_dedupe_remove(SRC, plan, output_dir=TMP / 'out')
st = preview['stats']
check('R-03 preview counts', st['groups_total'] == 3 and st['groups_resolved'] == 2
      and st['groups_unresolved'] == 1 and st['rows_to_remove'] == 2 and st['rows_to_remain'] == 5)

# R-04: preview refuses a keeper map naming an unknown group.
try:
    app.preview_dedupe_remove(SRC, dict(BASE, keep={'G999': {'rows': [2, 3], 'keep': 2}}), output_dir=TMP / 'out')
    check('R-04 unknown group refused', False)
except ValueError:
    check('R-04 unknown group refused', True)

# R-04b: preview refuses a keep entry whose rows are not the
# group's full member list from the fresh analysis.
try:
    app.preview_dedupe_remove(SRC, dict(BASE, keep={G_EXACT: {'rows': [2], 'keep': 2}}), output_dir=TMP / 'out')
    check('R-04b partial group refused at preview', False)
except ValueError:
    check('R-04b partial group refused at preview', True)

# R-05: changing one keeper invalidates the token.
other = app.preview_dedupe_remove(
    SRC, dict(BASE, keep={G_EXACT: {'rows': [2, 3], 'keep': 3},
                          G_FUZZY: {'rows': [4, 5], 'keep': 5}}), output_dir=TMP / 'out')
check('R-05 keeper change changes token', other['token'] != preview['token'])

# R-06: execute with the wrong token is refused; nothing written.
out_dir = TMP / 'out'
before = set(out_dir.glob('*')) if out_dir.exists() else set()
try:
    app.execute_dedupe_remove(SRC, plan, 'deadbeef', output_dir=out_dir)
    check('R-06 wrong token refused', False)
except ValueError:
    check('R-06 wrong token refused', True)
after = set(out_dir.glob('*')) if out_dir.exists() else set()
check('R-06b nothing written on refusal', before == after)

# R-07: execute happy path — output content is exactly the expected
# survivors in order, unresolved group untouched, source unchanged.
src_hash = sha(SRC)
result = app.execute_dedupe_remove(SRC, plan, preview['token'], output_dir=out_dir)
out_rows = app.load_csv(Path(result['output_path']))
check('R-07a output rows', [r[0] for r in out_rows] == ['Mã SV', 'SV01', 'SV04', 'SV05', 'SV05', 'SV07'])
check('R-07b keeper choice honored (row 5 kept, row 4 gone)',
      out_rows[2][1] == 'Trần Thị Bichs')
check('R-07c source unchanged', sha(SRC) == src_hash)
check('R-07d no temp leftovers', not list(out_dir.glob('*.tmp-*')) and not list(out_dir.glob('.tmp-*')))

# R-08: report twin is auditable — removed rows carry group/keeper.
report = json.loads(Path(result['report_path']).read_text(encoding='utf-8'))
removed = {(r['row'], r['group'], r['keep']) for r in report['removed']}
check('R-08 report removed rows', removed == {(3, G_EXACT, 2), (4, G_FUZZY, 5)})
check('R-08b report counts unresolved', report['groups_unresolved'] == 1)

# R-09: source changed after preview -> execute refuses (hash in token).
preview2 = app.preview_dedupe_remove(SRC, plan, output_dir=out_dir)
original = SRC.read_text(encoding='utf-8')
SRC.write_text(original.replace('SV07', 'SV77'), encoding='utf-8')
try:
    app.execute_dedupe_remove(SRC, plan, preview2['token'], output_dir=out_dir)
    check('R-09 stale token refused', False)
except ValueError:
    check('R-09 stale token refused', True)
SRC.write_text(original, encoding='utf-8')

# R-10: bulk keep-first builds a complete per-group map (explicit API).
bulk = app.bulk_keep_first(analysis['groups'])
check('R-10 bulk map complete', set(bulk) == set(GROUPS)
      and all(bulk[g]['keep'] == min(GROUPS[g]['rows']) for g in bulk)
      and all(bulk[g]['rows'] == GROUPS[g]['rows'] for g in bulk))

# R-11: output path can never be the source (collision guard).
try:
    app._ensure_not_source(SRC, SRC)
    check('R-11 collision refused', False)
except ValueError:
    check('R-11 collision refused', True)

# R-12: independent verification catches a tampered output
# (returns a problem list; empty means pass).
problems = app._verify_dedupe_output(Path(result['output_path']), snap, analysis['groups'],
                                     plan['keep'], src_hash)
check('R-12a verify passes on real output', problems == [])
tampered = TMP / 'tampered.csv'
rows_now = app.load_csv(Path(result['output_path']))
import csv as _csv
with open(tampered, 'w', encoding='utf-8-sig', newline='') as fh:
    w = _csv.writer(fh)
    for r in rows_now[:-1]:
        w.writerow(r)
check('R-12b verify catches missing row',
      app._verify_dedupe_output(tampered, snap, analysis['groups'], plan['keep'], src_hash) != [])

# R-13: empty keep map removes nothing but still executes honestly.
preview3 = app.preview_dedupe_remove(SRC, dict(BASE, keep={}), output_dir=out_dir)
res3 = app.execute_dedupe_remove(SRC, dict(BASE, keep={}), preview3['token'], output_dir=out_dir)
check('R-13 empty keep = full copy', len(app.load_csv(Path(res3['output_path']))) == 8
      and res3['rows_removed'] == 0)

# R-16: a group of FULLY IDENTICAL rows (every column equal)
# must verify cleanly — survivor counting is multiset-based
# (regression: value-membership counting false-failed this case
# on real demo data, found 2026-11-29 during demo recording).
SRC2 = TMP / 'identical.csv'
SRC2.write_text('Mã SV,Họ tên,Điểm\n'
                'SV20,Trùng Nguyên Văn,5\n'
                'SV20,Trùng Nguyên Văn,5\n'
                'SV21,Khác Hẳn,6\n', encoding='utf-8')
snap2 = app.inspect_file(SRC2)
an2 = app.run_dedupe(snap2, app.validate_plan(
    {'action': 'dedupe', 'key': 'Mã SV', 'selected_columns': 'Họ tên'}, snap2, None))
gid2 = an2['groups'][0]['group']
plan2 = dict(BASE, key='Mã SV', keep=app.bulk_keep_first(an2['groups']))
pv2 = app.preview_dedupe_remove(SRC2, plan2, output_dir=TMP / 'out2')
res2 = app.execute_dedupe_remove(SRC2, plan2, pv2['token'], output_dir=TMP / 'out2')
out2 = app.load_csv(Path(res2['output_path']))
check('R-16 identical-rows group executes + verifies', len(out2) == 3 and res2['rows_removed'] == 1)

# R-17: Semicolon + UTF-8 BOM CSV with Unicode headers round-trips through preview/execute/verify.
SRC_SEMI = TMP / 'semi_vn.csv'
SRC_SEMI.write_bytes((
    'Mã khách;Họ và tên;Đơn vị / Phòng ban\n'
    'KH01;Nguyễn Văn An;Kế toán\n'
    'KH02;Nguyen Van An;Kế toán\n'
    'KH03;Lê Hoàng Cường;Nhân sự\n'
).replace(';', ';').encode('utf-8-sig'))
snap_semi = app.inspect_file(SRC_SEMI)
an_semi = app.run_dedupe(snap_semi, app.validate_plan(
    {'action': 'dedupe', 'key': 'Họ và tên', 'selected_columns': 'Đơn vị / Phòng ban'}, snap_semi, None))
plan_semi = {'action': 'dedupe_remove', 'key': 'Họ và tên', 'selected_columns': 'Đơn vị / Phòng ban',
             'threshold': 0.85, 'fold_diacritics': True, 'keep': app.bulk_keep_first(an_semi['groups'])}
pv_semi = app.preview_dedupe_remove(SRC_SEMI, dict(plan_semi), output_dir=TMP / 'out_semi')
res_semi = app.execute_dedupe_remove(SRC_SEMI, dict(plan_semi), pv_semi['token'], output_dir=TMP / 'out_semi')
with open(res_semi['output_path'], encoding='utf-8-sig', newline='') as fh:
    semi_written = list(_csv.reader(fh))
check('R-17 semicolon UTF-8 BOM Unicode dedupe_remove executes + verifies header',
      res_semi['rows_removed'] == 1 and semi_written[0] == ['Mã khách', 'Họ và tên', 'Đơn vị / Phòng ban'])

# R-18: Single-column CSV whose cells contain ';' must verify cleanly (no Sniffer misclassification) and catch header tampering.
SRC_1COL = TMP / 'one_col_semi.csv'
SRC_1COL.write_text(
    'Ghi chú\n'
    'Nguyễn Văn An; khu A\n'
    'Nguyen Van An; khu A\n'
    'Lê Hoàng Cường; khu B\n',
    encoding='utf-8-sig',
)
snap_1c = app.inspect_file(SRC_1COL)
an_1c = app.run_dedupe(snap_1c, app.validate_plan(
    {'action': 'dedupe', 'key': 'Ghi chú', 'selected_columns': ''}, snap_1c, None))
plan_1c = {'action': 'dedupe_remove', 'key': 'Ghi chú', 'selected_columns': '',
           'threshold': 0.85, 'fold_diacritics': True, 'keep': app.bulk_keep_first(an_1c['groups'])}
pv_1c = app.preview_dedupe_remove(SRC_1COL, dict(plan_1c), output_dir=TMP / 'out_1c')
res_1c = app.execute_dedupe_remove(SRC_1COL, dict(plan_1c), pv_1c['token'], output_dir=TMP / 'out_1c')
bad_hdr_1c = TMP / 'bad_hdr_1c.csv'
with open(res_1c['output_path'], encoding='utf-8-sig', newline='') as fh:
    rows_1c = list(_csv.reader(fh))
with open(bad_hdr_1c, 'w', encoding='utf-8-sig', newline='') as fh:
    w = _csv.writer(fh)
    w.writerow(['Sai_tieu_de'])
    w.writerows(rows_1c[1:])
check('R-18 single-col semicolon-in-cells verifies + tampered header caught',
      res_1c['rows_removed'] == 1
      and rows_1c == [['Ghi chú'], ['Nguyễn Văn An; khu A'], ['Lê Hoàng Cường; khu B']]
      and any('tiêu đề' in p for p in app._verify_dedupe_output(
          bad_hdr_1c, snap_1c, an_1c['groups'], plan_1c['keep'], sha(SRC_1COL))))

# R-14/R-15: the generic workbook paths must REFUSE the action
# (CTO invariant: no removal rights in generic execution).
try:
    app.preview_plan(snap, None, dict(plan))
    check('R-14 generic preview refuses', False)
except ValueError:
    check('R-14 generic preview refuses', True)
try:
    app.execute(snap, None, dict(plan), approval_token='x')
    check('R-15 generic execute refuses', False)
except ValueError:
    check('R-15 generic execute refuses', True)

failed = [n for n, ok in CHECKS if not ok]
print(f'{len(CHECKS) - len(failed)}/{len(CHECKS)} dedupe-remove checks passed')
assert not failed, failed
