"""Offline stdlib tests for F5: multi-filter, sort_by/sort_order, and Top-N limit."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import ai_client  # noqa: E402
import app  # noqa: E402

CHECKS = []


def ok(name, cond, detail=''):
    assert cond, f'FAIL: {name}' + (f' :: {detail}' if detail else '')
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def _write_csv(path: Path, text: str):
    path.write_text(text, encoding='utf-8-sig')
    return app.inspect_file(path)


def run():
    with tempfile.TemporaryDirectory(dir=ROOT / '.work' if (ROOT / '.work').exists() else None) as td:
        base = Path(td)
        f_csv = base / 'nhan_su.csv'
        snap = _write_csv(
            f_csv,
            'Ma,Ten,Phong,Luong,Trang_thai\n'
            'E1,An,IT,10,Active\n'
            'E2,Binh,IT,25,Active\n'
            'E3,Chi,IT,18,\n'
            'E4,Dung,Sales,30,Active\n'
            'E5,Em,IT,40,Active\n'
            'E6,Giang,IT,abc,Active\n'
            'E7,Ha,IT,,Active\n',
        )

        # STF-01: Multi-filter AND (primary + 2 extra filters)
        plan_mf = {
            'action': 'filter',
            'key': 'Phong',
            'value': 'IT',
            'filters': [
                {'column': 'Trang_thai', 'value': '*'},
                {'column': 'Luong', 'value': '>= 15'},
            ],
        }
        sheets_mf, _, stats_mf = app.prepare_sheets(snap, None, plan_mf, 'stf01')
        res_mf = [s for s in sheets_mf if s['name'] == 'Ket_qua_stf01'][0]
        ok('STF-01 multi-filter AND intersects primary and extra criteria',
           [r[0] for r in res_mf['rows'][1:]] == ['E2', 'E5']
           and stats_mf.get('extra_filters') == 2,
           f'rows={res_mf["rows"]}')

        # STF-02: Sort desc + blanks last + mixed types + Top-N + selected_columns projection
        plan_sort = {
            'action': 'filter',
            'key': 'Phong',
            'value': 'IT',
            'sort_by': 'Luong',
            'sort_order': 'desc',
            'limit': 3,
            'selected_columns': 'Ma, Luong',
        }
        sheets_s, _, stats_s = app.prepare_sheets(snap, None, plan_sort, 'stf02')
        res_s = [s for s in sheets_s if s['name'] == 'Ket_qua_stf02'][0]
        # Numeric descend: 40, 25, 18 (E5, E2, E3) -> ascending keeps numbers first, blanks last
        plan_asc = {
            'action': 'filter',
            'key': 'Phong',
            'value': 'IT',
            'sort_by': 'Luong',
            'sort_order': 'asc',
            'selected_columns': 'Ma, Luong',
        }
        sheets_a, _, _ = app.prepare_sheets(snap, None, plan_asc, 'stf02a')
        res_a = [s for s in sheets_a if s['name'] == 'Ket_qua_stf02a'][0]
        ok('STF-02 filter sort_by asc/desc + blanks last + Top-N + projection',
           [r[0] for r in res_s['rows'][1:]] == ['E5', 'E2', 'E3']
           and stats_s['limit'] == 3 and stats_s['matched_before_limit'] == 6
           and res_a['rows'][-1][0] == 'E7'
           and [r[0] for r in res_a['rows'][1:5]] == ['E1', 'E3', 'E2', 'E5'],
           f'desc={res_s["rows"]}, asc={res_a["rows"]}')

        # STF-03: Validation errors for bad sort / limit / multi-filter inputs
        bad_cases = [
            {'action': 'filter', 'key': 'Phong', 'value': 'IT', 'filters': 'not_a_list'},
            {'action': 'filter', 'key': 'Phong', 'value': 'IT', 'filters': [{'column': 'NoCol', 'value': '1'}]},
            {'action': 'filter', 'key': 'Phong', 'value': 'IT', 'sort_by': 'NoCol'},
            {'action': 'filter', 'key': 'Phong', 'value': 'IT', 'sort_order': 'sideways'},
            {'action': 'filter', 'key': 'Phong', 'value': 'IT', 'limit': 0},
            {'action': 'filter', 'key': 'Phong', 'value': 'IT', 'limit': True},
            {'action': 'summary', 'key': 'Phong', 'value': 'Luong', 'agg': 'sum', 'sort_by': 'NoSuchMetric'},
        ]
        bad_ok = True
        for bp in bad_cases:
            try:
                app.validate_plan(dict(bp), snap)
                bad_ok = False
                break
            except ValueError:
                pass
        ok('STF-03 validate_plan rejects malformed filters/sort/limit cleanly', bad_ok)

        # STF-04: Legacy summary Top-N descending + formula check + token sensitivity
        sum_csv = _write_csv(
            base / 'sales.csv',
            'Nhom,Tien\n'
            'Bac,100\n'
            'Bac,50\n'
            'Trung,40\n'
            'Nam,300\n'
            'Tay,200\n',
        )
        p_sum_top2 = {'action': 'summary', 'key': 'Nhom', 'value': 'Tien', 'agg': 'sum', 'sort_by': 'value', 'sort_order': 'desc', 'limit': 2}
        p_sum_top3 = {'action': 'summary', 'key': 'Nhom', 'value': 'Tien', 'agg': 'sum', 'sort_by': 'value', 'sort_order': 'desc', 'limit': 3}
        pv2 = app.preview_plan(sum_csv, None, p_sum_top2, output_dir=base)
        pv3 = app.preview_plan(sum_csv, None, p_sum_top3, output_dir=base)
        sh_sum, _, st_sum = app.prepare_sheets(sum_csv, None, p_sum_top2, 'stf04')
        res_sum = [s for s in sh_sum if s['name'] == 'Ket_qua_stf04'][0]
        exp_sum_vals = [f['expected'] for f in res_sum['formulas'] if f['col'] == 3]
        ok('STF-04 legacy summary sort desc Top-2 + formulas + approval token bound to limit',
           [r[0] for r in res_sum['rows'][1:]] == ['nam', 'tay']
           and exp_sum_vals == [300.0, 200.0]
           and st_sum['independent_total'] == '500'
           and st_sum['groups_before_limit'] == 4
           and pv2['approval_token'] != pv3['approval_token'])

        # STF-05: F3 summary_ext (count & max) sort + Top-N + count refuses sort_by='value'
        p_ext_max = {'action': 'summary', 'key': 'Nhom', 'value': 'Tien', 'agg': 'max', 'sort_by': 'Tien', 'sort_order': 'desc', 'limit': 2}
        sh_ext, _, st_ext = app.prepare_sheets(sum_csv, None, p_ext_max, 'stf05')
        res_ext = [s for s in sh_ext if s['name'] == 'Ket_qua_stf05'][0]
        p_ext_cnt = {'action': 'summary', 'key': 'Nhom', 'agg': 'count', 'sort_by': 'count', 'sort_order': 'desc', 'limit': 1}
        sh_cnt, _, _ = app.prepare_sheets(sum_csv, None, p_ext_cnt, 'stf05c')
        res_cnt = [s for s in sh_cnt if s['name'] == 'Ket_qua_stf05c'][0]
        cnt_bad_sort = False
        try:
            app.validate_plan({'action': 'summary', 'key': 'Nhom', 'agg': 'count', 'sort_by': 'value'}, sum_csv)
        except ValueError:
            cnt_bad_sort = True
        ok('STF-05 extended summary sort + Top-N (max & count) + count sort_by guard',
           [r[0] for r in res_ext['rows'][1:]] == ['nam', 'tay']
           and st_ext['groups'] == 2 and st_ext['groups_before_limit'] == 4
           and [r[0] for r in res_cnt['rows'][1:]] == ['bac']
           and res_cnt['formulas'][0]['expected'] == 2
           and cnt_bad_sort)

        # STF-06: sanitize_plan normalizes/preserves F5 keys cleanly
        san = ai_client.sanitize_plan(
            {
                'action': 'filter',
                'key': 'Phong',
                'value': 'IT',
                'filters': [{'column': 'luong', 'value': '>= 10'}],
                'sort_by': 'luong',
                'sort_order': 'DESC',
                'limit': '5',
            },
            snap['headers'],
            (),
        )
        san_bad = ai_client.sanitize_plan(
            {'action': 'filter', 'key': 'Phong', 'value': 'IT', 'sort_order': 'bogus', 'limit': -3},
            snap['headers'],
            (),
        )
        ok('STF-06 ai_client.sanitize_plan resolves filters/sort/limit and drops invalid values',
           san['filters'] == [{'column': 'Luong', 'value': '>= 10'}]
           and san['sort_by'] == 'Luong' and san['sort_order'] == 'desc' and san['limit'] == 5
           and 'sort_order' not in san_bad and 'limit' not in san_bad)

    print(f'\nAll {len(CHECKS)} sort/top-N/multi-filter checks passed.')


if __name__ == '__main__':
    run()
