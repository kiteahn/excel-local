"""Intelligence evaluation for the heuristic router: realistic
Vietnamese requests in three writing styles (full diacritics, no
diacritics, typos/mixed) across every action, scored against the
expected routing. Evidence for the intelligence-upgrade round.

Run: python3 -X utf8 qa/intel_eval.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_client  # noqa: E402

STUDENTS = ['Mã SV', 'Họ tên', 'Ngày sinh', 'Lớp', 'Điểm', 'Quê quán']
STAFF = ['Mã NV', 'Họ tên', 'Phòng ban', 'Lương', 'Ngày vào làm']
PRODUCTS = ['Mã SP', 'Tên sản phẩm', 'Giá', 'Tồn kho', 'Danh mục']

# (prompt, source_columns, reference_columns, expected_action, style)
CASES = [
    # lookup
    ('đối chiếu mã sinh viên với danh mục để lấy điểm', STUDENTS, STUDENTS, 'lookup', 'dau'),
    ('tra cứu quê quán theo mã sinh viên', STUDENTS, STUDENTS, 'lookup', 'dau'),
    ('lấy lương từ bảng lương theo mã nhân viên', STAFF, STAFF, 'lookup', 'dau'),
    ('ghép họ tên và điểm từ file điểm vào file này theo mã', STUDENTS, STUDENTS, 'lookup', 'dau'),
    ('doi chieu ma sinh vien de lay diem', STUDENTS, STUDENTS, 'lookup', 'khongdau'),
    ('tra cuu que quan theo ma sv', STUDENTS, STUDENTS, 'lookup', 'khongdau'),
    ('lay luong theo ma nhan vien', STAFF, STAFF, 'lookup', 'khongdau'),
    ('đốí chiếu mã sv lấy điểm', STUDENTS, STUDENTS, 'lookup', 'loi'),
    # summary
    ('tổng hợp điểm theo lớp', STUDENTS, (), 'summary', 'dau'),
    ('tính điểm trung bình theo lớp', STUDENTS, (), 'summary', 'dau'),
    ('tổng lương theo phòng ban', STAFF, (), 'summary', 'dau'),
    ('đếm số sinh viên theo quê quán', STUDENTS, (), 'summary', 'dau'),
    ('tong hop diem theo lop', STUDENTS, (), 'summary', 'khongdau'),
    ('tinh diem trung binh theo lop', STUDENTS, (), 'summary', 'khongdau'),
    ('tong luong theo phong ban', STAFF, (), 'summary', 'khongdau'),
    ('tổng hợp điễm theo lớp', STUDENTS, (), 'summary', 'loi'),
    # clean
    ('làm sạch dữ liệu, bỏ dòng trống', STUDENTS, (), 'clean', 'dau'),
    ('xóa các dòng trùng nhau theo mã sinh viên', STUDENTS, (), 'clarify', 'dau'),
    ('chuẩn hóa họ tên và số điện thoại', STUDENTS, (), 'clean', 'dau'),
    ('lam sach du lieu trung lap theo ma', STUDENTS, (), 'clean', 'khongdau'),
    ('xoa dong trung theo ma nhan vien', STAFF, (), 'clarify', 'khongdau'),
    ('làm sạch dữ liệu trùng lặp theo mã', STUDENTS, (), 'clean', 'loi'),
    # filter
    ('lọc sinh viên có điểm từ 8 trở lên', STUDENTS, (), 'filter', 'dau'),
    ('trích xuất học sinh lớp A1', STUDENTS, (), 'filter', 'dau'),
    ('chỉ lấy sản phẩm còn tồn kho trên 10', PRODUCTS, (), 'filter', 'dau'),
    ('liệt kê nhân viên phòng kế toán', STAFF, (), 'filter', 'dau'),
    ('loc sinh vien diem tren 8', STUDENTS, (), 'filter', 'khongdau'),
    ('lay cac san pham con hang', PRODUCTS, (), 'filter', 'khongdau'),
    ('lọc sinh viên điễm cao', STUDENTS, (), 'filter', 'loi'),
    ('lọc lớp a1', STUDENTS, (), 'filter', 'dau'),
    # verify
    ('kiểm chứng dữ liệu có đúng với file đối chiếu theo mã', STUDENTS, STUDENTS, 'verify', 'dau'),
    ('so sánh file này với file đối chiếu xem có lệch không', STUDENTS, STUDENTS, 'verify', 'dau'),
    ('đối soát điểm giữa hai file', STUDENTS, STUDENTS, 'verify', 'dau'),
    ('kiem chung du lieu voi file doi chieu', STUDENTS, STUDENTS, 'verify', 'khongdau'),
    ('so sanh hai file xem lech o dau', STUDENTS, STUDENTS, 'verify', 'khongdau'),
    ('kiểm chứng dữ liêu theo mã', STUDENTS, STUDENTS, 'verify', 'loi'),
    # scan
    ('quét chất lượng dữ liệu theo mã sinh viên', STUDENTS, (), 'scan', 'dau'),
    ('kiểm tra chất lượng dữ liệu, tìm khóa trùng', STUDENTS, (), 'scan', 'dau'),
    ('tìm dòng trùng trong file này', STUDENTS, (), 'scan', 'dau'),
    ('quet du lieu tim khoa trung', STUDENTS, (), 'scan', 'khongdau'),
    ('tim dong trung trong file', STUDENTS, (), 'scan', 'khongdau'),
    ('quét dữ liệu tìm ô trống ô lỗi', STUDENTS, (), 'scan', 'dau'),
    # split
    ('tách file theo lớp', STUDENTS, (), 'split', 'dau'),
    ('chia file theo phòng ban', STAFF, (), 'split', 'dau'),
    ('tach file theo lop', STUDENTS, (), 'split', 'khongdau'),
    ('chia file theo danh muc', PRODUCTS, (), 'split', 'khongdau'),
    ('tách file theo từng lớp', STUDENTS, (), 'split', 'dau'),
    # dedupe
    ('tìm các dòng gần giống nhau theo họ tên', STUDENTS, (), 'dedupe', 'dau'),
    ('tìm dòng nghi trùng theo họ tên', STUDENTS, (), 'dedupe', 'dau'),
    ('khử trùng mờ danh sách sinh viên', STUDENTS, (), 'dedupe', 'dau'),
    ('tim cac dong gan giong nhau theo ho ten', STUDENTS, (), 'dedupe', 'khongdau'),
    ('tim dong nghi trung', STUDENTS, (), 'dedupe', 'khongdau'),
    ('tìm dòng gần giống nhâu theo họ tên', STUDENTS, (), 'dedupe', 'loi'),
    # out of scope -> None (falls through to the model / clarify)
    ('vẽ biểu đồ điểm theo lớp', STUDENTS, (), 'clarify', 'dau'),
    ('gửi email thông báo cho sinh viên', STUDENTS, (), 'clarify', 'dau'),
    ('dự báo điểm kỳ sau', STUDENTS, (), 'clarify', 'dau'),
    ('dịch cột họ tên sang tiếng anh', STUDENTS, (), 'clarify', 'khongdau'),
]

def main():
    styles = {}
    confusion = []
    for prompt, src, ref, expected, style in CASES:
        plan = ai_client._infer_smart_plan_python(prompt, src, ref)
        got = plan['action'] if plan else None
        ok = got == expected
        styles.setdefault(style, [0, 0])
        styles[style][1] += 1
        if ok:
            styles[style][0] += 1
        else:
            confusion.append((prompt, expected, got))

    total_ok = sum(v[0] for v in styles.values())
    print(f'TOTAL: {total_ok}/{len(CASES)} = {total_ok / len(CASES):.1%}')
    for style, (ok, n) in sorted(styles.items()):
        print(f'  style {style}: {ok}/{n} = {ok / n:.1%}')
    print(f'\nMISROUTES ({len(confusion)}):')
    for prompt, expected, got in confusion:
        print(f'  expected={expected} got={got} :: {prompt}')


if __name__ == '__main__':
    main()
