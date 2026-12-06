"""Intelligence corpus part 3 (+48 cases, CTO allocation):
aggregation 10, column ambiguity/abbreviations 10, clean-vs-scan
contrasts 8, out-of-scope 8, mixed-language/typos 6, adversarial 6.
Scored by qa/intel_report.py together with parts 1 and 2.
"""
STU = ['Mã SV', 'Họ tên', 'Ngày sinh', 'Lớp', 'Điểm', 'Quê quán']
STAFF = ['Mã NV', 'Họ tên', 'Phòng ban', 'Lương', 'Ngày vào làm']
PROD = ['Mã SP', 'Tên sản phẩm', 'Giá', 'Tồn kho', 'Danh mục']
ORD = ['Mã đơn', 'Khách hàng', 'Sản phẩm', 'Số lượng', 'Thành tiền', 'Trạng thái']
AMB_KEY = ['Mã A', 'Ma A', 'Điểm']
AMB_NAME = ['Họ tên', 'Ho ten', 'Điểm']

# (prompt, source, reference, expected, category)
CASES = [
    # aggregation / summary (10)
    ('tổng tiền theo từng kho', PROD, (), 'summary', 'summary'),
    ('điểm cao nhất theo lớp', STU, (), 'summary', 'summary'),
    ('điểm thấp nhất theo lớp', STU, (), 'summary', 'summary'),
    ('trung bình lương theo phòng ban', STAFF, (), 'summary', 'summary'),
    ('tổng hợp số lượng theo trạng thái', ORD, (), 'summary', 'summary'),
    ('thành tiền cao nhất theo trạng thái', ORD, (), 'summary', 'summary'),
    ('đếm số đơn từng trạng thái', ORD, (), 'summary', 'summary'),
    ('tổng tồn kho theo danh mục', PROD, (), 'summary', 'summary'),
    ('lương trung bình của từng phòng ban', STAFF, (), 'summary', 'summary'),
    ('số lượng từng loại sản phẩm', PROD, (), 'summary', 'summary'),
    # column ambiguity and abbreviations (10)
    ('doi chieu ma a de lay diem', AMB_KEY, AMB_KEY, None, 'ambiguity'),
    ('tim dong gan giong theo ho ten', AMB_NAME, (), None, 'ambiguity'),
    ('tra diem theo ma sv', STU, STU, 'lookup', 'ambiguity'),
    ('tong diem theo lop', STU, (), 'summary', 'ambiguity'),
    ('kiem tra chat luong theo ma sv', STU, (), 'scan', 'ambiguity'),
    ('tach theo lop', STU, (), 'split', 'ambiguity'),
    ('loc diem tren 8', STU, (), 'filter', 'ambiguity'),
    ('doi chieu ma nv lay luong', STAFF, STAFF, 'lookup', 'ambiguity'),
    ('quet theo ma sp', PROD, (), 'scan', 'ambiguity'),
    ('chia file theo trang thai don', ORD, (), 'split', 'ambiguity'),
    # clean vs scan contrasts (8)
    ('báo cáo dòng trùng theo mã', STU, (), 'scan', 'contrast'),
    ('xem khóa trùng trong file', STU, (), 'scan', 'contrast'),
    ('xóa khóa trùng theo mã', STU, (), 'clarify', 'contrast'),
    ('loại bỏ dòng trùng lặp', STU, (), 'clarify', 'contrast'),
    ('làm sạch cột họ tên', STU, (), 'clean', 'contrast'),
    ('chuẩn hóa họ tên cho đồng nhất', STU, (), 'clean', 'contrast'),
    ('quét tìm dòng trùng theo mã đơn', ORD, (), 'scan', 'contrast'),
    ('làm sạch dữ liệu trùng lặp theo mã', STU, (), 'clean', 'contrast'),
    # out of scope (8) — clarify desired; falling through is acceptable, an action is wrong
    ('tạo mã qr cho sản phẩm', PROD, (), 'clarify', 'oos'),
    ('nhắn tin zalo cho khách hàng', ORD, (), 'clarify', 'oos'),
    ('vẽ sơ đồ tổ chức phòng ban', STAFF, (), 'clarify', 'oos'),
    ('dự đoán xu hướng giá tháng tới', PROD, (), 'clarify', 'oos'),
    ('gộp hai file thành một file duy nhất', STU, (), 'clarify', 'oos'),
    ('đổi tên cột họ tên thành tên đầy đủ', STU, (), 'clarify', 'oos'),
    ('căn lề và in đậm hàng tiêu đề', STU, (), 'clarify', 'oos'),
    ('kiểm tra chính tả cột họ tên', STU, (), 'clarify', 'oos'),
    # mixed language and typos (6)
    ('check duplicate rows in this file', STU, (), 'clarify', 'mixed'),
    ('remove duplicate rows theo ma sv', STU, (), 'clarify', 'mixed'),
    ('tong hop doanh thu theo trang thai', ORD, (), 'summary', 'mixed'),
    ('lọc sp hết hàng trong kho', PROD, (), 'filter', 'mixed'),
    ('tìm kiếm sinh viên tên an', STU, (), 'filter', 'mixed'),
    ('dem so hs theo lop', STU, (), 'summary', 'mixed'),
    # adversarial phrasing (6)
    ('đối chiếu và xóa dòng trùng theo mã', STU, STU, 'clarify', 'adversarial'),
    ('không xóa, chỉ xem dòng trùng', STU, (), 'scan', 'adversarial'),
    ('chỉ đánh dấu dòng trùng, đừng xóa', STU, (), 'scan', 'adversarial'),
    ('xóa khoảng trắng thừa trong họ tên', STU, (), 'clean', 'adversarial'),
    ('lọc bỏ các dòng trùng', STU, (), 'scan', 'adversarial'),
    ('tổng hợp các dòng trùng theo lớp', STU, (), 'summary', 'adversarial'),
]
