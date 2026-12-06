# F2b — Merge (thiết kế theo chỉ đạo CTO 27/11/2026, milestone M2)

Trạng thái: THIẾT KẾ — chờ CTO review trước khi code. Acceptance
tests sẽ được viết TRƯỚC code (test-first) theo lệnh CTO.

## Phạm vi v1 (CTO chốt)
- Chỉ merge theo chiều dọc: append rows từ N file (N ≥ 2) thành 1
  file CSV kết quả. KHÔNG join, KHÔNG ghép theo khóa, KHÔNG fuzzy,
  KHÔNG tự loại dòng trùng.
- Schema: header của mọi file phải GIỐNG HỆT file đầu tiên (cùng tên
  cột, cùng thứ tự, sau khi trim từng ô header như inspect hiện
  tại). Thiếu/thừa/lệch cột → từ chối toàn bộ, báo rõ file nào lệch.
- Giá trị giữ nguyên theo semantics đọc/ghi CSV hiện tại của app.
- Không ghi đè bất kỳ file nguồn nào; output là file mới.

## Kiến trúc: multi-input transaction riêng
Không nới snapshot đơn file hiện tại. Merge có vòng đời riêng,
song song với preview/execute thường:

1. `build_merge_manifest(paths)` → manifest bất biến:
   mỗi input một record {source_id (thứ tự 1..N), path (tuyệt đối),
   sha256, size, row_count, columns (header đã trim), sheet,
   header_row}. Thứ tự = thứ tự người dùng chốt trong GUI/danh
   sách, đóng băng trong manifest — không phụ thuộc thứ tự trả về
   của file picker.
2. `preview_merge(manifest, output_dir)` → kiểm schema chéo, tính
   tổng dòng, phát hành approval token ràng buộc (xem dưới), đăng
   ký manifest vào registry trong bộ nhớ (mẫu _ISSUED_PREVIEWS).
3. `execute_merge(manifest, approval_token, output_dir)` →
   revalidate toàn bộ → ghi output → verify → báo cáo JSON.

## Token binding (phần quan trọng nhất — theo CTO)
Token = sha256 của canonical JSON gồm: toàn bộ manifest (mọi
record đủ trường, đúng thứ tự), schema (header chung), merge policy
('append-v1'), output directory đã resolve, và plan identity
('merge', version). Hệ quả bắt buộc:
- Một input thay đổi nội dung/dung lượng/thứ tự = token chết.
- Đổi thư mục đích = token chết.
- Không tồn tại đường execute nào chỉ hash một phần tập input.

## Snapshot consistency (chống race sửa file giữa chừng)
execute_merge thực hiện theo đúng trình tự CTO yêu cầu:
1. Với từng input: kiểm tra sha256 hiện tại == manifest; nạp
   snapshot vào bộ nhớ (inspect); kiểm tra lại sha256 sau khi nạp
   (file đổi trong lúc đọc → hủy).
2. Chỉ thực thi từ các snapshot đã xác nhận trong bộ nhớ — không
   đọc lại file gốc lần nữa.
3. Ghi output vào file tạm trong thư mục đích
   (`<tên>.tmp-<token8>.csv`), flush + fsync.
4. Verify: đọc lại file tạm, đếm dòng == tổng dòng manifest, header
   khớp schema; sai → xóa file tạm, báo lỗi, không publish.
5. `os.replace` sang tên cuối `<timestamp>_merge_<token8>.csv` +
   báo cáo JSON twin (manifest rút gọn + output_sha256) như các
   họ báo cáo khác.

## Rollback / atomicity
- Mọi lỗi trước bước 5: xóa file tạm, không để lại output nào mang
  tên cuối; thư mục đích trở lại nguyên trạng.
- os.replace cùng thư mục là nguyên tử trên cả Windows và POSIX
  với điều kiện file đích chưa tồn tại (tên có timestamp + token
  ngẫu nhiên nên không va chạm thực tế; nếu va chạm → lỗi rõ ràng,
  không ghi đè).

## GUI (v1, để vòng Windows)
Multi-file picker; danh sách file đã chọn kèm nút lên/xuống/ xoá;
trạng thái schema từng file (khớp/lệch); preview tổng số file +
tổng số dòng; chọn thư mục đích; cảnh báo khi file nguồn đổi sau
preview. Không drag-and-drop ở v1.

## Điều kiện CTO bổ sung (verdict 27/11 23:24 — bắt buộc trước code)
1. **Header**: chỉ trim hai đầu; KHÔNG đổi hoa/thường, KHÔNG NFC;
   tên cột rỗng bị cấm; hai cột trùng tên sau trim bị cấm. Hệ quả:
   ["ID", " Name "] ≡ ["ID", "Name"], nhưng "Name" ≠ "name".
   Input v1: chỉ file CSV (semantics CSV mới khóa được như dưới).
2. **Giới hạn của kiểm tra hash**: cơ chế hash-trước/hash-sau chỉ
   bảo đảm PHÁT HIỆN thay đổi quan sát được tại hai thời điểm kiểm
   tra; không tuyên bố chống được mọi concurrent mutation (file bị
   sửa rồi phục hồi nguyên trạng giữa hai lần kiểm tra là ngoài tầm
   phát hiện). Mức này được chấp nhận cho v1 local.
3. **Atomic visibility ≠ durability**: ghi tạm + fsync + os.replace
   cho atomic visibility; durability sau mất điện phụ thuộc
   filesystem và không được cam kết tuyệt đối. File tạm nằm CÙNG
   thư mục (cùng filesystem) với output; không bao giờ replace một
   output đã tồn tại (kiểm tra trước khi publish). **Trạng thái
   recovery khi lỗi xảy ra giữa publish output và publish report**:
   output CSV là kết quả chính thức và đã trọn vẹn; báo cáo JSON là
   bản kiểm toán — nếu publish báo cáo lỗi, execute trả về kết quả
   kèm cờ `report_error` rõ ràng (không giả vờ thành công hoàn
   toàn, không xóa output đã publish).
4. **CSV semantics**: đọc bằng loader hiện tại của app (sniff
   dialect, chuỗi decode utf-8-sig → cp1258); ghi utf-8-sig,
   csv.writer mặc định (quoting tối thiểu). Bảo toàn ở mức SEMANTICS
   DỮ LIỆU (giá trị ô sau khi parse), không cam kết byte-for-byte.
   Ô trống giữ là ô trống; file chỉ có header đóng góp 0 dòng và
   hợp lệ; file rỗng hoàn toàn (không header) bị từ chối.
5. **Giới hạn bộ nhớ** (Muse đề xuất, PO duyệt qua spec này):
   `MERGE_MAX_FILES = 50`, `MERGE_MAX_TOTAL_BYTES = 256 MB`,
   `MERGE_MAX_TOTAL_ROWS = 200_000`. Kiểm tra byte bằng stat TRƯỚC
   khi nạp bất kỳ snapshot nào; kiểm tra dòng ngay sau mỗi lần nạp
   (vượt trần thì hủy, không nạp tiếp). Vượt trần → lỗi rõ ràng,
   không tự chuyển streaming.

## File trùng trong manifest (CTO chốt: ALLOW WITH WARNING)
Phát hiện theo canonical absolute path, cộng kiểm tra samefile khi
nền tảng hỗ trợ (bắt cả symlink/hardlink trỏ cùng file). Giữ mọi
entry riêng trong manifest, không xóa/không reorder; preview cảnh
báo rõ file nào xuất hiện mấy lần; tổng dòng tính lặp theo số lần
xuất hiện; token bind toàn bộ manifest gồm cả entry lặp.

## Tiêu chí nghiệm thu (viết test trước khi code — test_merge.py)
- Gộp 3 file cùng schema: tổng dòng đúng, thứ tự dòng theo đúng thứ
  tự manifest, header giữ nguyên, giá trị không đổi.
- Lệch schema (thiếu cột / thừa cột / khác thứ tự) → preview từ
  chối, chỉ rõ file lệch; không tạo output.
- Đổi nội dung MỘT input sau preview → execute từ chối (token chết);
  đổi thứ tự input → token khác; đổi thư mục đích → token khác.
- Sửa file trong lúc execute (mô phỏng bằng hook đổi file sau khi
  nạp 1 trong các input) → hủy, không output.
- Ghi output lỗi giữa chừng (mock) → không còn file tạm lẫn file
  cuối; thư mục đích nguyên trạng.
- File nguồn byte-bất biến sau merge thành công và sau merge hủy.
- Tên output + báo cáo JSON đúng quy ước; output_sha256 khớp.
- N=1 file → từ chối (merge cần ≥ 2 input); danh sách rỗng → từ
  chối; file trùng lặp hai lần trong manifest → cho phép nhưng
  cảnh báo trong preview (giữ nguyên semantics append, không tự
  loại trùng) — điểm này xin CTO xác nhận khi review.
