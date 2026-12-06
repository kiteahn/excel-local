# Spec F2a — Split: tách file theo giá trị cột (Muse spec, PO ủy quyền, 27/11/2026)

F2 tách làm hai: **F2a Split làm ngay** theo họ chỉ-đọc/báo-cáo như
verify/scan (chạy trọn vòng không cần cầu Excel). **F2b Merge hoãn**:
gộp nhiều file cần bộ chọn nhiều file ở GUI + ngữ nghĩa hash tổng
hợp trong luồng duyệt token — quyết định thiết kế để dành vòng
CTO/PO, không tự chế. Lý do ghi rõ ở đây thay vì làm nửa vời.

## Hợp đồng plan
- `action`: `'split'`.
- `key`: MỘT cột tách (bắt buộc, phải tồn tại trong nguồn).
- `selected_columns`: các cột ghi vào file con; rỗng = mọi cột.
  Cột không phân giải được → lỗi (tiền lệ VĐ-18).
- Không dùng file đối chiếu.

## Hành vi
- Nhóm theo khóa chuẩn hoá của cột tách (NFC + trim + casefold như
  mọi action khác); tên hiển thị của nhóm = giá trị thô của dòng đầu
  tiên thuộc nhóm. Khóa trống → nhóm riêng "(trống)".
- Tối đa 200 nhóm; vượt → lỗi rõ ràng ở cả preview và execute.
- Preview: stats gồm groups, source_rows, và counts từng nhóm;
  sample = 10 dòng manifest đầu [Giá trị, Số dòng, Tên file dự kiến].
- Execute (token như mọi action): tạo thư mục con
  `<timestamp>_split_<token>` trong thư mục kết quả; mỗi nhóm một
  CSV (utf-8-sig, có header) + `index.json` manifest trong thư mục
  đó; báo cáo JSON twin ở thư mục kết quả như scan/verify, trường
  output trỏ tới thư mục con, kèm danh sách file và output_sha256
  của index.json. File nguồn không bị ghi.
- Tên file con: từ giá trị hiển thị, thay ký tự cấm của Windows
  (\/:*?"<>| và ký tự điều khiển) bằng '_', cắt 60 ký tự, rỗng →
  'nhom'; trùng tên sau khi làm sạch → hậu tố _2, _3...; nhóm trống
  → 'trong'.

## Tích hợp
- app.py: validate_plan (nhánh riêng như scan), plan_split_groups
  (thuần, dùng chung cho preview/execute), preview_plan,
  _execute_impl.
- ai_client.py: whitelist sanitize + phân giải selected_columns
  (chung nhánh scan), heuristic `_split_plan` với marker 'tách file',
  'chia file', 'tách theo', 'chia theo', 'split' — đặt sau scan,
  trước lookup; prompt cloud + schema thêm action split.
- GUI: thêm mục Split vào combobox + tên/màu (mirror scan); kiểm
  chứng GUI thuộc vòng Windows.

## Tiêu chí nghiệm thu (test_split.py)
- Nhóm đúng theo chuẩn hoá (hoa/thường + khoảng trắng gộp một nhóm);
  counts đúng; nhóm trống tách riêng.
- Tên file: ký tự cấm bị thay, trùng tên sau làm sạch có hậu tố,
  tên dài bị cắt.
- Trần 200 nhóm: 201 giá trị khác nhau → lỗi.
- validate: thiếu key → lỗi; key lạ → lỗi; selected_columns lạ →
  lỗi.
- sanitize/infer: prompt tách file ra action split; prompt lọc và
  kiểm chứng không bị giành.
- Preview → execute: token sai bị từ chối; token đúng tạo đủ file
  con + index.json khớp manifest; tổng số dòng các file con = số
  dòng nguồn; hash file nguồn bất biến.
- Full suite PASS; equivalence giữ nguyên.
