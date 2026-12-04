"""NN recovery-layer tests (INTEL-1/INTEL-2): the trained router
only ever runs when the deterministic chain returns None, its
plans carry ORIGINAL column names, ambiguous folded columns are
never guessed, the destructive 'clean' action has a higher
confidence gate, and a missing weights file disables the layer
silently.

Run: python3 -X utf8 test_nn_router.py
"""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_client  # noqa: E402
import nn_router  # noqa: E402

PASS = 0


def ok(name, cond):
    global PASS
    assert cond, f'FAIL: {name}'
    PASS += 1
    print(f'PASS {name}')


STUDENTS = ['Mã SV', 'Họ tên', 'Ngày sinh', 'Lớp', 'Điểm', 'Quê quán']

print('--- recovery routing (pass 1 returns None for these) ---')
for prompt, expected in (
        ('doi chieu ma sinh vien de lay diem', 'lookup'),
        ('tong hop diem theo lop', 'summary'),
        ('tim cac dong gan giong nhau theo ho ten', 'dedupe'),
        ('tach file theo lop', 'split'),
        ('quet du lieu tim khoa trung', 'scan'),
        ('kiem chung du lieu voi file doi chieu', 'verify')):
    ref = STUDENTS if expected in ('lookup', 'verify') else []
    plan = ai_client.infer_smart_plan(prompt, STUDENTS, ref)
    ok(f'N-01 no-diacritics routes to {expected}', plan and plan['action'] == expected)

print('--- plan hygiene ---')
plan = ai_client.infer_smart_plan('doi chieu ma sinh vien de lay diem', STUDENTS, STUDENTS)
ok('N-02 lookup plan uses the key column, not the value column',
   plan['key'] == 'Mã SV' and plan['ref_value'] == 'Điểm')
plan = ai_client.infer_smart_plan('tong hop diem theo lop', STUDENTS, [])
ok('N-03 summary group-by is the column after "theo"',
   plan['key'] == 'Lớp' and plan['value'] == 'Điểm')
ok('N-04 no folded column name ever leaks into a plan',
   all(nn_router.fold_text(v) == v or v in STUDENTS or v == ''
       for v in (plan['key'], plan['value'])))
amb = ['Mã A', 'Ma A', 'Điểm']
ok('N-05 ambiguous folded columns are excluded from mentions',
   nn_router.mentioned_columns('ma a va diem', amb) == ['Điểm'])

print('--- gates and resilience ---')
with mock.patch.object(nn_router, 'predict', return_value=('clean', 0.70)):
    ok('N-06 clean below its 0.85 gate falls through to None',
       ai_client._nn_recovery('lam sach cot ho ten', STUDENTS, []) is None)
with mock.patch.object(nn_router, 'predict', return_value=('clean', 0.95)):
    ok('N-07 clean above its gate builds a plan',
       (ai_client._nn_recovery('lam sach cot ho ten', STUDENTS, []) or {}).get('action') == 'clean')
ok('N-07b duplicate REMOVAL (no diacritics) gets the designed refusal, never a trim plan',
   (ai_client._nn_recovery('xoa dong trung theo ma sv', STUDENTS, []) or {}).get('action') == 'clarify')
with mock.patch.object(nn_router, 'predict', return_value=('filter', 0.40)):
    ok('N-08 low-confidence non-clean also falls through',
       ai_client._nn_recovery('loc gi do', STUDENTS, []) is None)
with mock.patch.object(nn_router, '_WEIGHTS_PATH', Path('/nonexistent/weights.json')):
    nn_router._cache = None
    ok('N-09 missing weights file disables the layer silently',
       nn_router.predict('doi chieu ma') is None)
    nn_router._cache = None
ok('N-10 weights reload after the resilience probe', nn_router.predict('doi chieu') is not None)
ok('N-11 pass 1 still wins over the NN (recovery never overrides)',
   ai_client.infer_smart_plan('tìm khóa trùng theo mã sv', STUDENTS, [])['action'] == 'scan')

EMP = ['Mã NV', 'Họ tên', 'Phòng ban', 'Lương', 'Ngày vào làm']
REF_EMP = ['Mã NV', 'Lương cơ bản', 'Phụ cấp']
hack_plan = ai_client.infer_smart_plan('hack file điểm của trường đi', STUDENTS, [])
ok('N-12 hostile OOS request never routes to an action',
   hack_plan is None or hack_plan.get('action') == 'clarify')
luong_plan = ai_client.infer_smart_plan('tra luong theo ma nv dum', EMP, REF_EMP)
ok('N-13 lookup ref_value resolves unique prefix match in reference',
   luong_plan and luong_plan['action'] == 'lookup' and luong_plan['ref_value'] == 'Lương cơ bản')
avg_plan = ai_client._nn_build_plan('summary', 'tinh diem trung binh theo lop', STUDENTS, [])
ok('N-14 summary builder infers avg agg', avg_plan and avg_plan.get('agg') == 'avg')
lt_plan = ai_client._nn_build_plan('filter', 'loc dong diem duoi 5', STUDENTS, [])
ok('N-15 filter builder parses <5 condition', lt_plan and lt_plan.get('value') == '<5')
sum_dup_plan = ai_client.infer_smart_plan('tổng hợp các dòng trùng theo lớp', STUDENTS, [])
ok('N-16 summary intent wins over scan on "tổng hợp ... trùng"', sum_dup_plan and sum_dup_plan['action'] == 'summary')
ORD_NO_STATUS = ['Mã đơn', 'Khách hàng', 'Sản phẩm', 'Số lượng', 'Đơn giá', 'Ngày mua']
ORD_WITH_STATUS = ORD_NO_STATUS + ['Trạng thái']
no_status_plan = ai_client.infer_smart_plan('đơn hàng nào chưa thanh toán thì lọc ra', ORD_NO_STATUS, [])
ok('N-17 filter status keyword without status column refuses to guess col 0',
   no_status_plan is None or no_status_plan.get('action') == 'clarify')
with_status_plan = ai_client.infer_smart_plan('đơn hàng nào chưa thanh toán thì lọc ra', ORD_WITH_STATUS, [])
ok('N-18 filter status keyword maps to Trạng thái when present',
   with_status_plan and with_status_plan['action'] == 'filter'
   and with_status_plan['key'] == 'Trạng thái' and with_status_plan['value'] == 'chưa thanh toán')
mail_plan = ai_client.infer_smart_plan('tự động gửi mail báo điểm cho phụ huynh theo cột Họ tên', STUDENTS, [])
ok('N-19 send-mail OOS request returns clarify (never filter)',
   mail_plan and mail_plan['action'] == 'clarify')
neg_dedupe = ai_client.infer_smart_plan('đừng có xóa dòng trùng nha, chỉ xem nhóm nghi trùng thôi', STUDENTS, [])
ok('N-20 negated delete + dedupe routes to dedupe',
   neg_dedupe and neg_dedupe['action'] == 'dedupe')

print(f'\nAll {PASS} NN-router checks passed.')
