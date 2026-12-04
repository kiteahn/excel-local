"""Fuzz infer_smart_plan + validate/prepare with randomized prompts, column
names and snapshots. Designed rejections (ValueError from validate/prepare)
are counted, not reported; any other exception type is a finding."""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass
import random, traceback
sys.path.insert(0, '.')
import ai_client, app

random.seed(20261126)

COL_POOL = ['Mã SV', 'Mã', 'Họ tên', 'Tên', 'tên', 'STT', 'Số thứ tự', 'Lớp', 'Điểm',
            'Học phí', 'Quê quán', 'VR', 'TTVR', 'VR sau KT', 'Mã hàng', 'Mã đơn',
            '', ' ', '  Tên  ', 'Cột (1)', 'Giá [x]', 'A' * 60, 'Điểm TB', 'điểm',
            'ID', 'MSSV', 'Mã sinh viên', 'Ngày sinh', '2024', '0', 'Tổng']
FRAGS = ['đối chiếu', 'lấy', 'kéo', 'theo', 'từ danh mục', 'ở file danh mục', 'vlookup',
         'ghép', 'điền vào cột', 'áp lên cột', 'lọc', 'tính tổng', 'trung bình',
         'làm sạch', 'kiểm chứng', 'có khớp không', '> 8', '>= 5.5', '*', 'theo cột',
         'khóa', 'dựa vào', 'bổ sung', 'sang cột', 'xyz123', '!!!', 'đăng ký team']
VALUES = ['500.000', '1,5', 'abc', '', None, 0, 8.5, '2024-01-15', '  x  ', 'Tổng cộng']

def rand_cols():
    return random.sample(COL_POOL, random.randint(0, 6))

def rand_prompt(cols):
    parts = random.sample(FRAGS, random.randint(1, 4))
    for c in random.sample(cols, min(len(cols), random.randint(0, 2))):
        parts.insert(random.randint(0, len(parts)), c)
    return ' '.join(parts)

def snap(cols):
    n = random.randint(0, 4)
    data = [[random.choice(VALUES) for _ in cols] for _ in range(n)]
    return {'path': 'f.xlsx', 'sheet': 'Data', 'hash': 'hf', 'header_row': 1,
            'headers': cols, 'data': data,
            'metadata': {'sheets': {'Data': {'formats': {}}}}}

def main():
    findings = []
    designed = 0
    plans = 0
    N = 3000
    for i in range(N):
        src_cols, ref_cols = rand_cols(), rand_cols()
        prompt = rand_prompt(src_cols + ref_cols)
        try:
            plan = ai_client.infer_smart_plan(prompt, list(src_cols), list(ref_cols))
        except Exception:
            findings.append(('infer', prompt, src_cols, ref_cols, traceback.format_exc()))
            continue
        if not plan or plan.get('action') not in ('lookup', 'summary', 'clean', 'filter'):
            continue
        plans += 1
        src, ref = snap(src_cols), snap(ref_cols) if ref_cols else None
        try:
            app.prepare_sheets(src, ref, plan, 'fz')
        except ValueError:
            designed += 1
        except Exception:
            findings.append(('prepare', prompt, src_cols, ref_cols, traceback.format_exc()))
    print(f'iterations={N} actionable_plans={plans} designed_value_errors={designed} findings={len(findings)}')
    for kind, prompt, s, r, tb in findings[:5]:
        print(f'--- {kind}: prompt={prompt!r} src={s} ref={r}')
        print(tb.strip().split('\n')[-1])

if __name__ == '__main__':
    main()
