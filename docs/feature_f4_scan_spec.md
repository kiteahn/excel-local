# Roadmap tính năng (Muse spec theo ủy quyền PO, 27/11/2026)

Kênh CTO tắc (ChatGPT đòi đăng nhập); PO lệnh "tự làm đi" — Muse xếp
hạng + spec, PO nghiệm thu theo kết quả như các vòng trước. Khi kênh
CTO mở lại, toàn bộ roadmap + spec này sẽ được trình lại để đối chiếu.

## Xếp hạng (giá trị người dùng × độ vừa kiến trúc × rủi ro)

1. **F4 Quét chất lượng dữ liệu (scan)** — chỉ đọc như verify, rủi ro
   thấp nhất, chạy trọn vòng trên mọi nền tảng, tái dùng nguyên khung
   báo cáo của verify. LÀM ĐẦU TIÊN.
2. **F3 Summary nâng cao** — group-by nhiều cột + nhiều phép tổng hợp.
3. **F1 Lookup nhiều khóa** — mở rộng lookup hiện tại.
4. **F2 Split/Merge** — action mới, bề mặt lớn hơn (nhiều file đầu ra).
5. **F5 Mẫu thao tác** — giá trị thật nhưng nằm ở tầng GUI (không kiểm
   chứng được trên Linux), làm sau khi engine ổn định.
6. **F7 Engine-consistent preview** — tối ưu, giữ deferred.
7. **F6 Fuzzy dedupe** — hoãn: ngữ nghĩa gộp dòng gần trùng có rủi ro
   làm sai dữ liệu, cần thiết kế ngưỡng + xem trước riêng.

## Spec F4 — action `scan` (Quét chất lượng dữ liệu)

### Hợp đồng plan
- `action`: `'scan'`.
- `key`: cột khóa kiểm tra trùng — KHÔNG bắt buộc; rỗng = bỏ qua kiểm
  tra khóa. Nếu có, phải tồn tại trong nguồn (fuzzy-match được).
- `selected_columns`: danh sách cột kiểm tra ô trống/lỗi/khoảng trắng,
  ngăn cách bằng dấu phẩy — KHÔNG bắt buộc; mỗi cột phải tồn tại trong
  nguồn (không phân giải được → lỗi rõ ràng, theo tiền lệ VĐ-18).
- Ít nhất một trong hai (key, selected_columns) phải có; nếu không →
  clarify/lỗi "chưa chọn cột khóa hoặc cột cần quét".
- Không dùng file đối chiếu: reference bị bỏ qua như clean/filter.

### Kiểm tra (xác định, không AI)
Chuẩn hoá khóa theo đúng quy ước verify: NFC + trim + casefold
(`normalized_keys`). Số dòng báo cáo là dòng Excel thật
(header_row + 1 + i) như verify.
1. `Khóa trùng`: khóa chuẩn hoá (khác trống) xuất hiện >1 lần — mọi lần
   xuất hiện sau lần đầu là một issue; summary đếm số nhóm khóa trùng
   và số dòng trùng.
2. `Khóa trống`: ô khóa trống khi có cột khóa.
3. `Ô trống`: ô trống trong các cột selected_columns.
4. `Ô lỗi Excel`: ô bằng đúng một literal lỗi Excel (#DIV/0!, #N/A,
   #VALUE!, #REF!, #NAME?, #NUM!, #NULL!, #GETTING_DATA) sau khi trim.
5. `Thừa khoảng trắng`: ô chuỗi khác trống có khoảng trắng ở đầu/cuối.

### Đầu ra
- `run_scan(source, plan)` thuần, chỉ đọc, trả
  `{summary, issues}`; issues tối đa 5.000 dòng lưu trữ, summary luôn
  đếm đủ và có cờ `issues_truncated`.
- summary: source_rows, key_column, checked_columns, duplicate_groups,
  duplicate_rows, blank_key_rows, blank_cells, error_cells,
  whitespace_cells, issues_total, issues_truncated.
- Preview: stats = summary, sample = 10 issue đầu, cột hiển thị
  [Dòng, Cột, Loại vấn đề, Giá trị]; scope text nêu rõ chỉ đọc.
- Execute (sau token như mọi action): xuất báo cáo CSV (utf-8-sig) +
  JSON twin vào thư mục kết quả, cùng quy ước verify; không ghi file
  nguồn; report có output_sha256 và source_unchanged=True.

### Tích hợp
- app.py: validate_plan (nhánh scan trước cổng khóa chung),
  run_scan, preview_plan, _execute_impl. execute_batch KHÔNG nhận
  scan trong pha này (batch hiện là verify/lookup — ghi rõ giới hạn).
- ai_client.py: sanitize_plan (whitelist + phân giải selected_columns
  theo nguồn), heuristic infer `_scan_plan` với marker riêng không
  giành prompt của verify/clean, prompt cloud + JSON schema enum thêm
  mô tả scan.
- GUI: thêm mục Scan vào combobox action + tên/màu hiển thị (mirror
  verify). Kiểm chứng GUI thuộc vòng Windows như thường lệ.
- Rust: KHÔNG đổi protocol/engine trong pha này. Hệ quả ghi rõ:
  heuristic scan chỉ có ở Python — khi bật cờ rust_plan_engine, prompt
  scan sẽ không ra action scan (parity gap có chủ đích, đóng khi tuyến
  Rust mở lại). Golden equivalence hiện tại không chứa prompt scan nên
  bộ 3072 ca vẫn nguyên vẹn.

### Tiêu chí nghiệm thu
- test_scan.py: đếm đúng cả 5 loại issue trên fixture biết trước;
  khóa trùng phân biệt hoa/thường + khoảng trắng (chuẩn hoá); cap
  5.000 + cờ truncated; validate: key sai → lỗi, selected_columns sai
  → lỗi, cả hai rỗng → lỗi, key rỗng + selected hợp lệ → PASS;
  sanitize phân giải selected_columns; infer nhận diện 3 prompt scan
  và KHÔNG giành 2 prompt verify/clean mẫu; preview + execute trọn
  vòng trên Linux: token sai bị từ chối, token đúng xuất CSV+JSON,
  hash file nguồn bất biến.
- Full suite PASS; diff audit đúng phạm vi spec.
