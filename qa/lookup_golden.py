"""Golden harness for the _lookup_plan refactor (P2): captures infer_smart_plan
outputs for a fixed battery of lookup-flavoured cases. Run before and after
the refactor; the two JSON dumps must be identical."""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass
import json
sys.path.insert(0, '.')
import ai_client

SRC = ['STT', 'Mã SV', 'Họ tên', 'Lớp', 'Điểm']
REF = ['Mã SV', 'Họ tên', 'Quê quán', 'Học bổng']
SRC2 = ['Mã hàng', 'Tên hàng', 'Số lượng', 'VR', 'TTVR']
REF2 = ['Mã hàng', 'Giá bán', 'VR sau KT', 'Đơn vị']
SRC3 = ['MSSV', 'Tên', 'Khoa']
REF3 = ['Mã sinh viên', 'Tên', 'Địa chỉ']

CASES = [
    ("Đối chiếu theo Mã SV để lấy Quê quán từ danh mục", SRC, REF),
    ("Lấy Học bổng ở file danh mục theo Mã SV", SRC, REF),
    ("Kéo Họ tên từ danh mục theo Mã SV", SRC, REF),
    ("Vlookup theo MSSV lấy Địa chỉ", SRC3, REF3),
    ("Đối chiếu để lấy giá trị Quê quán", SRC, REF),
    ("Ghép bảng theo Mã hàng lấy Giá bán", SRC2, REF2),
    ("Áp Giá bán lên cột VR theo Mã hàng", SRC2, REF2),
    ("Điền Giá bán vào cột TTVR theo Mã hàng", SRC2, REF2),
    ("Lấy VR sau KT từ danh mục theo Mã hàng", SRC2, REF2),
    ("Tra cứu danh mục lấy Đơn vị theo Mã hàng", SRC2, REF2),
    ("Đối chiếu theo Mã đơn lấy Tên hàng", ['Mã đơn', 'Mã hàng', 'Tên hàng'], ['Mã hàng', 'Tên hàng', 'Giá']),
    ("Đối chiếu theo Mã hàng lấy Tên hàng", ['Mã đơn', 'Mã hàng', 'Tên hàng'], ['Mã hàng', 'Tên hàng', 'Giá']),
    ("Bổ sung Quê quán cho sinh viên", SRC, REF),
    ("Chèn Học bổng vào bảng theo Mã SV", SRC, REF),
    ("Lấy thông tin từ file danh mục", SRC, REF),
    ("Đối chiếu với danh mục", SRC, REF),
    ("Đối chiếu theo Mã SV", SRC, []),
    ("Tra cứu mã số sinh viên", SRC3, []),
    ("Vlookup lấy quê quán", SRC, []),
    ("Lọc cán sự lớp", SRC, REF),
    ("Lọc sinh viên lớp trưởng", SRC, REF),
    ("Đối chiếu kiểm tra Điểm có khớp không", SRC, REF),
    ("Kiểm chứng dữ liệu theo Mã SV", SRC, REF),
    ("Lấy riêng sinh viên đăng ký team", SRC, REF),
    ("Áp lên bảng điểm", SRC, REF),
    ("Điền vào file này", SRC, REF),
    ("Theo MSSV ghép Địa chỉ", SRC3, REF3),
    ("Khớp theo Khoa lấy Địa chỉ", SRC3, REF3),
    ("Dựa vào Mã SV lấy Học bổng", SRC, REF),
    ("Bằng Mã SV tra Quê quán", SRC, REF),
    ("Đối chiếu họ tên sinh viên", SRC, REF),
    ("Lấy Tên từ danh mục theo MSSV", SRC3, REF3),
    ("Ghép theo số thứ tự", SRC, REF),
    ("Đối chiếu lấy giá trị", ['A', 'B'], ['A', 'C']),
    ("Tra cứu tham chiếu", ['X', 'Y'], ['X', 'Z']),
    ("Xin chào", SRC, REF),
    ("Tính tổng Điểm theo Lớp", SRC, REF),
    ("Lọc Điểm trên 8", SRC, REF),
    ("Làm sạch cột Họ tên", SRC, REF),
    ("Đối chiếu theo Lớp lấy Quê quán", SRC, REF),
    ("Đối chiếu theo Mã hàng lấy Giá", ['Mã', 'Mã hàng', 'Tên hàng'], ['Mã hàng', 'Giá']),
    ("Đối chiếu theo Mã lấy Giá", ['Mã', 'Mã hàng', 'Tên hàng'], ['Mã', 'Giá']),
]

def main():
    out = []
    for prompt, src, ref in CASES:
        plan = ai_client.infer_smart_plan(prompt, list(src), list(ref))
        out.append({'prompt': prompt, 'plan': plan})
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)
    print()

if __name__ == '__main__':
    main()
