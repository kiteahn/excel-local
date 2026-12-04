"""Extended intelligence corpus (CTO INTEL-1 step 4): ~120 further
requests in five categories, scored on the FULL public path
(infer_smart_plan = pass 1 + NN recovery) with three outcome
classes: correct action / correct clarification / incorrect.

Run: python3 -X utf8 qa/intel_eval_ext.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_client  # noqa: E402

STU = ['Mã SV', 'Họ tên', 'Ngày sinh', 'Lớp', 'Điểm', 'Quê quán']
STAFF = ['Mã NV', 'Họ tên', 'Phòng ban', 'Lương', 'Ngày vào làm']
PROD = ['Mã SP', 'Tên sản phẩm', 'Giá', 'Tồn kho', 'Danh mục']
CUST = ['Mã KH', 'Tên khách hàng', 'Số điện thoại', 'Địa chỉ', 'Tổng mua']
ORD = ['Mã đơn', 'Khách hàng', 'Sản phẩm', 'Số lượng', 'Thành tiền', 'Trạng thái']

# (prompt, source, reference, expected_action_or_'clarify', category)
CASES = [
    # --- no diacritics (beyond the base corpus) ---
    ('doi chieu don hang voi bang gia de lay thanh tien', ORD, ORD, 'lookup', 'khongdau'),
    ('tra cuu so dien thoai theo ma khach hang', CUST, CUST, 'lookup', 'khongdau'),
    ('ghep luong tu bang luong theo ma nv', STAFF, STAFF, 'lookup', 'khongdau'),
    ('tong hop thanh tien theo trang thai', ORD, (), 'summary', 'khongdau'),
    ('tinh tong mua theo khach hang', CUST, (), 'summary', 'khongdau'),
    ('dem so don theo trang thai', ORD, (), 'summary', 'khongdau'),
    ('gia trung binh theo danh muc', PROD, (), 'summary', 'khongdau'),
    ('lam sach bang khach hang theo ma kh', CUST, (), 'clean', 'khongdau'),
    ('xoa cac ban ghi trung theo ma don', ORD, (), 'clarify', 'khongdau'),
    ('loai bo dong trong va dong trung', STU, (), 'clarify', 'khongdau'),
    ('loc don hang co thanh tien tren 1000000', ORD, (), 'filter', 'khongdau'),
    ('loc khach hang o ha noi', CUST, (), 'filter', 'khongdau'),
    ('lay rieng san pham thuoc danh muc dien tu', PROD, (), 'filter', 'khongdau'),
    ('kiem chung thanh tien giua hai file theo ma don', ORD, ORD, 'verify', 'khongdau'),
    ('so sanh hai file khach hang xem co lech khong', CUST, CUST, 'verify', 'khongdau'),
    ('doi soat luong giua hai file', STAFF, STAFF, 'verify', 'khongdau'),
    ('quet file don hang tim loi', ORD, (), 'scan', 'khongdau'),
    ('kiem tra chat luong du lieu khach hang', CUST, (), 'scan', 'khongdau'),
    ('tim ma trung trong file san pham', PROD, (), 'scan', 'khongdau'),
    ('tach file don hang theo trang thai', ORD, (), 'split', 'khongdau'),
    ('chia file khach hang theo dia chi', CUST, (), 'split', 'khongdau'),
    ('tim khach hang gan giong nhau theo ten khach hang', CUST, (), 'dedupe', 'khongdau'),
    ('tim don hang nghi trung theo khach hang', ORD, (), 'dedupe', 'khongdau'),
    # --- full diacritics, other phrasings ---
    ('hãy đối chiếu mã đơn với bảng giá để lấy thành tiền', ORD, ORD, 'lookup', 'dau'),
    ('giúp tôi tra cứu số điện thoại theo mã khách hàng', CUST, CUST, 'lookup', 'dau'),
    ('tổng hợp thành tiền theo trạng thái đơn', ORD, (), 'summary', 'dau'),
    ('tính tổng mua theo khách hàng', CUST, (), 'summary', 'dau'),
    ('giá trung bình của từng danh mục', PROD, (), 'summary', 'dau'),
    ('làm ơn làm sạch bảng khách hàng theo mã khách hàng', CUST, (), 'clean', 'dau'),
    ('xóa các bản ghi trùng theo mã đơn giúp tôi', ORD, (), 'clarify', 'dau'),
    ('lọc đơn hàng có thành tiền trên 1000000', ORD, (), 'filter', 'dau'),
    ('lọc khách hàng ở hà nội', CUST, (), 'filter', 'dau'),
    ('lấy riêng sản phẩm thuộc danh mục điện tử', PROD, (), 'filter', 'dau'),
    ('kiểm chứng thành tiền giữa hai file theo mã đơn', ORD, ORD, 'verify', 'dau'),
    ('đối soát lương giữa hai file theo mã nhân viên', STAFF, STAFF, 'verify', 'dau'),
    ('quét file đơn hàng tìm lỗi dữ liệu', ORD, (), 'scan', 'dau'),
    ('kiểm tra chất lượng dữ liệu khách hàng theo mã', CUST, (), 'scan', 'dau'),
    ('tách file đơn hàng theo trạng thái', ORD, (), 'split', 'dau'),
    ('chia file khách hàng theo địa chỉ', CUST, (), 'split', 'dau'),
    ('tìm khách hàng gần giống nhau theo tên khách hàng', CUST, (), 'dedupe', 'dau'),
    ('khử trùng mờ danh sách khách hàng', CUST, (), 'dedupe', 'dau'),
    # --- typos and mixed language ---
    ('tổng hợp điễm theo lơp', STU, (), 'summary', 'typo'),
    ('lọc sinh viên có điẻm trên 8', STU, (), 'filter', 'typo'),
    ('tach file theo trang thai', ORD, (), 'split', 'typo'),
    ('check data quality cua file nay', STU, (), 'scan', 'typo'),
    ('split file theo danh muc', PROD, (), 'split', 'typo'),
    ('verify du lieu voi file doi chieu theo ma don', ORD, ORD, 'verify', 'typo'),
    ('dedupe danh sach khach hang theo ten', CUST, (), 'dedupe', 'typo'),
    ('lookup gia theo ma sp', PROD, PROD, 'lookup', 'typo'),
    ('tìm dòng trùng trong file', STU, (), 'scan', 'typo'),
    ('xóa dòng trùng theo mã sv', STU, (), 'clarify', 'typo'),
    ('tong hop luong theo phong ban', STAFF, (), 'summary', 'typo'),
    ('làm sạch dữ liêu theo mã kh', CUST, (), 'clean', 'typo'),
    # --- ambiguous / competing intents (deliberate contrasts) ---
    ('xem các dòng trùng theo mã sinh viên', STU, (), 'scan', 'competing'),
    ('báo cáo các dòng trùng theo mã', STU, (), 'scan', 'competing'),
    ('xóa các dòng trùng theo mã sinh viên', STU, (), 'clarify', 'competing'),
    ('loại bỏ bản ghi trùng theo mã đơn', ORD, (), 'clarify', 'competing'),
    ('đối chiếu mã sinh viên để lấy điểm từ danh mục', STU, STU, 'lookup', 'competing'),
    ('đối chiếu kiểm tra điểm giữa hai file', STU, STU, 'verify', 'competing'),
    ('liệt kê nhân viên phòng nhân sự', STAFF, (), 'filter', 'competing'),
    ('liệt kê các dòng thuộc lớp a1', STU, (), 'filter', 'competing'),
    ('tìm các dòng gần giống nhau theo họ tên', STU, (), 'dedupe', 'competing'),
    ('tìm các dòng trùng khớp hoàn toàn theo mã', STU, (), 'scan', 'competing'),
    ('tổng hợp và lọc sinh viên điểm cao', STU, (), 'summary', 'competing'),
    ('lọc rồi tổng hợp điểm theo lớp', STU, (), 'summary', 'competing'),
    # --- unsupported -> clarify is the desired product behavior ---
    ('vẽ biểu đồ thành tiền theo trạng thái', ORD, (), 'clarify', 'unsupported'),
    ('gửi email cho khách hàng ở hà nội', CUST, (), 'clarify', 'unsupported'),
    ('dịch tên sản phẩm sang tiếng anh', PROD, (), 'clarify', 'unsupported'),
    ('dự báo doanh thu tháng sau', ORD, (), 'clarify', 'unsupported'),
    ('sắp xếp sinh viên theo điểm giảm dần', STU, (), 'clarify', 'unsupported'),
    ('định dạng bảng lương cho đẹp', STAFF, (), 'clarify', 'unsupported'),
    ('tạo slide thuyết trình về đơn hàng', ORD, (), 'clarify', 'unsupported'),
    ('in danh sách khách hàng ra giấy', CUST, (), 'clarify', 'unsupported'),
    ('xuất file này sang pdf', STU, (), 'clarify', 'unsupported'),
    ('thêm cột tính tuổi từ ngày sinh', STU, (), 'clarify', 'unsupported'),
]

cats = {}
wrong = []
for prompt, src, ref, expected, cat in CASES:
    plan = ai_client.infer_smart_plan(prompt, list(src), list(ref))
    got = plan['action'] if plan else None
    entry = cats.setdefault(cat, {'action_ok': 0, 'clarify_ok': 0, 'none_ok': 0, 'wrong': 0, 'n': 0})
    entry['n'] += 1
    if expected == 'clarify':
        if got == 'clarify':
            entry['clarify_ok'] += 1
        elif got is None:
            entry['none_ok'] += 1
        else:
            entry['wrong'] += 1
            wrong.append((prompt, expected, got))
    elif got == expected:
        entry['action_ok'] += 1
    else:
        entry['wrong'] += 1
        wrong.append((prompt, expected, got))

print(f'EXTENDED CORPUS: {len(CASES)} cases, full public path')
tot_ok = 0
for cat, e in sorted(cats.items()):
    good = e['action_ok'] + e['clarify_ok']
    tot_ok += good
    print(f"  {cat}: action {e['action_ok']} | clarify {e['clarify_ok']} | fell-through {e['none_ok']} | wrong {e['wrong']}  (n={e['n']})")
print(f'strict correct (action+clarify): {tot_ok}/{len(CASES)} = {tot_ok / len(CASES):.1%}')
print('\nWRONG ROUTES:')
for prompt, expected, got in wrong:
    print(f'  expected={expected} got={got} :: {prompt}')
