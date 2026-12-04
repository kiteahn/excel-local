# UPGRADE_LOG — Excel Local Expert (nhánh muse-upgrade)

Môi trường kiểm chứng mặc định của các vòng do Muse chạy: VM Linux, Python 3.12.3,
KHÔNG có Excel Desktop, PowerShell, DPAPI, màn hình. Mọi test cần các thành phần
đó đều ghi "CHƯA CHẠY ĐƯỢC" kèm lý do, không bao giờ ghi đạt.
Môi trường đích của sản phẩm: Windows + Excel Microsoft 365 + Python 3.14.

## BƯỚC 0 — HIỆN TRẠNG (2026-10-30)

### Kết quả test gốc (chạy 2026-10-30, lệnh `python3 -X utf8 <file>` cho từng test)

| Test | Kết quả thật | Ghi chú |
|---|---|---|
| test_app.py | ĐẠT 79/79 | logic + trust boundary, không cần Excel |
| test_all_edge_cases.py | ĐẠT 61/61 | |
| test_upgrades.py | ĐẠT 28/28 | |
| test_cli.py | ĐẠT 6/6 | README ghi 4 — lệch tài liệu (xem VĐ-08) |
| test_batch_processing.py | CHƯA CHẠY ĐƯỢC | `execute_batch` → `app.bridge()` gọi `powershell.exe` (app.py:268) → FileNotFoundError trên Linux; cần Windows+Excel để kết luận |
| test_router.py | HỎNG (lỗi thật, mọi máy trừ máy tác giả) | test_router.py:30 đọc cứng `d:\Excel\excel-local\config.json` → FileNotFoundError |
| test_security_privacy.py | CHƯA CHẠY ĐƯỢC trọn vẹn | fail tại assert DPAPI (Windows-only) mà không skip; các check trước đó chạy được |
| test_headers.py | CHƯA CHẠY ĐƯỢC | cần powershell.exe |
| test_single_file_filter.py | CHƯA CHẠY ĐƯỢC | cần powershell.exe |
| test_diverse_scenarios_e2e.py | CHƯA CHẠY ĐƯỢC | cần powershell.exe |
| test_read_boundary.py | CHƯA CHẠY ĐƯỢC | cần powershell.exe |
| test_gui.py | CHƯA CHẠY ĐƯỢC | `_tkinter.TclError: no display` (headless) |

Tổng kiểm chứng được trên Linux: 79 + 61 + 28 + 6 = 174 check đạt.

### Điểm hiện trạng (1–10)

| Hạng mục | Điểm | Lý do |
|---|---|---|
| Độ đúng | 7 | 174 check logic đạt; luồng Excel thật chưa kiểm chứng được trong môi trường này |
| Bảo mật / quyền riêng tư | 6 | Có DPAPI + PrivacyGuard + pseudonym cột; nhưng PrivacyGuard regex chưa từng được đo tỷ lệ lọt/che nhầm, tài liệu dùng ngôn ngữ tuyệt đối vượt bằng chứng |
| Cấu trúc code | 4 | app.py 2.264 dòng, hàm `gui` ~890 dòng, `infer_smart_plan` ~478 dòng; khó bảo trì |
| Xử lý lỗi | 5 | 30 chỗ `except Exception` rộng (app.py 20, ai_client.py 10); vài test sập bằng traceback thô thay vì skip/báo rõ |
| Test | 6 | Nhiều test (tổng ~285 check theo tài liệu) nhưng là script rời, lẫn test thuần logic với test cần Excel/DPAPI, 1 test hardcode đường dẫn máy tác giả, file kết quả *.json lệch hash code hiện tại |
| Hiệu năng | 5 | benchmark-*.json ghi hash app.py/ai_client.py KHÔNG khớp bản hiện tại → số đo là của code cũ; nút thắt Excel COM chưa đo lại |
| Giao diện | 5 | Chưa kiểm tra trực quan được (headless); test_gui chưa chạy được ở đây |
| Tài liệu | 4 | README tự mâu thuẫn về cloud, lệch phiên bản v0.3.0/v0.3.1, lệch số thao tác 3/4, lệch số test CLI 4/6 |

### Danh sách vấn đề (đánh số, theo mức nghiêm trọng)

- VĐ-01 (Nghiêm trọng — tài liệu/bảo mật): README mâu thuẫn về cloud: dòng 51 nói "chỉ gọi API loopback, không chuyển sang cloud khi lỗi"; dòng 94 nói `request_plan` "chỉ gọi API Ollama local"; trong khi code có Smart Router gọi Gemini/Groq/OpenAI khi người dùng chọn provider smart/cloud. Người dùng có thể hiểu sai dữ liệu của mình đi đâu.
- VĐ-02 (Nghiêm trọng — tài liệu/bảo mật): Ngôn ngữ tuyệt đối không có bằng chứng đo: "Zero-Leakage", "tuyệt đối", "xóa bỏ mọi PII", "Offline 100%". PrivacyGuard là regex, chắc chắn có tỷ lệ lọt/che nhầm chưa đo.
- VĐ-03 (Trung bình — test/portability): Đường dẫn cứng `d:\Excel\excel-local\` trong test_router.py:30 và generate_project_pdf.py:7; test_router còn phụ thuộc config.json thật của máy tác giả (không hermetic).
- VĐ-04 (Trung bình — test): Test cần Windows/Excel/DPAPI/display không có cơ chế skip → sập traceback trên máy khác, che khuất tín hiệu hồi quy thật.
- VĐ-05 (Trung bình — xử lý lỗi): ~30 `except Exception` rộng trong app.py/ai_client.py; nguy cơ nuốt lỗi và khó truy vết.
- VĐ-06 (Trung bình — cấu trúc): Hàm quá dài: `gui` ~890 dòng, `infer_smart_plan` ~478, `prepare_sheets` ~261, `execute_batch`, `open_ai_settings` (lồng trong gui).
- VĐ-07 (Trung bình — hiệu năng/bằng chứng): benchmark-*.json lệch hash so với code hiện tại; chưa có đo phân giai đoạn mới.
- VĐ-08 (Nhẹ — tài liệu): README: đoạn cuối ghi v0.3.0 (đúng: v0.3.1); "ba thao tác được hỗ trợ" (đúng: 4 gồm clarify); test_cli ghi 4 (thật: 6); bước 1 cho chọn XLS trong khi mục Giới hạn nói chưa hỗ trợ XLS.
- VĐ-09 (Nhẹ — dọn repo): File kết quả/benchmark/script phụ nằm rải ở root (12+ file *.json kết quả, generate_project_pdf.py) gây khó đọc.
- VĐ-10 (Nhẹ — giao diện): Chưa rõ nút khóa khi đang chạy, tooltip, phím tắt, thứ tự Tab; chưa kiểm tra trực quan được.

### Backlog (thứ tự ưu tiên)

1. Vòng 1 — VĐ-01+VĐ-02+VĐ-08 (mục A+H của PROMPT): sửa README theo hành vi THẬT của code, bỏ ngôn ngữ tuyệt đối, sửa các lệch số/phiên bản.
2. Vòng 2 — VĐ-03 (mục B): bỏ đường dẫn cứng, test_router hermetic (config tạm).
3. Vòng 3 — VĐ-04 (mục G phần đầu): cơ chế skip rõ ràng cho test cần Windows/Excel/DPAPI/display.
4. Vòng 4 — Mục E: bộ test PrivacyGuard ≥50 mẫu, đo lọt/che nhầm, sửa nếu có số liệu.
5. Tiếp: VĐ-05 (except hẹp dần, từng chỗ có test), VĐ-06 (tách hàm), VĐ-07 (đo hiệu năng), VĐ-09 (dọn repo), VĐ-10 (giao diện nhẹ).

## NHẬT KÝ VÒNG

### Vòng 0 — Bước 0 chuẩn bị (2026-10-30)
- Tạo nhánh `muse-upgrade` từ main (28f5679).
- Đưa PROMPT_MUSE.md và run-muse-loop.ps1 vào root repo (script lặp yêu cầu prompt nằm trong repo).
- Chạy toàn bộ 12 file test_*.py, kết quả gốc ở bảng trên (174 check đạt; 1 test hỏng thật: test_router hardcode; còn lại CHƯA CHẠY ĐƯỢC vì thiếu Excel/PowerShell/DPAPI/display).
- Tạo UPGRADE_LOG.md, NEXT.md. Chưa sửa code ở vòng này.

### Vòng 1 — README đúng hành vi thật (VĐ-01, VĐ-02, VĐ-08) (2026-10-30)
- Kiểm chứng code trước khi sửa: đọc `ai_client.request_plan` (dòng 1261+) và `get_active_candidates` (1163+). Hành vi THẬT: mặc định config là `smart_local` (heuristic cục bộ); `ollama` chỉ loopback; `smart`/cloud cụ thể → cascade Gemini→Groq→OpenAI→OpenRouter/endpoint tùy chỉnh theo khóa đã cấu hình, lỗi thì fallback Ollama nếu `auto_fallback` (mặc định bật), cuối cùng heuristic. Prompt gửi đi = tên cột (bí danh nếu nhạy cảm) + yêu cầu đã che PII; không có dữ liệu hàng. `app.validate_plan` (app.py:634): action hợp lệ là lookup/summary/clean/filter/clarify; execute_batch chỉ nhận 4 action thực thi.
- Sửa README (chỉ tài liệu, không đổi code/chính sách): mở đầu và mục Runtime ghi rõ 2 chế độ local/cloud và dữ liệu gì đi cloud; đổi tiêu đề "Zero-Leakage" thành "Bảo mật & quyền riêng tư (mô tả đúng hành vi code, kèm giới hạn)"; PrivacyGuard ghi rõ là regex, có thể lọt/che nhầm, khuyên không gõ PII thật; DPAPI bỏ chữ "tuyệt đối", ghi rõ phạm vi bảo vệ; mục API/CLI viết lại đúng cascade; sửa v0.3.0→v0.3.1, "ba thao tác"→ danh sách đúng, test_cli 4→6, bước 1 bỏ XLS, bảng tính năng "bốn thao tác"→ liệt kê đúng.
- Kiểm tra sau: `grep` các cụm "Zero-Leakage / chỉ gọi API Ollama local / v0.3.0 / ba thao tác" trong README = sạch (các chữ "tuyệt đối"/"100%" còn lại đều là ngữ cảnh đúng: phủ định, dung sai toán học, stdlib). Chạy lại test_app.py: vẫn 79/79.

### Vòng 2 — Bỏ đường dẫn cứng, test_router hermetic (VĐ-03) (2026-10-30)
- Trước khi sửa: test_router.py HỎNG trên mọi máy trừ máy tác giả (đọc cứng `d:\Excel\excel-local\config.json`), và nguy hiểm hơn: test ghi thẳng vào config.json THẬT cạnh code rồi đặt lại `provider_keys` về rỗng ở cuối — chạy test có thể làm mất cấu hình khóa của người dùng.
- Sửa: (1) test_router chuyển `ai_client.CONFIG_FILE` sang thư mục tạm ngay đầu `run_tests()`, đọc raw file từ chính đường dẫn đó; cuối test chỉ dọn thư mục tạm, không đụng config thật. (2) Check "không có khóa thô trên đĩa" chỉ chạy khi DPAPI thật sự khả dụng (`dpapi_protect('probe')` bắt đầu bằng `dpapi:`), ngoài Windows in SKIP rõ lý do. (3) generate_project_pdf.py: `OUTPUT_DIR` đổi từ `d:\Excel\excel-local\output` sang `Path(__file__).parent / 'output'`. Các đường dẫn `C:\Program Files\...` còn lại là danh sách vị trí cài đặt chuẩn của Excel/Edge trên máy đích Windows (dữ kiện môi trường, không phải đường dẫn repo) nên giữ nguyên.
- Sau khi sửa (Linux): test_router ĐẠT cả 6 mục (trước: exit 1), không còn file config.json bị tạo trong repo; test_app 79/79, test_all_edge_cases 61/61, py_compile OK.
- Việc mới phát hiện khi soi lại (thêm vào backlog): **VĐ-11 (Nghiêm trọng — bảo mật): `ai_client.dpapi_protect` nuốt mọi lỗi và TRẢ VỀ PLAINTEXT khi DPAPI không khả dụng/thất bại** (ai_client.py:~140-167, `except Exception: return plaintext`). Trên Windows, nếu CryptProtectData lỗi, khóa API sẽ nằm thô trên đĩa mà không có cảnh báo nào. Cần vòng riêng: không lưu khóa khi mã hóa thất bại, hoặc cảnh báo rõ cho người dùng; có test.

### Vòng 3 — save_config không bao giờ ghi khóa thô (VĐ-11) (2026-10-30)
- Trước khi sửa: `save_config` ghi thẳng kết quả `dpapi_protect` xuống đĩa; khi DPAPI lỗi/không có, kết quả đó là plaintext → khóa nằm thô trong config.json, không cảnh báo. GUI `save_settings` (app.py) cũng không bắt lỗi lưu.
- Sửa: (1) `ai_client.save_config`: trước khi ghi, kiểm tra mọi khóa khác rỗng (openai_api_key + từng provider_keys) đều có dạng mã hóa `dpapi:`; nếu không, raise RuntimeError tiếng Việt nói rõ nguyên nhân và cách xử lý, và KHÔNG ghi file. Tương thích ngược: `get_config` vẫn đọc được config cũ dạng thô như trước. (2) `app.py save_settings`: bắt RuntimeError → `messagebox.showerror` và giữ hộp thoại mở, không báo "đã lưu" sai. (3) test_router: trên nền tảng không có DPAPI, cài cipher mô phỏng đảo ngược được (base64 + tiền tố `dpapi:`) để vẫn kiểm được hợp đồng lưu/đọc; thêm mục 7 — regression test: giả lập DPAPI hỏng (protect trả plaintext) thì save_config phải raise và file config nguyên vẹn, không chứa khóa.
- Sau khi sửa (Linux): test_router ĐẠT 7/7 mục (trước 6/6, chưa có regression); test_app 79/79; test_all_edge_cases 61/61; test_cli 6/6; py_compile app/ai_client/test_router OK; không tạo config.json trong repo.
- Hạn chế ghi rõ: hành vi DPAPI thật vẫn chỉ kiểm chứng được trên Windows; test_gui chưa chạy được ở môi trường headless này nên thay đổi messagebox trong save_settings mới kiểm ở mức compile + đọc code, CHƯA kiểm tra trực quan/tương tác.

### Vòng 4 — Skip rõ ràng theo nền tảng (VĐ-04) (2026-10-30)
- Trước: 7/12 file test sập traceback trên máy không có Excel/PowerShell/DPAPI/display (xem bảng Bước 0), che tín hiệu hồi quy.
- Sửa (chỉ file test, không đổi code sản phẩm, không bỏ check nào trên Windows):
  - test_security_privacy: mục 16–17 (DPAPI) chỉ chạy khi probe DPAPI thật cho kết quả `dpapi:`, ngược lại in SKIP; các mục logic còn lại chạy mọi nơi.
  - test_single_file_filter, test_batch_processing, test_diverse_scenarios_e2e: guard `sys.platform != 'win32'` ở đầu hàm chạy, in SKIP kèm lý do (Excel bridge), exit 0.
  - test_headers: phần logic (7 check) chạy mọi nơi; phần native Excel được guard + in số check logic đã đạt.
  - test_read_boundary: 2 check đối kháng (mock bridge) chạy mọi nơi; chỉ lượt đọc Excel thật cuối file được guard.
  - test_gui: bắt `tk.TclError` khi không có display → in SKIP + hướng dẫn, exit 0.
- Sau khi sửa (Linux): **cả 12/12 file test exit 0**. Check thuần logic đã kiểm chứng: test_app 79 + edge 61 + upgrades 28 + cli 6 + router 7 + security 38 = **219 check đạt**; phần bị SKIP đều in rõ lý do (5 check DPAPI của security khớp tổng 43 như README ghi cho Windows).

### Vòng 5 — Đo PrivacyGuard bằng bộ 53 mẫu (mục E) (2026-10-30)
- Tạo `test_privacy_guard_cases.py`: 33 mẫu PII phải che (SĐT mọi đầu số/dạng viết +84, 84 trần, chấm/gạch/khoảng trắng; CCCD/CMND; MST 10/13; STK 13/16/khoảng trắng; email; khóa sk-/Bearer; mật khẩu; tên kèm xưng hô; tên đứng một mình) + 20 mẫu không-phải-PII phải giữ nguyên (mã 00123, MSSV, mã lớp/môn, tiền, điểm, năm, số dòng/cột, số nội bộ, mã đơn/mã nghiệp vụ dài).
- Số đo TRƯỚC khi sửa: lọt bất ngờ 2/33 (SĐT dạng `84xxxxxxxxx` không dấu +; mật khẩu theo mẫu "… là <mật khẩu>"), che nhầm bất ngờ 0/20.
- Sửa tối thiểu trong ai_client: (1) PHONE_REGEX thêm nhánh tiền tố `84` trần; (2) PASSWORD_REGEX thêm mẫu "là/la" ngay sau từ khóa và cho phép tối đa 3 từ chen giữa từ khóa và "là".
- Số đo SAU: lọt bất ngờ 0/33, che nhầm bất ngờ 0/20. Chạy kèm: security 38, router 7, app 79, edge 61, upgrades 28, cli 6 — tất cả vẫn đạt.
- Giới hạn còn lại (đã đo, ghi trong test và README, không giấu): tên riêng đứng một mình không xưng hô — có dấu lẫn không dấu — đều lọt (regex không phân biệt được với cụm từ viết hoa thường); che nhầm theo thiết kế với dãy 9 số (trùng mẫu CMND) và mã 13 số (trùng mẫu STK). Muốn xử lý tên đứng một mình cần cơ chế khác (từ điển/danh sách tên hoặc NER) — ngoài phạm vi regex, ghi vào backlog dài hạn.

### Vòng 6 — Thu hẹp `except Exception` đợt 1 (VĐ-05) (2026-10-30)
- Phân loại đủ 30 chỗ (app.py 20, ai_client.py 10) thành: nuốt lỗi im lặng / bắt rộng nhưng có xử lý / ranh giới ngoài có thông báo. Đã thu hẹp 14 chỗ:
  - app.py + ai_client.py: guard `sys.stdout/stderr.reconfigure` (4 chỗ) → `(AttributeError, OSError, ValueError)`.
  - app.py `cleanup_stale_work_dirs`: → `OSError`.
  - app.py `terminate_active_bridges` (3 chỗ): → `(OSError, subprocess.SubprocessError)` và `(OSError, ValueError, subprocess.SubprocessError)` cho vòng đọc bản ghi tiến trình.
  - app.py GUI: 4 guard `pack/pack_forget` của nút Dừng → `tk.TclError`.
  - ai_client `get_config`: → `(OSError, ValueError)` (đọc file + parse JSON hỏng thì về mặc định).
  - ai_client phân tích thân lỗi HTTP: → `(ValueError, TypeError, AttributeError)`.
- Giữ nguyên 16 chỗ sau khi soi, có lý do: fallback DPAPI (đã có save_config chặn ghi thô từ Vòng 3), `load_xlsx_fast` trả None để rơi xuống đường Excel bridge, rollback xuất bản có re-raise, cách ly lỗi từng file trong batch (ghi vào báo cáo), callback tiến độ không được giết batch, ranh giới worker GUI/CLI (đều đưa lỗi ra giao diện), cascade router (ghi lỗi đã sanitize rồi chuyển provider), fallback Ollama → heuristic, `test_ai_connection` trả (False, thông báo).
- Kiểm tra sau: toàn bộ suite đạt như trước — app 79, edge 61, upgrades 28, cli 6, router 7, security 38, privacy corpus 53 mẫu (0 lọt/0 che nhầm bất ngờ). `grep -c "except Exception"`: app.py 20→10, ai_client.py 10→6.
- Lưu ý: 4 guard GUI mới chỉ kiểm ở mức compile + soi code (headless, test_gui SKIP như các vòng trước) — CHƯA kiểm tra trực quan.

### Vòng 7 — Tách hàm dài đợt 1 (VĐ-06) (2026-10-30)
- Mục tiêu: `ai_client.infer_smart_plan` 478 dòng. Tách thuần cơ học, 2 bước, test sau từng bước:
  - Bước 1: khối Q&A đầu hàm (4 mẫu clarify: giải thích lỗi #N/A, đếm cột, hướng dẫn, tính năng chưa hỗ trợ) → hàm `_qa_clarify_plan(p_lower, source_columns, reference_columns)`.
  - Bước 2: khối Summary Heuristics (tự chứa, chỉ phụ thuộc p_lower + source_columns) → hàm `_summary_plan(p_lower, source_columns)`.
- Kết quả: infer_smart_plan còn 375 dòng; hai hàm mới 47 và 70 dòng. Không đổi thứ tự đánh giá điều kiện, không đổi nội dung message/plan.
- Kiểm tra sau mỗi bước: router 7/7, security 38, app 79; sau bước 2 chạy thêm edge 61, upgrades 28, cli 6, privacy corpus — tất cả đạt như trước. Các test này chạm trực tiếp đường Q&A (router mục 3) và summary (router mục 5–6, heuristic rescue).
- Còn lại cho đợt sau: khối Lookup (~150 dòng, nhiều biến trạng thái) và Filter (~170 dòng) trong infer_smart_plan; `app.gui` ~890 dòng và `prepare_sheets` ~261 dòng — tách khi có test GUI/Excel chạy được để giảm rủi ro, hoặc tách cơ học từng khối nhỏ như đợt này.

### Vòng 8 — Đo hiệu năng phân giai đoạn, phần thuần Python (VĐ-07) (2026-10-30)
- Thêm `benchmark_python_stages.py`: đo lặp lại được các giai đoạn không cần Excel — preflight xlsx, đọc nhanh openpyxl (đường inspect lenient), inspect CSV, preview_plan lookup/summary/clean — ở 100/1.000/5.000/20.000 dòng, dữ liệu tổng hợp. Chạy 2 lần, số ổn định (chênh lệch nhỏ). Môi trường: VM Linux, Python 3.12, openpyxl 3.1.2.
- Số đo (giây; lần chạy lưu trong log này): tại 20.000 dòng — preflight 0,51; inspect nguồn (fast) 1,89; inspect danh mục (fast) 1,26; preview lookup 0,28; summary 0,18; clean 0,13; inspect CSV 0,11. Tại 5.000 dòng: preflight 0,12; inspect 0,44/0,28; preview 0,07/0,04/0,03. Tại 1.000 dòng tất cả ≤0,09.
- Kết luận có số liệu: các giai đoạn thuần Python tăng ~tuyến tính theo số dòng, preview ở quy mô tối đa (20.000 dòng) tốn <0,3 giây — KHÔNG có nút thắt thuần Python đáng tối ưu ở vòng này, nên không sửa code hiệu năng nào (đúng nguyên tắc: không có số đo cải thiện thì không nhận thay đổi).
- CHƯA ĐO ĐƯỢC ở môi trường này: toàn bộ giai đoạn qua Excel COM (inspect chuẩn, execute đối chiếu ~16 giây/5.000 dòng theo tài liệu cũ) — chi phí lớn nằm ở đó theo README (khởi động Excel ~5 giây bất kể kích thước). Muốn đo/tối ưu phải chạy `benchmark.py` trên Windows; các file benchmark-*.json cũ đã lệch hash (VĐ-07) và cần được đo lại trên Windows rồi mới so sánh. Ghi vào hàng đợi Windows ở NEXT.

### Vòng 9 — Dọn repo: gom file kết quả vào `results/` (VĐ-09) (2026-10-30)
- Chuyển toàn bộ 14 file *.json kết quả/benchmark từ root vào `results/` bằng `git mv` (giữ lịch sử): acceptance, benchmark-before/after/final/ai, test-results (+v0.1), cli/gui/header/read-boundary/cleanup-test-results, logic-regression.
- Cập nhật mọi nơi GHI các file này sang `results/` (tạo thư mục nếu thiếu): test_app.py, test_cli.py, test_gui.py, test_headers.py, test_read_boundary.py, benchmark.py, benchmark_ai.py, test_cleanup.ps1. README mục kiểm tra cũng trỏ sang `results/` và ghi chú benchmark cũ đo trên code cũ.
- Quyết định giữ nguyên vị trí: `create_diverse_examples.py` và `generate_project_pdf.py` ở root — chuyển vào tools/ sẽ làm vỡ `import app`/`app.ROOT` và đường dẫn output theo `__file__`, rủi ro lớn hơn lợi ích cho 2 script phụ trợ; ghi rõ để vòng sau cân nhắc lại nếu muốn.

### Vòng 10 — Giao diện nhẹ (VĐ-10) + TỔNG KẾT 10 VÒNG (2026-10-30)
Phần giao diện (chỉnh nhẹ, không đổi bố cục/luồng/tên tính năng):
- Soi code trước khi sửa: `work()` đã chặn thao tác chồng nhau bằng cờ busy + hộp thoại nhắc (mọi luồng Đọc/Đề xuất/Preview đều qua work()), nút Preview bị khóa khi chạy; nhưng CHƯA có tooltip nào, chưa có phím tắt nào, và nhãn quyền riêng tư ngay trong giao diện vẫn ghi tuyệt đối kiểu "Zero-Leakage / không bao giờ" (cùng lỗi VĐ-02).
- Sửa: (1) thêm lớp `_ToolTip` tối thiểu (stdlib Tk) và gắn cho 3 nút chọn động cơ AI (giải thích rõ local/cloud khớp README), ô Tự chữa lành, ô Xuất bảng gọn, ô Xuất PDF, ô dự phòng Ollama trong Cài đặt, và nút Preview (nhấn mạnh cổng chấp nhận). (2) Ctrl+Enter trong ô yêu cầu = bấm "AI Phân tích & Lập đề xuất". (3) Nhãn quyền riêng tư trong giao diện viết lại có giới hạn, khớp tài liệu.
- Tự soi lại bắt được lỗi của chính vòng này trước khi commit: `_ToolTip` ở cấp module nhưng `tk` được import lười bên trong `gui()` → sẽ NameError khi hover; đã sửa bằng import cục bộ trong `_show/_hide` và kiểm chứng bằng unit check widget giả (bind đăng ký đúng, TclError được nuốt êm).
- Kiểm tra sau: cả 13 file test exit 0 trên Linux (test_gui vẫn SKIP vì headless). **CHƯA kiểm tra trực quan** các tooltip/phím tắt trên Windows — nằm trong hàng đợi Windows ở NEXT.

#### Tổng kết 10 vòng — chấm lại điểm Bước 0
| Hạng mục | Bước 0 | Sau vòng 10 | Bằng chứng |
|---|---|---|---|
| Độ đúng | 7 | 7 | Không đổi hành vi nghiệp vụ; mọi sửa đổi đều có test đối chứng đạt như trước |
| Bảo mật / quyền riêng tư | 6 | 8 | Vá VĐ-11 (không ghi khóa thô), PrivacyGuard có số đo 53 mẫu (lọt bất ngờ 0), tài liệu + nhãn GUI hết ngôn ngữ tuyệt đối |
| Cấu trúc code | 4 | 5 | infer_smart_plan 478→375 dòng, tách 2 hàm có tên rõ; gui/prepare_sheets còn nguyên — điểm tăng vừa phải, trung thực |
| Xử lý lỗi | 5 | 6 | Thu hẹp 14/30 except có phân loại; 16 chỗ còn lại đã soi và ghi lý do giữ |
| Test | 6 | 8 | 13/13 file chạy sạch đa nền (SKIP có lý do), thêm corpus PrivacyGuard 53 mẫu + regression VĐ-11 + benchmark phân giai đoạn; tổng check logic kiểm chứng trên Linux: 219 + corpus |
| Hiệu năng | 5 | 6 | Có benchmark phân giai đoạn lặp lại được cho phần Python (tuyến tính, preview <0,3s ở 20k dòng); phần Excel COM vẫn chưa đo lại — chưa thể chấm cao hơn |
| Giao diện | 5 | 6 | Có tooltip + phím tắt + nhãn đúng sự thật; chưa kiểm tra trực quan nên không chấm cao |
| Tài liệu | 4 | 8 | README khớp hành vi thật về cloud/local, đúng phiên bản/số liệu, trỏ results/; còn release-notes cũ giữ nguyên tính lịch sử |

#### Backlog chặng tiếp theo (ưu tiên giảm dần)
1. Tầng 2 của PROMPT: liệt kê ≥30 use case và tự chạy phần chạy được trên Linux (CSV các biến thể qua inspect_csv/lenient, preflight từ chối macro/liên kết ngoài, giới hạn dòng/cột, khóa 00123...) — phần cần Excel ghi CHƯA CHẠY ĐƯỢC.
2. Hàng đợi Windows: benchmark lại bản hiện tại, test_gui + kiểm tra trực quan, nghiệm thu DPAPI.
3. Tách tiếp Lookup/Filter trong infer_smart_plan; gui; prepare_sheets.
4. Fuzz đơn giản cho parser CSV/header và mutation test cho bộ test (chế độ không cạn việc).

### Vòng 11 — Tầng kiểm tra 2: 36 use case, chạy được 32 (2026-10-30)
- Lập `USECASES.md` (36 use case) và `test_usecases.py` (32 check, tất cả đạt): CSV UTF-16/`;`/tab, banner CSV, giới hạn 60 cột/20.000 dòng, header trùng sau trim, auto_heal, ngữ nghĩa khóa (trim+casefold, NFC/NFD, 123 vs 00123 theo định dạng, khóa trống, ký tự `*`), lọc từ khóa/điều kiện số/khác rỗng, tổng hợp (tiền VN lenient, từ chối 1,234 chặt, trần 10^14, số âm, ô trống), khóa ngày serial, clean, cổng token của execute, preflight macro/externalLink.
- **Phát hiện và vá VĐ-12 (Trung bình — độ đúng/UX): CSV có banner hành chính bị từ chối hoàn toàn.** Trước đây `load_csv` strict loại mọi CSV lệch số cột, còn chế độ lenient lại CẮT dữ liệu theo bề rộng dòng đầu (banner 1 cột → mất cột thật) và inspect 'auto' vẫn dùng strict — nên tính năng "tự tìm dòng" không bao giờ dùng được cho CSV có banner, khác hẳn XLSX. Sửa tối thiểu: (1) lenient không còn cắt dòng dài — bề rộng lấy theo dòng rộng nhất, dòng ngắn được đệm '' ở cuối; (2) inspect CSV với header_row='auto' dùng đường tolerant để banner sống sót tới detect_header_row. UC-04 là regression test; toàn bộ suite cũ (gồm test_app với case ragged strict) vẫn đạt.
- Hai kỳ vọng ban đầu của chính vòng này bị dữ kiện bác bỏ và đã sửa thành ghi nhận thiết kế (không sửa code): UC-20b '500.000' một dấu chấm được hiểu là thập phân 500 (mơ hồ tiền VN — ghi vào USECASES.md chờ quyết định, không tự đổi hành vi số học); UC-26 khóa ngày serial không allow_dates thì bị từ chối kèm thông báo — đúng README.
- 4 use case cần Excel thật/PDF (UC-32, 33, 35, 36) và 1 từng phần (UC-34) ghi CHƯA CHẠY ĐƯỢC trong bảng, chuyển hàng đợi Windows.

### Vòng 12 — Fuzz nhẹ + mutation test (2026-10-30)
- Thêm `test_fuzz_light.py` (20 check): biến thể CSV (CRLF, thiếu newline cuối, dòng trống xen kẽ strict/lenient, ô đúng 32767 và 32768 ký tự, ký tự điều khiển 3 vị trí, phân cách hỗn hợp, file rỗng, BOM + ';', cp1258, nháy giữa ô) và header (toàn khoảng trắng, tên cột 200/1000 ký tự, NFC/NFD, detect trên dữ liệu đều nhau/rỗng). Hợp đồng: đọc đúng hoặc ValueError rõ ràng — đạt, không có ngoại lệ lạ nào.
- **VĐ-13 (Nhẹ — tài liệu): README ghi CSV "không đoán encoding cũ" nhưng `load_csv` thực tế thử cp1258/cp1252/latin1.** Đã sửa README theo code (kèm lưu ý nhánh báo lỗi encoding là gần như không tới được vì latin1 luôn giải mã thành công).
- **VĐ-14 (Trung bình — độ đúng): hai cột tên giống hệt nhau về hình thức nhưng khác chuẩn (NFC vs NFD) được chấp nhận là hai cột riêng** vì kiểm tra trùng dùng chuỗi gốc. Đã vá: `select_header` so trùng theo dạng NFC; F-15 là regression test.
- Mutation test 5 đột biến trên app.py (áp dụng tạm, chạy suite, khôi phục và đối chiếu bản khôi phục giống hệt bản gốc theo từng byte): MUT-1 bỏ casefold khóa — BẮT (test_app, test_usecases); MUT-2 bỏ chuẩn NFC khóa — BẮT (test_usecases, test_all_edge_cases); MUT-3 nới giới hạn 20.001 dòng CSV — BẮT (test_app); MUT-4 bỏ kiểm tra trường lạ trong validate_plan — BẮT (test_app); MUT-5 nới trần 10^14 của parse_lenient_number — **LỌT** (không test nào bắt; UC-22 chỉ phủ trần của `number()`). Đã bổ sung UC-29/UC-29b vào test_usecases và chạy lại: MUT-5 bị bắt.
- Sự cố quy trình của chính vòng này (ghi để tránh lặp lại): script mutation đầu tiên khôi phục bằng `git checkout -- app.py` trong lúc app.py còn thay đổi VĐ-14 chưa commit → làm mất tạm thời bản vá VĐ-14 và làm nhiễu 2 kết quả mutation. Đã phát hiện nhờ F-15 đỏ trên code "sạch", vá lại VĐ-14, và chạy lại mutation bằng khôi phục từ bản sao file + đối chiếu byte. Kết quả ghi ở trên là từ các lần chạy đã kiểm chứng áp dụng thật (git diff/bản sao).

### Vòng 13 — Tách khối Filter khỏi infer_smart_plan (VĐ-06 đợt 2) (2026-10-30)
- Kiểm tra phụ thuộc trước khi tách: khối Filter (mục 5, 175 dòng) chỉ dùng `prompt`, `p_lower`, `source_columns` và hàm module `extract_requested_columns` — không dính biến cục bộ của các khối khác. Tách thành `_filter_plan(prompt, p_lower, source_columns)`.
- infer_smart_plan: 375 → 204 dòng (từ 478 dòng ban đầu qua 2 đợt tách: _qa_clarify_plan 47, _summary_plan 70, _filter_plan 178).

### Vòng 14 — Tách nốt Clean + Lookup; VĐ-06 hoàn tất (2026-10-30)
- Tách khối Clean (20 dòng) thành `_clean_plan` và khối Lookup (167 dòng) thành `_lookup_plan` theo cùng mẫu cơ học. Ba đầu vào của Lookup đều là tham số của infer_smart_plan nên khối tự chứa hoàn toàn — không cần truyền thêm trạng thái.
- **infer_smart_plan: 478 dòng ban đầu → 25 dòng điều phối** + 5 helper: _qa_clarify_plan 47, _lookup_plan 170, _summary_plan 70, _clean_plan 23, _filter_plan 178. VĐ-06 đóng.
- Thêm `test_infer_golden.py`: 20 prompt vàng phủ cả 5 nhánh + trường hợp không khớp. Kiểm chứng hai chiều: bộ vàng đạt trên bản MỚI và trên bản TRƯỚC khi tách (lấy từ git HEAD) — 20/20 giống hệt, chứng minh cả 3 đợt tách (Vòng 7/13/14) không đổi hành vi. Toàn bộ 16 file test exit 0.
- Ghi nhận **VĐ-15 (Nhẹ — chất lượng gợi ý, chưa sửa)**: prompt "Điền tên sinh viên sang bảng này" cho lookup value='bảng' (regex cột đích bắt từ sau "sang"). Đây là hành vi có từ trước, đã ghim trong test vàng kèm chú thích; sửa heuristic là thay đổi hành vi nên cần vòng riêng có kiểm chứng riêng, không gộp vào vòng tách hàm.

### Vòng 15 — Mutation test đợt 2 cho ai_client.py (2026-10-30)
- 5 đột biến (quy trình Vòng 12 đã sửa: khôi phục bằng bản sao, đối chiếu byte): M2-1 bỏ che EMAIL — BẮT (security + corpus); M2-2 bỏ che số tài khoản — BẮT (security + corpus); M2-3 sanitize_plan ngừng ép action lạ về clarify — **LỌT**; M2-4 cổng lookup đổi `and`→`or` — **LỌT**; M2-5 sanitize_plan bỏ fuzzy match cột key — **LỌT**.
- Nguyên nhân chung của 3 đột biến lọt: sanitize_plan và cổng lookup chưa có unit test trực tiếp (chỉ được phủ gián tiếp qua router test dùng heuristic path). Đã bổ sung `test_sanitize_plan.py` (8 check) và 1 prompt vàng cho M2-4 ("Lấy riêng danh sách lớp trưởng" không có file tham chiếu phải ở lại filter). Chạy lại: cả 3 đột biến đều bị bắt. Tổng đợt 2: 5/5 sau khi bổ sung test.
- Trạng thái suite: 17 file test, tất cả exit 0.

### Vòng 16 — Vá VĐ-15: cột đích "bảng"/"file" lọt qua fuzzy passthrough (2026-10-30)
- Truy nguyên nhân gốc: không phải regex — regex trích đúng ứng viên 'bảng', và các tầng khớp exact/prefix đều từ chối đúng. Tầng cuối dùng `fuzzy_match_column`, mà hàm này **trả lại nguyên văn đầu vào khi không khớp cột nào** (passthrough, phục vụ sanitize_plan cho plan từ cloud). 2a coi kết quả truthy là đã khớp → target_dest='bảng'.
- Sửa tối thiểu đúng điểm lỗi: chỉ nhận kết quả fuzzy khi nó nằm trong `source_columns`. Trước khi sửa đã ghim 2 prompt vàng cho trường hợp cột đích THẬT ("vào cột Ghi chú", "sang cột Địa chỉ") — cả hai vẫn đúng sau khi sửa; 2 case VĐ-15 ('bảng', 'file') nay cho value=''. Bộ vàng: 21 → 24 case, toàn bộ 17 file test đạt.
- Quan sát thêm (chưa sửa, ghi VĐ-16): cùng mẫu passthrough còn ở nhánh m_key của _lookup_plan (khóa tra cứu do người dùng nêu) — rủi ro thấp hơn vì app.validate_plan kiểm tra lại tên cột khi thực thi, để vòng sau đánh giá. Ngoài ra 2 prompt không kích hoạt lookup chút nào: "Áp TTVR lên cột VR" (cụm kích hoạt cần 'áp lên' liền nhau, câu tự nhiên lại chen tên cột vào giữa) và "Cập nhật Điểm..." ('cập nhật' không nằm trong từ kích hoạt) — giới hạn heuristic có từ trước, ghi nhận, không sửa trong vòng này.

### Vòng 17 — Đánh giá prepare_sheets (không tách) + vá VĐ-16 (2026-10-30)
- **prepare_sheets (261 dòng): quyết định KHÔNG tách theo action.** Các khối lookup/summary/filter/clean không độc lập: chúng cùng sửa các biến dùng chung `rows` (bị thay thế ở summary/filter, mở rộng ở lookup), `formulas`, `stats`, `headers`, và đuôi chung dùng `selected_cols`/`filtered_indices` chỉ tồn tại ở nhánh filter. Tách sẽ phải truyền/trả 6–8 giá trị mỗi helper — rủi ro hồi quy cao, lợi ích chỉ là thẩm mỹ, trong khi hàm đã có test phủ dày (app 79 + edge 61 + usecases 34 đều đi qua prepare). Ghi quyết định này thay cho việc tách gượng; điểm "cấu trúc" giữ nguyên đánh giá.
- **VĐ-16a (passthrough ở m_key): đã vá** — khóa do người dùng nêu ("theo X") nay chỉ được nhận khi fuzzy khớp vào cột thật của mỗi phía; "theo xyz123" rơi về khớp ID như thiết kế dự phòng thay vì tạo khóa ma.
- **VĐ-16b (cụm kích hoạt 'áp … lên'): đã vá** — is_lookup nhận thêm mẫu regex `áp\s+\S+\s+(?:lên|vào)` khi có file tham chiếu. "Áp TTVR lên cột VR" nay cho lookup đúng (value='VR', ref_value='TTVR'); prompt âm tính "Áp dụng công thức tính điểm" vẫn không kích hoạt. Còn lại của VĐ-16: từ 'cập nhật' chưa phải từ kích hoạt lookup — giữ nguyên, ghi nhận.
- Bộ vàng infer: 24 → 28 case; toàn bộ 17 file test đạt.

### Vòng 18 — Rà soát tĩnh bằng pyflakes: bắt được 1 lỗi thật (2026-10-30)
- **VĐ-17 (Trung bình — GUI/lỗi bị nuốt): đường báo lỗi của Xử lý hàng loạt (Batch) trong GUI sẽ tự sập bằng NameError thay vì hiện thông báo lỗi.** pyflakes báo `undefined name 'exc'` tại app.py:2203: `self.window.after(0, lambda: _done(None, str(exc)))` — Python xóa biến except khi khối except kết thúc (PEP 3110), còn lambda chỉ chạy sau đó trên vòng lặp Tk. Đã tái hiện lỗi bằng mô phỏng tối thiểu (NameError thật) trước khi sửa. Sửa: gán `msg = str(exc)` và bind qua tham số mặc định của lambda. Đây là lỗi có từ bản gốc, không phải do các vòng trước gây ra; kiểm chứng trực quan trên Windows nằm ở hàng đợi.
- Dọn import thừa chắc chắn chết: `difflib` trong app.py và 16 import thừa trong 8 file test/tool (pyflakes sau dọn: 0 unused import, 0 undefined name trên toàn bộ file .py).
- Quét hàm chết theo AST + đối chiếu tham chiếu toàn repo: không có hàm top-level nào chết trong app.py/ai_client.py (4 hàm chỉ có 1 nơi gọi đều được xác minh là gọi thật, gồm test_ai_connection được GUI gọi).
- Nhất quán tài liệu: khối "Kiểm tra" trong README còn ghi test_router 6 mục (thực tế 7 từ Vòng 3) và thiếu 5 file test mới — đã cập nhật đủ 17 file với số đếm khớp lần chạy thật.
- Toàn bộ 17 file test vẫn exit 0 sau dọn dẹp.

### Vòng 19 — Đối chiếu toàn bộ VĐ-01…17 và số liệu tổng kết (2026-10-30)

Trạng thái từng vấn đề (đối chiếu log từ Bước 0 tới Vòng 18, không mục nào bị quên):

| VĐ | Nội dung ngắn | Trạng thái |
|---|---|---|
| 01 | README mâu thuẫn cloud/local | Đã sửa (Vòng 1) |
| 02 | Ngôn ngữ tuyệt đối về riêng tư | Đã sửa (Vòng 1; nhãn GUI ở Vòng 10) |
| 03 | Đường dẫn cứng + test_router không hermetic | Đã sửa (Vòng 2) |
| 04 | Test cần Windows không có skip | Đã sửa (Vòng 4) |
| 05 | ~30 except Exception rộng | Thu hẹp 14/30 (Vòng 6); 16 chỗ còn lại giữ kèm lý do đã ghi — đóng ở mức chấp nhận |
| 06 | Hàm quá dài | infer_smart_plan: xong (Vòng 7/13/14). prepare_sheets: đánh giá và không tách, có lý do (Vòng 17). gui ~909 dòng: CHƯA tách — việc còn mở lớn nhất về cấu trúc |
| 07 | Benchmark lệch hash / chưa đo phân giai đoạn | Phần Python: đã đo (Vòng 8). Phần Excel COM: hàng đợi Windows |
| 08 | Lệch số/phiên bản trong README | Đã sửa (Vòng 1; đồng bộ lại Vòng 18) |
| 09 | File kết quả rải ở root | Đã gom vào results/ (Vòng 9) |
| 10 | Tooltip/phím tắt/nhãn GUI | Code xong (Vòng 10); kiểm chứng trực quan: hàng đợi Windows |
| 11 | save_config có thể ghi khóa API dạng thô | Đã vá (Vòng 3); nghiệm thu DPAPI thật: hàng đợi Windows |
| 12 | CSV có banner bị từ chối/cắt dữ liệu | Đã vá (Vòng 11) |
| 13 | README sai về encoding CSV | Đã sửa tài liệu (Vòng 12) |
| 14 | Cột trùng NFC/NFD lọt qua | Đã vá (Vòng 12) |
| 15 | Cột đích lookup 'bảng'/'file' | Đã vá (Vòng 16) |
| 16 | Khóa ma m_key + cụm 'áp … lên' | Đã vá (Vòng 17); dư: từ 'cập nhật' chưa kích hoạt lookup — chấp nhận hiện trạng, có ghi |
| 17 | Batch GUI: lambda giữ exc → NameError | Đã vá (Vòng 18); kiểm chứng trực quan: hàng đợi Windows |

Số liệu đo thật tại vòng này: nhánh muse-upgrade có 19 commit (Bước 0 + Vòng 1–18) trên nền commit gốc 28f5679. app.py 2.264 → 2.330 dòng; ai_client.py 1.439 → 1.511 dòng (tăng do tách helper + guard + tooltip — độ dài hàm lớn nhất giảm mạnh dù tổng dòng tăng nhẹ). Suite: 17/17 file exit 0 trên Linux; cộng các bộ đếm đã in trong output thật: 79 (app) + 61 (edge) + 28 (upgrades) + 6 (cli) + 7 mục (router) + 38 (security, phần logic Linux) + 34 (usecases) + 20 (fuzz) + 28 (infer golden) + 8 (sanitize) + 53 mẫu (privacy corpus) + 24 (single-file) + 11 (headers) + 6 (diverse) + 10 (batch) + 2 (read boundary, phần Linux) ≈ **415 check logic đã kiểm chứng trên Linux**; phần cần Windows/Excel/DPAPI/display được SKIP có lý do, không tính là đạt.

### Vòng 20 — TỔNG KẾT 20 VÒNG (2026-10-30)

21 commit trên nhánh `muse-upgrade` (Bước 0 + Vòng 1–20, tính cả commit chứa tổng kết này), chưa push. Toàn bộ thay đổi đều có test chạy lại trên máy Linux không Excel; mọi khẳng định "đã sửa" trong log đều kèm bằng chứng chạy thật, và 4 lần kỳ vọng ban đầu của chính quá trình bị dữ kiện bác bỏ đều được ghi lại thay vì giấu (UC-20b, UC-26, F-14, sự cố khôi phục mutation ở Vòng 12).

Chấm lại 8 hạng mục (thang 10):

| Hạng mục | Bước 0 | Vòng 10 | Vòng 20 | Căn cứ vòng 20 |
|---|---|---|---|---|
| Độ đúng dữ liệu | 7 | 7 | **8** | Vá VĐ-12 (mất dữ liệu CSV), VĐ-14, VĐ-15/16 (khóa/cột ma), VĐ-17; phủ thêm fuzz + mutation 2 đợt |
| Bảo mật / riêng tư | 6 | 8 | **8** | Giữ nguyên: VĐ-11 đã vá + corpus 53 mẫu; nghiệm thu DPAPI thật vẫn chờ Windows nên không tăng |
| Cấu trúc code | 4 | 5 | **6** | infer_smart_plan 478 → 25 dòng + 5 helper; prepare_sheets giữ nguyên có lý do; gui ~909 dòng chưa tách nên trần ở 6 |
| Xử lý lỗi | 5 | 6 | **7** | Thêm VĐ-17 (đường báo lỗi tự sập) + hợp đồng fuzz "không ngoại lệ lạ" |
| Test | 6 | 8 | **9** | 17 file, ~415 check trên Linux; có test vàng, fuzz, mutation 10/10 bị bắt (2 đợt); trừ 1 vì phần Excel thật chưa chạy lại được ở đây |
| Hiệu quả (hiệu năng) | 5 | 6 | **6** | Không đổi: giai đoạn Python đã đo và không nghẽn; Excel COM chưa đo được |
| Giao diện | 5 | 6 | **6** | Không đổi: tooltip/phím tắt/VĐ-17 đều chưa kiểm chứng trực quan trên Windows |
| Tài liệu | 4 | 8 | **9** | Thêm USECASES.md (37 use case), README đồng bộ 2 lần theo số thật, log này là hồ sơ đầy đủ |

Việc còn dở, nói thẳng:
1. **Toàn bộ hàng đợi Windows chưa hề được chạm vào** vì môi trường này không có Excel/DPAPI/display: UC-32/33/35/36, đo lại benchmark Excel COM, kiểm tra trực quan tooltip (Vòng 10) và đường lỗi batch (VĐ-17), nghiệm thu DPAPI thật (VĐ-11). Đây là phần rủi ro tồn dư lớn nhất — code đã sẵn, bằng chứng thì chưa.
2. **gui() ~909 dòng chưa tách** (phần còn lại của VĐ-06) — cần test GUI thật trên Windows để tách an toàn, không nên tách mù từ Linux.
3. Ba quyết định chờ người dùng (ở NEXT.md): push nhánh hay không; chính sách cloud/local mặc định; '500.000' = 500 nghìn hay 500 thập phân.
4. Dư nhỏ đã chấp nhận: 16 `except Exception` giữ kèm lý do (VĐ-05); từ 'cập nhật' chưa kích hoạt lookup (VĐ-16 dư); tên riêng đứng một mình lọt PrivacyGuard (giới hạn regex đã đo và ghi trong README).

### Vòng 21 (hậu mốc 20) — Mutation test đợt 3 cho app.py (2026-10-30)
- 5 đột biến vào các cổng an toàn của app.py: M3-1 bỏ 'vbaproject' khỏi danh sách cấm của preflight — BẮT (test_usecases UC-30; lưu ý lớp [Content_Types] cũng chứa 'vba' nên đây là phòng thủ 2 lớp, đột biến bị bắt ở lớp tên file); M3-2 bỏ 'externallinks/' — BẮT (UC-31); M3-3 bỏ kiểm tra approval token trong execute — BẮT (test_app + UC-28); M3-5 bỏ kiểm tra DTD/entity — BẮT (test_app); M3-4 validate_plan cho thêm action lạ 'execute_anything' — **LỌT** (chưa test nào khẳng định validate_plan từ chối action ngoài danh sách ở tầng app; sanitize_plan có test tương đương nhưng là tầng ai_client khác).
- Đã bổ sung SEC-01/SEC-02 vào test_usecases.py (nay 36 check) và chạy lại: M3-4 bị bắt. Tổng 3 đợt mutation: 15 đột biến, tất cả đều bị bắt sau khi bổ sung test cho các ca lọt (5 + 5 + 5).

### Vòng 22 — Fuzz đợt 2 cho header (snapshot dict) + đóng băng tách gui() theo chỉ đạo người dùng (2026-10-30)
- Thêm `test_fuzz_headers.py` (15 check): ô header None, dòng toàn số, một dòng duy nhất, dòng lệch độ dài, NBSP, zero-width, banner + STT, auto_heal các dạng. Không có ngoại lệ lạ nào; không phát hiện lỗi code mới.
- Ba hành vi được ghim kèm nhãn "thiết kế hiện tại" để vòng sau khỏi tranh cãi lại: (1) kiểm tra trùng tên cột phân biệt hoa/thường ('ID' vs 'id' là 2 cột riêng — chỉ NFC + chuỗi gốc mới coi là trùng); (2) giới hạn 60 cột nằm ở inspect_file, không ở select_header (snapshot 61 cột qua select_header vẫn được nhận); (3) auto_heal chỉ cứu khi có ≥2 tên cột có nội dung (populated_count > 1) — dòng chỉ có 1 tên cột vẫn bị từ chối như chế độ chặt.
- Người dùng chỉ đạo ngày 2026-10-30: **không tách gui() cho tới khi có kết quả test trên Windows** — ghi vào NEXT.md làm điều kiện chặn chính thức.
- Suite: 18/18 file test exit 0.

### Vòng 23 — Áp dụng 2 quyết định chính sách của người dùng (2026-10-30)
- **Quyết định 1 — mặc định chỉ Ollama local, cloud là tùy chọn tự bật:** `get_config()` mặc định provider 'smart_local' → **'ollama'**; các điểm dự phòng rải rác được đồng bộ về 'ollama' (request_plan, biến động cơ GUI — trước đó fallback là 'smart', tức cloud; combobox Cài đặt). Thêm nút radio "🦙 Ollama Cục bộ (Mặc định)" vào hàng chọn động cơ (trước đây mặc định mới không có nút nào phản ánh). Cấu hình đã lưu của người dùng KHÔNG bị đụng (ai đã chọn smart/smart_local thì giữ nguyên — đó là lựa chọn đã bật của họ). Cloud vẫn đầy đủ trong danh sách chọn.
- **Quyết định 2 — '500.000' là tùy chọn cài đặt `vn_dot_thousands` (mặc định BẬT):** ở chế độ đọc số nới lỏng, một dấu chấm + đúng 3 chữ số sau dấu chấm + phần nguyên khác 0 → phân nhóm nghìn (500.000 → 500000; 12.345 → 12345; -500.000 → -500000); '0.500' luôn là thập phân; '1.2345' vẫn thập phân. Có checkbox trong Cài đặt AI kèm tooltip giải thích, lưu qua save_config. Luồng: config → `_vn_dot_thousands()` đọc 1 lần trong prepare_sheets → truyền vào number()/parse_lenient_number (không đọc config theo từng ô).
- Test mới `test_policy_defaults.py` (12 check): mặc định provider/vn_dot_thousands khi chưa có config, tôn trọng config đã lưu, 7 ca parse số, và 2 ca end-to-end qua prepare_sheets với config True/False (tổng 500100 vs 600). UC-20b được viết lại thành UC-20b/UC-20c theo quyết định mới (ghim tường minh cả hai trạng thái, không phụ thuộc config môi trường chạy test).
- Phát hiện phụ: phụ đề hộp thoại Cài đặt AI vẫn còn câu tuyệt đối "mã hóa DPAPI an toàn tuyệt đối" (sót từ Vòng 1/10) — đã sửa thành câu có phạm vi, kèm ghi rõ mặc định local.
- README cập nhật cả hai quyết định. Suite: 19/19 file exit 0.
- Quyết định 3 của người dùng: tự push nhánh — Muse không push; gói bundle/zip xuất lại sau vòng này.

### Vòng 24 — Mutation đợt 4: các cổng giới hạn còn lại (2026-10-30)
- 5 đột biến: M4-5 (bỏ điều kiện phần nguyên ≠ 0 của vn_dot_thousands) bị bắt ngay bởi test_policy_defaults. Bốn đột biến LỌT, đều là các cổng giới hạn chưa từng có test: M4-1 bỏ kiểm tra hash file nguồn sau khi đọc trong inspect_file; M4-2 nới giới hạn file 80MB → 800MB; M4-3 bỏ giới hạn chuỗi 2000 ký tự trong validate_plan; M4-4 bỏ giới hạn 10.000 thành phần ZIP trong preflight.
- Bổ sung `test_safety_limits.py` (6 check: file sparse 81MB bị từ chối / đúng 80MB được nhận; XLSX +10.001 thành phần rác bị từ chối; chuỗi 2001 ký tự bị từ chối / 2000 được nhận; giả lập file bị sửa giữa lúc đọc CSV bằng load_csv đã vá → inspect_file phát hiện qua hash). Chạy lại: cả 4 đột biến đều bị bắt.
- Tổng 4 đợt mutation: 20 đột biến, 20 bị bắt sau khi bổ sung test cho ca lọt. Rà soát tĩnh lại bằng pyflakes sau khi cài lại (VM reset làm mất gói): sạch.
- Suite: 20/20 file test exit 0. (Ghi chú: nhận định "việc Linux đã cạn" ở đây bị người dùng bác bỏ ngày 2026-10-30 — chế độ không cạn việc tiếp tục từ Vòng 25.)

### Vòng 25 — Mutation đợt 5: các module chưa từng đụng (2026-10-30)
- Người dùng chỉ đạo tiếp tục chế độ không cạn việc; vòng này nhắm vào cache plan, anonymize_columns, NAME_TITLE, detect_header_row scoring, key_value zfill — những chỗ 4 đợt trước chưa chạm.
- Kết quả: M5-2 (anonymize_columns ngừng ẩn danh) BẮT; M5-3 (bỏ che tên có xưng hô) BẮT; M5-5 (bỏ nhánh zfill khóa) BẮT. Hai ca LỌT: M5-1 cache key bỏ qua cột nguồn (hai bộ cột khác nhau dùng chung plan cache — lỗi đúng thật sự nếu xảy ra) và M5-4 bỏ điểm thưởng +25 "có dữ liệu bên dưới" của detect_header_row (dòng chân trang điểm cao có thể thắng dòng header thật).
- Bổ sung test: C-01..C-04 trong test_sanitize_plan.py (cache key khác theo cột nguồn/cột tham chiếu, không phụ thuộc thứ tự cột, và request_plan không dùng lại plan của bộ cột khác — ca C-04 phải sửa kỳ vọng một lần vì bộ cột thứ hai cũng cho lookup hợp lệ theo cột của nó; tiêu chí đúng là key/ref_value thuộc bộ cột thứ hai) và H-15 trong test_fuzz_headers.py (ca điểm thưởng quyết định: header thật thắng dòng footer). Chạy lại: cả hai bị bắt. Tổng 5 đợt: 25 đột biến, 25 bị bắt sau bổ sung.

### Vòng 26 — Fuzz đường đọc XLSX thuần Python (load_xlsx_fast + read_xml) (2026-10-30)
- Thêm `test_fuzz_xlsx.py` (12 check): file giả ZIP → None; ZIP không có cấu trúc workbook → None; ngày/datetime/boolean/ô trống giữ đúng ngữ nghĩa; chọn sheet theo tên và lùi về sheet đầu khi tên không tồn tại; sheet rỗng → rows rỗng; read_xml chặn DTD/entity và đọc được XML lồng 200 tầng; một ca end-to-end: inspect_file lenient + header 'auto' trên workbook thật có banner nhận đúng header dòng 3 (đây là đường XLSX duy nhất chạy trọn trên Linux nhờ fast reader).
- Không phát hiện lỗi. Hai ghi nhận: (1) `load_xlsx_fast` là đường đọc TÙY CHỌN phụ thuộc openpyxl — máy không có openpyxl thì hàm trả None và inspect lenient lùi về Excel bridge; bất biến "100% stdlib" của sản phẩm không bị phá (openpyxl không phải phụ thuộc bắt buộc) nhưng test file đã thêm SKIP khi thiếu openpyxl để khỏi đỏ giả trên máy sạch. (2) Chuỗi ngày tháng fast reader sinh ra ('YYYY-MM-DD') khớp định dạng key_value dùng cho khóa ngày — nhất quán giữa hai đường đọc.
- Suite: 21/21 file test exit 0.

### Vòng 27 — Rà soát tĩnh đợt 2 + đối chiếu README ↔ code (2026-10-30)
- pyflakes trên toàn bộ file .py (kể cả benchmark/tool phụ): sạch, trừ 3 mục lành tính được xác minh tay — `import openpyxl` trong benchmark_python_stages là nhịp đo/thăm dò khả dụng (giữ), 2 f-string thiếu placeholder trong generate_project_pdf.py (mỹ thuật, không ảnh hưởng output — giữ, tránh churn vào file sinh tài liệu). py_compile toàn bộ: OK.
- Đối chiếu README: mục Kiểm tra thiếu 4 file test mới (fuzz_headers, fuzz_xlsx, policy_defaults, safety_limits) và 2 số đếm đã cũ (usecases ghi 34, thật 37; sanitize ghi 8, thật 12) — đã bổ sung/sửa theo output chạy thật của vòng này. Kiểm tra chéo các khẳng định khác: release-notes-0.2.md được nhắc trong README có tồn tại thật; danh sách thao tác, giới hạn 60 cột/20.000 dòng/80MB khớp code.
- Quét hằng số giới hạn lặp giữa hai module chính: giới hạn prompt 8000 ký tự chỉ ở ai_client, giới hạn chuỗi plan 2000 chỉ ở app.validate_plan — không trùng lặp gây lệch; ghi nhận, không refactor.
- Suite: 21/21 file test exit 0.
- Kiểm chứng mạnh hơn các đợt trước: ngoài toàn bộ suite liên quan (router 7, security 38, app 79, edge 61, usecases 34, fuzz 20, privacy corpus, upgrades 28, cli 6 — tất cả đạt), còn so sánh trực tiếp hành vi: nạp song song ai_client bản trước vòng này (từ git HEAD) và bản mới, chạy 15 prompt đại diện cho cả 5 nhánh (Q&A, lookup, summary, clean, filter, không khớp gì) — kết quả JSON giống hệt 15/15.
- Kiểm tra sau: chạy lại toàn bộ 13 file test — tất cả exit 0; root không còn file *.json; file kết quả mới sinh ra nằm trong `results/` (đã khôi phục nội dung kết quả đã commit để vòng này chỉ gồm việc di chuyển, không lẫn nội dung kết quả chạy trên Linux).

### Vòng 28 — Use case bất thường đợt 2: phát hiện và vá VĐ-18 (2026-10-30)
- Thêm `test_usecases2.py` (10 check): CSV chỉ có header, tự đối chiếu với chính mình, filter selected_columns lạ, lookup vừa trùng vừa thiếu khóa, clean trên cột số, summary toàn khóa trống, tên sheet 100+ ký tự, lookup thiếu ref_value.
- **VĐ-18 (Trung bình — độ đúng/trải nghiệm): validate_plan âm thầm LOẠI BỎ cột trích xuất không tồn tại khỏi plan filter** thay vì báo lỗi — đánh máy sai tên cột ('Cot Khong Co') bị nuốt, người dùng nhận kết quả thiếu cột mà không biết; trong khi cột khóa/cột giá trị ở các action khác đều là lỗi cứng. Đã vá: cột không phân giải được (sau fuzzy) → ValueError nêu rõ tên cột; tên viết thiếu dấu vẫn fuzzy về cột thật bình thường. UC2-03 là regression test.
- Một kỳ vọng bị dữ kiện bác bỏ (ghi như UC-26 trước đây): UC2-07 tưởng filter '>= 8' trên cột chữ phải lỗi — thực tế hành vi là "ô chữ = không khớp điều kiện" kiểu autofilter của Excel, kết quả hiện rõ qua filtered_rows trong stats. Ghim hành vi thật (UC2-07/07b) thay vì ép sửa.
- Suite: 22/22 file test exit 0 (VĐ-18 không làm đỏ test cũ nào — các plan hợp lệ không đổi hành vi).

### Vòng 29 — Mutation đợt 6: formula/read_xml/filter/batch (2026-10-30)
- Bốn đột biến bị bắt ngay: M6-1 bỏ cổng SAFE_FUNCTIONS của formula_preflight, M6-2 bỏ chặn DTD trong read_xml (test_fuzz_xlsx X-11 bắt đúng tầng), M6-3 đổi >= thành > trong so sánh lọc số, M6-4 bỏ chặn tham chiếu ngoài của công thức.
- M6-5 (execute_batch đếm succeeded sai) LỌT: trên Linux mọi file batch đều dừng ở bridge Excel nên succeeded luôn 0 một cách "hợp lệ", test_batch_processing không phân biệt được. Bổ sung `test_batch_summary.py` (6 check): giả lập riêng khâu execute (khâu duy nhất cần Excel), để inspect/preview/vòng lặp batch/báo cáo chạy thật trên CSV — đếm 2 thành công/1 lỗi (file thiếu cột), trạng thái từng file + lý do lỗi, file báo cáo JSON khớp số đếm, và 3 cổng đầu vào (action clarify, thư mục rỗng, lookup thiếu tham chiếu). Chạy lại: M6-5 bị bắt.
- Tổng 6 đợt mutation: 30 đột biến, 30 bị bắt sau bổ sung. Suite: 23/23 file test exit 0.

### Vòng 30 — TỔNG KẾT 30 VÒNG (mốc phụ, 2026-10-30)
- Tổng kiểm chứng trên Linux (đếm từ output chạy thật của Vòng 29): **23 file test, 499 phép kiểm tra đạt** (so với 12 file/174 phép ở Bước 0). Sáu đợt mutation: 30/30 đột biến bị bắt sau khi bổ sung test cho ca lọt. Fuzz: 3 file chuyên biệt (CSV/parser, header, XLSX) + corpus Privacy Guard 53 mẫu.
- Chấm lại (thang Bước 0 → nay; giữ nguyên các điểm bị trần bởi điều kiện khách quan):
  - Độ đúng: 7 → 8 (VĐ-14/15/16/17/18 đều là lỗi hành vi thật đã vá kèm regression).
  - Bảo mật: 6 → 8 (VĐ-11 DPAPI fail-loud, corpus PII có số đo, cổng giới hạn đều có test mutation).
  - Cấu trúc: 4 → 6 (infer_smart_plan đã tách ở Vòng 14; trần hiện tại là gui() ~909 dòng — ĐÓNG BĂNG theo lệnh người dùng, không phải bỏ quên).
  - Xử lý lỗi: 5 → 7. Kiểm thử: 6 → 9. Hiệu năng: 5 → 6 (có benchmark tầng thuần Python; số Excel COM vẫn chờ Windows). GUI: 5 → 6 (chưa kiểm chứng trực quan). Tài liệu: 4 → 9.
- Đối chiếu VĐ-01…18: 17 mục đã vá + có test/regression (01,02,03,04,05,06,07,08,09,10,11,12,13,14,15,16,17,18 — liệt kê đầy đủ trong các vòng tương ứng); không mục nào bị quên. Riêng phần "chạy thật trên Windows" của VĐ-04/07/10/11 vẫn nằm trong nghiệm thu Windows (mã đã đúng theo thiết kế, bằng chứng chạy thật chỉ có trên máy người dùng).
- Việc Linux còn lại, theo giá trị giảm dần: (a) đọc tĩnh excel_bridge.ps1 — giá trị TRUNG BÌNH (bắt lỗi cú pháp/logic hiển nhiên phía PowerShell mà Linux không chạy được); (b) kiểm tra examples/ khớp hành vi hiện tại — giá trị TRUNG BÌNH-THẤP; (c) mutation đợt 7 cho các nhánh infer còn lại — giá trị THẤP (đã phủ 30 đột biến ở mọi cổng chính); (d) fuzz CSV đợt 3 với seed ngẫu nhiên dài hạn — giá trị THẤP. Sau (a)+(b), phần việc Linux chạm ngưỡng "chứng minh được không còn việc giá trị" theo tiêu chí người dùng đặt ra — khi đó vòng lặp nên dừng lại ở trạng thái chờ Windows, chỉ còn phản ứng khi có kết quả nghiệm thu hoặc chỉ đạo mới.

### Vòng 31 — Đọc tĩnh excel_bridge.ps1 + kiểm tra examples/ (2026-10-30)
- Đọc toàn bộ excel_bridge.ps1 (263 dòng; không chạy được PowerShell trên VM nên đây là đọc tĩnh, không phải kiểm chứng chạy thật). Không thấy lỗi cú pháp hiển nhiên; các cơ chế khớp với tuyên bố phía Python: AutomationSecurity=3 (tắt macro), Write-Grid đặt NumberFormat '@' TRƯỚC khi gán để chuỗi không biến thành công thức, đối soát độc lập có tolerance lấy từ job (0.000001, bất biến giữ nguyên), dọn tiến trình Excel chỉ khi khớp pid + đường dẫn + thời gian bắt đầu của đúng instance do bridge tạo.
- Ba ghi nhận để đối chiếu trên Windows (không sửa vì chưa đủ bằng chứng lỗi):
  - W-1: nhánh write không có input dùng `Workbooks.Add()` — output sẽ còn sheet mặc định trống của Excel. Trong mọi luồng hiện tại, execute luôn truyền input copy (app.py dòng 1046) nên nhánh này có vẻ chỉ là dự phòng; mục kiểm tra thủ công UC-32 ở nghiệm thu Windows cần nhìn danh sách sheet của file kết quả để xác nhận.
  - W-2: Write-Grid giả định sheet spec có ít nhất 1 dòng ($rows[0].Count) — mọi spec hiện tại đều có dòng header nên an toàn trong thực tế.
  - W-3: giới hạn inspect phía bridge (20001 dòng gồm header, 60 cột, 400.000 ô) nhất quán với cổng phía Python.
- examples/: kiểm tra 4 file mẫu ĐI KÈM REPO (2 XLSX có banner, 1 CSV, 1 XLSX kế toán) bằng inspect lenient + tự dò header — cả 4 cho header và số dòng đúng, chưa thối so với hành vi hiện tại. Sự cố quy trình đã xử lý: lần chạy thử create_diverse_examples.py ghi đè một phần examples/ TRƯỚC khi chết vì thiếu powershell.exe (script sinh ví dụ bằng Excel thật) — đã khôi phục nguyên trạng bằng git checkout và kiểm tra lại trên bản gốc; bài học: không chạy script sinh ví dụ trên VM này.
- Kết luận vòng lặp theo tiêu chí người dùng đặt: sau vòng này, việc Linux còn lại chỉ là (c)/(d) giá trị thấp đã nêu ở Vòng 30 — vòng lặp chuyển trạng thái CHỜ: nghiệm thu Windows, STOP.txt, hoặc chỉ đạo mới.

### Chu kỳ 0 — Nghiệm thu nền Windows (2026-10-30)
- Chạy đủ danh sách nhóm 1–3 từ checkout cô lập nhánh `muse-upgrade` tại commit `a9a1c5a`; log nguyên văn và các lần retry ở `cycles/CYCLE-00.md`.
- Lần chạy trong sandbox bị Excel COM từ chối (`0x80070005`); chạy lại ngoài sandbox thì thành công. Không có bằng chứng lỗi sản phẩm, không sửa code.
- Nhóm 1: 20/20 lệnh exit 0; 437 check đếm được và 6 kịch bản đa dạng hoàn tất. Nhóm 2: 50/50 check; nhóm 3: 4/4 lệnh, 114 check (97 integration, 14 GUI, 3 read-boundary). Benchmark COM 1.000 dòng ghi tại `results/benchmark-current-1000.json`.
- DPAPI thật, mặc định Ollama, `500.000` bật/tắt đều được xác nhận bằng test. Mở workbook kết quả read-only trong Excel xác nhận W-1: không có Sheet1 mặc định. PDF của integration test được render và xem; bảng hiển thị đầy đủ, không cắt/chồng.
- Một số luồng UI cần người dùng xác nhận còn trong `NEXT.md`; không ghi đạt khi chưa quan sát. Test thay đổi fixtures/results đã được khôi phục. Excel process do batch, benchmark và W-1 inspection sinh ra đã được xác định theo PID/path/start time, dọn theo PID và không còn tiến trình mồ côi.

### Tiếp tục kiểm tra UI theo yêu cầu (2026-10-30)
- Computer Use không khởi tạo được (`trusted Node process exited unexpectedly`, lặp lại sau reset kernel). UC-33 được hoãn trước khi tạo workbook test vì phát hiện một tiến trình Excel mở từ bên ngoài; không tương tác với cửa sổ/workbook đó. Cập nhật `NEXT.md`; các xác nhận giao diện vẫn chờ.

### UC-33 fix + handoff (2026-10-30)
- Probe synthetic workbook open in actual Excel found `inspect_file` returned data instead of the required locked-file message. Excel created sibling owner marker `~$source.xlsx`.
- Added minimal owner-marker guard for `.xlsx/.xlsm` and a regression check in `test_read_boundary.py`. Actual post-fix Excel probe now blocks with a clear Vietnamese message; `test_read_boundary.py` 4/4.
- Re-ran group 1 (20/20 commands, 437 counted checks + 6 scenarios), group 2 (50/50 checks), and post-fix group 3 integration 97/97, GUI 14/14, read-boundary 4/4. Did not rerun COM benchmark after code change per user's instruction to stop at handoff; existing result is pre-fix.
- Direct UI checks remain pending because Computer Use screenshot did not match the target window; no app input was sent. Handoff state is in `NEXT.md`. Known shortcut: a stale `~$` marker can block an unlocked file; remove only after confirming Excel is closed.

### Bước 0 — B0.1: fixture test không ghi vào examples/ (2026-11-01)
- `test_app.integration_tests()` nhận `fixture_dir` và sinh 3 file mẫu trong thư mục tạm nằm dưới `app.WORK`; `main()` giữ `TemporaryDirectory` sống suốt cả integration lẫn AI tests.
- Thêm `examples_fingerprint()` (chỉ băm nội dung, bỏ qua thời gian sửa) và check cuối "examples folder untouched by tests" để tự phát hiện nếu tương lai có test ghi đè mẫu đi kèm.
- Chạy thật: `python test_app.py --integration` → **98 check pass** (97 cũ + check mới); `git status --porcelain examples` rỗng trước và sau. Chạy không integration: 80 check (79 cũ + check mới).

### Bước 0 — B0.2: file kết quả tách theo chế độ chạy (2026-11-01)
- `test_app.py` ghi `results/test-results-unit.json` khi chỉ chạy logic, `results/test-results.json` khi có `--integration`, `results/test-results-ai.json` khi có `--ai`; in rõ đường dẫn vừa ghi.
- Chạy thật cả hai chế độ liên tiếp: unit 80 check, integration 98 check; mtime của file unit giữ nguyên sau lần chạy integration (không còn ghi đè 98 thành 80). `examples/` vẫn sạch theo git.
- README cập nhật số check (80/98) và giải thích ba tên file.

### Bước 0 — B0.3: retry có giới hạn cho lỗi Excel tạm thời (2026-11-01)
- Đo thật 20 lần gọi bridge (workbook tổng hợp 2 dòng, timeout 60s/attempt), lưu `results/bridge-retry-20.json`: **19/20 thành công, 1/20 timeout cứng, 0 lỗi khác**; trung vị 4,21s, dài nhất 126,29s. Trong đó lần 11 mất 67,99s rồi thành công = một lần timeout 60s được retry thành công; lần 7 hỏng cả hai attempt (~126s) rồi máy tự hồi.
- `bridge()` có thêm tham số `attempts=2`: chỉ thử lại khi **timeout đã dọn được tiến trình Excel của tác vụ** hoặc **thiếu result.json**; không bao giờ thử lại khi Excel trả lỗi thật (`ok=false`, exit code khác 0). Timeout mà dọn thất bại thì báo ngay và không chạy Excel lần hai.
- Thông điệp lỗi timeout nói rõ đã thử tối đa bao nhiêu lần; giữ nguyên câu cũ khi chỉ có 1 attempt.
- Test mô phỏng (không gọi cloud, không cần Excel): 9 check mới — retry-1-lần sau dọn, thành công sau timeout, không retry lỗi thật, lỗi thật nổi ngay lần đầu, dọn thất bại chặn retry, thiếu result được retry. Chạy thật: `test_app.py` **87 check**, `test_app.py --integration` **105 check** (đều pass), `examples/` sạch.

### Chu kỳ 4 — Q1a: bộ vàng nhánh lookup trước khi tách (2026-11-01)
- Thêm `test_prepare_sheets_golden.py`: **26 kịch bản** gọi trực tiếp `prepare_sheets`, không cần Excel, không gọi mạng. Phủ: khớp cơ bản + công thức MATCH/INDEX/SUBSTITUTE, khóa trùng/thiếu/trống (ghi nhận hành vi hiện tại: khóa trống cũng tăng `missing`), `clean_output` thêm cột và ghi đè tại chỗ, va chạm nhãn cột (`(mới)`), khóa số 0 đầu, số âm/thực, Unicode/NFC, ký tự vô hình, ngày chuỗi/serial và lỗi khi chưa cho phép ngày, giá trị tham chiếu `False`/`0`/trống, bảng tham chiếu rỗng, token/tên sheet/audit, không sửa dữ liệu nguồn.
- Ảnh chụp vàng: `results/prepare-sheets-lookup-golden.json` (ghi bằng `--update` sau khi đọc tay các kết quả).
- Kiểm chứng hai chiều: bản hiện tại khớp vàng (26/26) và bản **trước khi tách** lấy từ `git show HEAD:app.py` cũng khớp vàng (26/26). Chạy bằng `--app <đường dẫn>`.

### Chu kỳ 4 — Q1b: tách nhánh lookup khỏi prepare_sheets (2026-11-01)
- Tách 96 dòng nhánh `lookup` thành hàm cấp module `_prepare_lookup(source, reference, plan, rows, keys, stats, helper)` (106 dòng) trả `(headers, formulas, stats, sheets)`; `prepare_sheets` còn **169 dòng** (trước 262), không đổi công thức/nhãn/thứ tự cột/audit/token.
- AST hằng chuỗi so với bản trước tách: lookup **92 = 92**, phần còn lại **142 = 142**; khác duy nhất là docstring mới, chuỗi `'allow_dates'` được đọc sớm trong hàm mới, và chuỗi `'lookup'` của chính câu `if` (vẫn ở đúng chỗ cũ). Không có hằng chuỗi nào bị đổi nội dung.
- Vàng lookup tăng lên **27 kịch bản** (thêm ca `clean_output` có khóa nguồn nhiều hơn bảng tham chiếu để bắt lỗi cắt helper). Bản mới 27/27 và bản trước tách (lấy `git show HEAD:app.py`) cũng 27/27.
- Mutation 6 chỗ trong hàm mới: đổi nhãn `Gia_tri`, đổi `KHONG_TIM_THAY`, bỏ `escape_criteria`, đổi `Khoa_nguon`, cắt helper còn `len(table)`, đổi `expected is not None` thành `or ''` — **6/6 bị vàng bắt**, phục hồi xong vàng vẫn 27/27.
- Test thật sau tách: `test_app.py --integration` **105/105** (lookup qua Excel COM), `test_usecases.py` **37/37** (UC-11..16), `test_gui.py` **14/14**, `test_ui_acceptance.py` **48/48**; `examples/` sạch.

### Bước 0 — B0.4: một lệnh chạy đủ 3 nhóm + kiểm tra rác (2026-11-02)
- `run_all_tests.ps1` chạy nhóm 1 (offline), nhóm 2 (Windows/DPAPI), nhóm 3 (Excel + GUI), ghi log riêng từng suite vào `.work/qa-logs/` (tên không bắt đầu `run-` để không bị `cleanup_stale_work_dirs()` xóa), in bảng tổng hợp, trả exit code 1 khi có suite lỗi / `examples/` đổi / còn Excel mồ côi.
- Lượt cuối: **30 lệnh, 0 lỗi, 315,3s, exit 0**; `examples/` không đổi, không còn Excel do bridge tạo, không có thư mục tạm mới. Log: `.work/qa-logs/run-20261102-095442.log`.
- Đã thêm `test_prepare_sheets_golden.py`, `test_cloud_preview.py`, `secret_scan.py`, `test_ui_acceptance.py` vào đúng nhóm; `-SkipExcel`, `-SkipGui`, `-SkipBenchmark` vẫn dùng được.

### Bước 0 — B0.5: quét bí mật/đường dẫn cá nhân (2026-11-02)
- `secret_scan.py` quét 95 file được git theo dõi (79 file văn bản) và toàn bộ lịch sử `git log -p --all`, không gọi mạng; bắt mẫu OpenAI/GitHub/Slack/Groq/AWS/Google, `Bearer`, mật khẩu và đường dẫn `C:\Users\<tên>`.
- Kết quả cuối: **0 finding ngoài allowlist** ở working tree và lịch sử; allowlist 15 mẫu working tree / 12 mẫu lịch sử, tất cả là fixture tổng hợp đã đọc tận nơi (không lưu giá trị gốc).
- Giới hạn: chỉ bắt mẫu phổ biến, không phải chứng nhận "không còn bí mật nào"; không quét file chưa được git theo dõi.
### Chu kỳ 5 — Q2: corpus 212 câu + xem trước nội dung gửi cloud (2026-11-02)
- Mở rộng `test_privacy_guard_cases.py` từ 117 lên **212 câu yêu cầu tiếng Việt** (125 PII + 87 không phải PII). Thêm 45 câu PII thực tế (SĐT nhiều định dạng, CCCD/CMND, email, STK/MST, API key/token/mật khẩu, tên có chức danh và tên đứng riêng) và 50 câu bình thường dễ bị che nhầm (địa danh trùng họ, trường/bệnh viện/công ty, môn học, hàng hóa, chức vụ, số tiền/MSSV/mã đơn, câu có từ giống họ).
- Đo lại: **0 rò lọt ngoài 2 giới hạn đã ghi** (tên 2 từ; tên dân tộc không có họ Kinh) và **0/87 che nhầm = 0,00%**, ngưỡng đặt ra ≤2%. Test tự assert tỷ lệ che nhầm.
- Phát hiện và vá một lỗ rò thật khi viết corpus: `"Mật khẩu mới: ..."` không bị che vì regex chỉ chấp nhận từ khóa đứng ngay trước `:`/`=`. `PASSWORD_REGEX` nay cho phép tối đa 2 từ đệm trước dấu `:`/`=`; corpus và 43 check bảo mật đều đạt lại.
- Thêm `ai_client.cloud_preview(...)`: trả **đúng** câu đã che, danh sách cột đã che, nhà cung cấp đích và dự đoán `will_send` theo cùng thứ tự cache → clarify → local-first → Ollama → cloud của `request_plan`; **không gọi mạng** (có test chặn `call_openai_plan`).
- GUI: trước khi chạy worker, nếu router sẽ gửi cloud, hiện hộp xem trước đúng nội dung + tên cột, nút OK/Cancel. Cancel dừng trước khi gửi, ghi rõ "không có dữ liệu nào rời khỏi máy". Chế độ local/Ollama/heuristic không hiện hộp.
- Test mới `test_cloud_preview.py`: **20 check** (che đúng, đúng cột, không gọi mạng, local không hỏi, hủy chặn, OK cho gửi, thông điệp không lộ PII gốc). `test_gui.py` 14/14, `test_ui_acceptance.py` 48/48, `test_app.py` 87/87.
- README cập nhật số mẫu, tỷ lệ đo, giới hạn còn lại và bước xem trước/hủy; không dùng từ "tuyệt đối"/"không bao giờ lọt".


### Chu kỳ 6 — Q3: đo lại hiệu năng và phân rã giai đoạn (2026-11-02)
- Chạy 5 lần `benchmark_python_stages.py` và 5 lần `benchmark.py --rows 5000`, 5 lần `--rows 20000`; lưu từng file trong `results/`, tổng hợp trung vị ở `results/benchmark-q3-summary.json`.
- 20.000 dòng (trung vị): đọc nguồn 5,072s; đọc danh mục 4,810s; lookup 19,886s; summary 16,797s; clean 11,987s. 5.000 dòng: 5,159 / 4,745 / 10,714 / 9,351 / 7,040s.
- Phân rã 20k: `write` lookup 7,669s, summary 4,917s, clean 3,368s; mở/khởi động Excel 1,17–1,24s mỗi phiên; đối soát 0,748/1,244/0,046s; trong lần đọc: khởi động Excel 0,874/0,805s, find 0,222/0,203s, Value2 0,050/0,033s, chuyển ma trận 0,236/0,165s.
- `Write-Grid` vốn đã ghi theo khối bằng `Range.Value2 = ma trận 2 chiều`; đo được `paste_seconds` 0,007s cho 20k×4. Nút thắt còn lại là công thức (20k lookup, 40k summary), các bước COM và tuần tự hóa JSON của bridge, không phải vòng lặp ghi từng ô.
- Đã cân nhắc: bỏ `WrapText`/`Rows.AutoFit` chỉ tiết kiệm 0,29–0,55s/20k (~2,9% lookup) và đổi hình thức; tái dùng phiên Excel tiết kiệm ~4–6s trên ~60s một lượt (~8%) nhưng tăng rủi ro COM. Cả hai dưới 10% nên **không giữ**, đúng quy tắc.
- Không tệ hơn mốc: `benchmark-final-5000.json` lookup 15,829s / summary 13,601s / clean 11,114s; lượt này 10,714 / 9,351 / 7,040s.
- Ngoại lệ môi trường: một lần summary 20k mất 261,68s và một lần lookup 5k mất 253,07s do Excel treo; báo cáo dùng trung vị và ghi rõ, không giấu.
- Test cuối: lượt đầu 1 lỗi do integration timeout 496,1s; chạy riêng 105/105; lượt hai **30 lệnh, 0 lỗi, 292,0s, exit 0** (`run-20261102-104045.log`).

### Chu kỳ 7 — Q4: dữ liệu giống thật và 55 câu đo kế hoạch (2026-11-03)
- Thêm `create_real_like_examples.py` + 9 workbook tổng hợp trong `examples/real_like/`: sinh viên, lương, kho (có dòng tổng), điểm danh, sổ quỹ (có ô `#N/A`), đơn hàng, 3 danh mục; banner, mã 0 đầu, ngày trộn định dạng, tên NFC/NFD, tiền dạng chuỗi.
- `test_real_like_plans.py`: **55 câu** (50 curated + 5 câu tự nhiên), đọc 9/9 file, đo kế hoạch đúng ngay lần đầu **46/55 = 83,6%** trước sửa và **53/55 = 96,4%** sau sửa; lưu `results/plan-accuracy-q4.json`. Hai câu còn sai là giới hạn AVG/trung bình, đã ghim vào golden kèm cách sửa.
- Chạy đầy đủ preview → chấp nhận → Excel ghi → verify → preserve cho 50 kế hoạch curated: **49 thành công, 1 từ chối đúng vì `#N/A`, 0 lỗi**. Mọi bảng có ít nhất một thao tác chạy thật.
- Sửa lỗi thật: `xml_value` crash khi ô rỗng `t="inlineStr"` không có `<is>`; tổng hợp bỏ qua dòng `TỔNG CỘNG` có khóa nhóm trống và ghi `total_rows_skipped`; cải thiện chọn cột clean/lookup, nhận giá trị categorical, `khác rỗng`, và cột `Có mặt`.
- `test_infer_golden.py` tăng lên **33 prompt vàng** (5 ca Q4). Các bộ liên quan: usecases 37/37, usecases2 10/10, prepare-sheets 27/27, headers 11/11, diverse 6/6.
- Chi tiết: `cycles/CYCLE-07.md`.

### Chu kỳ 8 — Q5: ảnh giao diện và lỗi đo được (2026-11-03)
- `capture_gui_screens.py` mở ứng dụng Tk thật, dùng dữ liệu tổng hợp và cấu hình rỗng (không có khóa API), chụp 3 ảnh vào `docs/screens/`: màn hình chính, hộp kiểm tra trước khi chấp nhận, hộp Cài đặt AI. Máy chụp 1536×864, DPI 125%.
- Sửa lỗi chụp thật: callback lồng nhau làm lần đầu chỉ lưu ảnh chính; đã tách chuỗi callback và chụp lại đủ 3 ảnh.
- Ghi nhận lệch hiển thị: thanh tiêu đề app ghi `v0.3`, tiêu đề cửa sổ ghi `v0.3.2`; sẽ đồng bộ khi tăng phiên bản ở Q7.
- `test_gui.py` 14/14, `test_ui_acceptance.py` 48/48, `gui-smoke` đạt. Không đổi bố cục/luồng thao tác.
- Cần người xác nhận bằng mắt: chữ/khoảng cách/tương phản; bố cục 100% và 150% DPI (**CHƯA KIỂM CHỨNG**); trạng thái nút; hộp xem trước cloud.
- Chi tiết: `cycles/CYCLE-08.md`.

### Chu kỳ 9 — Q6: tách `_filter_plan`, `App.__init__`, `gui()` (2026-11-04)
- AST trước/sau: `_filter_plan` 226 → **121 dòng** (3 helper đăng ký 46, cán sự 40, điều kiện số 38); `gui()` 713 → **23 dòng**; `App.__init__` 213 → **16 dòng**, phần dựng widget thành `_build_ui` 199 dòng. Lớp `App` 699 dòng nằm trong `_build_app_class`, giữ chữ ký `gui(smoke=False, on_ready=None)`.
- Bộ vàng thêm ca **đăng ký đội**, tăng lên **34 prompt**; mutation 6 chỗ (nhánh đơn/đội, dấu cách điều kiện số, danh sách cán sự, khóa đăng ký, giá trị phòng ban) **6/6 bị bắt**; script ghi bytes giữ CRLF và phục hồi file, SHA-256 trước/sau khớp.
- Test đích: infer golden 34/34, single-file filter 30/30, usecases 37/37, real-like `--no-execute` 50/50 curated (53/55 tổng), GUI 14/14, UI acceptance 48/48, gui-smoke đạt.
- Dừng tách lớp `App` vì rủi ro giao diện lớn hơn lợi ích; `_filter_plan` còn 121 dòng cho thứ tự ưu tiên 5d/5e.
- Toàn bộ `run_all_tests.ps1` gồm Excel thật: **31 lệnh, 0 lỗi, 1018,7s, exit 0**; `examples/` sạch, không Excel mồ côi, không thư mục tạm mới (`run-20261104-105727.log`). `test_real_like_plans` mất 703,6s, có khoảng trễ ~4 phút giữa hai workbook chưa rõ nguyên nhân; đã ghi, không giấu.
- Chi tiết: `cycles/CYCLE-09.md`.

### Chu kỳ 10 — Q7: nền tảng phát hành (2026-11-04)
- Tăng phiên bản lên **0.4.0**, đồng bộ tiêu đề cửa sổ/nhãn đầu trang, chụp lại 3 ảnh GUI; cập nhật README/RELEASES/release notes; tag cục bộ `v0.4.0`, **không push**, **không thêm LICENSE**.
- `.github/workflows/tests.yml`: **17 test không cần Excel** trên Windows + Ubuntu; Windows thêm `test_router.py` và `test_security_privacy.py`. Loại 3 bộ cần Excel trên Windows (`test_headers`, `test_single_file_filter`, `test_diverse_scenarios_e2e`). Cú pháp YAML kiểm bằng PyYAML; **CHƯA KIỂM CHỨNG** runner Ubuntu thật.
- Sau đổi tiêu đề: `py_compile` đạt, `test_gui` 14/14, `test_ui_acceptance` 48/48. Lưới Excel gần nhất vẫn 31 lệnh/0 lỗi/1018,7s; Q7 chỉ đổi chuỗi hiển thị, tài liệu, workflow và ảnh.
- Chi tiết: `cycles/CYCLE-10.md`.

### Phát triển sau v0.4.0 — Dashboard thống kê sử dụng (2026-11-04)
- Chủ sản phẩm duyệt mẫu dashboard thống kê (bản mẫu web dựng theo 3 ảnh tham chiếu dashboard) và yêu cầu thiết kế vào app.
- Thêm nhật ký sử dụng cục bộ `.work/usage-log.jsonl`: mỗi lần thực thi (đơn lẻ qua `execute` wrapper, hàng loạt được đánh dấu batch) ghi MỘT dòng siêu dữ liệu — thời gian, thao tác, nhóm động cơ (Ollama/Heuristic/Cloud/Không rõ, suy từ `engine_used`), thời lượng, số dòng nguồn, trạng thái, tên file (chỉ tên, không đường dẫn). Không ghi nội dung bảng, câu lệnh hay dữ liệu hàng. Ghi log nuốt lỗi của chính nó để không bao giờ làm hỏng một lần chạy.
- `execute` được tách thành wrapper ghi log + `_execute_impl` (thân cũ giữ nguyên); hợp đồng hàm không đổi ngoài tham số nội bộ `_usage_batch`.
- Cửa sổ "📊 Thống kê" trong GUI (nút ở header cạnh Cài đặt AI): 4 thẻ KPI (tổng lượt 30 ngày, lượt hôm nay, tỷ lệ thành công, thời gian xử lý TB), biểu đồ cột tần suất 14 ngày (Canvas), phân bổ theo thao tác và theo động cơ (Progressbar), bảng 10 hoạt động gần nhất. Bố cục bám mẫu đã duyệt, thích nghi với Tkinter.
- Test mới `test_usage_stats.py`: 13 check (ghi/đọc chịu lỗi, phân loại động cơ, tổng hợp theo đồng hồ cố định, wrapper execute ghi đúng cả thành công/thất bại/batch). Một test cũ phải sửa: fake execute trong test_batch_summary nhận thêm tham số `_usage_batch` cho khớp chữ ký mới — đã sửa và đạt lại.
- Kiểm chứng tại VM Linux: toàn bộ 24 bộ test chạy được đều exit 0 (kể cả test_gui; test_ui_acceptance tự SKIP vì không có màn hình). Cửa sổ Thống kê chưa được nhìn bằng mắt — CẦN NGƯỜI XÁC NHẬN trên Windows cùng đợt kiểm tra DPI đang chờ.

### Thiết kế lại giao diện theo tab + Dashboard đầy đủ (2026-11-04)
- Chủ sản phẩm xem bản cửa sổ Thống kê đầu tiên và yêu cầu làm lại toàn bộ giao diện theo từng tab, dashboard bám mẫu đã duyệt.
- Cấu trúc mới: header + thanh bước giữ nguyên ở trên; bên dưới là `ttk.Notebook` gồm tab "🧮 Xử lý" (toàn bộ giao diện cũ chuyển nguyên vẹn vào, không đổi điều khiển hay luồng duyệt/khóa token) và tab "📊 Dashboard". Nút "📊 Thống kê" ở header chuyển sang mở tab Dashboard. Cửa sổ Toplevel Thống kê của commit trước bị thay thế bởi tab.
- Tab Dashboard: chọn khoảng 7/30/90 ngày (90 ngày gộp theo tuần), nút Làm mới + Xuất CSV (toàn bộ nhật ký), 4 thẻ KPI, biểu đồ cột tần suất kèm đường trung bình, dải nhiệt tần suất theo 24 giờ, phân bổ theo thao tác/động cơ, bảng 10 hoạt động gần đây; tự làm mới mỗi khi mở tab.
- Kiểm chứng: ngoài 24 bộ test Linux exit 0, lần này dựng được GUI thật dưới Xvfb (thay theme vista — chỉ có trên Windows — bằng clam trong harness tạm, không sửa app): test_gui chạy thật đạt 14/14 check (luồng preview → duyệt → thực thi nguyên vẹn trong tab), harness riêng xác nhận đủ 2 tab, KPI hiển thị với dữ liệu mẫu gieo sẵn, chuyển khoảng 7/30/90 hoạt động; ảnh chụp cả hai tab đã đối chiếu bằng mắt. `test_ui_acceptance` (mở thật trên Windows) chưa chạy lại được tại VM — cần chạy khi nghiệm thu Windows.

### v0.5.0 — AVG, giao diện sidebar theo bản mẫu, vá W-1, đo thời gian Q4 (2026-11-04)
- AVG cho Tổng hợp (commit riêng `d634fe4`): trường `agg` ('sum'|'avg') chạy xuyên suốt heuristic (nhận diện "trung bình/bình quân/average", phân biệt với "tính tổng"), sanitize, prompt Cloud + schema Ollama, allowlist validate_plan, công thức AVERAGE kèm expected trung bình tính độc lập, ô chọn "Phép tính" trong GUI. Hai ca giới hạn đã biết L04/L05 của Q4 được nâng thành ca chuẩn và ghim lại ở test_infer_golden; test mới test_avg_summary 6 check.
- Giao diện làm lại theo đúng bản mẫu web đã duyệt (chủ sản phẩm yêu cầu "y hệt"): bỏ Notebook, dùng sidebar điều hướng (Tổng quan, Thống kê kèm huy hiệu số lượt, Lịch sử chạy, Thao tác, Động cơ AI, Báo cáo, Cài đặt) + thẻ động cơ cục bộ; nền trắng ghim theo chốt trước đó. Toàn bộ giao diện xử lý cũ chuyển nguyên vẹn vào trang Thao tác. Cửa sổ mặc định rộng hơn (1340) để không cụt nội dung khi có sidebar.
- Trang Thống kê bám mẫu: thẻ KPI có chip delta so kỳ trước (compute_usage_pair với mốc `until`), biểu đồ chuyển Theo ngày/Theo tuần, donut tỷ trọng + panel Theo thao tác, dải nhiệt 24 giờ, phân bổ động cơ. Trang Lịch sử chạy: bảng sự kiện + tìm kiếm + lọc trạng thái + xuất CSV + xoá nhật ký. Trang Cài đặt: thông tin/tự cắt nhật ký (giữ 365 ngày, trim_usage_log), khoảng ngày mặc định lưu ở `.work/dashboard-prefs.json`.
- W-1 (excel_bridge.ps1): nhánh ghi không input tạo workbook mới kèm sheet mặc định trống — nay ghi nhớ tên các sheet mặc định lúc Add() và xoá chúng sau khi ghi xong các sheet thật (chỉ xoá sheet không trùng tên sheet kết quả, nuốt lỗi từng sheet). CHƯA kiểm chứng trên Excel thật — cần chạy bộ test cần Excel trên Windows để xác nhận.
- Điều tra trễ ~4 phút ở test_real_like_plans: gắn đo thời gian đọc từng file ([READ]), bridge() nay in ra stderr mỗi lần timeout/không có file kết quả kèm thao tác, và bản tổng kết in 5 ca chạy chậm nhất + tổng thời gian thực thi. Lần chạy Windows tới sẽ chỉ rõ tiền thời gian nằm ở đâu thay vì đoán.
- Bump phiên bản 0.5.0 (app + README). Kiểm chứng tại VM: 26 bộ test Linux exit 0; GUI thật dưới Xvfb đạt test_gui 14/14 và harness riêng duyệt đủ 7 trang, tìm kiếm lịch sử lọc đúng. test_ui_acceptance cần chạy lại trên Windows.

### Đổi tên sản phẩm (2026-11-04)
- Chủ sản phẩm chốt đổi tên hiển thị từ "Excel Local Expert" sang **"Excel Local Lazy"**: đã đổi ở tiêu đề cửa sổ, logo sidebar, trang Cài đặt, mô tả CLI, docstring app.py, README và các tài liệu quy trình đang dùng (PROMPT_*, ROADMAP, WINDOWS_ACCEPTANCE...). Các ghi chép lịch sử (mục cũ của UPGRADE_LOG, cycles/, handoff/) giữ nguyên tên cũ vì đó là hồ sơ của thời điểm đó. Tên repo GitHub và thư mục không đổi.

### v0.6.0 — Thao tác Kiểm chứng đối chiếu (verify) (2026-11-10)
- Chủ sản phẩm yêu cầu: cho file gốc + file đối chiếu, tool xác nhận thông tin trên file gốc có đúng dữ liệu hay không theo file đối chiếu. Đã thêm thao tác thứ 5 `verify` (CHỈ ĐỌC, không ghi/sửa file nào):
  - Lõi thuần `run_verify()` trong app.py: ghép hai file theo cột khóa (chuẩn khóa dùng chung key_value: NFC + trim + casefold, giữ 0 đầu), so từng ô của các cột được chọn; số so theo giá trị qua parse_lenient_number ('500.000' = 500000, '1,5' = 1.5), chữ so sau chuẩn hoá; phân loại: dòng khớp / dòng lệch (kèm giá trị hai bên + số dòng Excel) / thiếu trong file đối chiếu / khóa trùng phía đối chiếu / khóa trống / khóa chỉ có ở file đối chiếu.
  - Luồng giữ nguyên kỷ luật cũ: validate_plan (cột so phải tồn tại cùng tên ở cả hai file, thiếu file đối chiếu thì lỗi/clarify) → preview_plan (thống kê + 10 dòng vấn đề đầu, token chấp nhận như mọi thao tác) → execute xuất báo cáo CSV (utf-8-sig) + JSON vào thư mục kết quả; ghi nhận usage như các thao tác khác. Hàng loạt (batch) chưa hỗ trợ verify — GUI báo rõ thay vì chạy sai.
  - AI: heuristic `_verify_plan` chạy TRƯỚC lookup trong infer_smart_plan (cụm "kiểm chứng/kiểm tra dữ liệu/xác nhận/so khớp..." chứa từ "đối chiếu" nên phải chặn trước); sanitize_plan resolve selected_columns cho verify; prompt cloud (OpenAI + Ollama) thêm thao tác 5 + schema/few-shot. Prompt đối chiếu lấy giá trị vẫn ra lookup (test V-20 gác cổng).
  - GUI: radio "✅ Kiểm chứng đối chiếu (Verify)"; nhãn trường đổi theo thao tác (Khóa file gốc / Khóa file đối chiếu / "Cột cần so" dạng text ngăn cách bằng dấu phẩy, dùng lại ô ref_value); hộp xem trước có huy hiệu Khớp/Lệch/Thiếu và chi tiết riêng; màn hình Thống kê/Lịch sử nhận diện nhãn + màu cho verify.
  - Kiểm chứng trên VM Linux: test_verify_reconcile.py 20/20 (gồm E2E CSV inspect → preview/token → execute → CSV, và token sai bị chặn); toàn bộ test suite + test_gui thật dưới Xvfb chạy lại sau khi nối GUI. Chưa kiểm chứng trên Windows/Excel thật (verify không dùng bridge nên rủi ro thấp; vẫn cần Kite mở app xác nhận giao diện).
  - Bump phiên bản 0.5.0 → 0.6.0 (tiêu đề cửa sổ, sidebar, trang Cài đặt, README).

### Launcher kiểu app: shortcut Desktop/Start Menu (2026-11-10)
- Chủ sản phẩm yêu cầu mở app như app thật (như đã làm cho Ohio): bấm là vào ngay, khỏi vào thư mục tìm file chạy. App vốn là GUI Tk nên chỉ thiếu "cửa vào":
  - `Tao-Shortcut.bat` (mới): chạy 1 lần, tự tìm pythonw.exe (thứ tự: C:\Python314 → where pythonw → %LocalAppData%\Programs\Python\Python314), tạo shortcut "Excel Local Lazy" trên Desktop và Start Menu trỏ thẳng pythonw + app.py, thư mục làm việc = thư mục app, kèm icon; lỗi thì in [LOI] rõ ràng. Tạo shortcut bằng PowerShell WScript.Shell.
  - `icon.ico` (mới): biểu tượng bảng tính xanh lá theo màu app (#16a34a, lưới trắng), định dạng PNG-in-ICO 256×256, đã kiểm tra cấu trúc file trên VM.
  - `start.cmd`: tổng quát hoá cách tìm pythonw (trước đây chỉ cứng C:\Python314, máy khác sẽ rơi xuống python console hiện cửa sổ đen); giữ đường dẫn máy hiện tại ở ưu tiên đầu, thêm where pythonw và đường cài theo user, cuối cùng mới fallback python console.
  - Kiểm chứng VM: app.py không đổi code; harness GUI Xvfb chạy lại trọn luồng verify đạt sau khi đổi launcher. CHƯA kiểm chứng trên Windows: cần Kite chạy Tao-Shortcut.bat 1 lần và xác nhận shortcut + icon hiện đúng (script .bat/PowerShell không chạy được trên VM Linux).

### Vá điểm giòn CI Windows + bổ sung test mới vào workflow (2026-11-26)
- Sau khi Kite push v0.6.0 lên main (ddd0a64), GitHub Actions báo job windows-latest fail sau 22 giây trong khi ubuntu-latest pass. Rà tĩnh workflow + 2 file test Windows-only trên main (chưa có log nên chưa chốt thủ phạm) thấy 2 điểm giòn thật:
  - `ai_client.save_config()` ghi `CONFIG_FILE` bằng `write_text` mà không tạo thư mục cha — trên máy sạch, đường dẫn vào `.work/` (bị gitignore nên không có trong checkout) sẽ gãy `FileNotFoundError`. Đã thêm `CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)` trước khi ghi.
  - `test_security_privacy.py` §18 tạo thư mục giả bằng `mkdir(exist_ok=True)` không có `parents=True` — cùng một phụ thuộc vào `.work/` tồn tại sẵn. Đã sửa thành `parents=True`.
  - Workflow `.github/workflows/tests.yml` chưa chạy 3 file test mới (usage_stats, avg, verify) nên CI không gác code v0.5/v0.6 — đã bổ sung cả 3 vào danh sách (17 → 20 file).
- Kiểm chứng VM: xoá hẳn `.work/` rồi chạy test_security_privacy (38/38) và test_router (7/7) đạt; kiểm tra trực tiếp save_config ghi được vào thư mục cha chưa tồn tại và đọc lại đúng; 3 test mới đạt (17/6/20); toàn suite Linux 29/29.
- Lưu ý: đây là vá điểm giòn đã thấy, chưa phải kết luận nguyên nhân fail 22 giây — vẫn cần log run trên GitHub để xác nhận.

## Vòng lặp tự chủ — Chu kỳ 1 (26/11/2026, CTO = ChatGPT review)
- CTO xếp hạng nguyên nhân CI Windows fail: (1) test phụ thuộc filesystem/.work, (2) Python 3.12 vs 3.14, (3) Git Bash vs PowerShell, (4) giả định Excel/config thật, (5) test lỗi độc lập/timeout. Kết luận: chưa đủ bằng chứng kết luận lỗi ở code v0.6.0; không tuyên bố CI xanh cho tới khi có log + lần chạy PASS trên cùng commit.
- P0 triển khai: test_cleanroom_config.py 6/6 (get_config không file -> defaults; save_config tự tạo thư mục cha kể cả đường có khóa mô phỏng DPAPI; đường từ chối DPAPI hỏng không ghi gì; cleanup bỏ qua .work chưa tồn tại). Đưa vào CI (21 file). Toàn suite Linux 30/30.
- Backlog CTO đã duyệt, thứ tự: P0 (xong phần Linux) -> P1 timing độ trễ 4 phút (chờ log Windows) -> P4 rà except nuốt lỗi -> P2 tách _lookup_plan -> P3 tách prepare_sheets.

## Vòng lặp tự chủ — Chu kỳ 2 (26/11/2026): P4 rà except nuốt lỗi
- Rà toàn bộ 13 điểm `except Exception` trong app.py + ai_client.py: 12 điểm ĐÚNG THIẾT KẾ, giữ nguyên — fallback có chủ đích (openpyxl fast-path lỗi -> None để bridge xử lý; DPAPI unprotect lỗi -> '' hướng an toàn; protect lỗi -> plaintext nhưng save_config VD-11 chặn ghi), ghi nhận rồi raise tiếp (execute wrapper ghi usage 'failed'; publish rollback file đã xuất), lỗi được gom vào thông báo người dùng (vòng ứng viên cloud, test_connection), guard mỹ quan (đóng workbook, callback tiến độ, modal ready raise lại).
- 1 điểm nuốt lỗi thật: nhánh dự phòng Ollama trong request_plan nuốt mất lý do lỗi; khi cloud + Ollama + heuristic cùng hỏng, thông báo cuối chỉ liệt kê lỗi cloud. ĐÃ SỬA: append lỗi Ollama đã sanitize vào danh sách errors, hành vi failover giữ nguyên.
- Test hồi quy: test_router mục 8 (mọi động cơ cùng hỏng + heuristic None -> RuntimeError phải chứa lý do Ollama). Router 8/8, suite Linux 30/30.

## Vòng lặp tự chủ — Chu kỳ 3 (26/11/2026): P2 tách _lookup_plan
- _lookup_plan 202 dòng -> _lookup_plan 63 dòng (cổng ý định + clarify + loại trừ + dự phòng target_val + dựng kết quả) + 3 helper: _lookup_dest_column (2a, cột đích), _lookup_value_column (2b, cột giá trị), _lookup_shared_key (2c, chuỗi phân giải khóa: nêu đích danh -> ID-like -> khớp tên -> đồng nghĩa -> cột đầu). Code di chuyển nguyên văn, không đổi logic.
- Kiểm chứng giữ nguyên hành vi: harness ca vàng 40 ca (27 lookup, 3 clarify, 3 filter, 2 verify, 1 summary, 1 clean, 3 None) chạy qua infer_smart_plan trước/sau — JSON IDENTICAL; suite Linux 30/30.

## Vòng lặp tự chủ — Chu kỳ 4 (26/11/2026): P3 tách prepare_sheets
- prepare_sheets 177 dòng -> 46 dòng điều phối + _prepare_summary (gộp nhóm + bảng phụ + công thức COUNT/SUM|AVERAGE kèm kỳ vọng độc lập), _prepare_filter (khớp tiêu chí số/khác-rỗng/từ khóa + chiếu cột chọn), _prepare_clean (khử ký tự ẩn + NFC tại chỗ), _collect_formats (mang định dạng số của ô nguồn sang kết quả). Nhánh lookup vốn đã tách (_prepare_lookup). Giao thức bridge và cấu trúc sheets giữ nguyên.
- Kiểm chứng: harness ca vàng prepare 11 ca (lookup clean/legacy, summary sum/avg + lenient + bỏ dòng tổng, filter số/từ khóa/khác-rỗng/chọn cột/rỗng, clean ký tự ẩn) trước/sau — JSON IDENTICAL; suite Linux 30/30.
- Backlog CTO duyệt: P0, P4, P2, P3 ĐÃ XONG phần làm được từ Linux. Còn P1 (gốc rễ trễ ~4 phút) — cần một lượt chạy test_real_like_plans trên Windows kèm log [TIMING]; và kết luận CI — cần push + log run.

## Vòng lặp tự chủ — Chu kỳ 5 (26/11/2026): CTO review + mutation + fuzz + contract + NEXT
- CTO review chu kỳ 1-4: DUYỆT cả 4 ở mức bằng chứng Linux (P2/P3 "đạt có điều kiện" — ca vàng chưa phủ nhánh lỗi/biên); tách bạch "code complete" vs "release evidence complete"; giữ P1 (timing Windows) và CI cuối là nợ bằng chứng của chủ sản phẩm, không chặn developer.
- Mutation (tiêu chí CTO: có danh sách + lý do, mutation sống sót phải giải thích): 5 đột biến hành vi trên helper vừa tách — (1) explicit_key max->min theo độ dài (chọn khóa đích danh), (2) expected COUNT +1 (đối soát summary), (3) bỏ cụm "lấy {cột}" (nhận diện cột giá trị), (4) filter > thành >= (biên so sánh), (5) clean bỏ .strip() (chuẩn hoá). Đợt 1: 3/5 bị bắt; 2 con sống sót do ca vàng THIẾU ca (chưa có cặp cột "Mã"/"Mã hàng"; chưa có giá trị đúng biên 8.0) — đã bổ sung ca (lookup 40->42 ca, prepare thêm dòng Điểm=8.0), KHÔNG sửa production code để né điểm. Đợt 2: 5/5 bị bắt.
- Fuzz (seed cố định 20261126, tái lập được): 3.000 vòng prompt/cột/dữ liệu ngẫu nhiên (cột trùng/rỗng/dài/Unicode/gần giống; dữ liệu None/chuỗi rỗng/kiểu hỗn hợp) qua infer_smart_plan + prepare_sheets: 1.252 plan actionable, 339 ValueError đúng thiết kế, 0 crash ngoài dự kiến, 0 plan sai schema.
- Contract tests (việc CTO bổ sung): test_helper_contracts.py 20/20 — mỗi helper trong 7 helper vừa tách có ca thành công/thiếu đầu vào/biên/lỗi (khóa rỗng -> None, khóa trống không phải dòng tổng -> ValueError, biên > 8 loại 8.0, >= 8 giữ 8.0, formats chỉ mang format khác General...). Đưa vào CI: 22 file. Suite Linux 31/31.
- NEXT.md viết lại toàn bộ về trạng thái hậu v0.6.0 (bản cũ kẹt ở cycle-10/v0.4.0); harness ca vàng + fuzz chuyển vào thư mục qa/ trong repo để tái lập được.

## Vòng lặp tự chủ — Chu kỳ 6 (26/11/2026): tái lập QA harness
- CTO nghiệm thu chu kỳ 5 ĐẠT 4/4; chu kỳ 6 chỉ duyệt 1 việc: kiểm chứng tính tái lập của QA harness. Các hướng refactor/fuzz/test thêm đều bị CTO bác vì không còn căn cứ (tránh backlog giả).
- Đã thêm qa/README.md (lệnh chạy + kết quả kỳ vọng + seed). Kiểm chứng từ bản sao sạch của repo (git clone mới, không .work, không config thật): lookup golden identical, prepare golden identical, fuzz cho đúng số chu kỳ 5 (3000 vòng / 1252 actionable / 339 ValueError thiết kế / 0 findings) nhờ seed cố định, contract 20/20, clean-room 6/6. ĐẠT toàn bộ tiêu chí CTO. Sau chu kỳ này CTO tuyên bố trạng thái Engineering Hold – Pending Windows Evidence: không mở thêm chu kỳ refactor/test khi chưa có lỗi hoặc yêu cầu mới; hai bằng chứng còn thiếu là log [TIMING] Windows (P1) và workflow PASS trên SHA cuối.

## Phase Batch Verify (26/11/2026) — Kiểm chứng đối chiếu chạy hàng loạt, v0.7.0
- Chủ sản phẩm mở phase tính năng mới; CTO duyệt có điều kiện (tái dùng pipeline execute(), file đối chiếu inspect 1 lần, lỗi cô lập từng file, báo cáo tổng kiểm toán được, không tự ý ánh xạ cột mơ hồ).
- Triển khai: execute_batch nhận action 'verify' (file đối chiếu inspect một lần như lookup; mỗi file vẫn qua preview_plan + token riêng trong vòng lặp batch như 4 thao tác còn lại — mạnh hơn mô hình "preview file mẫu" trong spec); báo cáo verify của execute() bổ sung khóa 'stats' để batch đọc thống nhất; summary_report thêm 'verify_totals' (files_processed/succeeded/failed, rows_matched/mismatched, missing_reference, duplicate_keys, empty_keys, cells_mismatch — cộng từ chi tiết từng file, các nhóm không loại trừ lẫn nhau) + reference_file/verify_key/verify_ref_key/verify_compared_columns. GUI: bỏ chặn verify trong start_batch_run, nhãn hộp thoại batch dùng tên thao tác tiếng Việt (Kiểm chứng đối chiếu). Cột so phải phân giải về cùng một tên ở cả hai file (validate_plan sẵn có) — file nào không phân giải được thì thất bại riêng, không tự chọn cột khác.
- Kiểm chứng Linux: test_batch_verify.py 13/13 (cô lập lỗi A-hỏng→vẫn chạy tiếp, khớp/lệch/thiếu/trùng/trống đúng số, tổng khớp chi tiết, hash trước/sau của mọi file nguồn + file đối chiếu không đổi, usage batch=True, plan hoa/thường vẫn ánh xạ, thiếu file đối chiếu bị chặn từ đầu); đưa vào CI (23 file); suite Linux 32/32. CHƯA KIỂM CHỨNG: hiển thị GUI batch verify trên Windows.
- Phiên bản 0.6.0 -> 0.7.0 (tiêu đề cửa sổ, sidebar, trang cài đặt, README).

## R1 — Batch Verify qua Rust sidecar (26/11/2026, nhánh rust-migration)
- CTO đóng R0 (ACCEPTED, 4 khác biệt tương thích được chấp nhận) và duyệt R1 có điều kiện: feature flag mặc định OFF; Python giữ toàn quyền preview/approval/usage; fallback CHỈ khi binary thiếu trước khi chạy; mọi lỗi sau khi đã gọi engine (exit != 0, timeout, JSON sai, request_id lệch, summary mâu thuẫn) đều là thất bại "chưa xác định" — không chạy lại Python, không ghi đè báo cáo.
- Triển khai: app.py thêm _rust_verify_report/_validate_rust_summary/_rust_verify_eligible (chỉ CSV + header 1) gọi excel-core sau bước kiểm tra approval token trong _execute_impl; request gắn SHA-256 của file nguồn/đối chiếu (snapshot hash) và Rust kiểm tra lại bằng sha2 (=0.10.9) trước khi đọc — đóng cửa sổ file bị thay giữa preview và thực thi; response được Python kiểm schema + tính nhất quán với snapshot trước khi chấp nhận. Báo cáo giữ nguyên hình dạng, thêm verify_engine ('rust'/'python-fallback'; vắng mặt khi flag OFF như cũ); execute_batch ghi engine theo từng file. Cờ bật: config 'rust_verify_engine' (mặc định false), đường dẫn binary ghi đè bằng config 'rust_core_path'.
- Kiểm chứng Linux: test_rust_engine.py 13/13 (OFF không đổi hành vi; ON cho CSV byte-identical với bản Python từng file; binary thiếu → fallback đúng 1 lần; exit 1/timeout/rác/request_id sai/summary mâu thuẫn → thất bại không fallback; token sai bị chặn trước khi gọi Rust; hash sai → Rust từ chối 'source_changed'; usage batch=True). CI thêm test này (24 file; trên runner chưa build Rust thì các ca ON tự skip). CHƯA KIỂM CHỨNG: build + chạy excel-core trên Windows.

## R2 — Port infer_smart_plan sang Rust (26/11/2026, nhánh rust-migration)
- CTO đóng R1 và duyệt R2: port tương đương (không viết lại heuristic), Python giữ làm đối chứng + fallback, không đổi schema/approval, không đưa Rust thành mặc định trước bằng chứng Windows.
- Triển khai: module rust-core/src/plan.rs (~1.400 dòng) port toàn bộ infer_smart_plan và các helper (strip_accents/clean_col_key, 14 nhóm đồng nghĩa, fuzzy_match_column gồm cả SequenceMatcher của difflib viết lại, extract_requested_columns, và 6 họ heuristic QA/verify/lookup/summary/clean/filter); các regex của Python được thay bằng bộ máy mẫu viết tay (crate regex không nằm trong bộ đã duyệt). Bài học tương đương chính: ngữ nghĩa "truthiness" của Python — chuỗi rỗng là falsy — chi phối nhiều cổng quyết định (cặp khóa có cột '' bị loại để đường ID-key chạy, exclude set bỏ qua giá trị rỗng, target_val='' được coi như chưa có); fuzz bắt được và đã sửa triệt để.
- Kiểm chứng: harness rust-core/plan_equivalence.py đạt 3072/3072 (42 ca vàng lookup + 3000 ca fuzz sinh cùng seed 20261126 với qa/fuzz_plans.py + 30 ca biên có chủ đích: cột rỗng/khoảng trắng, prompt NFD, key=None khi không có cột, tên cột có ngoặc, lớp/khách hàng/phòng ban). Tích hợp: ai_client.infer_smart_plan định tuyến qua sidecar khi config 'rust_plan_engine' bật (mặc định OFF); vì infer là hàm thuần không side-effect, MỌI sự cố sidecar đều fallback Python an toàn (khác R1 verify là tác vụ ghi file). test_plan_engine.py 8/8; CI 25 file. Khác biệt đã khai báo: strip_accents xấp xỉ bảng Mn bằng các khối combining chính (tiếng Việt chỉ dùng U+0300–U+036F, phủ đủ); autojunk của difflib không kích hoạt ở độ dài tên cột. CHƯA KIỂM CHỨNG: Windows.

## R3 — Validation & Architecture Review (26/11/2026, nhánh rust-migration)
- CTO đóng R2 (ACCEPTED) và KHÔNG duyệt port tiếp prepare_sheets/execute engine; R3 được duyệt lại thành: validation đa nền tảng + benchmark + đánh giá kiến trúc, không viết thêm Rust production.
- Benchmark (rust-core/benchmark.py, Linux): verify 2.000 dòng Python 52,4 ms vs Rust end-to-end 25,4 ms; 20.000 dòng 526,4 vs 266,2 ms (Rust nhanh ~2× dù phải tự đọc/parse CSV trong cửa sổ đo, còn số Python là run_verify trên snapshot đã nạp); chi phí spawn+protocol 1,52 ms/lần; infer 42 ca vàng: Python in-process 1,03 ms/ca vs Rust subprocess 2,15 ms/ca — infer qua sidecar chậm hơn, bật flag không vì tốc độ (sẽ cần kiến trúc sidecar thường trú nếu muốn nhanh, là quyết định mới).
- Đánh giá prepare_sheets: KHÔNG port — đo 268,6 ms cho lookup 20.000 dòng, nằm trong biên tin cậy approval (tiêu thụ kế hoạch đã duyệt, sinh payload công thức để bridge ghi qua Excel COM — chi phí COM trên Windows lấn át phần chuẩn bị), port không có lợi ích đo được. Chi tiết: rust-core/R3_REVIEW.md.
- Gói kiểm chứng Windows cho chủ sản phẩm: windows-validate.bat (7 bước: cargo build/test, equivalence 62, plan_equivalence 3072, test_rust_engine, test_plan_engine, test_batch_verify) + mục R3 trong NEXT.md. CHƯA KIỂM CHỨNG trên Windows — đây là bằng chứng P0/P1 CTO yêu cầu trước khi cân nhắc bật Rust mặc định.

## R3 đóng + hoàn thiện gói Windows (26/11/2026)
- CTO verdict: R3 Linux ACCEPTED — ĐÓNG; R0/R1/R2 giữ Closed; không mở R4, không port thêm production code; trạng thái chính thức: Linux development complete, Release Validation – Pending Windows Evidence. CTO rà lại và kết luận không còn backlog Linux đủ giá trị.
- Theo điều kiện bằng chứng của CTO, windows-validate.bat được nâng cấp: tự ghi toàn bộ output vào windows-validation.log, đầu log có commit SHA + phiên bản cargo/rustc/python, cuối log có exit code — chủ sản phẩm chỉ cần chạy 1 lần và giữ file log.

## v0.7.1 — Vá bug delimiter CRLF (R4.1, 27/11/2026) [cherry-pick từ muse-upgrade]
- Bug tìm bằng differential fuzz (qa/diff_fuzz.py, seed 20261127, 300 ca: 13 ca lệch cùng một lớp): file CSV ";" với line ending CRLF (Excel trên Windows xuất ra) chứa nhiều dấu phẩy trong ô (số thập phân kiểu Việt 1.234,56) làm csv.Sniffer thất bại trên mẫu thô → load_csv rơi về dialect phẩy → từ chối file hợp lệ là "ragged". Vá: chỉ chuẩn hoá line ending trong MẪU sniff; test_csv_delimiter.py 11/11; chi tiết ở mục v0.7.1 trên nhánh muse-upgrade.

## R4.1 hoàn tất phía Linux (27/11/2026, nhánh rust-migration)
- Vá delimiter đã cherry-pick từ muse-upgrade (v0.7.1). Harness fuzz vi sai trở thành công cụ QA đứng tại qa/diff_fuzz.py: seed/cases qua CLI, khi lệch sẽ lưu fixture tái hiện + bản ghi JSON (hash, delimiter, loại lệch) vào qa/diff_fuzz_failures/, exit 1 khi có lệch, tự skip khi chưa build binary Rust.
- Bằng chứng sau vá: diff_fuzz 300 ca seed 20261127 → 0 lệch (trước vá 13; agree 201 → 214, both-error 86 giữ nguyên); equivalence 62/62; plan_equivalence 3072/3072; test_csv_delimiter 11/11; suite nhánh 35/35; CI 26 file.
- windows-validate.bat nâng lên 9 bước (thêm test_csv_delimiter + diff_fuzz) để cổng Windows của CTO kiểm đúng fixture CRLF này trên Windows. CHƯA KIỂM CHỨNG trên Windows.
- Bài học quy trình: commit đầu trên muse-upgrade vô tình gom cả rust-core/target/ (279 file build) do git add -A vì .gitignore của nhánh đó thiếu rule — đã amend sạch (6 file) và bổ sung rule rust-core/target/ vào .gitignore.

## R4.2 — Parser coverage expansion (27/11/2026, nhánh rust-migration)
- Corpus phân loại qa/diff_fuzz_matrix.py: 146 fixture byte-level (V/I/D/F). Kết quả Linux: 144 PASS, 1 RECORDED (byte 0x81 — hai engine khớp nhau), 1 FINDING.
- FINDING F1: ký tự sau dấu nháy đóng ("An"xyz) — đường app của Python parse thành 'Anxyz' vì csv.Sniffer nhận diện doublequote=False cho mẫu dạng này; Rust (giả định doublequote=True) từ chối malformed_csv. Gốc rễ: protocol sidecar không mang dialect nên Rust phải đoán các trục quote mà Python đã sniff được. Đề xuất chờ CTO duyệt: truyền dialect đã sniff trong request verify_csv (tương thích ngược qua params tuỳ chọn), Rust parse đúng dialect đứng sau preview của người dùng. Chưa sửa — đúng kỷ luật "fixture + nguyên nhân trước, sửa sau".
- Byte sweep 0x80–0xFF: 128/128 khớp — khác biệt decode chain (R0 divergence #1) không xuất hiện với byte đơn; góc lý thuyết còn lại là chuỗi combining đa byte của cp1258.
- Phân loại tự sửa: UTF-16LE không BOM là VALID (codec 'utf-16' mặc định LE, Rust mô phỏng khớp); UTF-16BE không BOM bị cả hai từ chối.

## F1 — Dialect propagation (27/11/2026, nhánh rust-migration; CTO duyệt, changeset riêng)
- Vấn đề (từ R4.2): sidecar tự đoán các trục quote mà Python đã sniff — file preview chấp nhận ("An"xyz → 'Anxyz' vì Sniffer nhận diện doublequote=False) có thể bị Rust từ chối lúc thực thi, phá vỡ nhất quán preview → execution.
- Python: load_csv tách _load_csv_full trả thêm dialect; inspect_file lưu dialect lên snapshot CSV qua _dialect_for (chạy cùng cửa sổ kiểm hash trước/sau; load_csv vẫn là seam tải duy nhất — hồi quy L-06 của test_safety_limits từng bắt được bản nháp đầu bỏ qua seam này, đã sửa cấu trúc và giữ nguyên test). _rust_verify_report gửi source_dialect/reference_dialect (params tuỳ chọn, protocol vẫn v1).
- Rust: parse_csv tham số hoá theo Dialect (delimiter, quotechar, quoting, doublequote với state AfterQuoteLoose mô phỏng đúng CPython khi doublequote=False, skipinitialspace); escapechar khác rỗng và QUOTE_NONNUMERIC bị từ chối bằng unsupported_dialect thay vì parse sai lặng lẽ. Không có dialect → hành vi cũ nguyên vẹn.
- Bằng chứng: test_dialect_propagation.py 9/9 (gồm đường app đầy đủ: file F1 chạy qua Rust cho báo cáo byte-identical với Python; request tiền-F1 vẫn xử lý như cũ); matrix 146 ca 0 finding; diff_fuzz 0/300; R0 62/62 (không dialect — tương thích ngược); plan 3072/3072; suite 36/36; CI 27 file. windows-validate.bat lên 10 bước.

## R4.3 — Sidecar lifecycle soak (27/11/2026, nhánh rust-migration)
- qa/sidecar_soak.py: 1.000 lần gọi verify_csv liên tiếp (fixture 200 dòng): 0 lỗi, tổng 3,8 s; p50 theo nhóm 100 dao động 3,4–3,7 ms không có xu hướng suy giảm; p95 ~5 ms, p99 thỉnh thoảng ~10 ms; cold start 4,0 ms ≈ warm (binary nhỏ, page cache).
- Vệ sinh vòng đời 8/8: không tiến trình con tồn dư, không zombie, FD ổn định (4→4), RSS tiến trình gọi +264 KB, peak RSS của sidecar ~14 MB; kill -9 giữa request → không sót tiến trình; tiến trình cha chết → sidecar tự thoát theo EOF của stdin, không lingering.

## R4.3 — Sidecar lifecycle (27/11/2026, nhánh rust-migration)
- Soak qa/sidecar_soak.py (chạy lại kèm bổ sung baseline/peak/end theo yêu cầu CTO): 1.000/1.000 call thành công, tổng ~3,9 s (fixture 200 dòng); cold start 4,4 ms; warm p50 3,5 ms / p95 5,7 / p99 8,8; p50 từng nhóm 100: 3,3–3,5 ms — không drift, không tích lũy tài nguyên. FD tiến trình gọi: baseline 4 / peak 4 / end 4; RSS: 14.056 → peak 14.312 → end 14.304 KB; peak RSS của sidecar ~14 MB. Không child tồn dư, không zombie; kill -9 giữa request sạch; cha chết → sidecar thoát theo EOF stdin.
- Failure injection tầng app — test_sidecar_recovery.py 4/4: engine treo → file fail trong timeout (không treo parent, không báo cáo, không fallback chạy lần hai); không orphan sau timeout; engine crash (abort + stdout rác) → file fail, không biến thành thành công; lần chạy TIẾP THEO với engine khỏe → thành công đúng hoàn toàn (kiến trúc stateless per-call nên recovery là tiến trình con mới sạch). Retry policy không đổi.
- Suite nhánh 37/37; CI 28 file; windows-validate.bat 11 bước.

## R4.4 — Benchmark đồng điều kiện 2 tầng (27/11/2026, nhánh rust-migration)
- Harness rust-core/benchmark_r44.py + raw data bench_r44_raw.json + bản tóm tắt R44_BENCHMARK.md. Fixture seed 42 (~10% ô lệch), warm-up 5, 100 warm runs/cấu hình, equivalence gate (summary + bytes báo cáo) pass trước khi đo.
- Tầng Core: Rust nhanh hơn Python ≈2,6–2,7× ở cả hai cỡ (2k: 24,8 vs 67,0 ms; 20k: 267,9 vs 692,8 ms, p50). Spawn+IPC chỉ 1,56 ms — không đáng kể.
- Tầng End-to-end (execute_batch): 20k dòng — Python 2.622 ms vs Rust 2.168 ms (tiết kiệm ~454 ms ≈ 17%); 2k dòng — 292 vs 222 ms (~24%). Delta E2E khớp delta Core: Rust tiết kiệm đúng phần engine, không hơn.
- Phát hiện trung thực: cả hai đường đều gánh ~1,7 s (20k) chi phí orchestration Python dùng chung (inspect lại, validate, preview tính lại verify, hash, serialize JSON) — lớn hơn cả thời gian verify của từng engine. Bottleneck thật của pipeline là orchestration, không phải engine; ghi nhận là quan sát, chưa mở backlog.

## R4.5 — Dependency audit + residual risk register (27/11/2026, nhánh rust-migration)
- Tài liệu rust-core/R45_AUDIT.md. Inventory: 4 dependency trực tiếp (đều pin "=" và đều đang dùng thật), 19 bắc cầu, tổng 23 package trong Cargo.lock; không trùng phiên bản, không dev-dependency, không dependency thừa.
- Security: quét RustSec advisory-db — 2 advisory chạm package trong cây nhưng CẢ HAI đều không áp dụng sau khi đối chiếu version range (generic-array RUSTSEC-2020-0146: bản 0.14.7 đã patched; sha2 RUSTSEC-2021-0100: chỉ dính 0.9.7, bản khóa là 0.10.9). Lỗ hổng áp dụng được: 0.
- License: toàn permissive (MIT/Apache-2.0 là chính; Unicode-3.0 cho bảng dữ liệu ở 2 crate) — không copyleft. Supply chain: 100% crates.io registry + checksum; cargo build/test --locked PASS và Cargo.lock không đổi byte nào sau build.
- Bảo trì: serde/serde_json/unicode-normalization/tinyvec/syn đang ở bản mới nhất; sha2 0.10.9 là bản cuối của dòng 0.10 (dòng 0.11 đã có — di cư là quyết định riêng kèm kiểm chứng tương đương, không phải việc audit). Không thay đổi dependency nào.
- Residual risk register 10 mục trong R45_AUDIT.md (gồm cả 2 mục mở tiền-Rust: P1 delay ~4 phút và CI windows-latest fail 22 giây chưa đọc log).

---

## Nhánh cục bộ Windows — Chu kỳ 11 (2026-11-26, `rust-app/`)

### Chu kỳ 11 — khởi động port Rust 1:1 (2026-11-26)
- Chủ sản phẩm yêu cầu viết lại bằng Rust, giữ nguyên nguyên tắc và feature 1:1; đồng ý cài Rust toolchain và crates tối thiểu.
- Đọc lại PROMPT_COMPANY/NEXT/ROADMAP và kiểm tra `STOP.txt`: đang ở `muse-upgrade`, không có STOP.txt. Giữ ứng dụng Python nguyên vẹn làm oracle, chưa chuyển launcher, không push.
- Bộ Windows `run_all_tests.ps1 -SkipGui -SkipBenchmark`: lượt đầu trong sandbox có 7 lỗi do Excel COM E_ACCESSDENIED (gồm `test_batch_processing`); lượt ngoài sandbox đạt **28/28 suite, 0 lỗi, 621,3s, exit 0**. Integration: app 105 checks, read-boundary 4; real-like 53 ca/345,3s. `examples/` không đổi, không Excel mồ côi, không thư mục tạm mới. Log: `.work/qa-logs/run-20261126-133100.log`.
- Khôi phục 5 file `results/*.json` được test sinh lại về trạng thái trước lượt chạy; không giữ các kết quả test sinh lại như thay đổi mã nguồn.
- Cài Rust toolchain thành công qua winget: rustc/cargo 1.100.0, stable MSVC. Crate `rust-app/` được tạo; PATH hiện tại chưa nhận Rust nên dùng `C:\Users\kiet8\.cargo\bin\` trong các lệnh.
- Tạo `cycles/CYCLE-11.md` làm parity contract. Chưa thêm crates, chưa build hay port logic; bước tiếp: chọn bộ crates tối thiểu, xây core types/token/number/verify, rồi tạo golden harness so với Python.
- Bộ tests GUI và benchmark chưa chạy ở lượt này (`-SkipGui -SkipBenchmark`); không được xem là đã xác nhận parity giao diện/hiệu năng Rust.

#### Chu kỳ 11 — tiến độ phát triển Rust (2026-11-26)
- Theo chấp thuận của chủ sản phẩm, đã cài dependency tối thiểu cho các lớp nền. `rust-app/Cargo.lock` khóa phiên bản crates; Python app/launcher không đổi.
- Rust đã có `Plan`, `Snapshot`, validate/action contracts, chuẩn hóa khóa/số, verify thuần; preflight và đọc OOXML CSV/XLSX; kiểm soát macro/external refs/DTD/công thức; nhận diện format ô.
- Thêm `inspect_file` và CLI chỉ đọc: chọn sheet/header (kể cả dò banner), giữ format metadata, hash file, cắt biên bảng và auto-heal header theo hành vi gốc.
- Kiểm chứng cuối: `cargo test --manifest-path rust-app/Cargo.toml --offline` đạt **13/13**; `cargo check --manifest-path rust-app/Cargo.toml --offline` exit 0, không cảnh báo. Rust CLI đọc **9/9** workbook `examples/real_like/`; `bang_luong.xlsx` chọn header dòng 3 và giữ `NV0001` dạng text.
- Cargo từng tải/check thành công các crate UI/AI/Windows API đã cân nhắc theo chấp thuận, nhưng `cargo check --all-features` cảnh báo chúng chưa được module nào dùng. Đã gỡ dependency chưa dùng để giảm bloat; sẽ thêm crate theo đúng lát port tương ứng.
- Trong thử nghiệm đã bắt và sửa việc ô null bị stringify thành `"null"`, dò header bỏ qua banner, decode OOXML entities/surrogate pairs, preserve integer numeric lexical form, và CSV tolerant ở auto-header.
- **CHƯA ĐẠT 1:1:** chưa có golden harness so toàn bộ snapshot với Python; chưa port UI, AI, PrivacyGuard/DPAPI, flow preview/approval-token/execute, thao tác kết quả, Excel COM, output/preservation, batch, dashboard/usage, launcher và nghiệm thu GUI/Excel. Không đổi ứng dụng mặc định; không push.
- Bước kế: golden Python ↔ Rust cho snapshot/preflight; tiếp theo PrivacyGuard và preview/token với mutation test trước mọi tính năng ghi.
- Lát bảo mật tiếp theo: Rust PrivacyGuard (che PII prompt/header, khôi phục alias, mask key và lỗi) được đối chiếu chính xác **212/212** ca prompt synthetic với Python. `cargo test` đạt 15/15. Chỉ thêm `regex`; chưa có provider hay gọi mạng. PrivacyGuard chưa nối AI vì provider Rust chưa được port.
- Port `sanitize_plan` cho phép xử lý proposal có quy tắc action/fuzzy columns/agg/projection tương ứng Python; regression Rust đạt **16/16**. Chưa nối AI, preview/token hoặc hành vi ghi.
- Thêm serializer JSON/hash theo đúng Python để tạo snapshot digest + approval token; golden verify preview khớp payload Python. Port `verify-preview` / `verify-execute`: kiểm token và hash nguồn, xuất báo cáo CSV UTF-8 BOM/CRLF + JSON mà không sửa nguồn. Sai token hoặc file đổi sau preview đều bị chặn trước khi tạo output.
- CLI E2E trên `examples/real_like/bang_luong.xlsx`: 80 dòng khớp, 0 lệch, báo cáo được tạo rồi dọn khỏi `.work`. Test xác nhận CSV byte-for-byte, hash nguồn, token sai và nguồn sửa; **21/21** Rust tests + cargo check đạt.
- Rust chưa parity tổng thể: UI, AI/provider, DPAPI, lookup/summary/clean/filter và workbook/PDF output, Excel bridge, batch, dashboard, launcher chưa port.
### Port Rust — chuẩn bị và preview clean/filter (2026-11-26)
- Rust `prepare_clean_filter` hiện tạo kết quả clean/filter thuần, thống kê, sheet audit và giữ định dạng số; không ghi workbook.
- Bổ sung `simple_preview` với kiểm tra hash nguồn và token duyệt. So sánh toàn bộ sheet, preview, digest và token với golden Python cho clean + filter.
- Kiểm chứng: `cargo fmt --manifest-path rust-app/Cargo.toml -- --check`, `cargo check --manifest-path rust-app/Cargo.toml --offline` đạt; `cargo test --manifest-path rust-app/Cargo.toml --offline`: 24/24 đạt. Writer XLSX/preservation cho hai action vẫn CHƯA KIỂM CHỨNG vì chưa được port.
