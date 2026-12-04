# F7 — Engine-consistent preview (spec theo lệnh CTO, M1, 27/11/2026)

Mục tiêu: approval chỉ có ý nghĩa khi preview phản ánh ĐÚNG những
gì executor sẽ làm. F7 không thay đổi approval protocol (CTO cấm
khi chưa chứng minh được defect); nó định nghĩa các bất biến nhất
quán, kiểm chứng chúng bằng test độc lập, và ghi rõ ranh giới nền
tảng.

## Bất biến
- **C1 — Một engine duy nhất.** Preview và execute tính kết quả
  bằng cùng một hàm: verify → `run_verify`/`_cached_verify`; scan →
  `run_scan`; split → `plan_split_groups`; các action workbook →
  `prepare_sheets`. Không tồn tại heuristic riêng ở tầng preview.
- **C2 — Không lệch chấp nhận.** Với cùng input + plan, nếu preview
  thành công thì execute không được thất bại vì lý do tính toán
  (chỉ được dừng ở ranh giới nền tảng: cầu Excel COM trên Windows),
  và ngược lại preview phải bắt được mọi lỗi tính toán mà execute
  sẽ gặp (validate + prepare chạy ngay trong preview).
- **C3 — Input đổi sau preview ⇒ token chết.** Mọi action đều kiểm
  tra hash file tại execute; sửa một byte trong file nguồn sau khi
  preview thì execute phải từ chối.
- **C4 — Sample là tiền tố thật.** Các dòng mẫu trong preview là
  những dòng đầu của đúng kết quả executor tạo ra (họ chỉ-đọc: dòng
  báo cáo; workbook: dòng sheet kết quả của prepare_sheets).
- **C5 — Stats bằng nhau.** Với họ chỉ-đọc, `preview['stats']` bằng
  `report['stats']` của execute trên cùng input. Với workbook,
  stats của preview bằng stats của prepare_sheets mà execute dùng
  (kiểm chứng tới ranh giới cầu — xem Giới hạn).

## Điểm đã biết và chấp nhận
- Khi bật cờ Rust verify engine (mặc định TẮT), preview vẫn tính
  bằng Python còn execute có thể tính bằng Rust; tính nhất quán
  giữa hai engine được bảo đảm bằng corpus tương đương R0–R4
  (62/62 ca verify + ma trận fuzz), không phải bằng F7.
- Token là hash của toàn bộ preview dict (P1-a) nên C3 còn được
  củng cố ở tầng registry; F7 kiểm chứng ở tầng hành vi.

## Giới hạn nền tảng (ghi rõ, không giấu)
- Trên Linux, execute của các action workbook (lookup/summary/
  clean/filter) dừng ở cầu PowerShell/Excel COM sau khi
  prepare_sheets đã chạy xong. C5 cho các action này được kiểm
  chứng bằng cách đối chiếu stats preview với stats prepare_sheets
  (chính là số liệu executor dùng để ghi workbook + đối soát), và
  đối chiếu trọn vòng thuộc vòng Windows như W-B01..03.

## Nghiệm thu — test_preview_consistency.py
- C5 + C4 trọn vòng cho verify, scan, split (stats bằng nhau; sample
  khớp các dòng đầu của báo cáo thật).
- C5-proxy + C4 cho lookup, summary (gồm F3 mở rộng), clean, filter
  qua prepare_sheets.
- C3 cho scan + lookup: sửa file sau preview → execute từ chối.
- C2: bộ fixture hợp lệ cho mọi action — preview thành công và
  execute hoặc hoàn thành (họ chỉ-đọc) hoặc tới đúng ranh giới cầu
  (workbook); bộ fixture lỗi (thiếu cột, khóa trống ở summary...) —
  preview từ chối giống execute.
