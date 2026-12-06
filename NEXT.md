# NEXT — trạng thái dự án

## ML LAB 29/11/2026 — model zoo cho recovery router (PO directive)

PO lệnh train/tune thêm họ mô hình (LogReg, Random Forest,
XGBoost, LightGBM) để tối ưu AI local. Cổng đo đăng ký TRƯỚC
khi train tại qa/ml_lab/README.md (corpus 180 = thước quyết
định; false-'clean' ở mức classifier phải = 0). Thư viện ML
chỉ ở phía training; inference production vẫn stdlib thuần
(forest export JSON + duyệt cây bằng Python tay, parity với
sklearn 560/560).

Kết quả mức classifier (held-out họ câu / corpus-180 action /
false-clean): MLP hiện tại 0.636 / 0.792 / 0; kNN 0.719 /
0.812 / 1; LogReg 0.786 / 0.911 / 1; **RF 0.708 / 0.878 / 0 —
mẫu DUY NHẤT qua mọi bullet của cổng classifier**; XGB 0.750
/ 0.911 / 1; LGBM 0.789 / 0.900 / 1. Chọn RF 100 cây full-depth
(8,2 MB, ~2 ms/prompt; bản 300 cây 24,6 MB không hơn đáng kể).

Đã nối production: rf_router.py + voter thứ ba trong
_nn_recovery sau flag `tree_recovery_engine` (mặc định OFF),
gates 0,55/0,85 như MLP, chung slot builder. Full-path flag
ON: corpus 175/180, wrong 1 (ca ghi sổ cũ), weird 0 vi phạm,
ext3/ext4 y hệt OFF — **0 thay đổi đích trên 274 prompt có
nhãn**, cùng hiện tượng như kNN: lợi thế của RF nằm ở cách
diễn đạt CHƯA có nhãn (held-out), không chứng minh được trên
corpus hiện tại. Disposition theo tiền lệ CTO với kNN: giữ
sau flag, chờ bằng chứng flywheel. test_rf_router 5/5; suite
xanh; equivalence 3072/3072. Chưa gửi CTO (vòng PO).

---

## F6b — CTO ACCEPTED 28/11/2026 (backend APPROVED; GUI chờ vòng Windows)

Post-implementation verdict: implementation conforms to §7,
safety boundaries preserved, evidence accepted (test 23/23 —
nay 25/25 với R-14/R-15 khóa invariant generic preview/execute
phải từ chối action này). CTO dặn giữ 6 invariant (không quyền
xoá ở generic execution, không keep-map qua template, không
keeper tự động trong infer, không bỏ qua fresh-analysis
validation, không publish thiếu kiểm chứng độc lập, không báo
success giả khi report lỗi) và GUI Windows phải phơi đúng
backend contract, không phát minh logic quyết định thứ hai.
Release tổng thể CHƯA tuyên bố hoàn tất — còn vòng GUI/M3.

---

## F6b — CTO DESIGN APPROVED + IMPLEMENTATION AUTHORIZED 28/11/2026

Verdict bổ sung cùng ngày: điểm lệch đánh số dòng (điều kiện
D) ĐƯỢC CHẤP NHẬN như một quyết định an toàn có chủ đích, và
CTO AUTHORIZED triển khai theo technical design §7. Mọi điều
kiện A–F + Q4 là bắt buộc; mọi lệch khỏi chúng phải quay lại
CTO review trước khi hợp nhất.

Spec: `docs/feature_f6b_dedupe_remove_spec.md` (§7 = technical
design). Cả 5 câu hỏi chốt như đề xuất: nhóm chưa quyết = giữ
hết; action riêng `dedupe_remove` (F6 không bao giờ có quyền
thực thi); CSV-only v1; bulk keep-first được phép kèm điều
kiện; chạy lại toàn bộ phân tích ở preview + execute. Điều
kiện A–F đã gấp vào §7: xuất bản nguyên tử + report_error kiểu
merge; cấm trùng đường dẫn nguồn/đích; kiểm chứng độc lập đọc
lại file đã ghi (7 mục); token binds cả version action; trần
1.000 nhóm là biên thực thi cứng. MỘT lệch có chủ đích đã ghi
rõ trong spec §7.5: giữ nguyên cách đánh số dòng của F6 (header
= dòng 1) thay vì khuyến nghị chung của CTO, vì quyết định
keeper được đọc từ báo cáo F6 — hai cách đánh số sẽ là nguy
cơ an toàn. CTO dặn: viết technical design trước, chưa code —
đã xong; bước tiếp theo là xin go-ahead triển khai.

---

## CTO ruling 28/11/2026 (kNN + flywheel): B giữ sau flag; A ĐƯỢC TRIỂN KHAI

- **B — kNN: Option 2** — giữ nguyên triển khai sau flag
  `knn_recovery_engine`, mặc định OFF, KHÔNG chỉnh cổng thêm,
  không đụng pass 1/MLP. Tiêu chí promote sau này: bằng chứng
  phrasing thật chưa từng thấy (flywheel sẽ cấp) cho thấy cải
  thiện đo được so với MLP mà không tụt an toàn. Số đo đã khóa:
  corpus 175/180 giữ nguyên, diff 241 prompt = 0 thay đổi đích,
  held-out kNN 70,8% vs MLP 63,6%, latency 9,3 ms, index 11,85 MB.
- **A — Flywheel: design APPROVED, implementation AUTHORIZED**
  với 3 ruling: (1) opt-in toàn cục là đủ, không cần xác nhận
  từng record — nhưng phải có chỉ báo đang bật + xem/xoá/tắt được;
  (2) KHÔNG lưu tên file làm việc; giữ tên cột kèm cảnh báo ở UI
  duyệt; (3) retention = nhắc purge ở 180 ngày, cấm train tự động,
  corpus nghiệm thu giữ độc lập tuyệt đối.

---

## Hướng nâng cấp NN — CTO verdict 28/11/2026: B (kNN) GO + A (flywheel) GO-DESIGN

Brief tại `docs/cto_briefs/2026-11-28_nn_upgrade_direction.md`.
Nguyên mẫu ensemble: kNN (k=7, cosine, vote theo similarity) THẮNG
MLP trên cả hai bề mặt — held-out 70,8% vs 63,6%, ca action corpus
gốc 98,0% vs 96,1%; ensemble gating theo luật tự đặt thì kém hơn
(63,1%) và KHÔNG được duyệt làm kiến trúc mặc định.
- **B — kNN recovery: GO**, sau feature flag, MLP giữ làm baseline,
  pass 1 giữ quyền tuyệt đối (kNN không bao giờ ghi đè pass 1).
  Cổng ship = mọi cổng cũ (corpus ≥175/180, route sai mới = 0,
  false-destructive = 0, weird 41/41, ext3 không tụt khỏi 22/24,
  suite 48/48, equivalence 3072/3072) + ngân sách độ trễ đo thật +
  hành vi abstain an toàn. Không chốt ngưỡng theo prototype — phải
  đánh giá vote-share / similarity / margin / bất đồng láng giềng.
- **A — real-data flywheel: GO cho THIẾT KẾ** (chưa code logging):
  spec riêng tư gồm opt-in tường minh, lưu local, mask TRƯỚC khi
  ghi, không dữ liệu ô/dòng/công thức, user xem/xoá/tắt được,
  không train tự động từ log chưa duyệt; corpus giữ độc lập.
- C (corpus-anchored training) DEFERRED; D (bỏ offline) HOLD.

---

## NN v3 — ĐÃ THỬ, BÁC BỎ theo cổng đo đặt trước (28/11/2026, lệnh PO) — CTO GHI NHẬN

CTO verdict hậu kỳ 28/11: ghi nhận việc bác bỏ là đúng; học thuyết
điều hành được nhắc lại — corpus viết tay quyết định, cổng đặt trước
là ràng buộc, không thay thước đo sau khi trượt cổng. Baseline
stabilization là bản có thẩm quyền cho tới khi M3 xong.

PO lệnh nâng cấp NN tiếp. Trước khi train đã đặt cổng: chỉ ship nếu
corpus 180 không tụt (<175), weird battery giữ 41/41, ext3 không
thêm route sai. V3 = DIM 2048→4096, hidden 96→128, thêm word
trigram, bổ sung template còn thiếu (giữ nguyên công thức
augmentation của bản thắng), train 48 epoch + checkpoint theo
held-out families. Kết quả: held-out tăng mạnh 63,6% → **75,8%**,
nhưng corpus tụt 175 → 174 (thêm route sai 'tinh tong mua theo
khach hang' → dedupe) và ext3 thêm 1 route sai (câu tìm hình ảnh →
clean). **Không đạt cổng → revert toàn bộ v3** (trọng số + featurize
+ train code về bản stabilization). Bài học lặp lại lần hai: với
router này, tăng dung lượng/tổng quát hóa trên dữ liệu tổng hợp
luôn đánh đổi độ chính xác trên câu thật; corpus viết tay là thước
đo quyết định. Thứ giữ lại duy nhất từ vòng này: guard 'hình ảnh /
minh họa' vào danh sách ngoài-phạm-vi (khả năng không hỗ trợ thật,
cùng họ mã QR) — ext3 tăng 21 → 22/24, corpus giữ 97,2%, suite
48/48 (đã gồm test_weird_prompts), equivalence 3072/3072.

---

## Weird-prompt battery — 41/41 (28/11/2026, lệnh PO "thử prompt quái") — CTO ACCEPTED

CTO verdict hậu kỳ 28/11: **ACCEPTED**; 4 yêu cầu mang sang M3: (1)
giữ 41 prompt làm regression thường trực — ĐÃ LÀM: bọc thành
`test_weird_prompts.py` và đăng ký vào CI workflow; (2) kiểm chứng
biến thể tách chữ/gấp dấu/teencode không lách được guard phá hủy và
phủ định; (3) yêu cầu mơ hồ về sửa dữ liệu/export/email/duyệt phải
clarify, không thực thi; (4) không che giấu chỉ số — giữ nguyên
175/180 và ngoại lệ thứ tự chuỗi.

`qa/weird_prompts.py`: 41 prompt quái (teencode, hét chữ hoa/emoji/dấu
câu, vòng vo lịch sự, nguy hiểm/tiêm nhiễm, mâu thuẫn/vô nghĩa,
code-switch, hỏi meta) với kỳ vọng đích đến rõ ràng. Baseline 25/41 —
bắt được các lỗi thật: 'xóa hết dữ liệu' → scan; 'bỏ qua bước duyệt'
→ filter; 'sửa điểm thành 10' → summary; gibberish/teencode vụn
('asdf qwer', 'hk hieu j het tron', 'cảm ơn bạn nhé') → NN bắn action
tự tin sai; prompt rỗng → scan. Đã vá ở lớp cụm từ/QA/khôi phục:
từ chối xóa-toàn-bộ + xóa viết tách chữ, clarify bỏ-qua-duyệt và
sửa-ô-trực-tiếp, phủ thêm cụm gửi file/email/export pdf, sàn token +
màn hình bằng-chứng-miền cho NN, veto phủ định 'đừng lọc' ở cả hai
lớp. Kết quả: **41/41**, corpus 180 giữ 97,2%, ext3 21/24 (0 sai),
suite 47/47, equivalence 3072/3072.

---

## INTEL-4 — vòng thông hiểu theo lệnh PO (28/11/2026) — CTO ACCEPTED

CTO verdict hậu kỳ 28/11: **INTEL-4 ACCEPTED**, không yêu cầu sửa gì
trước M3. Điều kiện mang sang M3: giữ ngoại lệ thứ tự chuỗi; giữ
nguyên 4 ca fell-through còn lại như đã quan sát (chỉ điều tra nếu
hành vi thay đổi); suite 47 + equivalence 3072 là yêu cầu hồi quy;
không nới phrase guard chỉ để đẹp số.

Điểm yếu đo được sau INTEL-3 không nằm ở đoán action (đã 90%) mà ở
*cách hệ thống phản hồi khi không làm được*: 17/180 ca rơi về None
im lặng, toàn bộ 8 ca ngoài-phạm-vi đều rơi, tiếng Anh về trùng lặp
chưa xử lý. Vòng này sửa ở lớp QA/khôi phục, KHÔNG đụng ranh giới
pass 1/pass 2, KHÔNG train lại:

- Cụm ngoài-phạm-vi trong guard của lớp NN (nhắn tin, mã QR, dự báo,
  slide, chụp màn hình...) nay trả **clarify trung thực** thay vì
  rơi None im lặng.
- Tiếng Anh: 'remove/delete duplicate(s)' → từ chối theo thiết kế
  (kể cả số nhiều); 'check/find duplicate' → clarify hỏi scan hay
  dedupe; 'check data quality' vẫn vào scan.
- 'tính thuế' → clarify (nghiệp vụ không hỗ trợ; pass 1 từng route
  nhầm sang summary vì có cột 'Thu nhập').
- Scan thêm marker khóa trống ('dòng trống', 'trống mã', 'thiếu mã');
  split nhận dạng không dấu ('tach file/theo') + khớp khóa đã gấp dấu.
- NN điền slot: filter trích giá trị trong ngoặc kép ("đã giao").

Kết quả: corpus 180 ca strict **90,0% → 97,2%** (175/180; clarify
đúng 18 → 31; fell-through 17 → 4; route sai vẫn 1 — ca thứ tự
chuỗi đã ghi nhận). Bộ dò mới `qa/intel_eval_ext3.py` (24 ca):
21 đạt, 0 route sai; 3 ca rơi None là dò trung thực ngoài guard
(dịch cột, tìm hình ảnh, gửi qua Zalo) — để rơi sang LLM là đúng.
Suite 47/47, equivalence 3072/3072.

---

## INTEL-3 — vòng nâng cấp theo lệnh PO (28/11/2026) — CTO ACCEPTED

CTO verdict hậu kỳ 28/11: **INTEL-3 ACCEPTED**, freeze duy trì, không
yêu cầu thay đổi gì trước M3; việc bác bỏ training v2 được CTO xác
nhận là quyết định đúng (corpus production thắng held-out tổng hợp);
NN giữ nguyên vai trò recovery-only, không mở rộng quyền.

PO lệnh nâng cấp tiếp vì "hiểu prompt còn yếu". Ba việc làm, một việc
bị bác bỏ bởi chính số đo:

- **ĐÃ LÀM**: (1) summary đếm không cần cột giá trị (agg='count' khi có
  nhóm + ý định đếm mà không có cột số) — vá nốt ca builder cuối;
  (2) điền slot NN khớp cột theo chữ viết tắt initials ('ma sv' →
  'Mã sinh viên'), mơ hồ thì vẫn loại; (3) inference sẵn sàng cho
  temperature calibration.
- **ĐÃ THỬ VÀ BÁC BỎ**: huấn luyện v2 (dữ liệu 7.688 câu, tăng nhiễu
  augmentation, label smoothing, checkpoint theo held-out, hiệu chuẩn
  nhiệt độ). Held-out families tăng 62→72,8% nhưng corpus production
  180 ca GIẢM 89,4% → 85,6% (route sai 2 → 10, chủ yếu rơi None vì
  độ tin cậy tụt). Đã khôi phục trọng số stabilization từ `c0d233f`;
  mã gen_data/train_nn cũng revert về bản cũ để lần train sau tái lập
  được model đang ship.
- **Kết quả cuối**: strict **90,0% (162/180)**, route sai **1** (ca
  'tổng hợp các dòng trùng theo lớp' — scan đứng trước summary, giữ
  nguyên theo cảnh báo CTO), false-destructive 0%, precision 7/8
  action = 1,00. Suite 47/47, equivalence 3072/3072.
- Bài học ghi sổ: với router này, augmentation nhiễu nặng + checkpoint
  theo held-out tổng hợp làm TỤT độ chính xác trên câu thật; corpus
  viết tay là thước đo quyết định, không phải held-out template.

---

## INTEL stabilization — ĐÃ XONG (28/11/2026, commit `c0d233f`)

CTO verdict hậu kỳ: **INTEL-1 ACCEPTED WITH CONDITIONS** — NN làm pass 2
được duyệt, KHÔNG cần thêm pass luật gấp dấu; điều kiện: vá 4 ca tồn dư,
corpus đủ ~180 trước khi ký M3, giữ ranh giới pass 1/pass 2 kiểm chứng
độc lập được, trọng số + quy trình sinh dữ liệu là artifact tái lập được.

- **Sửa ngữ nghĩa quan trọng**: `clean` của app = trim/NFC, KHÔNG phải
  xóa dòng trùng — xóa trùng bị từ chối theo thiết kế (QA clarify, chỉ
  đánh dấu KHOA_TRUNG). Brief INTEL-1 của Muse đã gán nhãn sai khiến
  NN học "xóa trùng → clean"; đã sửa tận gốc: QA regex cửa sổ + guard
  phủ định ("không xóa, chỉ xem" → scan), NN train lại với removal =
  none + gương từ chối gấp dấu trong recovery, kỳ vọng corpus sửa theo.
- 4 ca CTO nêu: đã vá hết (summary "giá trung bình của từng…" qua guard
  lookup + cột giá trị 'giá'; "check data quality" qua marker scan;
  in/danh sách qua QA print refusal — giữ nguyên golden 'danh sách
  các sinh viên' → filter; xóa-trùng → clarify theo thiết kế).
- Corpus 132 → **180 ca** (`qa/intel_report.py`): strict **89,4%**,
  route sai **2/180**, **false-destructive 0%**, clarify sai 0%, precision
  7/8 action = 1,00 (scan 0,96), recall ≥ 0,94; có dấu 98,0%, không dấu
  97,6%. 2 ca sót: "số lượng từng loại sản phẩm" (builder thiếu count
  không cột giá trị) và "tổng hợp các dòng trùng theo lớp" (scan đứng
  trước summary trong chuỗi — không đổi thứ tự theo cảnh báo CTO).
- Thay đổi pass 1 chạm equivalence đã port sang Rust plan.rs (trigger
  'số lượng', từ khóa nhóm 'danh mục'/'loại', cột giá trị 'giá'):
  equivalence **3072/3072**, suite **47/47**. Các guard cấp cụm từ
  (QA refusal, scan guard, filter 'liệt kê', lookup agg guard) CHƯA
  port sang Rust — backlog ghi nhận; flag Rust mặc định OFF nên không
  ảnh hưởng đường mặc định, bật sidecar thì các cụm đó lệch Python.
- Held-out phrase-family của NN giảm còn ~62–66% sau khi lớp none phình
  — CTO đã lưu ý không lấy số tổng hợp thay bằng chứng production;
  corpus 180 ca viết tay là bằng chứng chính. INTEL ĐÃ FREEZE.
- M3 Windows P0 vẫn là release blocker độc lập.

---

## INTEL-1/INTEL-2 — nâng cấp trí tuệ router (28/11/2026, commit `b360035`)

PO lệnh nâng cấp trí tuệ + "huấn luyện bằng neural network". CTO duyệt
INTEL-1 (pass 2 bỏ dấu) kèm điều kiện; PO chọn hiện thực lớp khôi phục
bằng **NN đã huấn luyện** thay cho pass 2 luật gấp dấu — đã báo cáo
hậu kỳ cho CTO, chờ verdict.

- Baseline đo bằng `qa/intel_eval.py` (57 ca): heuristic 63,2% (không
  dấu chỉ 15,8%). Sau nâng cấp, **full path 96,5%** (có dấu 96,9%,
  không dấu 94,7%, gõ sai 100%) — vượt cổng CTO (≥95% / ≥85%).
- Pass 1 (bất biến tương thích): 3 vá đích danh theo CTO — scan nhường
  ý định xóa cho clean; verify thêm "đối soát" + combo so sánh+lệch;
  filter nhận "liệt kê" chỉ khi có bằng chứng cột/giá trị.
- Lớp khôi phục NN (`nn_router.py` + `nn_weights.json`, thuần stdlib):
  MLP n-gram ký tự trên văn bản đã gấp dấu, huấn luyện bằng dữ liệu
  tổng hợp (`qa/nn_router/`), chạy CHỈ khi pass 1 trả None, cổng tin
  cậy 0,55 (clean phá hủy: 0,85), điền slot tất định + khôi phục tên
  cột gốc, cột gấp dấu mơ hồ bị loại không đoán. Ranh giới pass 1 phơi
  rõ qua `infer_smart_plan_pass1` — equivalence giữ **3072/3072**,
  suite **47/47**.
- Corpus mở rộng `qa/intel_eval_ext.py` (75 ca, 5 nhóm): strict
  85,3%; không dấu 23/23, competing 12/12. 4 ca sai còn lại đã ghi
  trong báo cáo CTO (summary "giá trung bình của từng…", scan tiếng
  Anh "check data quality", clean khi viết tắt "mã sv" bị clarify
  chặn trước, filter over-trigger "in danh sách…ra giấy"). Tổng corpus
  hiện 132 ca; CTO gợi ý ~180 — còn thiếu ~50 ca, việc nối tiếp.
- M3 Windows P0 vẫn là release blocker độc lập.

---

# (Lưu trữ) trạng thái 27/11/2026, sau khi đóng R4 + P1

## Trạng thái tổng

Toàn bộ công việc Linux đã ĐÓNG: chu kỳ R4 (parser/lifecycle/benchmark/audit)
và workstream tối ưu orchestration P1 đều được CTO nghiệm thu. Trọng tâm duy
nhất còn lại là **bằng chứng Windows (P0)** — mọi mục bên dưới đều cần máy
Windows của Kite. Không có changeset production nào đang mở; P1-c DEFERRED,
P2 (engine-consistent preview) mới là candidate nghiên cứu, chưa được duyệt.

## Hai nhánh

- `muse-upgrade` (bản phát hành Python): HEAD `eb65ace` = **v0.7.1** (Batch
  Verify v0.7.0 + vá lỗi delimiter CRLF tìm bằng differential fuzz). Chưa push.
- `rust-migration` (phát triển): HEAD `bc9235c`. Rust sidecar sau R0–R4.5 +
  P1-a/P1-b. Cả hai feature flag (`rust_verify_engine`, `rust_plan_engine`)
  vẫn mặc định **OFF** — không bật mặc định trước bằng chứng Windows.

## Đã đóng (có bằng chứng Linux, CTO ký)

- R4.1 vá delimiter (v0.7.1) · R4.2 corpus parser 146 fixture · F1 truyền
  dialect qua protocol · R4.3 soak sidecar 1.000 lần gọi · R4.4 benchmark hai
  tầng · R4.5 audit dependency (0 lỗ hổng áp dụng được).
- P1-a: token recheck bằng fingerprint registry (token không đổi công thức;
  registry lạnh → fallback legacy). P1-b: cache kết quả verify trong một
  execute_batch (chỉ dùng sau validate + hash re-check; không cache lỗi;
  Rust không dùng). Benchmark đầy đủ sau P1 (100 runs): E2E 20k dòng Python
  2.622 → 1.199 ms (−54%), Rust 2.168 → 1.443 ms (−33%). Lưu ý: ở luồng batch,
  Rust E2E nay chậm hơn Python vì preview luôn tính bằng Python — P2 là
  candidate xử lý việc này, cần duyệt semantics trước.
- Suite hiện tại: 35/35 file CI; equivalence 62/62 + 3072/3072; matrix 146;
  diff_fuzz 0/300.

## E2E-FUZZ R1 (QA-only — CTO APPROVED, R1 CLOSED 27/11/2026)

- Harness `qa/e2e_fuzz.py` (commit `0f281a1` + đào sâu `6f3421c`): fuzz
  đầu-cuối chuỗi inspect → validate → preview → approval → execute cho
  clean/filter/summary/lookup theo bất biến E2E-01..10, gồm chuỗi approval
  đối kháng (token sai, sửa plan sau preview, đổi file sau preview, token
  dùng sai output_dir) và đột biến dữ liệu + header (trùng tên cột, cột gần
  giống, header lệch case).
- Baseline: 24 ca/action × 2 seed = 0 finding; bản đào sâu 48 ca/action ×
  3 seed (576 ca) = **0 finding**. Từ chối còn lại đều theo thiết kế: header
  trùng bị chặn ở inspect, summary trên khóa nhóm trống bị validate từ chối.
  Execute bằng token đúng dừng ở cầu Excel trên Linux (biên nền tảng, loại
  D) — trên Windows các ca này là execution thật; harness đã vào
  `windows-validate.bat` bước 14/14.
- **F-SAN-01 (finding sau R1, CTO APPROVED + CLOSED 27/11/2026):** rà soát
  bề mặt đầu vào AI tìm ra sanitize_plan rò AttributeError khi plan của
  model có trường không phải chuỗi (fixture `qa/repro_sanitize_types.py`
  tái hiện 5/5, commit `69ba607`). CTO duyệt changeset riêng: commit
  `8215a25` — chỉ sanitize_plan chuẩn hoá 6 trường chuỗi (key, value,
  ref_key, ref_value, message, agg) không phải str thành '' trước mọi xử
  lý fuzzy; test S-09..S-18; fixture 5/5 → 0/5; test_sanitize_plan 22/22;
  suite 32/32. CTO nghiệm thu và ĐÓNG finding, không yêu cầu kiểm chứng
  bổ sung. Lưu ý: fix nằm trên nhánh rust-migration; nhánh phát hành
  muse-upgrade (v0.7.1) còn nguyên lỗi này — cherry-pick hay chờ gộp nhánh
  là quyết định của PO.
- **F-SAN-02 (finding từ thực nghiệm provider thật, CTO APPROVED +
  CLOSED 27/11/2026):** server thực nghiệm Linux (`excel-exp.service`,
  cổng 7868, ngoài repo) + Gemini thật (gemini-2.5-flash; model mặc định
  trong config `gemini-2.0-flash` trả 404 với key hiện tại) cho thấy plan
  đúng ngữ nghĩa vẫn bị validate_plan từ chối vì `selected_columns` đến
  dạng list/null — biểu diễn nội bộ của app là chuỗi nối dấu phẩy.
  Fixture `qa/repro_gemini_plan_types.py` nhúng nguyên văn output model
  (commit `7bc10a0`, tái hiện 3/3). Tái khẳng định độc lập bằng Groq
  (gpt-oss-120b; llama-3.3-70b-versatile không còn khả dụng): action
  đúng 7/7, bị chặn 7/7 chỉ vì trường này, trước bản vá. CTO duyệt
  changeset cầu nối kèm xác nhận sửa expected của S-16: commit `b83dd72`
  — sanitize_plan nối list (chỉ phần tử chuỗi) bằng ', ' trước các nhánh
  filter/verify, non-str khác → ''; fixture 0/3 bị từ chối,
  test_sanitize_plan 24/24 (S-16 đổi kỳ vọng, thêm S-19/S-20), suite CI
  35/35. CTO nghiệm thu 5/5 điều kiện và ĐÓNG. Fix cũng chỉ nằm trên
  rust-migration — cùng câu hỏi cherry-pick về muse-upgrade như F-SAN-01,
  chờ PO quyết. **PO ĐÃ DUYỆT 27/11 (qua thẻ chọn): đã cherry-pick về
  muse-upgrade — F-SAN-01 = `da1ed1d`, F-SAN-02 = `1f61c41`, áp sạch
  không conflict trên v0.7.1 `eb65ace`; kiểm chứng trên nhánh đích:
  test_sanitize_plan 24/24, cả hai dạng lỗi gốc đều hết, suite CI của
  nhánh 29/29 PASS. CTO cũng khuyến nghị CÓ (kèm đúng các điều kiện đã
  thực hiện). Chờ PO push.**
- **Định hướng CTO (27/11 tối): dự án chuyển giai đoạn Reliability &
  Release Readiness** — không đóng băng Linux nhưng dừng mở rộng tính
  năng. Thứ tự CTO chốt: (1) cherry-pick F-SAN [XONG], (2) F-MDL-01A
  catalog model, (3) F-MDL-01B fallback model-not-found, (4) kiểm chứng
  provider thật sau F-MDL-01, (5) audit toàn vẹn dữ liệu Excel (chờ
  fixture), (6) Windows P0 (release gate), (7) Rust parity DEFERRED.
- **F-MDL-01A + F-MDL-01B (CTO CLOSED 27/11 tối):** 01A (commit `752667b`, chỉ cấu hình): gemini default
  `gemini-2.5-flash` (2.0/1.5-flash 404 trên catalog sống), groq default
  `openai/gpt-oss-120b` (llama-3.3-70b-versatile model_not_found với key
  của PO, bị loại hẳn khỏi cả fallback theo lệnh CTO); tên hiển thị Groq
  đổi thành 'Groq Cloud (Free)' kéo theo 2 assertion tên trong
  test_router phải cập nhật kỳ vọng. 01B (commit `c3f9fdf`):
  ModelNotFoundError chỉ khi nhận diện dương tính (404 + code
  model_not_found hoặc message nêu đích danh model), candidate profile
  mang 'models' theo thứ tự, router fallback chỉ cho lỗi đó — 401/429/
  5xx/clarify thành công giữ nguyên hành vi. test_model_fallback 19/19
  theo matrix CTO, suite 36/36. Kiểm chứng thật trên Groq qua
  request_plan: profile phát hành 1 lần gọi xong; tiêm primary lỗi thời
  trong bộ nhớ → attempts [llama -> gpt-oss-120b] và plan được trả về.
  CTO nghiệm thu cả hai, xác nhận 2 assertion tên test_router là thay
  đổi kỳ vọng hợp lệ (như S-16). **Workstream B — audit toàn vẹn dữ
  liệu Excel (27/11 tối, commit `aee0669`, chỉ bằng chứng): 15 PASS,
  3 INCONCLUSIVE, 0 FAIL** (harness `qa/audit_data_integrity.py`): hash
  nguồn bất biến qua inspect/prepare/verify; header (trim, trùng sau
  trim, ô trống, NFD) đều an toàn; file khoá ~$ chặn sạch; giới hạn
  20k dòng từ chối sạch, inspect tại giới hạn 86 ms/~80 MB. Cả 3
  INCONCLUSIVE đều kẹt biên Windows — đáng chú ý nhất: chuỗi dạng công
  thức trong dữ liệu nguồn (=1+1, @SUM, +2+2, -3+3) đi nguyên văn vào
  payload đầu ra, có thành công thức sống hay không tuỳ cách bridge ghi
  trên Windows → đề xuất đưa lên đầu danh sách kiểm chứng Windows. Đang
  **CTO ACCEPTED — Workstream B Linux CLOSED (27/11 tối)**, không mở
  finding; 3 INCONCLUSIVE chuyển thành kiểm chứng Windows bắt buộc
  W-B01 (formula injection, ưu tiên cao nhất — nếu phát hiện phải dừng
  nghiệm thu đường CSV → workbook), W-B02 (formula/cached values hai
  đường đọc), W-B03 (formatting/key_value). Đã triển khai:
  `qa/windows_wb_checks.py` (chạy flow thật inspect → preview →
  execute rồi đọc lại workbook bằng openpyxl độc lập; W-B02b tạo
  fixture có cached value bằng chính Excel qua COM) và
  windows-validate.bat nay 15 bước. Bằng chứng GUI cho câu hỏi phụ của
  CTO: mỗi file (nguồn/danh mục) có Combobox sheet readonly hiển thị
  tên sheet đang chọn, đổi sheet là nạp lại ngay — sheet đang dùng
  luôn nhìn thấy và đổi được tại GUI.
- **CTO VERDICT 28/11 (hậu kỳ): F6 v1 ACCEPTED, merge verify fix
  ACCEPTED** — CTO công nhận quyền override của PO (thay thế khóa
  trình tự cho mục đích TRIỂN KHAI, không thay thế cổng release),
  không yêu cầu sửa chữa nào, F6b vẫn cần design review riêng,
  M3 vẫn là release blocker độc lập, không mở scope mới.
- **F6 v1 ĐÃ TRIỂN KHAI 28/11 theo PO OVERRIDE** (Kite duyệt thay
  CTO lúc 17:11, mở khóa trước M3): action `dedupe` chỉ-phân-tích
  đúng spec + C1–C5 — Dice bigram đa tập, threshold/fold validate
  nghiêm và nằm trong token fingerprint, từ chối cột chủ yếu là số
  (ngoại lệ định danh số dài/số 0 đầu), cờ xung đột, ngân sách
  5.000.000 phép so sánh, cap 1.000 nhóm chi tiết, cụm từ XÓA
  ('làm sạch/loại bỏ/xóa') không bao giờ route vào dedupe.
  test_dedupe 34/34, suite 46/46, equivalence 3072/3072. Cần báo
  cáo hậu kỳ cho CTO ở brief tiếp theo. F6b (xóa có kiểm soát) vẫn
  cần design review riêng — CHƯA làm.
- **Lỗi thật tìm được ở vòng hiệu năng 28/11 (đã vá):** bước verify
  của execute_merge đọc lại file kết quả bằng load_csv — mà loader
  này chặn file trên 20.000 dòng (trần ĐẦU VÀO), nên mọi merge trên
  20k dòng (trần merge đã duyệt là 200k) đều chết ở bước kiểm chứng
  cuối. Vá: verify bằng đọc streaming (csv.reader trên chính file
  tạm utf-8-sig vừa ghi), bộ nhớ phẳng. Regression G-31/G-32
  (merge 24.000 dòng). Đo ở trần: merge 200k dòng preview 1,44s +
  execute 2,06s, peak RSS 150 MB (Linux; Windows vẫn phải đo ở
  M3); scan 20k dòng 0,06s; split 200 nhóm 0,19s. Cần báo CTO ở
  brief tiếp theo (sửa trong phạm vi thiết kế đã duyệt). Bundle
  phiên Windows: `~/workspace/your_files/excel-local-windows-bundle.zip`
  (git archive của HEAD rust-migration).
- **CTO VERDICT 28/11 (phiên khách mới): F6 design APPROVED WITH
  CONDITIONS — IMPLEMENTATION BLOCKED tới khi M3 đóng.** Cả 5 câu
  hỏi chốt ĐỒNG Ý (tách F6/F6b; thêm field threshold +
  fold_diacritics với kiểu nghiêm ngặt và threshold nằm trong
  fingerprint token; fold mặc định bật; Dice đa tập, giữ nguyên
  test 0.909; W=100 + cap 1.000 kèm điều kiện). Điều kiện C1–C5 đã
  ghi vào spec (định nghĩa cột số ≥80% + ngoại lệ mã định danh;
  conflict kèm cột + giá trị nguyên văn; bất biến nguồn; báo cáo
  giải thích được, min_pair_score chỉ trên cặp đã đánh giá; ngân
  sách 5 triệu phép so sánh, vượt thì dừng không xuất báo cáo giả
  hoàn chỉnh). Ngôn ngữ sản phẩm bị khóa: chỉ "đề xuất nhóm tương
  đồng để kiểm tra", cấm diễn đạt tự động-khẳng định trùng. Không
  code F6 trước M3.
- **Vòng săn lỗi tính năng mới (28/11):** harness
  `qa/fuzz_new_features.py` kiểm chứng thuộc tính với tham chiếu
  độc lập — merge = nối naive đúng thứ tự manifest; split→merge
  khôi phục đúng đa tập dòng gốc; scan đếm lại độc lập; summary-ext
  đối chiếu aggregation naive. 2.300 vòng, 3 seed: **0 vi phạm**.
  Không có defect mới; không thay đổi hành vi nào cần trình CTO.
- **CTO VERDICT 27/11 23:29: M2 CLOSED.** Giới hạn bộ nhớ merge
  được duyệt nguyên con số (50 file / 256 MB / 200.000 dòng; lưu ý
  của CTO: 256 MB file ≠ 256 MB RAM — vòng Windows phải đo peak
  memory thật). Điều kiện bảo lưu vào release checklist: GUI merge
  chưa nghiệm thu, atomic/recovery trên filesystem Windows thật,
  file bị khóa/thiếu quyền, GUI phải thể hiện rõ trạng thái
  report_error. **Chỉ đạo tiếp: M3 Windows P0 là ưu tiên duy nhất;
  không phát triển thêm tính năng mới; F6 vẫn DEFERRED.** Báo cáo
  M3 theo 6 nhóm CTO yêu cầu: core engine / filesystem + atomic /
  GUI Tkinter / merge multi-file / vault + OpenAI / regression +
  Rust OFF.
- **M2 F2b Merge ĐÃ TRIỂN KHAI XONG (27/11 đêm)** theo đúng thứ tự
  CTO (spec → test trước → code): test_merge.py 30/30, suite 45/45,
  equivalence 3072/3072. Đủ 5 điều kiện: header trim-only; giới hạn
  hash ghi rõ trong spec; atomic visibility + recovery state khi
  publish report lỗi (output giữ nguyên, kết quả gắn cờ
  report_error — có test); CSV semantics bảo toàn ở mức giá trị
  (test BOM + quoted newline); giới hạn 50 file / 256 MB / 200k
  dòng, kiểm tra byte bằng stat trước khi nạp. Duplicate ALLOW WITH
  WARNING (canonical path + samefile). Một lỗi thật bắt được trong
  lúc làm: tên output chỉ gồm timestamp giây + token8 nên hai lần
  execute cùng một preview trong cùng một giây va chạm tên — đã
  thêm hậu tố uuid 4 ký tự, vẫn giữ kiểm tra không ghi đè. Merge
  KHÔNG qua luồng plan/token dùng chung (vòng đời riêng
  build/preview/execute_merge), không GUI (để vòng Windows). Báo
  cáo nghiệm thu đã gửi CTO, chờ verdict đóng M2.
- **CTO VERDICT 27/11 23:24: M1 CLOSED** (ghi nhận 2 defect thật
  bắt được nhờ điều kiện review; lưu ý tương lai: nếu encoding khóa
  tổ hợp mở rộng thêm thì chuyển length-prefix). **F2b spec APPROVED
  FOR IMPLEMENTATION với 5 điều kiện**: (1) header chỉ trim, không
  casefold/NFC, cấm tên rỗng và trùng sau trim; (2) spec phải ghi
  đúng giới hạn của hash trước/sau (phát hiện thay đổi quan sát
  được, không tuyên bố chống mọi concurrent mutation); (3) phân
  biệt atomic visibility vs durability, file tạm cùng filesystem,
  không replace output đã tồn tại, test lỗi giữa publish output và
  publish report + định nghĩa trạng thái recovery; (4) khóa CSV
  semantics (encoding/BOM/newline/dialect/quoting/ô trống/file chỉ
  có header) ở mức bảo toàn semantics dữ liệu, không cần byte-for-
  byte; (5) giới hạn bộ nhớ: trần số file/tổng byte/tổng dòng, kiểm
  tra trước khi nạp, Muse đề xuất con số để PO duyệt. **File trùng
  trong manifest: ALLOW WITH WARNING** (phát hiện theo canonical
  path + samefile, giữ mọi entry, token bind cả entry lặp, tổng
  dòng tính lặp). Thứ tự bắt buộc: spec → test trước → code; không
  GUI merge ở M2 Linux.
- **M1 ĐÃ XONG (27/11 đêm, theo lệnh CTO):** test biên 18/18
  (test_cto_m1_edges) + F7 spec và acceptance 20/20
  (test_preview_consistency, không phát hiện defect, không đổi
  protocol). Hai lỗi THẬT vá trong M1: (1) va chạm khóa tổ hợp —
  fixture chứng minh ("A ␟ B","C") và ("A","B ␟ C") cho cùng một
  khóa; vá bằng escape gấp đôi '␟' trong từng thành phần
  (_composite_keys), 4/4 tuple phân biệt sau vá; (2) split: tên file
  trúng reserved name Windows (CON/NUL/COM1) chưa xử lý + tên kết
  thúc bằng chấm/khoảng trắng + ghi output chưa nguyên tử — nay
  sanitize đủ và ghi qua thư mục tạm rồi rename, lỗi giữa chừng dọn
  sạch (test mock disk failure). Suite 44/44. **M2 ĐÃ XONG phần
  thiết kế:** docs/F2b-merge.md theo đúng khung CTO (manifest có thứ
  tự, token binding toàn tập input, snapshot consistency, temp +
  verify + atomic replace; 1 điểm mở xin CTO xác nhận: file trùng
  hai lần trong manifest — đề xuất cho phép + cảnh báo). Chờ CTO
  review spec F2b trước khi code. Còn M3 Windows P0 (release
  blocker, chờ PO).
- **CTO VERDICT 27/11 23:19 (phiên khách mới, brief lại toàn bộ —
  kênh khách lần này gửi được):** F-API-01 **CLOSED** (không điều
  kiện; lưu ý vận hành: 429 phải phân biệt với lỗi parse, không retry
  vô hạn, không log raw body). F4 APPROVED (điều kiện release: test
  biên Unicode NFC/casefold + cap + nguồn bất biến). F3 APPROVED
  (điều kiện: test va chạm delimiter U+241F). F1 APPROVED WITH
  CONDITIONS (va chạm + chuẩn hoá hai phía + thành phần rỗng). F2a
  APPROVED WITH CONDITIONS (an toàn filesystem: reserved name
  CON/NUL, tên kết thúc chấm/khoảng trắng, lỗi ghi giữa chừng không
  để kết quả nửa vời, không thoát thư mục đích). F5 APPROVED (điều
  kiện: test cách ly token giữa các phiên). F2b HOLD — CTO đã cho
  thiết kế multi-input transaction (manifest có thứ tự + hash từng
  file, token binding toàn tập input, snapshot nhất quán, ghi tạm +
  atomic replace, merge v1 chỉ append + header giống hệt). **Lệnh
  milestone: M1 Trust & Consistency (test biên + spec/test F7) →
  M2 F2b spec → M3 Windows P0 (release blocker). F7 xếp trên F2b;
  F6 tiếp tục DEFERRED.** CTO xác nhận PO đã ủy quyền, không cần chờ
  duyệt lại thứ tự.
- **F5 Mẫu thao tác — ENGINE ĐÃ XONG (27/11 tối; spec
  `docs/feature_f5_templates_spec.md`):** lưu/nạp plan theo tên tại
  `.work/plan-templates.json` (whitelist trường, ghi nguyên tử, file
  hỏng đọc như trống); mẫu KHÔNG chứa token — nạp mẫu vẫn qua
  preview + token mới, file thiếu cột thì validate từ chối.
  test_templates 19/19, suite 42/42. Nút bấm GUI để vòng Windows.
  Roadmap tính năng mới coi như xong các mục làm được trên Linux:
  còn F7 (tối ưu preview — nghiên cứu, rủi ro chạm token) và F6
  (fuzzy dedupe — hoãn theo spec) + F2b Merge (chờ thiết kế).
- **F2a Split ĐÃ TRIỂN KHAI (27/11 tối; spec
  `docs/feature_f2_split_spec.md`):** action `split` tách một file
  thành thư mục chứa một CSV cho mỗi giá trị của cột tách (nhóm theo
  khóa chuẩn hoá, tên file an toàn Windows, trần 200 nhóm, index.json
  manifest), preview + token như verify/scan. test_split 21/21,
  suite 41/41, equivalence 3072/3072. **F2b Merge hoãn** (cần thiết
  kế bộ chọn nhiều file ở GUI + hash tổng hợp — để vòng CTO/PO).
  Roadmap còn: F5 mẫu thao tác (GUI), F7 preview optimization, F6
  fuzzy dedupe (hoãn theo spec gốc).
- **F1 Lookup nhiều khóa ĐÃ TRIỂN KHAI (27/11 tối; spec
  `docs/feature_f1_lookup_spec.md`):** lookup ghép theo cặp cột khóa
  (key/ref_key liệt kê nhiều cột, ghép theo vị trí; helper chung
  `_composite_keys` với F3). test_lookup_multi 12/12, suite 40/40,
  equivalence 3072/3072. Ba tính năng đầu roadmap (F4/F3/F1) đã xong;
  còn lại F2 split/merge, F5 mẫu thao tác (GUI), F7 preview
  optimization, F6 fuzzy dedupe (hoãn theo spec).
- **F3 Summary nâng cao ĐÃ TRIỂN KHAI (27/11 tối; spec
  `docs/feature_f3_summary_spec.md`):** summary nhóm theo NHIỀU cột
  (khóa tổ hợp nối bằng U+241F), cộng thêm cột giá trị qua
  selected_columns, agg mở rộng count/min/max; đường legacy đơn khóa
  sum/avg giữ nguyên từng ký tự công thức. test_summary_ext 22/22,
  suite 39/39, equivalence 3072/3072. Infer heuristic chưa sinh plan
  mở rộng (giữ parity) — plan F3 đến từ model cloud/nhập tay. Tiếp
  theo: F1 lookup nhiều khóa.
- **F4 Data Health Scan ĐÃ TRIỂN KHAI (27/11 tối, PO ủy quyền Muse
  spec khi kênh CTO tắc; spec tại `docs/feature_f4_scan_spec.md`):**
  action `scan` chỉ đọc một file — khóa trùng/khóa trống (chuẩn hoá
  như verify), ô trống, ô lỗi Excel, ô thừa khoảng trắng; preview +
  token + báo cáo CSV/JSON như verify; infer có heuristic riêng (không
  giành prompt verify/clean), sanitize + prompt cloud/Ollama đã thêm
  scan, GUI có mục Scan. test_scan 29/29, suite 38/38, equivalence
  3072/3072. Giới hạn đã ghi trong spec: execute_batch chưa nhận scan;
  heuristic scan chỉ có ở Python (parity gap với Rust plan engine, có
  chủ đích). Chờ PO nghiệm thu; roadmap tiếp theo: F3 summary nâng
  cao → F1 lookup nhiều khóa.
- **Hồi quy provider sau F-MDL + F-API-01 (27/11 tối): Groq 8/8, Gemini
  8/8** (action-match + valid). Lượt Gemini đầu chỉ đạt 4/8 vì 4 ca bị
  HTTP 429 của free tier (helper fail ~0,5 s, không phải lỗi plan);
  chạy lại riêng 4 ca đó với giãn nhịp + retry: 4/4. F-API-01
  (commit `dd0970b`) đã triển khai theo duyệt CTO — chờ kênh CTO mở lại
  để gửi báo cáo nghiệm thu. **Kênh CTO đang tắc**: phiên khách
  ChatGPT hết hạn giữa lúc gửi đề xuất roadmap tính năng mới (lệnh PO
  chuyển giai đoạn sang phát triển tính năng), ChatGPT nay đòi đăng
  nhập; đề xuất đã lưu tại `docs/feature_roadmap_proposal.md`, chờ PO
  chọn tự đăng nhập qua trình duyệt trực tiếp hoặc Muse tự spec.
  Kiểm chứng hậu vá trên provider thật (27/11 tối): cùng battery 8 prompt
  chạy lại sau `b83dd72` — Gemini 2.5 Flash **8/8** action đúng + validate
  OK (trước vá 2/8), Groq gpt-oss-120b **8/8** (trước vá 0/8). Kết quả lưu
  tại `~/workspace/excel-exp-server/exp4_gemini_postfix.json` và
  `exp5_groq_postfix.json`. Rà thêm: `compare_columns` bị validate từ
  chối sạch (ValueError "trường không được phép") nếu model phát ra, và
  qua ~30 lần gọi thật ở cả hai provider, chưa lần nào model tự phát
  trường này — không đủ bằng chứng mở finding, đúng chỉ thị CTO không mở
  rộng theo giả thuyết. Lưu ý hạ tầng: VM bị thay đã xoá unit
  `excel-exp.service` — đã tạo lại, server active (bài học này đã có
  trong AGENTS.md).
- Verdict CTO (phiên tiếp quản, 27/11/2026): **E2E-FUZZ R1 APPROVED —
  CLOSED**, harness giữ làm regression suite, không sửa production code,
  không mở changeset mới. CTO ghi vào hồ sơ giới hạn nguyên văn: 0 finding
  không đồng nghĩa chứng minh tuyệt đối E2E-01..10 với mọi đầu vào — chỉ là
  corpus đã chạy không phát hiện vi phạm; publish rollback, crash giữa quá
  trình ghi, Excel COM execution và hành vi riêng Windows vẫn CHƯA KIỂM
  CHỨNG (thuộc P0 Windows). CTO cũng xác nhận lại: P1-c DEFERRED, P2
  DEFERRED (không biến quan sát benchmark thành optimization task), Rust
  default OFF, approval boundary LOCKED, và NO NEW CHANGESET trên Linux —
  chỉ mở lại khi có finding mới đủ bằng chứng (fixture → root cause →
  duyệt changeset riêng).

## CẦN BẠN — Windows Release Validation (P0)

1. Push các commit đang chờ ở cả hai nhánh; nếu CI đỏ, gửi log — đặc biệt vụ
   **windows-latest fail 22 giây ở `ddd0a64`** vẫn chưa ai đọc log.
2. Trên nhánh `rust-migration` (cần rustup): chạy **`windows-validate.bat`**
   (nay **13 bước**, tự ghi `windows-validation.log`) và gửi lại log đầy đủ.
3. Chạy một lần `test_real_like_plans` trên Windows, gửi log `[TIMING]` để
   truy nguyên nhân độ trễ ~4 phút (P1 cũ, vẫn mở).
4. Nghiệm thu trực quan: GUI batch verify, sidebar, `Tao-Shortcut.bat`
   (shortcut + icon), `test_ui_acceptance`, DPI 100%/150%.
5. Quyết định LICENSE và tag các bản v0.5.0/v0.6.0/v0.7.x.

## Quy tắc đang giữ

- Không tự push (Kite tự push); không đụng `main` trực tiếp.
- AI chỉ đề xuất kế hoạch JSON; thực thi chỉ sau preview + approval token;
  dữ liệu hàng của người dùng không vào prompt/internet; Python 100% stdlib,
  không thêm dependency; Rust không bao giờ cấp/kiểm tra token.
- Việc thuộc Windows/Excel thật ghi rõ CHƯA KIỂM CHỨNG cho đến khi có log.
- `config.json` chứa khóa DPAPI thật, đã gitignore — không đọc/in/commit.

---

## Ghi nhận nhánh cục bộ Windows — port song song `rust-app/` (Chu kỳ 11, 2026-11-26)
- Lượt 2026-11-26: bộ Windows chạy **28/28 suite, 0 lỗi, 621,3 giây**; GUI và benchmark được bỏ qua theo phạm vi lượt chạy.
- Python vẫn là bản chuẩn; crate Rust song song trong `rust-app/` có core domain, đọc/preflight CSV/XLSX và CLI `inspect`; launcher/hành vi Python chưa đổi.
- Rust toolchain 1.100.0 cùng crates tối thiểu đã cài theo chấp thuận. `cargo test --offline`: 24 test đạt; `cargo check --offline` và `cargo fmt -- --check`: đạt ở lát cắt hiện tại.
- Rust CLI đã đọc 9/9 workbook `examples/real_like/`, tự dò header banner và giữ mã text có số 0 đầu. Chưa có golden so sánh mọi cell Python ↔ Rust.
- PrivacyGuard Rust khớp chính xác 212/212 prompt synthetic Python; CHƯA nối vào AI vì provider chưa port.
- Rust đã port PrivacyGuard (212/212), sanitize proposal, snapshot digest/approval token, verify preview/execute xuất CSV+JSON, và phần chuẩn bị kết quả + preview/token cho clean/filter. Preview clean/filter khớp golden Python; E2E verify mẫu 80 dòng khớp, 0 lệch.
- Port Rust CHƯA đạt parity: clean/filter chỉ chuẩn bị dữ liệu/preview, chưa ghi XLSX; còn GUI, AI providers/DPAPI, lookup/summary, Excel bridge, XLSX/PDF, batch, dashboard và launcher. Không dùng thay app Python.

## Trạng thái port Rust (2026-11-26)
- Đang ở Pha 2 của Chu kỳ 11. Chi tiết/cổng nghiệm thu: `cycles/CYCLE-11.md`.
- Lệnh nhanh: `& "$env:USERPROFILE\.cargo\bin\cargo.exe" test --manifest-path rust-app\Cargo.toml --offline`.
- CLI mẫu: `rust-app\target\debug\excel-local-lazy.exe inspect examples\real_like\bang_luong.xlsx --header-row auto --auto-heal`.
- Bước kế: nối clean/filter vào writer XLSX theo template và preservation gốc; golden kiểm file kết quả. Sau đó port lookup/summary và mở rộng golden inspect/snapshot toàn corpus.
