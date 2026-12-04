# Đề xuất roadmap tính năng — đã soạn để gửi CTO ngày 27/11/2026

Bối cảnh: PO (Kite) ra lệnh chuyển sang giai đoạn nâng cấp: tối ưu hoá
và phát triển tính năng mới, tạm gác các mục chờ Windows/vault. Bản
nháp này đã được soạn trong phiên ChatGPT khách nhưng phiên khách hết
hạn trước khi gửi (ChatGPT đổi chính sách: chat khách không gửi được
nữa). Giữ lại đây để gửi khi có kênh CTO hoặc dùng làm cơ sở spec nội bộ.

## Các ứng viên

- F1. Lookup nhiều khóa: đối chiếu theo 2+ cột khóa cùng lúc (mở rộng
  plan lookup hiện tại).
- F2. Tách/gộp dữ liệu: action split (tách sheet/file theo giá trị một
  cột) và merge (gộp nhiều file cùng cấu trúc thành một).
- F3. Summary nâng cao: group-by nhiều cột + nhiều phép tổng hợp trong
  một plan (sum/avg/count/min/max).
- F4. Quét chất lượng dữ liệu (data health scan): chỉ đọc như verify —
  khóa trùng, ô trống ở cột bắt buộc, số/ngày sai định dạng, báo cáo CSV.
- F5. Mẫu thao tác (operation templates): lưu plan đã duyệt thành mẫu,
  chạy lại cho file khác — chỉ tầng GUI/config, không đổi engine.
- F6. Clean nâng cao: gộp dòng gần trùng theo độ tương đồng tên
  (fuzzy dedupe).
- F7. Tối ưu: engine-consistent preview (candidate P2 đang deferred).

## Yêu cầu đã định gửi CTO

(1) Xếp hạng theo giá trị người dùng + độ vừa kiến trúc; (2) chốt thứ
tự pha; (3) spec chi tiết tính năng đầu tiên (hợp đồng plan/schema,
hành vi biên, tiêu chí nghiệm thu, test bắt buộc); (4) nêu rõ tính
năng bị bác và vì sao. Các bất biến giữ nguyên: AI chỉ đề xuất plan
JSON, preview + approval token, dữ liệu dòng không rời máy, Python
stdlib thuần, Rust sidecar chỉ tính toán thuần.
