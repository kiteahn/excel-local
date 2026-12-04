# F6 — Fuzzy dedupe (SPEC — APPROVED WITH CONDITIONS, 28/11/2026)

Trạng thái: **CTO APPROVED WITH CONDITIONS — IMPLEMENTATION
BLOCKED cho tới khi M3 Windows P0 đóng.** F6 v1 KHÔNG có hành
động xóa; F6b (xóa có kiểm soát) cần design review RIÊNG và không
nằm trong phê duyệt này. Không sửa code production theo spec này
cho tới khi được mở khóa.

**PO OVERRIDE (28/11/2026 17:11): Kite duyệt thay CTO, mở khóa
triển khai F6 v1 ngay theo đúng spec + C1–C5, không chờ M3.** M3
vẫn là release blocker độc lập. Việc triển khai phải báo cáo hậu
kỳ cho CTO ở brief tiếp theo, kèm ghi nhận override này.

Verdict CTO (phiên khách mới 28/11): cả 5 câu hỏi mở đều được
chốt ĐỒNG Ý (câu 4 Dice đa tập và câu 5 W/cap kèm điều kiện).
Các điều kiện C1–C5 của CTO đã được bổ sung ở cuối spec này.

## Nguyên tắc an toàn số 1: không bao giờ tự xóa
Dedupe là tính năng duy nhất trong app có thể làm MẤT dữ liệu nếu
sai, nên thiết kế tách hai giai đoạn độc lập:
- **F6 v1 (spec này): chỉ PHÂN TÍCH, chỉ đọc** — cùng họ với
  verify/scan. Đầu ra là báo cáo các NHÓM dòng nghi trùng (kèm điểm
  tương đồng), không sửa/xóa bất cứ thứ gì.
- **F6b (spec riêng, sau): xóa có kiểm soát** — người dùng chọn
  dòng giữ lại theo từng nhóm từ báo cáo F6, thực thi qua preview +
  token như mọi action ghi khác. Không nằm trong spec này.

## Bài toán và thuật toán (chỉ stdlib)
- So sánh trên các cột người dùng chọn: `key` = cột chính,
  `selected_columns` = cột phụ thêm. Ghép thành một chuỗi so sánh
  duy nhất sau chuẩn hoá.
- Chuẩn hoá: NFC + trim + casefold (dùng chung `key_value` hiện
  tại) + gập khoảng trắng thừa + (tùy chọn, mặc định BẬT) bỏ dấu
  tiếng Việt: ánh xạ riêng 'đ'→'d' (chữ đ KHÔNG phân rã qua NFD —
  đo thật: thiếu bước này 'Đỗ Văn Đức' vs 'Do Van Duc' chỉ đạt
  0.667 thay vì 1.000) rồi NFD và loại ký tự tổ hợp Mn. Cờ plan:
  `fold_diacritics`.
- Điểm tương đồng: **hệ số Dice trên bigram ký tự dạng đa tập**
  (Counter — bigram lặp được tính đủ số lần; dạng tập hợp làm
  '100' và '1000' giống hệt nhau 1.000, đa tập cho 0.800) của chuỗi
  đã chuẩn hoá — xác định, không phụ thuộc thư viện. Hai mức:
  - score = 1.0 → nhóm 'exact' (trùng sau chuẩn hoá — trùng với
    những gì scan đã phát hiện, nhưng dedupe gom nhóm đầy đủ hơn).
  - threshold ≤ score < 1.0 → nhóm 'fuzzy'.
- Ngưỡng: plan field mới `threshold` (float, mặc định 0.85, sàn
  cứng 0.70, trần 1.00). Cần CTO duyệt việc thêm field này vào
  sanitize/validate/template whitelist.
- Gom nhóm: union-find trên các cặp đạt ngưỡng. Vì quan hệ tương
  đồng không bắc cầu (A~B, B~C nhưng A≁C), báo cáo ghi **điểm cặp
  thấp nhất trong nhóm** (min_pair_score) để người duyệt thấy mắt
  xích yếu nhất.
- Blocking để tránh O(n²): sắp xếp theo chuỗi chuẩn hoá, so sánh
  trong cửa sổ trượt W=100 + cùng block theo token đầu. Trần cứng
  theo giới hạn file hiện tại của app (20.000 dòng).

## Số đo thật trên thuật toán đã chốt (chạy 28/11, trước khi trình)
| Cặp | Điểm | Kỳ vọng |
|---|---|---|
| 'Nguyễn Văn An' / 'Nguyen Van An' (bỏ dấu) | 1.000 | cùng nhóm |
| 'Đỗ Văn Đức' / 'Do Van Duc' (có đ→d) | 1.000 | cùng nhóm |
| 'Trần Thị Bích' / 'Trần Thị Bichs' (lỗi gõ) | 0.960 | cùng nhóm ở 0.85 |
| 'Phạm Hồng Sơn' / 'Phạm Hồng Sen' (khác tên thật) | 0.870 | VÀO nhóm ứng viên — con người phán quyết |
| 'Nguyễn Văn A' / 'Nguyễn Văn B' (chỉ cột tên) | 0.909 | VÀO nhóm ứng viên — xem giảm thiểu dưới |
| 'Nguyễn Văn A + 2004-01-15' / 'Nguyễn Văn B + 2004-02-02' (thêm ngày sinh) | 0.750 | tách nhóm ở 0.85 |
| '100' / '1000' (số) | 0.800 | minh chứng phải loại cột số khỏi fuzzy |

Kết luận trung thực: với CHỈ một cột tên, hai người khác nhau chỉ
lệch một chữ cái sẽ luôn đạt ~0.9 ở mọi metric chuỗi — không
ngưỡng nào tách được mà còn giữ được lỗi gõ 0.96. Giảm thiểu nằm ở
thiết kế, không nằm ở con số ngưỡng: (a) khuyến nghị so sánh NHIỀU
cột (thêm ngày sinh/lớp là điểm rơi xuống 0.75); (b) báo cáo luôn
hiển thị điểm + cờ conflict; (c) F6 v1 không xóa gì cả — ứng viên
sai chỉ tốn thời gian đọc báo cáo, không mất dữ liệu.

## Chống dương tính giả (phần CTO quan tâm nhất)
1. **Cột số không tham gia fuzzy**: cột mà đa số giá trị là số chỉ
   được dùng làm ngữ cảnh khớp-chính-xác, không tính điểm tương
   đồng (vì '100' và '1000' rất giống nhau theo bigram nhưng khác
   hẳn về nghĩa). Vi phạm → validate từ chối, yêu cầu bỏ cột số
   khỏi danh sách fuzzy.
2. **Cờ conflict**: nếu hai dòng trong một nhóm KHÁC nhau ở một cột
   nằm ngoài danh sách so sánh, nhóm bị đánh dấu `conflict=true`
   trong báo cáo (xóa nhầm sẽ mất dữ liệu thật). F6b sau này bắt
   buộc xử lý riêng các nhóm conflict.
3. **Sàn ngưỡng 0.70** không thể hạ thấp hơn qua plan.
4. Báo cáo hiển thị NGUYÊN VĂN các dòng trong nhóm cạnh nhau kèm
   điểm — con người luôn là người phán quyết cuối; app không kết
   luận "đây là trùng", chỉ kết luận "đây là nghi trùng với điểm X".
5. Trần báo cáo: tối đa 1.000 nhóm lưu chi tiết, summary đếm đủ +
   cờ truncated (mẫu scan).

## Plan và tích hợp
- `{'action': 'dedupe', 'key': ..., 'selected_columns': ...,
  'threshold': 0.85, 'fold_diacritics': true}` — validate branch
  riêng như scan/split; sanitize resolve cột theo phía nguồn;
  heuristic infer (Python-only, parity gap ghi rõ như scan/split):
  'trùng lặp', 'gần giống', 'giống nhau', 'khử trùng', 'dedupe'.
- Preview (token như verify/scan) → execute ghi báo cáo CSV + JSON
  twin: mỗi dòng báo cáo = một cặp (nhóm, dòng) với cột [Nhóm, Dòng,
  Điểm thấp nhất nhóm, Loại, Xung đột, ...giá trị gốc các cột so
  sánh]. Nguồn byte-bất biến, `source_unchanged=True`.
- GUI: thêm mục combobox như scan/split — để vòng Windows.

## Tiêu chí nghiệm thu (khi được duyệt code — test_dedupe.py)
- Fixture xác định: cặp có/không dấu ('Nguyễn Văn An'/'Nguyen Van
  An') vào cùng nhóm fuzzy khi bật fold, tách nhóm khi tắt; cặp có
  chữ đ ('Đỗ Văn Đức'/'Do Van Duc') đạt 1.000 khi bật fold.
- Lỗi gõ ('Trần Thị Bích'/'Trần Thị Bichs') đạt ngưỡng mặc định;
  cặp khác người khi so sánh kèm ngày sinh khác nhau ('Nguyễn Văn
  A'/'Nguyễn Văn B' + ngày sinh) KHÔNG vào nhóm ở ngưỡng mặc định
  (0.750 < 0.85 theo bảng đo); cặp chỉ-khác-một-chữ ở cột tên đơn
  độc ĐƯỢC GHI NHẬN là sẽ vào nhóm ứng viên (0.909) — test khóa
  hành vi này để không ai hiểu nhầm, và nhóm đó phải mang cờ xem
  xét thủ công.
- Cột số trong danh sách fuzzy → bị từ chối; làm cột ngữ cảnh thì
  khác số = khác nhóm.
- Nhóm bắc cầu A~B~C: min_pair_score phản ánh đúng cặp yếu nhất.
- Ngưỡng biên: 0.69 bị từ chối; 1.00 chỉ còn nhóm exact.
- Conflict flag đúng khi khác cột ngoài danh sách.
- Nguồn bất biến; token sai bị từ chối; cap nhóm + truncated đúng.

## Câu hỏi mở — ĐÃ CHỐT bởi CTO 28/11
1. Tách v1 chỉ-phân-tích / F6b xóa riêng — ĐỒNG Ý (điều kiện kiến
   trúc bắt buộc; F6 không được dùng chung quyền thực thi với F6b).
2. Thêm plan field `threshold` + `fold_diacritics` — ĐỒNG Ý, với
   kiểu nghiêm ngặt: threshold là float hữu hạn trong [0.70, 1.00],
   từ chối NaN/Infinity/ngoài khoảng, KHÔNG tự clamp;
   fold_diacritics phải là bool thật (không nhận "true"/1); mặc
   định nhất quán giữa template/sanitize/validate/preview;
   threshold nằm TRONG fingerprint của preview + approval token
   (đổi ngưỡng sau duyệt = token chết).
3. fold_diacritics mặc định BẬT — ĐỒNG Ý; báo cáo luôn hiển thị
   nguyên văn dữ liệu nguồn, không hiển thị chuỗi đã chuẩn hoá.
4. Dice bigram đa tập cho v1 — ĐỒNG Ý; không hybrid Jaccard. Test
   0.909 của cặp 'Nguyễn Văn A'/'Nguyễn Văn B' phải được GIỮ và
   khóa — cấm âm thầm đổi metric để làm biến mất kết quả này.
5. W=100 và cap 1.000 nhóm — ĐỒNG Ý kèm điều kiện ở C4/C5 dưới.

## Điều kiện CTO bổ sung (C1–C5, bắt buộc khi triển khai)
- **C1 — Nhận diện cột số, định nghĩa chính xác**: một cột bị coi
  là "đa số số" khi ≥ 80% ô không trống đọc được thành số theo
  semantics `number()` của app — cột như vậy bị từ chối làm cột
  fuzzy. NGOẠI LỆ định danh: chuỗi toàn chữ số có số 0 ở đầu (trừ
  chính "0") hoặc dài trên 6 ký tự được coi là MÃ ĐỊNH DANH dạng
  text (mã khách hàng, số điện thoại), không phải số đo lường —
  vẫn được khuyến nghị chỉ làm cột ngữ cảnh. Test bắt buộc: cột
  toàn số / cột hỗn hợp / cột có ô trống / cột mã định danh.
- **C2 — Conflict có ngữ nghĩa rõ**: báo cáo mang `conflict`
  (bool), `conflicting_columns` (danh sách cột) và giá trị NGUYÊN
  VĂN của các cột xung đột. Conflict là tín hiệu để người duyệt
  chú ý, KHÔNG phải bằng chứng hai dòng chắc chắn khác người.
- **C3 — Bất biến nguồn**: F6 không ghi workbook nguồn, không sửa
  công thức/định dạng, không tạo file tạm chứa nội dung workbook
  ngoài chính sách đã duyệt, báo cáo không ghi đè nguồn. Test hash
  byte trước/sau là bắt buộc.
- **C4 — Báo cáo giải thích được**: mỗi nhóm có group id, các dòng
  nguồn (số dòng thật), điểm từng cặp đã đánh giá, `min_pair_score`
  (định nghĩa chính xác: nhỏ nhất trên các cặp THỰC SỰ được đánh
  giá — blocking không đánh giá mọi cặp nên không gọi là điểm tối
  thiểu toàn cục), threshold đã dùng, selected_columns, conflict,
  tùy chọn chuẩn hoá, và trạng thái truncated ở cấp báo cáo (tổng
  số nhóm phát hiện vs số nhóm có chi tiết PHẢI tách bạch). Báo cáo
  ghi rõ thuật toán blocking + cửa sổ; không tuyên bố exhaustive.
- **C5 — Ngân sách tài nguyên**: trần phép so sánh
  `DEDUPE_MAX_COMPARISONS = 5_000_000` (cửa sổ trượt + block token
  đầu đều đếm vào ngân sách). Vượt ngân sách: dừng an toàn, KHÔNG
  xuất báo cáo trông như hoàn chỉnh, ghi trạng thái không hoàn
  tất, nguồn nguyên vẹn. Test chứng minh ngân sách không bị vượt.
- **Ngôn ngữ sản phẩm** (CTO chốt): chỉ dùng "phân tích và đề xuất
  các nhóm dòng có dấu hiệu tương đồng để người dùng kiểm tra";
  cấm diễn đạt kiểu "tự động phát hiện người trùng" / "xác định
  cùng một người" / "loại bỏ trùng chính xác" trong GUI, báo cáo
  và tài liệu hướng dẫn.
