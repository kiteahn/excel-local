# Phiên Windows — runbook khép toàn bộ cổng phát hành

Mục tiêu: một phiên Windows duy nhất thu thập đủ bằng chứng còn thiếu
cho cả hai nhánh. Thứ tự dưới đây quan trọng: push trước để CI chạy
trong lúc làm các bước còn lại.

## 0. Chuẩn bị
- Cài rustup (nếu chưa có): https://rustup.rs — cần cho các bước Rust.
- Máy có Excel Desktop (các bước bridge/W-B bắt buộc).
- Cập nhật bản sao `D:\Excel_update` về đúng commit mới nhất của từng
  nhánh trước khi chạy (ghi lại `git rev-parse HEAD` của mỗi nhánh).

## 1. Push cả hai nhánh (làm đầu tiên)
- `muse-upgrade`: gồm v0.7.1 + cherry-pick F-SAN-01 (`da1ed1d`) +
  F-SAN-02 (`1f61c41`) — đã kiểm chứng trên nhánh: suite 29/29.
- `rust-migration`: gồm toàn bộ tuyến Rust + F-MDL-01A/01B + Workstream B.
- Sau khi push: mở GitHub Actions, kiểm tra workflow của cả hai nhánh.
  **Đọc log của run windows-latest từng fail 22 giây trên `ddd0a64`**
  (vụ tồn đọng từ 26/11) — ghi lại file test và lỗi cụ thể.

## 2. windows-validate.bat — 17 bước (nhánh rust-migration; bước 16 = toàn bộ suite Python 48 file, bước 17 = bằng chứng INTEL: intel_report + weird battery + ext3)
- Chạy `windows-validate.bat` ở gốc repo; nó tự lưu toàn bộ log vào
  `windows-validation.log`. Giữ nguyên file log, không cắt.
- Bước 15/15 là Workstream B Windows (W-B01/W-B02/W-B03):
  - **W-B01 formula injection là ưu tiên cao nhất**: nếu harness báo
    FAIL-FORMULA-INJECTION (chuỗi `=1+1`, `@SUM(...)`, `+2+2`, `-3+3`
    từ CSV thành công thức sống trong file kết quả) → DỪNG nghiệm thu
    đường CSV → workbook, gửi log về ngay để mở finding riêng.
  - W-B02/W-B03 chỉ ghi bằng chứng (file
    `qa/windows_wb_checks_results.json`) — gửi kèm log.

## 3. Điều tra độ trễ ~4 phút (tồn đọng từ v0.5.0)
- Chạy `python -X utf8 test_real_like_plans.py` một lần, giữ lại toàn
  bộ output có các dòng `[TIMING]` — đây là bằng chứng duy nhất còn
  thiếu để kết luận nguyên nhân.

## 4. Kiểm chứng giao diện (nhánh muse-upgrade hoặc rust-migration)
- Chạy `Tao-Shortcut.bat` một lần: xác nhận shortcut + icon mở đúng app.
- Mở app: sidebar 7 trang, nền trắng; mở màn hình verify đơn + batch
  verify (tính năng v0.7.0) chạy thử với 2 file CSV nhỏ.
- Chạy `test_ui_acceptance` nếu có trong bản sao.
- Nhìn nhanh ở DPI 100% và 150%: bố cục không vỡ, chữ không tràn.

## 5. Gửi về
- `windows-validation.log` (toàn văn), `qa/windows_wb_checks_results.json`,
  output `[TIMING]`, kết quả CI hai nhánh + log vụ fail 22 giây cũ,
  vài dòng ghi nhận mục 4 (đạt/chưa đạt từng điểm).

Sau khi có đủ các bằng chứng trên: CTO mới có cơ sở đóng Windows P0
(cổng phát hành) và xét các candidate đang deferred (P2
engine-consistent preview, P1-c, Rust default).

---

## Bổ sung M3 (theo chỉ đạo CTO 27/11 23:29 — sau khi M1/M2 đóng)

Báo cáo kết quả phiên Windows theo 6 nhóm: (1) Windows core engine,
(2) Filesystem và atomic output, (3) Tkinter GUI, (4) Merge
multi-file, (5) Vault và OpenAI integration, (6) Regression và Rust
sidecar mặc định OFF. Ngoài các bước cũ, làm thêm:

- **Merge trên Windows thật** (engine, chưa có GUI): chạy một merge
  3 file CSV nhỏ qua `preview_merge`/`execute_merge` trong Python
  shell; kiểm tra: output đúng thứ tự + tổng dòng; thử mở một file
  nguồn bằng Excel (bị khóa) rồi merge — ghi lại hành vi lỗi; thử
  merge chạm trần dòng nhỏ (đặt tạm MERGE_MAX_TOTAL_ROWS thấp) và
  ghi lại thông báo; đo peak memory bằng Task Manager khi merge
  file lớn nhất bạn có sẵn.
- **Split nguyên tử trên NTFS**: chạy split một file nhỏ, xác nhận
  thư mục kết quả xuất hiện trọn vẹn (đủ file + index.json), không
  còn thư mục `.tmp-` nào sót.
- **Report recovery của merge**: nếu gặp trường hợp report_error,
  ghi lại nguyên văn thông báo — GUI/log phải thể hiện rõ output đã
  xong nhưng báo cáo lỗi, không được hiểu nhầm là xong hoàn toàn.
