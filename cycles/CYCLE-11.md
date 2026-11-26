# Chu kỳ 11 — Port Rust với parity 1:1

## Mục tiêu

Chuyển Excel Local Lazy v0.6.0 từ Python sang ứng dụng Rust, giữ nguyên hành vi
người dùng, nguyên tắc an toàn và toàn bộ tính năng đã công bố. Code Python hiện
tại tiếp tục làm chuẩn so sánh cho tới khi bản Rust vượt cổng nghiệm thu; không
xóa hay đổi đường khởi chạy cũ trước thời điểm đó.

## Phạm vi parity bắt buộc

- Các thao tác: lookup, summary (sum/avg), clean, filter + trích cột, verify
  chỉ đọc, xử lý hàng loạt, preview, token chấp nhận, xuất XLSX/CSV/PDF tùy chọn.
- Đọc CSV/XLSX, tiền Việt, NFC/NFD, khóa giữ số 0, header/banner, giới hạn tệp,
  preflight nội dung nguy hiểm, bảo toàn sheet nguồn và đối soát Excel độc lập.
- AI chỉ trả kế hoạch JSON. Mặc định Ollama loopback; cloud chỉ khi người dùng
  chọn. Giữ PrivacyGuard, bí danh cột, xem trước payload cloud/hủy, fallback,
  DPAPI và che bí mật trong log/lỗi.
- Giao diện giữ luồng và các màn hình hiện có: Tổng quan, Thống kê, Lịch sử,
  Thao tác, Động cơ AI, Báo cáo, Cài đặt; giữ batch, CSV, PDF và phím tắt.
- Giữ CLI `awaiting_approval` và yêu cầu token khớp trước mọi thao tác ghi.

## Bất biến sản phẩm

AI không nhận dữ liệu hàng; file nguồn không bị sửa; mọi công thức từ template
cố định và được đối soát độc lập trong Excel; dung sai số giữ nguyên; không log
khóa/API/prompt/dữ liệu hàng; test chỉ dùng fixture tổng hợp và không gọi cloud;
chỉ dọn Excel do test tạo. Không thêm tính năng hoặc đổi chính sách trong port.

## Kế hoạch lát cắt

1. Tạo crate Rust song song và contract types; giữ Python làm ứng dụng mặc định.
2. Port logic thuần: chuẩn hóa khóa/số, schema + sanitize plan, validate,
   preview digest/token và verify; so sánh golden với Python.
3. Port đọc/preflight CSV/XLSX và PrivacyGuard; chạy lại corpus/giới hạn.
4. Port công thức/template, Excel bridge, output, kiểm chứng và preservation.
5. Port AI config/providers/cache/DPAPI; xác nhận local-only mặc định và payload
   cloud đã che qua test không mạng.
6. Port GUI/CLI/batch/usage dashboard, đóng gói Windows và launcher.
7. Chạy toàn bộ bộ test tương đương (offline, Windows/DPAPI, Excel, UI), fuzz,
   secret scan, rồi mới đổi launcher mặc định. Mọi chênh lệch phải được sửa hoặc
   ghi rõ là blocker; không hạ hoặc bỏ test để đạt parity.

## Tiêu chí nghiệm thu

- Mỗi suite Python hiện có có đối tác Rust hoặc harness tương đương; golden
  output khớp 100% trên fixtures, ngoại trừ trường động được canonicalize rõ.
- Corpus PrivacyGuard không tăng số lọt/che nhầm so với mốc đã ghi; tất cả
  token sai/hết hạn/chỉnh snapshot đều bị chặn trước khi ghi.
- Excel thật: công thức, kết quả, báo cáo, hash nguồn và preservation khớp;
  `examples/` không đổi, không Excel mồ côi.
- CLI/UI giữ các luồng/tuỳ chọn đã công bố; cloud không tự bật; test không gọi
  mạng cloud; secret scan sạch.
- Cả bản Rust và Python có thể chạy song song cho đến khi nghiệm thu hoàn tất.

## Trạng thái

Đang ở Pha 2 — crate song song `rust-app/` đã có lõi domain (plan, validate,
verify), đọc CSV, preflight/đọc giá trị XLSX, định dạng số ô, chọn sheet/header,
phát hiện header banner, PrivacyGuard, sanitize proposal, snapshot digest,
preview/token/execute cho verify và preview/token + chuẩn bị dữ liệu clean/filter.
Python vẫn là chuẩn; launcher chưa đổi. Clean/filter chưa ghi XLSX.
Toolchain 1.100.0 và crates tối thiểu đã cài theo chấp thuận của chủ sản phẩm.

### Tiến độ 2026-11-26

- `cargo test --manifest-path rust-app/Cargo.toml --offline`: **24 test Rust đạt**.
- `cargo check --manifest-path rust-app/Cargo.toml --offline`: đạt, không cảnh báo.
- Cargo từng check thành công đồ thị phụ thuộc thử nghiệm `--all-features`, nhưng
  phát hiện UI/AI/Windows API chưa có module dùng crate; các dependency chưa dùng
  đã được gỡ để crate chỉ mang dependency thật đang cần. Chúng sẽ được thêm lại
  cùng lúc với port từng lớp.
- CLI đọc 9/9 workbook `examples/real_like/` thành công; header tự dò lần lượt
  3, 1, 1, 1, 3, 3, 3, 4, 3; giữ mã `NV0001` dạng text và số Excel dạng số.
- Verify preview/token/report khớp golden Python; CLI E2E trên workbook mẫu đạt
  80 dòng khớp, 0 lệch. CSV output kiểm byte-for-byte BOM + CRLF.
- Chưa có golden harness toàn bộ snapshot/file corpus với Python; chưa có GUI,
  AI, providers/DPAPI, Excel bridge, lookup/summary/XLSX/PDF output,
  batch, dashboard/usage, đóng gói hay launcher Rust. Đây là blocker nghiệm thu,
  không được quảng bá bản Rust là parity hoặc dùng thay app Python.
- Sai lệch vừa phát hiện/sửa trong Rust: null header thành chuỗi `"null"`, dò
  header banner và phân biệt CSV strict/tolerant khi bật auto header. Cần tiếp tục
  thêm golden fixtures trước khi port các thao tác ghi.

### Việc kế tiếp

1. Xây golden harness toàn corpus inspect/preflight/snapshot Python ↔ Rust; ghim
   type/format của cell và metadata trên từng workbook mẫu.
2. Nối clean/filter preparation + preview/token vào writer XLSX và preservation;
   so workbook kết quả với Python golden, tuyệt đối không sửa nguồn.
3. Port preview/output lookup và summary (sum/avg), với golden + token mutation
   cho từng action.
4. Port AI/providers/PrivacyGuard pipeline/DPAPI rồi GUI/Excel bridge, batch,
   dashboard và đóng gói qua các cổng riêng.
5. Chỉ đổi launcher sau mọi tiêu chí nghiệm thu ở đầu tài liệu đều đạt.

### Bổ sung PrivacyGuard (2026-11-26)

- Port prompt anonymization, bảo vệ ngữ cảnh tiền/MSSV/mã nghiệp vụ khỏi nhận
  nhầm thành PII, phát hiện tên Việt có tiêu đề/tên đứng riêng, alias cột PII,
  deanonymize plan, mask secret và sanitize lỗi.
- Tạo fixture golden bằng implementation Python hiện tại: 212 prompt synthetic
  (125 PII + 87 non-PII), so từng output chính xác; **212/212 khớp**. Helper
  alias/secret có thêm kiểm tra riêng. Không có prompt/dữ liệu nào gửi qua mạng.
- Crate `regex` được thêm vì cần regex Unicode tương đương; chưa thêm HTTP hay
  gọi provider. PrivacyGuard chưa được nối vào bất kỳ đường gọi AI nào vì Rust
  provider chưa được port.

### Chuẩn hóa proposal (2026-11-26)

- Port `sanitize_plan`: action lạ chuyển thành `clarify`, fuzzy-match cột theo
  snapshot, giới hạn `agg`, tách/lọc/dedupe danh sách cột filter và chỉ giữ cột
  verify cùng tồn tại, cùng tên ở hai workbook.
- Kiểm tra hồi quy 8 hành vi kế hoạch; `cargo test --offline` đạt **16/16**.
- Chưa nối với provider và chưa triển khai preview/approval token; chưa có lệnh
  ghi nào ở Rust nên bước này không thay đổi workbook.

### Luồng verify có token và báo cáo (2026-11-26)

- JSON serializer, snapshot digest và approval token khớp golden Python.
- Port preview verify và `execute_verify`: kiểm token trước khi tạo output, hash
  hai nguồn trước/sau, xuất CSV UTF-8 BOM + CRLF và JSON; từ chối token sai/file
  đổi sau preview; test xác nhận không sửa nguồn.
- CLI `verify-preview` hiển thị token; `verify-execute` bắt buộc `--approve`.
  Smoke E2E trên `bang_luong.xlsx`: 80 dòng khớp, 0 lệch; báo cáo test được dọn.
- `cargo test --offline` **21/21**, `cargo check` đạt. Chưa port lookup/summary/
  clean/filter, GUI, providers/DPAPI, Excel bridge, XLSX/PDF output, batch.

### Chuẩn bị và preview clean/filter (2026-11-26)

- Port pure preparation cho clean/filter: lọc/chiếu cột, chuẩn hóa ô văn bản,
  giữ format số, tạo sheet kết quả + audit và thống kê. Chưa ghi hoặc sửa XLSX.
- Port preview và approval token cho hai action; source hash được kiểm tra trước
  preview thật. Hai payload/token đối chiếu toàn bộ với golden do Python sinh.
- `cargo test --manifest-path rust-app/Cargo.toml --offline`: **24/24 đạt**;
  gồm golden preparation, preview/token và nguồn đổi sau khi inspect bị chặn.
  Chưa có kiểm thử writer/preservation
  cho clean/filter vì lớp ghi workbook chưa được port.
