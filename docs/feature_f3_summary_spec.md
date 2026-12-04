# Spec F3 — Summary nâng cao (Muse spec theo ủy quyền PO, 27/11/2026)

Mở rộng action `summary` hiện tại, GIỮ NGUYÊN hành vi cũ cho plan
đơn giản (một cột nhóm + một cột giá trị + sum/avg): đường legacy
trong `_prepare_summary` không đổi một ký tự công thức nào.

## Hợp đồng plan mở rộng
- `key`: một cột nhóm (cũ) HOẶC nhiều cột nhóm ngăn cách bằng dấu
  phẩy ("Lớp, Khoa"). Nhóm = tổ hợp giá trị chuẩn hoá (NFC + trim +
  casefold từng cột), nối bằng ký tự phân cách U+241F (␟) — thực tế
  không xuất hiện trong dữ liệu thật nên không thể nhập nhằng hai tổ
  hợp khác nhau. Cột nhóm trống ở bất kỳ cột nào → cùng quy tắc cũ:
  bỏ qua dòng tổng in sẵn, còn lại báo lỗi rõ ràng.
- `value`: cột giá trị chính (như cũ). Bắt buộc trừ khi agg='count'.
- `selected_columns`: các cột giá trị BỔ SUNG, cùng agg với cột chính.
  Cột trùng cột nhóm/cột chính bị loại. Không phân giải được → lỗi.
- `agg`: mở rộng từ ('sum', 'avg') thành
  ('sum', 'avg', 'count', 'min', 'max'). 'count' chỉ đếm số dòng theo
  nhóm (không cần cột giá trị). Giá trị khác vẫn bị từ chối (test cũ
  agg='median' phải còn FAIL).

## Công thức (đường tổng quát)
Bảng phụ: một dòng cho mỗi dòng nguồn thuộc nhóm, cột A = khóa tổ
hợp, các cột B.. = giá trị từng cột giá trị theo thứ tự. Sheet kết
quả: [Nhom_chuan_hoa, So_dong, <Nhãn agg>_<Cột giá trị>...] với nhãn
Tong/Trung_binh/Nho_nhat/Lon_nhat; 'count' chỉ có [Nhom_chuan_hoa,
So_dong]. Công thức theo đúng mẫu bảo vệ cũ
`=IF(A{i}='<helper>'!$A$<first>, <FN>(<khối>), NA())` với FN =
SUM/AVERAGE/MIN/MAX trên khối của nhóm; So_dong dùng COUNTA trên cột
A của khối. Expected tính độc lập bằng Python như cũ.

## Tích hợp
- validate_plan: nhánh summary MỞ RỘNG chạy trước cổng khóa chung,
  chỉ kích hoạt khi key chứa dấu phẩy, hoặc selected_columns khác
  rỗng, hoặc agg thuộc ('count', 'min', 'max'); ngoài các điều kiện
  đó, plan summary đi đúng đường cũ. Nhánh này phân giải từng cột
  nhóm/cột giá trị (fuzzy + clarify/lỗi cùng văn phong cũ) rồi trả
  plan sớm như scan/filter.
- sanitize_plan: agg giữ nguyên nếu thuộc 5 phép (trước đây mọi agg
  lạ bị ép về 'sum' — nay 'count'/'min'/'max' là hợp lệ, agg lạ vẫn
  ép 'sum' như cũ); key summary nhiều cột phân giải theo từng phần;
  selected_columns của summary phân giải theo nguồn như filter/scan.
- prepare_sheets: key_col của summary = cột nhóm đầu tiên; keys tổ
  hợp tính từ normalized_keys từng cột.
- Prompt cloud + schema Ollama: mô tả agg mở rộng, key nhiều cột,
  selected_columns là cột giá trị bổ sung; enum agg thêm count/min/max.
- Infer cục bộ (heuristic): KHÔNG đổi trong pha này (giữ parity
  3072/3072 với Rust plan engine). Plan mở rộng đến từ model cloud
  hoặc nhập tay; ghi rõ giới hạn này.

## Tiêu chí nghiệm thu (test_summary_ext.py)
- Nhóm 2 cột: fixture Lớp×Khoa cho tổng đúng từng tổ hợp; khóa tổ hợp
  hiển thị có U+241F; công thức SUM trên đúng khối.
- Nhiều cột giá trị: value + selected_columns cho 2 cột kết quả đúng
  expected; nhãn cột đúng.
- agg: count (không cần value), min, max cho expected đúng; 'median'
  vẫn bị từ chối; agg lạ qua sanitize vẫn ép 'sum', agg='min' giữ
  nguyên.
- validate: cột nhóm thứ hai không tồn tại → lỗi; cột giá trị bổ sung
  không tồn tại → lỗi; key nhiều cột phân giải fuzzy từng phần.
- Tương thích ngược: plan legacy (đơn khóa, sum/avg, không
  selected_columns) cho công thức Y HỆT trước đây (đối chiếu chuỗi
  công thức COUNT/SUM mẫu).
- Full suite PASS; plan equivalence giữ 3072/3072.
