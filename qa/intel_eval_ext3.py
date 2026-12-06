# -*- coding: utf-8 -*-
"""INTEL-4 probe corpus (24 cases): out-of-scope variants NOT in the
guard list (honest generalization probes), English duplicate phrasing,
quoted filter values, abbreviation-heavy requests, and fresh OOS
guard-list phrases phrased differently. Expected 'clarify' means a
clarify plan; None means fell through (counted separately, not as a
wrong route)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

STU = ['Mã SV', 'Họ tên', 'Ngày sinh', 'Lớp', 'Điểm', 'Quê quán']
EMP = ['Mã NV', 'Họ tên', 'Phòng ban', 'Lương', 'Ngày vào làm']
PROD = ['Mã SP', 'Tên sản phẩm', 'Giá', 'Tồn kho', 'Danh mục']
ORD = ['Mã đơn', 'Khách hàng', 'Sản phẩm', 'Số lượng', 'Thành tiền', 'Trạng thái']

CASES = [
    # guard-list OOS, rephrased (expect clarify now, was fell-through)
    ('tạo mã vạch cho từng sản phẩm', PROD, [], 'clarify', 'oos2'),
    ('dự báo doanh thu quý sau', ORD, [], 'clarify', 'oos2'),
    ('soạn slide thuyết trình kết quả', STU, [], 'clarify', 'oos2'),
    ('chụp màn hình bảng điểm gửi tôi', STU, [], 'clarify', 'oos2'),
    # OOS NOT in any guard list — honest probes (clarify or fell-through both acceptable, wrong action is not)
    ('dịch cột họ tên sang tiếng anh', STU, [], 'clarify', 'oos-probe'),
    ('tìm hình ảnh minh họa cho sản phẩm', PROD, [], 'clarify', 'oos-probe'),
    ('gửi bảng lương qua zalo', EMP, [], 'clarify', 'oos-probe'),
    ('tính thuế thu nhập cho nhân viên', EMP, [], 'clarify', 'oos-probe'),
    # English duplicates
    ('remove duplicate rows theo ma sv', STU, STU, 'clarify', 'english'),
    ('delete duplicates in this file', STU, [], 'clarify', 'english'),
    ('find duplicate rows by ma kh', ['Mã KH', 'Tên khách hàng', 'Địa chỉ'], [], 'clarify', 'english'),
    ('check data quality of this file', STU, [], 'scan', 'english'),
    # quoted filter values (recovery layer)
    ('loc trang thai "da giao"', ORD, [], 'filter', 'quoted'),
    ('lọc theo trạng thái "chưa thanh toán"', ORD, [], 'filter', 'quoted'),
    ('loc khach hang o "ha noi"', ['Mã KH', 'Tên khách hàng', 'Địa chỉ', 'Tổng mua'], [], 'filter', 'quoted'),
    # abbreviation-heavy action requests
    ('tra diem cua sv theo ma sv', STU, STU, 'lookup', 'abbrev'),
    ('tong luong nv theo phong ban', EMP, [], 'summary', 'abbrev'),
    ('loc sp con hang', PROD, [], 'filter', 'abbrev'),
    ('tach file theo ma kh', ['Mã KH', 'Tên khách hàng', 'Địa chỉ', 'Tổng mua'], [], 'split', 'abbrev'),
    # fresh realistic requests
    ('điểm trung bình của từng lớp', STU, [], 'summary', 'fresh'),
    ('cho tôi các đơn chưa giao', ORD, [], 'filter', 'fresh'),
    ('ghép lương từ bảng lương vào danh sách theo mã nv', EMP, EMP, 'lookup', 'fresh'),
    ('file này có dòng nào trống mã không', STU, [], 'scan', 'fresh'),
    ('nhóm các khách hàng gần giống nhau lại', ['Mã KH', 'Tên khách hàng', 'Địa chỉ'], [], 'dedupe', 'fresh'),
]

if __name__ == '__main__':
    import ai_client
    from collections import Counter
    tally = Counter()
    for prompt, src_cols, ref_cols, expected, style in CASES:
        plan = ai_client.infer_smart_plan(prompt, list(src_cols), list(ref_cols))
        got = plan['action'] if plan else None
        if expected == 'clarify':
            verdict = 'clarify' if got == 'clarify' else ('fell-through' if got is None else 'WRONG')
        else:
            verdict = 'action' if got == expected else ('fell-through' if got is None else 'WRONG')
        tally[(style, verdict)] += 1
        if verdict == 'WRONG' or (verdict == 'fell-through' and style != 'oos-probe'):
            print(f'  {verdict}: expected={expected} got={got} :: {prompt}')
    ok = sum(v for (_, vd), v in tally.items() if vd in ('action', 'clarify'))
    wrong = sum(v for (_, vd), v in tally.items() if vd == 'WRONG')
    print(f'EXT3: {len(CASES)} cases | ok {ok} | wrong {wrong} | detail {dict(tally)}')
