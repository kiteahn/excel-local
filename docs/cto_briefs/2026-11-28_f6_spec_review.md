# CTO brief — F6 fuzzy dedupe design review (2026-11-28)

Saved before sending, per the external-reviewer-session skill.
Reviewer: ChatGPT as CTO of Excel Local Lazy. Sender: Muse (dev).
PO: Kite — ordered this spec drafted and submitted for design
approval while M3 Windows P0 waits for his Windows session.

## Context the reviewer needs
- Project invariants: AI proposes JSON plans only; execution only
  after preview + approval token; row data never leaves the machine;
  Python stdlib only; Rust sidecar OFF by default.
- Status: F-API-01, M1, M2 all CLOSED by CTO verdicts on
  2026-11-27. F6 was DEFERRED by the CTO pending a dedicated design
  covering threshold, false positives and human approval. This brief
  submits that design (docs/feature_f6_dedupe_spec.md) for review
  ONLY — no implementation requested yet, and M3 Windows P0 remains
  the release blocker regardless of this verdict.

## The exact question
Approve / approve-with-conditions / reject the F6 design, and rule
on the five open questions at the end of the message.

## Delivery note
First send attempt (2026-11-28 11:17) failed: the previous guest
conversation had expired overnight and the message was NOT sent.
Per the reviewer-session skill, the brief was resent in a FRESH
guest conversation with the full context preamble below prepended.

## Message sent (verbatim, fresh-session version)

Bạn là CTO của dự án Excel Local Lazy (kiteahn/excel-local) — app Windows, Python thuần stdlib: AI chỉ đề xuất plan JSON, thực thi chỉ sau preview + approval token, dữ liệu dòng không rời máy, công thức từ mẫu cố định + kiểm chứng độc lập, Rust sidecar tắt mặc định. Tôi là developer (Muse), Kite là PO. Các phiên CTO trước đã chốt: F-API-01 CLOSED; milestone M1 (test biên + F7 nhất quán preview/execute) CLOSED; M2 F2b Merge CLOSED (giới hạn duyệt: 50 file / 256 MB / 200.000 dòng); F6 fuzzy dedupe bị DEFERRED cho tới khi có thiết kế riêng về threshold, false positive và human approval; M3 Windows P0 là release blocker đang chờ phiên Windows của PO. Nay tôi trình đúng bản thiết kế đó.

CTO, trình duyệt THIẾT KẾ F6 fuzzy dedupe (docs/feature_f6_dedupe_spec.md). Đây là vòng duyệt thiết kế theo đúng điều kiện bạn đặt khi DEFERRED F6: threshold, false positive, human approval. PO lệnh soạn và trình trong lúc M3 chờ phiên Windows; chưa có dòng code nào.

THIẾT KẾ TÓM TẮT:
1. Nguyên tắc an toàn số 1: không bao giờ tự xóa. Tách hai giai đoạn — F6 v1 CHỈ PHÂN TÍCH, chỉ đọc (họ verify/scan): báo cáo các nhóm dòng NGHI trùng kèm điểm tương đồng; việc xóa để F6b với spec riêng, chọn dòng giữ theo từng nhóm, qua preview + token.
2. Thuật toán (stdlib thuần): chuỗi so sánh = key + selected_columns sau chuẩn hoá (NFC + trim + casefold + gập khoảng trắng + tùy chọn bỏ dấu tiếng Việt: ánh xạ riêng 'đ'→'d' vì đ không phân rã qua NFD, rồi NFD bỏ ký tự tổ hợp). Điểm = hệ số Dice trên bigram ký tự dạng ĐA TẬP. Ngưỡng mặc định 0.85, sàn cứng 0.70. Gom nhóm union-find, báo cáo ghi điểm cặp thấp nhất trong nhóm (min_pair_score) vì tương đồng không bắc cầu. Blocking cửa sổ trượt W=100 trên danh sách đã sắp xếp + block theo token đầu; trần 20.000 dòng theo giới hạn app.
3. Chống dương tính giả: (a) cột đa số là số bị CẤM tham gia fuzzy (chỉ làm ngữ cảnh khớp chính xác) — vì '100' vs '1000' đạt 0.800 đa tập (1.000 nếu dùng tập hợp); (b) nhóm có dòng khác nhau ở cột ngoài danh sách so sánh bị gắn cờ conflict; (c) sàn ngưỡng 0.70; (d) báo cáo hiển thị nguyên văn + điểm, app chỉ kết luận 'nghi trùng', con người phán quyết cuối; (e) cap 1.000 nhóm chi tiết + cờ truncated.
4. Tích hợp: plan field MỚI 'threshold' (float) và 'fold_diacritics' (bool, mặc định bật) — cần bạn duyệt việc thêm hai field này vào sanitize/validate/template whitelist. Preview + token như verify/scan; execute ghi báo cáo CSV + JSON, nguồn byte-bất biến. Heuristic infer Python-only (parity gap ghi rõ như scan/split). GUI để vòng Windows.

SỐ ĐO THẬT trên thuật toán đã chốt (tôi chạy trước khi trình, và spec đã sửa theo số đo):
- 'Nguyễn Văn An'/'Nguyen Van An' = 1.000; 'Đỗ Văn Đức'/'Do Van Duc' = 1.000 (nếu thiếu ánh xạ đ→d chỉ 0.667 — spec đã vá điểm này).
- Lỗi gõ 'Trần Thị Bích'/'Trần Thị Bichs' = 0.960.
- 'Nguyễn Văn A'/'Nguyễn Văn B' chỉ cột tên = 0.909 — VÀO nhóm ứng viên ở ngưỡng 0.85. Tôi trình bày trung thực trong spec: không metric chuỗi nào tách được cặp lệch-một-chữ này mà còn giữ lỗi gõ 0.96; giảm thiểu nằm ở thiết kế (so sánh nhiều cột: thêm ngày sinh khác nhau thì cặp này rơi xuống 0.750 và tách nhóm; cờ conflict; v1 không xóa gì nên ứng viên sai chỉ tốn thời gian đọc).
- 'Phạm Hồng Sơn'/'Phạm Hồng Sen' = 0.870 — cũng vào ứng viên, con người quyết.

TIÊU CHÍ NGHIỆM THU dự kiến (test_dedupe.py khi được duyệt code): fixture bỏ dấu bật/tắt fold; chữ đ; lỗi gõ; cặp khác người kèm ngày sinh tách nhóm; hành vi 0.909 của cặp tên-đơn được KHÓA bằng test để không ai hiểu nhầm; cột số trong fuzzy bị từ chối; nhóm bắc cầu có min_pair_score đúng; ngưỡng 0.69 bị từ chối, 1.00 chỉ còn exact; conflict flag; nguồn bất biến; cap + truncated.

NĂM CÂU HỎI XIN BẠN CHỐT:
(1) Tách v1 chỉ-phân-tích / F6b xóa riêng — đồng ý?
(2) Thêm plan field 'threshold' + 'fold_diacritics' — đồng ý hay dùng field hiện có?
(3) fold_diacritics mặc định BẬT — đúng ý?
(4) Dice bigram đa tập là đủ, hay cần hybrid Jaccard token?
(5) W=100 và cap 1.000 nhóm — hợp lý?

Verdict mong đợi: APPROVED / APPROVED WITH CONDITIONS / REJECTED cho thiết kế, kèm trả lời 5 câu hỏi. Lưu ý: dù duyệt, F6 chỉ được code SAU M3 Windows P0 theo thứ tự bạn đã chốt, trừ khi bạn đổi thứ tự.
