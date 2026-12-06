# Spec F1 — Lookup nhiều khóa (Muse spec theo ủy quyền PO, 27/11/2026)

Mở rộng action `lookup`: ghép theo TỔ HỢP nhiều cột khóa thay vì một
cột. Plan đơn khóa giữ nguyên hành vi (cùng tiền lệ F3/F4).

## Hợp đồng plan mở rộng
- `key`: một cột khóa (cũ) HOẶC nhiều cột khóa nguồn ngăn cách bằng
  dấu phẩy, ví dụ "Mã SV, Lớp".
- `ref_key`: số cột khóa đối chiếu PHẢI bằng số cột khóa nguồn, ghép
  theo vị trí từng cặp. Lệch số lượng → lỗi rõ ràng.
- Khóa tổ hợp = các giá trị đã chuẩn hoá (NFC + trim + casefold từng
  cột) nối bằng " ␟ " (U+241F) — cùng quy ước F3. Bất kỳ thành phần
  nào trống → khóa trống (trạng thái KHOA_TRONG như cũ). Trùng tổ hợp
  trong file đối chiếu → KHOA_TRUNG như cũ; không có tổ hợp →
  KHONG_TIM_THAY như cũ.
- `ref_value` không đổi: một cột giá trị lấy về.

## Tích hợp
- validate_plan: nhánh lookup MỞ RỘNG trước cổng khóa chung, chỉ
  kích hoạt khi key hoặc ref_key chứa dấu phẩy; phân giải từng phần
  ở cả hai file (fuzzy + clarify/lỗi cùng văn phong nhánh lookup cũ),
  kiểm tra bằng số lượng hai phía, trả plan sớm.
- prepare_sheets: key_col = cột khóa nguồn đầu tiên (vòng sửa định
  dạng '0+' giữ nguyên trên cột đó); keys tổ hợp qua helper chung
  `_composite_keys` (F3 dùng chung helper này).
- _prepare_lookup: ref_keys tổ hợp khi ref_key chứa dấu phẩy; ref_col
  = cột khóa đối chiếu đầu tiên. Toàn bộ máy MATCH/INDEX, bảng phụ và
  thống kê dùng nguyên khóa chuỗi tổ hợp — không đổi logic.
- sanitize_plan: key/ref_key của lookup phân giải theo từng phần khi
  chứa dấu phẩy.
- Prompt cloud/Ollama: mô tả key/ref_key có thể liệt kê nhiều cột
  khóa ghép cặp theo vị trí.
- Infer heuristic: không đổi (giữ parity Rust 3072/3072); plan nhiều
  khóa đến từ model cloud hoặc nhập tay — cùng giới hạn đã ghi ở F3.

## Tiêu chí nghiệm thu (test_lookup_multi.py)
- Fixture: khóa đơn trùng nhưng cặp khóa duy nhất → ghép đúng giá
  trị theo cặp; stats matched/missing/duplicate/blank đúng.
- Cặp không tồn tại → KHONG_TIM_THAY; thành phần trống → KHOA_TRONG;
  tổ hợp trùng trong file đối chiếu → KHOA_TRUNG.
- validate: lệch số cột hai phía → lỗi; cột khóa lạ ở nguồn hoặc ở
  file đối chiếu → lỗi; fuzzy từng phần hoạt động.
- sanitize: phân giải từng phần cho cả key và ref_key.
- Tương thích ngược: lookup đơn khóa cho kết quả như cũ (stats +
  expected).
- Full suite PASS; equivalence giữ nguyên.
