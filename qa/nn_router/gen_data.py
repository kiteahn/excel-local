"""Synthetic training data for the NN router: Vietnamese office
requests generated from per-action templates with slot filling,
then augmented (diacritic stripping, typo noise). Held-out phrase
families (verify 'đối soát', filter 'liệt kê', dedupe 'khử trùng')
are generated ONLY into general.jsonl, never into train.jsonl, so
generalization to unseen phrasing is measurable. The 57 intel_eval
prompts are never used as templates.

Run: python3 -X utf8 qa/nn_router/gen_data.py
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import fold  # noqa: E402

RNG = random.Random(20261128)
OUT = Path(__file__).resolve().parent

COLUMN_SETS = [
    ['Mã SV', 'Họ tên', 'Ngày sinh', 'Lớp', 'Điểm', 'Quê quán'],
    ['Mã NV', 'Họ tên', 'Phòng ban', 'Lương', 'Ngày vào làm'],
    ['Mã SP', 'Tên sản phẩm', 'Giá', 'Tồn kho', 'Danh mục'],
    ['Mã KH', 'Tên khách hàng', 'Số điện thoại', 'Địa chỉ', 'Tổng mua'],
    ['Mã đơn', 'Khách hàng', 'Sản phẩm', 'Số lượng', 'Thành tiền', 'Trạng thái'],
]
KEYS = ['mã sv', 'mã nhân viên', 'mã sp', 'mã khách hàng', 'mã đơn', 'mã số', 'mã']
NAMES = ['họ tên', 'tên khách hàng', 'tên sản phẩm', 'khách hàng']
GROUPS = ['lớp', 'phòng ban', 'danh mục', 'trạng thái', 'quê quán']
VALUES = ['điểm', 'lương', 'giá', 'tồn kho', 'số lượng', 'thành tiền', 'tổng mua']
PLACES = ['a1', 'a2', 'kế toán', 'nhân sự', 'điện tử', 'thực phẩm', 'đang giao', 'hà nội']

# {k}=key {n}=name col {g}=group col {v}=value col {p}=a value/place {num}=number
TEMPLATES = {
    'lookup': [
        'đối chiếu {k} với danh mục để lấy {v}', 'tra cứu {v} theo {k}',
        'lấy {v} từ file danh mục theo {k}', 'ghép {n} và {v} theo {k}',
        'điền {v} vào bảng theo {k}', 'tra {v} của từng {k}',
        'bổ sung cột {v} dựa trên {k}', 'lấy thông tin {v} cho các dòng theo {k}',
        'đối chiếu theo {k} để điền {v}', 'map {v} theo {k} từ bảng phụ',
        'lấy {v} theo {k}', 'tra {v} theo {k}', 'ghép {v} theo {k}',
        'tra {v} theo {k} dum',
    ],
    'summary': [
        'tổng hợp {v} theo {g}', 'tính tổng {v} theo {g}',
        'tính {v} trung bình theo {g}', 'đếm số dòng theo {g}',
        'thống kê {v} theo {g}', 'tổng {v} của từng {g}',
        '{v} cao nhất theo {g}', '{v} thấp nhất theo {g}',
        'nhóm theo {g} và tính tổng {v}', 'báo cáo {v} theo {g}',
        'group by {g} sum {v}', 'gom {v} theo {g}',
        'dem {g} co bao nhieu dong', 'tinh tong {v} cho tung {g}',
    ],
    'clean': [
        # 'clean' in this app means trim + Unicode NFC normalize ONLY.
        # Duplicate-row removal is refused by design (see the QA
        # handler), so removal phrasings are trained as 'none' below,
        # never as clean — a removal request must not become a trim.
        'làm sạch dữ liệu', 'làm sạch dữ liệu theo {k}',
        'chuẩn hóa {n}', 'làm sạch và chuẩn hóa dữ liệu',
        'làm sạch cột {n}', 'bỏ khoảng trắng thừa trong cột {n}',
        'chuẩn hóa unicode cột {n}', 'làm sạch {n} theo {k}',
    ],
    'filter': [
        'lọc các dòng có {v} trên {num}', 'lọc theo {g} là {p}',
        'trích xuất các dòng thuộc {g} {p}', 'chỉ lấy dòng có {v} lớn hơn {num}',
        'lấy những dòng ở {g} {p}', 'lọc ra các bản ghi có {v} dưới {num}',
        'tìm các dòng có {g} bằng {p}', 'xuất riêng các dòng {v} cao nhất',
        'chọn các dòng thuộc {p}', 'lọc danh sách theo điều kiện {v} trên {num}',
        'lấy các sản phẩm còn hàng', 'lấy các dòng còn {v}',
        'tìm kiếm sinh viên tên {p}', 'tìm khách hàng tên {p}',
        'loc {n} {g} {p} {v} cao nhat',
        'show me {v} tren {num}', 'filter {v} lon hon {num}',
        'cho xem nhung dong {v} duoi {num}',
    ],
    'verify': [
        'kiểm chứng dữ liệu với file đối chiếu theo {k}',
        'so sánh file này với file đối chiếu theo {k}',
        'kiểm tra {v} giữa hai file có khớp không',
        'đối chiếu kiểm tra {v} theo {k} xem có lệch không',
        'so khớp {v} giữa bảng này và bảng đối chiếu',
        'kiểm chứng {k} và {v} so với file gốc',
        'xem {v} có sai lệch giữa hai file không',
        'đối chiếu lại toàn bộ {v} theo {k}',
        'so sanh {v} giua hai file',
    ],
    'scan': [
        'quét chất lượng dữ liệu', 'quét dữ liệu tìm lỗi',
        'kiểm tra chất lượng dữ liệu theo {k}', 'tìm khóa trùng theo {k}',
        'tìm dòng trùng trong file', 'quét tìm ô trống và ô lỗi',
        'kiểm tra dữ liệu bẩn', 'quét toàn bộ file xem có lỗi gì không',
        'tìm các khóa bị trùng', 'rà soát chất lượng dữ liệu',
        'quét theo {k}', 'quét file theo {k}', 'quét dữ liệu theo {k}',
        'co bao nhieu dong chua co {v}',
    ],
    'split': [
        'tách file theo {g}', 'chia file theo {g}',
        'tách thành nhiều file theo {g}', 'mỗi {g} một file riêng',
        'chia nhỏ file theo cột {g}', 'tách dữ liệu theo từng {g}',
        'split file theo {g}', 'phân file theo {g}',
        'chia nho file theo {g}', 'tach bang theo tung {g}',
    ],
    'dedupe': [
        'tìm các dòng gần giống nhau theo {n}', 'tìm dòng nghi trùng theo {n}',
        'tìm bản ghi gần trùng theo {n} và {g}', 'gom các dòng giống nhau theo {n}',
        'tìm những dòng có vẻ trùng lặp theo {n}', 'phát hiện dòng nghi trùng',
        'tìm các cặp gần giống nhau', 'dò tìm trùng mờ theo {n}',
    ],
    'none': [
        'vẽ biểu đồ {v} theo {g}', 'gửi email thông báo kết quả',
        'dự báo {v} kỳ sau', 'dịch cột {n} sang tiếng anh',
        'sắp xếp theo {v} tăng dần', 'định dạng lại bảng cho đẹp',
        'tạo bài thuyết trình từ dữ liệu này', 'in bảng này ra giấy',
        'đổi màu các dòng theo {g}', 'thêm cột tính tuổi từ ngày sinh',
        'xuất file này sang pdf', 'hôm nay thời tiết thế nào',
        # Duplicate-row removal: refused by design, NOT clean.
        'xóa dòng trùng theo {k}', 'loại bỏ các dòng trùng lặp theo {k}',
        'xóa bản ghi trùng theo {k}', 'xóa các dòng trùng nhau',
        'loại bỏ dòng trống và dòng trùng',
        # Wider out-of-scope coverage (measured weakness: the NN
        # over-fired actions on unseen OOS surfaces).
        'nhắn tin zalo cho khách hàng', 'gọi điện cho khách hàng',
        'vẽ sơ đồ tổ chức', 'dự đoán xu hướng {v} tháng tới',
        'căn lề và in đậm hàng tiêu đề', 'kiểm tra chính tả cột {n}',
        'đổi tên cột {n}', 'tạo mã qr cho sản phẩm',
        'gộp hai file thành một', 'chụp ảnh màn hình bảng này',
        'đặt lịch nhắc việc', 'tính tuổi trung bình của nhân viên',
        'hack file du lieu', 'sua {v} len 10',
    ],
}
HELD_OUT = {
    'verify': ['đối soát {v} giữa hai file theo {k}', 'đối soát lại {v} theo {k}'],
    'filter': ['liệt kê các dòng thuộc {g} {p}', 'liệt kê những bản ghi có {v} trên {num}'],
    'dedupe': ['khử trùng mờ theo {n}', 'khử trùng danh sách theo {n}'],
}

PREFIXES = ['', '', '', 'hãy ', 'làm ơn ', 'giúp tôi ', 'cho tôi ', 'tôi muốn ', 'cần ']
SUFFIXES = ['', '', '', ' nhé', ' đi', ' giúp tôi', ' cho tôi', '.']


def fill(tpl):
    return (tpl.replace('{k}', RNG.choice(KEYS)).replace('{n}', RNG.choice(NAMES))
            .replace('{g}', RNG.choice(GROUPS)).replace('{v}', RNG.choice(VALUES))
            .replace('{p}', RNG.choice(PLACES)).replace('{num}', str(RNG.choice([5, 7, 8, 10, 100]))))


def typo(text):
    chars = list(text)
    for _ in range(max(1, len(text) // 18)):
        i = RNG.randrange(len(chars))
        op = RNG.random()
        if op < 0.45 and i > 0:
            del chars[i]
        elif op < 0.8 and i + 1 < len(chars):
            chars[i], chars[i + 1] = chars[i + 1], chars[i]
        else:
            chars.insert(i, chars[i])
    return ''.join(chars)


def augment(text):
    r = RNG.random()
    if r < 0.38:
        return text
    if r < 0.72:
        return fold(text)
    if r < 0.86:
        return typo(text)
    return typo(fold(text))


def gen(templates, per_template):
    rows = []
    for action, tpls in templates.items():
        for tpl in tpls:
            for _ in range(per_template):
                text = RNG.choice(PREFIXES) + fill(tpl) + RNG.choice(SUFFIXES)
                rows.append({'text': augment(text), 'action': action})
    RNG.shuffle(rows)
    return rows


train = gen(TEMPLATES, 46)
general = gen(HELD_OUT, 60)
(OUT / 'train.jsonl').write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in train), encoding='utf-8')
(OUT / 'general.jsonl').write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in general), encoding='utf-8')
from collections import Counter
print('train:', len(train), Counter(r['action'] for r in train))
print('generalization (held-out families):', len(general), Counter(r['action'] for r in general))
