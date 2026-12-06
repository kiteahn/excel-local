"""R2 equivalence harness: ai_client.infer_smart_plan (Python) vs the
excel-core sidecar action 'infer_plan' (Rust), compared as parsed JSON.

Case sources:
  * the 42 golden lookup cases from qa/lookup_golden.py (imported),
  * the qa/fuzz_plans.py generator replicated call-for-call (seed
    20261126, 3000 randomized prompt/column cases),
  * targeted edge cases: empty inputs, officer/numeric plans with no
    columns (Python yields key=None there), NFD prompts, duplicate and
    near-identical column names, bracketed names (clean_cname), class /
    customer / department value shapes, registration focus edge cases.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import json
import random
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qa'))
import ai_client  # noqa: E402
import lookup_golden  # noqa: E402

BINARY = ROOT / 'rust-core' / 'target' / 'release' / 'excel-core'


def rust_infer(prompt, src, ref):
    req = {'protocol_version': 1, 'request_id': 'eq', 'action': 'infer_plan',
           'params': {'prompt': prompt, 'source_columns': src, 'reference_columns': ref}}
    proc = subprocess.run([str(BINARY)], input=json.dumps(req, ensure_ascii=False),
                          capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    resp = json.loads(proc.stdout)
    assert resp['status'] == 'ok', resp
    return resp['result']['plan']


def fuzz_cases():
    random.seed(20261126)
    col_pool = lookup_golden and None  # placeholder to keep linters quiet
    COL_POOL = ['Mã SV', 'Mã', 'Họ tên', 'Tên', 'tên', 'STT', 'Số thứ tự', 'Lớp', 'Điểm',
                'Học phí', 'Quê quán', 'VR', 'TTVR', 'VR sau KT', 'Mã hàng', 'Mã đơn',
                '', ' ', '  Tên  ', 'Cột (1)', 'Giá [x]', 'A' * 60, 'Điểm TB', 'điểm',
                'ID', 'MSSV', 'Mã sinh viên', 'Ngày sinh', '2024', '0', 'Tổng']
    FRAGS = ['đối chiếu', 'lấy', 'kéo', 'theo', 'từ danh mục', 'ở file danh mục', 'vlookup',
             'ghép', 'điền vào cột', 'áp lên cột', 'lọc', 'tính tổng', 'trung bình',
             'làm sạch', 'kiểm chứng', 'có khớp không', '> 8', '>= 5.5', '*', 'theo cột',
             'khóa', 'dựa vào', 'bổ sung', 'sang cột', 'xyz123', '!!!', 'đăng ký team']

    def rand_cols():
        return random.sample(COL_POOL, random.randint(0, 6))

    def rand_prompt(cols):
        parts = random.sample(FRAGS, random.randint(1, 4))
        for c in random.sample(cols, min(len(cols), random.randint(0, 2))):
            parts.insert(random.randint(0, len(parts)), c)
        return ' '.join(parts)

    cases = []
    for _ in range(3000):
        src_cols, ref_cols = rand_cols(), rand_cols()
        prompt = rand_prompt(src_cols + ref_cols)
        cases.append((prompt, list(src_cols), list(ref_cols)))
    return cases


def targeted_cases():
    import unicodedata
    src = ['STT', 'Mã SV', 'Họ tên', 'Lớp', 'Điểm', 'Học phí']
    ref = ['Mã SV', 'Họ tên', 'Quê quán', 'Học bổng']
    nfd_prompt = unicodedata.normalize('NFD', 'Đối chiếu theo Mã SV để lấy Quê quán từ danh mục')
    return [
        ('', [], []),
        ('', src, ref),
        ('lọc danh sách lớp trưởng', [], []),                      # officer, no columns -> key None
        ('lọc điểm > 8', [], []),                                  # numeric, no columns -> key None
        ('lớp trưởng của lớp', ['Họ tên', 'Chức vụ'], []),
        (nfd_prompt, src, ref),                                    # NFD prompt text
        ('Đối chiếu theo Mã để lấy Tên', ['Mã', 'Mã hàng', 'Tên'], ['Mã', 'Tên', 'Giá']),
        ('tính tổng học phí theo lớp', src, []),
        ('tổng Cột (1) theo Giá [x]', ['Cột (1)', 'Giá [x]', 'Lớp'], []),
        ('lọc theo lớp 12a1', ['Họ tên', 'Lớp'], []),
        ('lọc danh sách của khách hàng thân thiết', ['Tên khách', 'SĐT'], []),
        ('lọc nhân viên phòng kế toán', ['Họ tên', 'Phòng ban'], []),
        ('lọc các bạn vắng mặt', ['Họ tên', 'Trạng thái'], []),
        ('lọc đăng ký cá nhân lấy mssv họ tên', ['MSSV', 'Họ và tên', 'Hình thức đăng ký'], []),
        ('lấy danh sách đăng ký team', ['Tên đội', 'TV1 - MSSV', 'TV1 - Họ và tên', 'Hình thức'], []),
        ('kiểm chứng theo Mã SV so sánh Điểm và Học phí', src, ['Mã SV', 'Điểm', 'Học phí']),
        ('kiểm chứng dữ liệu', src, []),
        ('làm sạch cột Họ tên', src, []),
        ('chuẩn hóa khoảng trắng', ['Tên', 'Tên', 'Tên '], []),   # duplicate columns
        ('lọc quê ở Hà Nội', ['Họ tên', 'Quê quán'], []),
        ('điểm từ 8 trở lên', ['Họ tên', 'Điểm'], []),
        ('lọc điểm nhỏ hơn hoặc bằng 5,5', ['Họ tên', 'Điểm'], []),
        ('tại sao bị lỗi #N/A khi vlookup', src, ref),
        ('file có bao nhiêu cột', src, ref),
        ('hướng dẫn sử dụng', src, []),
        ('sắp xếp theo điểm', src, []),
        ('áp TTVR lên VR sau KT theo Mã hàng', ['Mã hàng', 'VR', 'TTVR'], ['Mã hàng', 'TTVR', 'VR sau KT']),
        ('ghép theo mã số lấy tên sinh viên', ['Mã số', 'Tên'], ['Mã định danh', 'Tên sinh viên']),
        ('tính trung bình điểm theo khoa', ['Khoa', 'Điểm', 'Tên'], []),
        ('lọc học phí khác rỗng', ['Họ tên', 'Học phí'], []),
        ('Lọc các mặt hàng có Số lượng >= 30', ['Mã hàng', 'Tên hàng', 'Nhóm hàng', 'Số lượng'], []),
        ('Lọc các đơn hàng có Số lượng > 5', ['Mã đơn', 'Khách hàng', 'Mã hàng', 'Số lượng'], []),
        ('Số lượng từng loại sản phẩm', ['Loại', 'Tên sản phẩm'], []),
        ('Làm sạch cột Mã', ['Ma', 'Ma\u0303'], []),
        ('Lọc Ma\u0303 >= 5', ['Ma', 'Ma\u0303'], []),
        ('Làm sạch cột Họ tên', ['Ho\u0323 te\u0302n', 'Lơ\u0301p'], []),
    ]


def main():
    cases = [(p, list(s), list(r)) for (p, s, r) in lookup_golden.CASES]
    cases += fuzz_cases()
    cases += targeted_cases()
    mismatches = []
    py_errors = 0
    for idx, (prompt, src, ref) in enumerate(cases):
        try:
            # INTEL boundary (CTO ruling): Rust implements pass 1
            # only, so the reference is the pass-1 entry point; the
            # NN recovery layer in infer_smart_plan is Python-only
            # and out of scope for engine equivalence.
            expected = ai_client.infer_smart_plan_pass1(prompt, list(src), list(ref))
        except Exception as exc:  # Python itself raised; Rust cannot be compared
            py_errors += 1
            print(f'  [PY-ERROR case {idx}] {type(exc).__name__}: {exc} prompt={prompt!r}')
            continue
        got = rust_infer(prompt, list(src), list(ref))
        if got != expected:
            mismatches.append((idx, prompt, src, ref, expected, got))
            if len(mismatches) <= 5:
                print(f'  [MISMATCH case {idx}] prompt={prompt!r} src={src} ref={ref}')
                print(f'    python: {json.dumps(expected, ensure_ascii=False)}')
                print(f'    rust  : {json.dumps(got, ensure_ascii=False)}')
    total = len(cases)
    print(f'{total - len(mismatches) - py_errors}/{total} plan-equivalence checks passed '
          f'(golden={len(lookup_golden.CASES)}, fuzz=3000, targeted={len(targeted_cases())}, py_errors={py_errors}).')
    if mismatches or py_errors:
        sys.exit(1)


if __name__ == '__main__':
    main()
