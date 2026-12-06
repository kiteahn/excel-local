"""Offline stdlib tests for local AI brain v3.0: Top-N, multi-filter AND,
ranked summary, colloquial/unaccented routing, underscore column resolution,
end-to-end execution via prepare_sheets, safety refusals, and Flywheel feedback
loading.

Run: python -X utf8 test_local_ai_v3.py
"""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qa' / 'nn_router'))

import ai_client  # noqa: E402
import app  # noqa: E402
import gen_data  # noqa: E402
import nn_router  # noqa: E402

PASS = 0


def ok(name: str, cond, detail: str = ''):
    global PASS
    assert cond, f'FAIL: {name}' + (f' :: {detail}' if detail else '')
    PASS += 1
    print(f'PASS {name}')


SRC = ['Ma_NV', 'Ho_ten', 'Phong', 'Chi_nhanh', 'Luong', 'Doanh_thu', 'Trang_thai']
REF = ['Ma_NV', 'Chuc_vu', 'Luong']


def _infer_san(prompt: str, src=SRC, ref=REF) -> dict:
    plan = ai_client.infer_smart_plan(prompt, list(src), list(ref))
    assert plan is not None, f'Expected plan for {prompt!r}, got None'
    return ai_client.sanitize_plan(dict(plan), list(src), list(ref))


# 1. All 18 hard v3.0 Vietnamese prompts
p1 = _infer_san('lấy top 5 người lương cao nhất')
ok('V3-01 top-N filter', p1['action'] == 'filter' and p1.get('sort_by') == 'Luong'
   and p1.get('sort_order') == 'desc' and p1.get('limit') == 5, str(p1))

p2 = _infer_san('lọc phòng IT và lương >= 15 lấy top 3 cao nhất')
ok('V3-02 multi-filter + top-N', p2['action'] == 'filter' and p2['key'] == 'Phong' and p2['value'] == 'it'
   and p2.get('filters') == [{'column': 'Luong', 'value': '>=15'}]
   and p2.get('sort_by') == 'Luong' and p2.get('sort_order') == 'desc' and p2.get('limit') == 3, str(p2))

p3 = _infer_san('tổng hợp doanh thu theo chi nhánh lấy top 3 cao nhất')
ok('V3-03 ranked sum summary', p3['action'] == 'summary' and p3['key'] == 'Chi_nhanh'
   and p3['value'] == 'Doanh_thu' and p3.get('agg') == 'sum'
   and p3.get('sort_by') == 'value' and p3.get('sort_order') == 'desc' and p3.get('limit') == 3, str(p3))

p4 = _infer_san('lọc nhân viên phòng IT và sắp xếp lương giảm dần')
ok('V3-04 compound filter + sort rescue', p4['action'] == 'filter' and p4['key'] == 'Phong'
   and p4['value'] == 'it' and p4.get('sort_by') == 'Luong' and p4.get('sort_order') == 'desc', str(p4))

p5 = _infer_san('tính trung bình lương theo phòng và xếp giảm dần')
ok('V3-05 ranked avg summary', p5['action'] == 'summary' and p5['key'] == 'Phong'
   and p5['value'] == 'Luong' and p5.get('agg') == 'avg'
   and p5.get('sort_by') == 'value' and p5.get('sort_order') == 'desc', str(p5))

p6 = _infer_san('loc may ban phong it luong >= 20 xep giam dan')
ok('V3-06 unaccented colloquial multi-filter + sort', p6['action'] == 'filter' and p6['key'] == 'Phong'
   and p6['value'] == 'it' and p6.get('filters') == [{'column': 'Luong', 'value': '>=20'}]
   and p6.get('sort_by') == 'Luong' and p6.get('sort_order') == 'desc', str(p6))

p7 = _infer_san('loc trang thai da chi va doanh thu > 100')
ok('V3-07 unaccented status + numeric multi-filter', p7['action'] == 'filter' and p7['key'] == 'Trang_thai'
   and p7['value'] == 'da chi' and p7.get('filters') == [{'column': 'Doanh_thu', 'value': '>100'}], str(p7))

p8 = _infer_san('xem top 10 don doanh thu thap nhat')
ok('V3-08 top-N ascending filter', p8['action'] == 'filter' and p8.get('sort_by') == 'Doanh_thu'
   and p8.get('sort_order') == 'asc' and p8.get('limit') == 10, str(p8))

p9 = _infer_san('gom tong doanh thu tung chi nhanh lay top 5')
ok('V3-09 colloquial gom-tong + tung + top-N', p9['action'] == 'summary' and p9['key'] == 'Chi_nhanh'
   and p9['value'] == 'Doanh_thu' and p9.get('agg') == 'sum' and p9.get('limit') == 5, str(p9))

p10 = _infer_san('tìm 5 người lương thấp nhất ở phòng IT')
ok('V3-10 top-N asc inside category filter', p10['action'] == 'filter' and p10['key'] == 'Phong'
   and p10['value'] == 'it' and p10.get('sort_by') == 'Luong'
   and p10.get('sort_order') == 'asc' and p10.get('limit') == 5, str(p10))

p11 = _infer_san('so sanh 2 file xem cot Luong co lech khong theo Ma_NV')
ok('V3-11 unaccented two-file verify', p11['action'] == 'verify' and p11['key'] == 'Ma_NV'
   and p11['ref_key'] == 'Ma_NV' and 'Luong' in p11.get('selected_columns', ''), str(p11))

p12 = _infer_san('chia nho bang theo tung chi nhanh dum minh')
ok('V3-12 unaccented colloquial split', p12['action'] == 'split' and p12['key'] == 'Chi_nhanh', str(p12))

p13 = _infer_san('tra cuu chuc vu tu danh muc theo Ma_NV')
ok('V3-13 unaccented lookup', p13['action'] == 'lookup' and p13['key'] == 'Ma_NV'
   and p13['ref_key'] == 'Ma_NV' and p13['ref_value'] == 'Chuc_vu', str(p13))

p14 = _infer_san('sap xep bang theo doanh thu tang dan lay 10 dong dau')
ok('V3-14 unaccented sort + first-N rows filter', p14['action'] == 'filter' and p14.get('sort_by') == 'Doanh_thu'
   and p14.get('sort_order') == 'asc' and p14.get('limit') == 10, str(p14))

p15 = _infer_san('quet toan bang coi co o trong hay loi cong thuc khong')
ok('V3-15 formula check stays clarify (OOS safety)', p15['action'] == 'clarify', str(p15))

p16 = _infer_san('quét toàn bảng coi có ô trống hay ô lỗi không')
ok('V3-16 clean scan without formula stays scan', p16['action'] == 'scan' and p16['key'] == 'Ma_NV', str(p16))

p17 = _infer_san('đếm số nhân viên theo phòng xếp từ cao xuống thấp')
ok('V3-17 ranked count summary picks Phong', p17['action'] == 'summary' and p17['key'] == 'Phong'
   and p17.get('agg') == 'count' and p17.get('sort_by') == 'count' and p17.get('sort_order') == 'desc', str(p17))

p18 = _infer_san('check trung ten khach hang coi co giong nhau khong')
ok('V3-18 colloquial dedupe prefers Ho_ten', p18['action'] == 'dedupe' and p18['key'] == 'Ho_ten', str(p18))


# 2. End-to-end execution via app.prepare_sheets
with tempfile.TemporaryDirectory(dir=ROOT / '.work' if (ROOT / '.work').exists() else None) as td:
    base = Path(td)
    csv_path = base / 'erp_test.csv'
    csv_path.write_text(
        'Ma_NV,Ho_ten,Phong,Chi_nhanh,Luong,Doanh_thu,Trang_thai\n'
        'NV1,An,IT,HN,12,150,da chi\n'
        'NV2,Binh,IT,HCM,30,400,da chi\n'
        'NV3,Chi,IT,HN,20,250,cho duyet\n'
        'NV4,Dung,IT,DN,45,300,da chi\n'
        'NV5,Em,Sales,HCM,25,600,da chi\n'
        'NV6,Giang,Sales,CT,18,120,da chi\n'
        'NV7,Ha,HR,HN,15,90,da chi\n'
        'NV8,Khang,IT,HCM,28,350,da chi\n',
        encoding='utf-8-sig',
    )
    snap = app.inspect_file(csv_path)

    def _run_sheet(plan, tok):
        sheets, _, _stats = app.prepare_sheets(snap, None, plan, tok)
        return [s for s in sheets if s['name'] == 'Ket_qua_' + tok][0]

    r1 = _run_sheet(p1, 'T01')
    luongs1 = [float(row[4]) for row in r1['rows'][1:]]
    ok('E2E-01 top 5 Luong desc', len(luongs1) == 5 and luongs1 == [45, 30, 28, 25, 20], str(luongs1))

    r2 = _run_sheet(p2, 'T02')
    rows2 = r2['rows'][1:]
    ok('E2E-02 multi-filter IT + Luong>=15 top 3 desc',
       len(rows2) == 3 and all(r[2] == 'IT' and float(r[4]) >= 15 for r in rows2)
       and [float(r[4]) for r in rows2] == [45, 30, 28], str(rows2))

    r3 = _run_sheet(p3, 'T03')
    branches = [r[0] for r in r3['rows'][1:]]
    # HCM: 400+600+350=1350, HN: 150+250+90=490, DN: 300, CT: 120
    ok('E2E-03 ranked sum summary top 3 branches',
       branches == ['hcm', 'hn', 'dn'], str(branches))

    r5 = _run_sheet(p5, 'T04')
    depts5 = [r[0] for r in r5['rows'][1:]]
    # Avg Luong: IT=(12+30+20+45+28)/5=27.0, Sales=(25+18)/2=21.5, HR=15.0
    ok('E2E-04 ranked avg summary by Phong desc',
       depts5 == ['it', 'sales', 'hr'], str(depts5))

    r17 = _run_sheet(p17, 'T05')
    depts17 = [r[0] for r in r17['rows'][1:]]
    # Counts: IT=5, Sales=2, HR=1
    ok('E2E-05 ranked count summary by Phong desc',
       depts17 == ['it', 'sales', 'hr'], str(depts17))


# 3. Safety & column ambiguity pins
bare_sort = ai_client.infer_smart_plan('sort điểm từ cao xuống thấp', ['Mã SV', 'Họ tên', 'Điểm'], ())
ok('SAFE-01 bare sort stays clarify', bare_sort and bare_sort['action'] == 'clarify', str(bare_sort))

rm_dup = ai_client.infer_smart_plan('xóa dòng trùng theo Ma_NV', SRC, ())
ok('SAFE-02 duplicate removal stays clarify', rm_dup and rm_dup['action'] == 'clarify', str(rm_dup))

chat = ai_client.infer_smart_plan('cảm ơn bạn nhiều nhé', SRC, ())
ok('SAFE-03 chitchat stays None/clarify', chat is None or chat.get('action') == 'clarify', str(chat))

amb_cols = ['Ma_NV', 'Ma NV', 'Luong']
ok('COL-01 underscore resolves when unique and rejects when ambiguous',
   nn_router.mentioned_columns('theo Ma_NV lay Luong', SRC) == ['Ma_NV', 'Luong']
   and nn_router.mentioned_columns('theo ma nv lay luong', amb_cols) == ['Luong']
   and 'ma nv' in nn_router.ambiguous_mentions('theo ma nv lay luong', amb_cols))


# 4. Flywheel feedback ingestion unit test (in temp dir, never mutates repo train.jsonl)
with tempfile.TemporaryDirectory(dir=ROOT / '.work' if (ROOT / '.work').exists() else None) as td:
    base = Path(td)
    jsonl_p = base / 'fb.jsonl'
    jsonl_p.write_text(
        '\n'.join([
            json.dumps({'kind': 'fallthrough', 'prompt': 'ignored raw'}),
            json.dumps({'kind': 'correction', 'prompt': 'gom doanh thu theo chi nhanh', 'corrected_action': 'summary'}, ensure_ascii=False),
            json.dumps({'kind': 'correction', 'prompt': 'bad action row', 'corrected_action': 'hack_all'}),
        ]),
        encoding='utf-8',
    )
    db_p = base / 'fb.db'
    conn = sqlite3.connect(str(db_p))
    try:
        conn.execute('CREATE TABLE prompt_feedback (id INTEGER PRIMARY KEY, kind TEXT, prompt_masked TEXT, corrected_action TEXT)')
        conn.execute("INSERT INTO prompt_feedback (kind, prompt_masked, corrected_action) VALUES ('fallthrough', 'skip me', 'filter')")
        conn.execute("INSERT INTO prompt_feedback (kind, prompt_masked, corrected_action) VALUES ('correction', 'check trung ten khach', 'dedupe')")
        conn.commit()
    finally:
        conn.close()
    loaded = gen_data.load_feedback_rows([jsonl_p, db_p])
    ok('FB-01 loads correction x3 from JSONL + SQLite, ignores fallthrough/invalid',
       len(loaded) == 6
       and sum(1 for r in loaded if r['action'] == 'summary') == 3
       and sum(1 for r in loaded if r['action'] == 'dedupe') == 3, str(loaded))

print(f'\nAll {PASS} local AI v3.0 checks passed.')
