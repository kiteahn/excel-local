# Excel Local Lazy (v2.6)

Ứng dụng Windows xử lý bảng tính cục bộ theo hướng **Web-first Local Product** trên một lõi Python duy nhất ([app.py](app.py)):

- **Local Workspace Server — Giao diện chính (`Mo-Web-App.cmd` / `local_server.py` + `web_ui.html`):** máy chủ web cục bộ FastAPI + SQLite + xác thực `scrypt` + cô lập tài khoản, chạy chế độ **headless (`allow_com=False`)** không phụ thuộc Excel COM, hỗ trợ **nối chuỗi pipeline 1-click (`POST /api/runs/{run_id}/promote-to-file` — dùng ngay kết quả vừa chạy làm tệp nguồn cho bước kế tiếp)**, **gộp nhiều file CSV/XLSX kèm tự dò dòng tiêu đề & cột đánh dấu `Nguon_tep` (`allow_xlsx=True`)**, **chạy hàng loạt Batch cả cho `summary`/`clean`/`filter`/`lookup` xuất ZIP XLSX chuẩn headless lẫn `verify`/`scan`**, trình dựng kế hoạch trực quan cho khóa ghép cặp & `selected_columns` an toàn với `,`/`;`, chuẩn hóa Unicode NFC đồng bộ Python–Rust, cảnh báo `formula_cells`, xem tóm tắt dữ liệu F6b (`row_previews`), chọn chế độ AI cục bộ (Heuristic/Ollama) hoặc **Cloud Smart Router kèm hộp duyệt PII bắt buộc (`POST /api/ai/cloud-preview` + `cloud_approval_token`)**, phản hồi AI (`Flywheel`), lọc lịch sử/nạp lại kế hoạch, xuất/nhập Template JSON, xuất CSV/`?format=xlsx`/PDF an toàn và quản lý qua `server.ps1`.
- **Desktop GUI/CLI — Chế độ bảo trì (`app.py`, 100% Python Standard Library):** giao diện Tk + đối soát độc lập bằng native Microsoft Excel Desktop (COM) dành cho các ca cần Excel Desktop tính lại công thức gốc.
- **Rust sidecar tùy chọn (`rust-core/`):** tăng tốc kiểm chứng đối chiếu CSV (`verify_csv`); nhánh thử nghiệm port 1:1 `rust-app/` tạm đóng băng để tập trung nguồn lực vào 1 lõi duy nhất.

Người dùng tự chọn động cơ AI: chế độ cục bộ (heuristic/Ollama) không gửi gì ra ngoài; chế độ cloud gửi **tên cột và câu yêu cầu đã qua bước che PII bằng regex** tới nhà cung cấp đã chọn — không gửi dữ liệu hàng (xem mục "Bảo mật & quyền riêng tư" để biết giới hạn).

## Yêu cầu

- **Chế độ Desktop (`app.py`):** **Windows 10/11**, **Microsoft Excel Desktop** (đã kiểm chứng với Excel Microsoft 365 16.0.20430.20092; chưa kiểm chứng với Excel Microsoft Store, Excel Online, LibreOffice hay macOS) và **Python 3.12+** (đã chạy thật trên Python 3.14). **Không cần cài thư viện ngoài** (100% Python Standard Library).
- **Chế độ Local Server (`local_server.py`):** Python 3.12+ và các gói trong `requirements-server.txt` (`python -m pip install -r requirements-server.txt`). Không cần Excel Desktop vì toàn bộ đường đọc/xuất XLSX/PDF chạy thuần Python (`allow_com=False`).
- **Rust sidecar tùy chọn (`rust-core/`):** tăng tốc kiểm chứng đối chiếu CSV (`verify`) với parity byte-for-byte cùng Python; mặc định tắt feature flag và chỉ dùng khi đã build binary (`cd rust-core && cargo build --release`).
- Các test không cần Excel (`tests_offline.txt`) và `test_local_server.py` chạy được trên cả Windows và Linux trong CI.

## Mở ứng dụng

Chạy một lần `Tao-Shortcut.bat` để tạo biểu tượng **Excel Local Lazy** trên Desktop và Start Menu (kèm `icon.ico`) — từ đó chỉ cần nhấp đúp biểu tượng là app mở ngay, không cửa sổ đen, không cần vào thư mục. Cách cũ vẫn dùng được: nhấp đúp `start.cmd` hoặc chạy `python app.py`. Máy hiện tại đã có Python 3.14 và Excel Microsoft 365. Không cần cài thêm bất kỳ thư viện ngoài nào (100% Python Standard Library).

1. Chọn **File nguồn** XLSX/CSV (định dạng XLS cũ chưa được hỗ trợ — xem mục Giới hạn). Bấm **🔍 Tự tìm dòng** nếu file có các dòng tiêu đề/banner phía trên. Bật tùy chọn **Tự chữa lành ô gộp & cột khuyết** để tự động xử lý ô gộp và cột trùng tên.
2. Với đối chiếu, chọn thêm **Danh mục đối chiếu** và các cột khóa/giá trị.
3. Chọn động cơ AI:
   - **🏠 Ollama Cục bộ (Offline) — MẶC ĐỊNH (quyết định 2026-10-30):** Ứng dụng chỉ gọi Ollama tại 127.0.0.1 trên máy, không cần internet, không gửi gì ra ngoài. Đây là động cơ được chọn sẵn khi chưa có cấu hình đã lưu; cấu hình bạn đã lưu trước đó vẫn được tôn trọng.
   - **⚡ Smart Multi-Model Router (tùy chọn, bạn tự bật):** Tự động luân phiên giữa các model AI miễn phí & trả phí chất lượng cao (Google Gemini Free Tier, Groq Llama 3.3 70B, OpenAI). Tự động failover sang model kế tiếp khi gặp giới hạn hạn mức (quota) và tự động fallback về Ollama Local khi mất mạng internet. Cloud KHÔNG tự bật — chỉ chạy khi bạn chọn chế độ này (hoặc một nhà cung cấp cloud) trong giao diện/Cài đặt AI.
4. Bấm **⚙ Cài đặt AI & Smart Router** để nhập API Key (được mã hóa bằng Windows DPAPI; chỉ tài khoản Windows hiện tại mới giải mã được — đây là lớp bảo vệ khi file cấu hình bị sao chép, không phải bảo vệ tuyệt đối nếu chính tài khoản/máy đã bị xâm nhập). Có thể dùng API Key hoàn toàn miễn phí từ Google AI Studio hoặc Groq Cloud.
5. Nhập yêu cầu tự nhiên rồi bấm **✨ AI Phân tích & Lập đề xuất**, hoặc chọn cột thủ công. Nếu động cơ sắp gửi lên cloud, ứng dụng hiện hộp **xem trước đúng đoạn chữ và tên cột đã che**; bấm Cancel để hủy, khi đó không có dữ liệu nào rời máy.
6. Bấm **3. Kiểm tra kết quả dự kiến (Preview)** để xem trước dữ liệu mẫu và các thẻ thống kê trực quan.
7. Bấm **Chấp nhận và thực hiện** để Excel native thực thi, tính toán và đối soát độc lập.


| Thao tác | Kết quả |
|---|---|
| Lọc & Trích xuất | Lọc dòng dữ liệu theo từ khóa/chức vụ (cán sự, lớp trưởng, tổ trưởng...), điều kiện số (>=, <=, >, <) hoặc không trống từ **1 file đơn lẻ** (KHÔNG CẦN file đối chiếu); hỗ trợ trích xuất riêng các cột mong muốn (Column Projection / Trích chọn cột); tự động bỏ qua banner hành chính ("Cộng hòa...", "Độc lập...") |
| Đối chiếu | Khớp khóa chính xác, công thức INDEX/MATCH từ mẫu cố định, liệt kê `KHOP`, `KHONG_TIM_THAY`, `KHOA_TRUNG`, `KHOA_TRONG` |
| Kiểm chứng đối chiếu | **Chỉ đọc**: so từng dòng file gốc với file đối chiếu theo khóa, báo cáo dòng khớp / dòng lệch (kèm giá trị hai bên) / thiếu trong file đối chiếu / khóa trùng / khóa chỉ có ở file đối chiếu; xuất báo cáo CSV, không sửa file nào. Số so theo giá trị (`500.000` = `500000`), chữ so sau chuẩn NFC, bỏ khoảng trắng thừa, không phân biệt hoa thường. **Hỗ trợ chạy hàng loạt (batch)**: đối chiếu cả thư mục file nguồn với một file đối chiếu, báo cáo CSV riêng từng file + JSON tổng hợp (khớp/lệch/thiếu/trùng/trống), lỗi từng file được cô lập |
| Tổng hợp (`summary`) | Cộng/đếm/trung bình một cột số theo nhóm; SUM/COUNT trên vùng riêng của từng nhóm trong Excel được so với tổng Decimal và số dòng tính độc lập bằng Python |
| Làm sạch (`clean`) | Bỏ khoảng trắng đầu/cuối và chuẩn NFC ở một cột, trên sheet kết quả; không xóa dòng trùng |
| Tách tệp (`split` / F2a) | **Chỉ đọc file nguồn**: tách 1 tệp theo giá trị cột khóa thành nhiều CSV trong thư mục con + `index.json` + biên bản JSON (ghi nguyên tử qua thư mục tạm) |
| Gộp tệp (`merge` / F2b) | **Chỉ đọc file nguồn**: gộp nhiều CSV (hoặc cả `.xlsx` cùng cấu trúc cột trên Local Server với `header_row` tự dò) theo thứ tự manifest thành 1 CSV mới + tùy chọn thêm cột `Nguon_tep` + biên bản JSON kiểm `output_sha256` |
| Quét & Hàng loạt (`scan`, `batch_*`) | Chạy hàng loạt (`Batch`) không phụ thuộc Excel COM cho cả **CSV (`verify`, `scan`)** lẫn **workbook XLSX (`summary`, `clean`, `filter`, `lookup`)** qua thư mục ZIP + `batch_summary.json`, lỗi từng file được cô lập; hỗ trợ **Dùng làm nguồn (`promote-to-file`)** để nối chuỗi nhiều bước xử lý trên một kết quả đơn |
| Phân tích nghi trùng (`dedupe` / F6) | **Chỉ đọc**: gom nhóm bản ghi giống/gần giống theo NFC + bỏ dấu + Dice bigram đa tập, gắn cờ cột xung đột, không sửa file nguồn |
| Loại bỏ trùng (`dedupe_remove` / F6b) | **Chỉ hỗ trợ CSV ở v1**: xóa đúng các dòng đã chọn giữ (`keep`) sau bước preview + approval token, đối soát độc lập multiset dòng kết quả + xuất CSV mới và biên bản JSON (UI/Server chặn `.xlsx` ngay trước khi ghi) |
| AI tiếng Việt | Tự động phân tích yêu cầu ngôn ngữ tự nhiên thành thao tác phù hợp (hoặc `clarify` để hỏi lại); hỗ trợ mẫu kế hoạch (`plan_templates` / F5) tách biệt token giữa các file |
| Xem trước và chấp nhận | Dự kiến tính trong RAM; thay đổi file, dữ liệu, cột, PDF hoặc thư mục đầu ra làm mất hiệu lực bản chấp nhận |
| Xuất bản | Sau khi chấp nhận và đối soát: workbook XLSX mới (hoặc báo cáo CSV + JSON nguyên tử), biên bản `output_sha256`, xuất `?format=xlsx` an toàn không công thức và báo cáo PDF tùy chọn |

## Chạy nhanh Local Workspace Server (`Mo-Web-App.cmd` / `server.ps1`)

Cài phụ thuộc một lần (chỉ cần cho chế độ server; Desktop không cần):

```powershell
python -m pip install -r requirements-server.txt
```

**Mở 1-click:** nhấp đúp `Mo-Web-App.cmd` để tự bật server nền, kiểm `/api/health` và mở trình duyệt tại `http://127.0.0.1:8787`.

Hoặc quản lý chi tiết bằng `server.ps1` (PowerShell 5.1, luôn khóa `--data-dir` về `server_data/` và `TEMP`/`TMP` về `.work/`):

```powershell
powershell -NoProfile -File .\server.ps1 start        # Bật server nền tại http://127.0.0.1:8787 và kiểm /api/health
powershell -NoProfile -File .\server.ps1 status       # Xem PID, /api/health và dung lượng SQLite
powershell -NoProfile -File .\server.ps1 restart      # Khởi động lại sạch
powershell -NoProfile -File .\server.ps1 stop         # Dừng tiến trình Python đang nghe cổng 8787
powershell -NoProfile -File .\server.ps1 backup       # Sao lưu online SQLite (an toàn với WAL) + PRAGMA quick_check
powershell -NoProfile -File .\server.ps1 cleanup      # Chạy khô liệt kê rác tmp/outputs quá 14 ngày (thêm -Apply để xóa)
```

**Dùng thử trong 2 phút:**
1. Mở `http://127.0.0.1:8787` và tạo tài khoản Admin đầu tiên trên màn hình khởi tạo.
2. Chọn 1 hoặc nhiều tệp mẫu trong `examples/` (hoặc tệp `.csv`/`.xlsx` của bạn) rồi bấm **Tải lên** (tệp có dòng tiêu đề/banner tự động nhận đúng dòng tiêu đề).
3. Chọn thao tác và cột ngay trên **Trình dựng kế hoạch trực quan** (hoặc gõ yêu cầu tiếng Việt rồi bấm **AI đề xuất cục bộ**), bấm **Xem trước & Cấp token**, kiểm bảng xem trước rồi bấm **Thực thi theo token** và tải CSV / XLSX / PDF.

**Xử lý sự cố thường gặp:**
- *Trùng cổng 8787:* chạy `powershell -NoProfile -File .\server.ps1 start -Port 8788` và mở `http://127.0.0.1:8788`.
- *Sao lưu / khôi phục dữ liệu:* chạy `server.ps1 backup` (tạo bản sao trong `server_data\backups\`); để khôi phục, chạy `server.ps1 stop`, thay `server_data\excel_server.db` bằng tệp sao lưu rồi chạy `server.ps1 start`.
- *Cần đặt lại tài khoản local:* chỉ làm khi chưa có dữ liệu cần giữ — dừng server, sao lưu rồi di chuyển `server_data\excel_server.db`, khởi động lại để hiện màn hình bootstrap Admin.

Toàn bộ dữ liệu upload, lịch sử chạy và kết quả nằm 100% cục bộ trong `server_data/` (được loại trừ khỏi git). Mọi phiên ghi trên server dùng `BEGIN IMMEDIATE` + `claim_token` chống ghi đè đồng thời, cache snapshot kiểm tra SHA-256 trực tiếp trên đĩa và chạy headless `allow_com=False`.

Sheet nguồn trong XLSX vẫn nằm trong workbook kết quả. Sheet kết quả chứa ảnh chụp giá trị đã tính lại; các công thức nguồn vẫn được giữ tại sheet gốc. Công thức đối chiếu/tổng hợp mới tham chiếu dữ liệu nội bộ của workbook kết quả. Tác vụ không cập nhật tự động từ một file danh mục đã đổi: nạp lại dữ liệu rồi chạy tác vụ mới.

Khóa được chuẩn NFC, bỏ khoảng trắng đầu/cuối, không phân biệt hoa thường. Mã chuỗi `00123` giữ số 0 đầu; mã số với định dạng toàn số 0 như `00000` được đối chiếu theo mã hiển thị. Số `123` ở định dạng General khớp chuỗi `123`; không khớp `00123`. Khóa ngày/giờ dạng số phải chuyển thành chuỗi theo quy tắc rõ ràng trước.

Khóa danh mục xuất hiện nhiều lần luôn được báo trùng, kể cả các giá trị giống nhau; ứng dụng không tự lấy dòng đầu. Ký tự `*`, `?`, `~` được xử lý như ký tự thường khi tra cứu. Ô không tìm thấy giữ trống ở cột giá trị và có trạng thái riêng.

## Giới hạn v1

- XLSX/CSV tối đa 80 MB; XLSX tối đa 256 MB dữ liệu giải nén; tối đa 20.000 dòng dữ liệu, 60 cột và 400.000 ô được đọc trên sheet chọn.
- Một hàng tiêu đề, tên cột đầy đủ và không trùng (so trùng theo dạng chuẩn NFC, nên cùng một tên viết kiểu NFC và NFD cũng bị coi là trùng). CSV ưu tiên UTF-8 hoặc UTF-16 có BOM, dấu phân cách phẩy/chấm phẩy/tab; nếu không giải mã được bằng hai encoding đó, bộ đọc sẽ thử lần lượt cp1258/cp1252/latin1 (hành vi thực tế của `load_csv`, bản cũ của tài liệu ghi "không đoán encoding cũ" là không đúng với code).
- Số tổng hợp: ô số Excel hoặc chuỗi số dùng dấu chấm thập phân và không phân nhóm nghìn. Không tự đoán `1,234`, không tự đổi ô trống thành 0; từ chối số/tổng nhóm vượt 10^14 hoặc có hơn 15 chữ số có nghĩa. Dung sai đối soát số học tuyệt đối 0,000001; tác vụ dừng khi vượt dung sai.
- V1 từ chối sheet có giá trị lỗi Excel sau khi tính lại; không biến mã lỗi COM thành số. CSV không nhận ô dài quá 32767 ký tự hoặc ký tự điều khiển không hợp lệ.
- Chưa hỗ trợ XLS/XLSM, macro, OCR, Word, công thức tự do, cập nhật PivotTable, ghép nhiều-nhiều hay chọn bản ghi trùng theo quy tắc nghiệp vụ.
- Từ chối workbook có VBA/macro Excel 4.0, ActiveX, đối tượng nhúng, kết nối dữ liệu hoặc quan hệ ngoài; chính sách hiện tại cũng từ chối hyperlink ngoài. Kiểm tra cả công thức trong defined names. Chỉ nhận các hàm trong allowlist ở `app.py`; INDIRECT và tham chiếu bảng có ngoặc vuông chưa hỗ trợ.
- Bảo toàn được kiểm tra tự động ở mức giá trị/công thức của sheet gốc và hash file nguồn. Chưa chứng minh bảo toàn mọi kiểu định dạng, biểu đồ, PivotTable, chữ ký hoặc đối tượng trên mọi workbook; cần nghiệm thu bằng file đại diện trước khi mở rộng cam kết.
- PDF được xuất từ Excel, có trạng thái **chưa kiểm tra trực quan** trong biên bản. Bảng quá rộng vẫn cần điều chỉnh vùng in/bố cục.

## Runtime AI

Runtime portable: Ollama **0.35.1**, cổng **127.0.0.1:11435**; model **qwen3:4b-q4_K_M**, digest **2bfd38a7daaf4b1037efe517ccb73d1a3bbd4822cf89f1a82be1569050a114e0**. `runtime/runtime-lock.json` ghi hash binary và model đã chuẩn bị. Ứng dụng kiểm tra lock trước khi dùng.

`setup-runtime.ps1` dành cho giai đoạn chuẩn bị có mạng: tải bản phát hành chính thức đã khóa SHA-256 và model. **Đoạn này chỉ mô tả chế độ Ollama cục bộ:** ở chế độ đó, ứng dụng chỉ gọi API loopback (127.0.0.1:11435), không tự tải model, không dùng proxy/chuyển hướng và không tự chuyển sang cloud khi lỗi; `OLLAMA_NO_CLOUD=1` được đặt khi khởi động server Ollama. **Ở chế độ Smart Router hoặc khi chọn một nhà cung cấp cloud, ứng dụng CÓ gửi dữ liệu ra internet** — cụ thể là tên cột và câu yêu cầu của người dùng, sau khi đã qua bước che PII/bí danh cột (xem mục Bảo mật) — tới đúng nhà cung cấp đã cấu hình khóa; khi cloud lỗi/hết quota và tùy chọn `auto_fallback` đang bật (mặc định bật), ứng dụng mới rơi xuống Ollama cục bộ. Ở mọi chế độ, AI chỉ nhận tên cột và yêu cầu để lập kế hoạch; dữ liệu hàng không được đưa vào prompt.

Máy đã kiểm tra: RAM khoảng 16 GB, i5-12450H, RTX 2050 VRAM 4 GB, Excel Microsoft 365 16.0.20430.20092. Trong lần triển khai, `nvidia-smi` báo **GPU is lost**; Ollama đang dùng CPU. Không thay đổi driver hoặc khởi động lại máy trong tác vụ này. Sau khi người dùng khởi động lại và GPU hoạt động, runtime có thể cần khởi động lại để nhận diện GPU.

## Bảo mật & quyền riêng tư (mô tả đúng hành vi code, kèm giới hạn)

1. **Che PII bằng regex + ngữ cảnh (Privacy Guard):** Trước khi gọi bất kỳ động cơ AI nào (cloud hoặc Ollama), hệ thống quét câu yêu cầu và che CCCD (12 số), CMND (9 số), SĐT VN (+84, 03x-09x), email, số tài khoản ngân hàng, mã số thuế, mật khẩu, cùng tên riêng có từ xưng hô hoặc tên đứng một mình từ 3 từ trở lên bắt đầu bằng họ Việt phổ biến. **Giới hạn (đã đo bằng bộ 125 mẫu PII + 87 mẫu không phải PII = 212 câu trong `test_privacy_guard_cases.py`; 0 rò lọt ngoài 2 giới hạn đã ghi, 0 che nhầm = 0% ≤ ngưỡng 2%):** đây vẫn là regex nên không bảo đảm che hết — tên chỉ 2 từ, tên dân tộc không bắt đầu bằng họ Kinh, hoặc định dạng lạ có thể lọt; tên đường/phố trùng họ người được loại trừ bằng danh sách và từ chỉ địa danh, nhưng có thể còn sót. Ngược lại, số 9 chữ số đứng sau đơn vị tiền, sau MSSV/mã sinh viên, và mã 13 chữ số sau chữ "mã" (trừ ngữ cảnh tài khoản/ngân hàng) được giữ nguyên thay vì che. Đừng gõ thông tin định danh thật vào ô yêu cầu.
2. **Bảo vệ tiêu đề cột (Column Pseudonymization):** Tiêu đề cột chứa dữ liệu nhạy cảm được thay thế bằng bí danh `[COT_BAO_MAT_i]` khi gọi API và hoàn nguyên cục bộ khi nhận kết quả.
3. **Mã hóa khóa API bằng Windows DPAPI:** Khóa OpenAI API Key được mã hóa bằng chuẩn Windows Data Protection API (DPAPI). Không lưu văn bản thô trên ổ đĩa; chỉ tài khoản Windows hiện tại mới có thể giải mã.
4. **Bộ nhớ đệm kế hoạch cục bộ (Local Plan Cache):** Yêu cầu lặp lại cùng ý định được phục vụ ngay từ RAM trong 0ms, không phát sinh bất kỳ kết nối mạng nào ra ngoài (Zero Egress).
5. **Cách ly chỉ thị & Chống Prompt Injection:** Sử dụng ranh giới XML (`<danh_sach_cot_nguon>`, `<yeu_cau_nguoi_dung>`) và chỉ thị hệ thống cấm mô hình thực thi shell hoặc phá vỡ cấu trúc schema.
6. **Dữ liệu hàng không vào prompt:** Theo thiết kế, prompt gửi cho AI chỉ gồm tên cột (đã thay bí danh nếu nhạy cảm) và câu yêu cầu đã che PII; giá trị các hàng dữ liệu không được đưa vào prompt ở bất kỳ chế độ nào. AI chỉ trả JSON kế hoạch thuộc 6 loại: 5 thao tác thực thi (`lookup`, `summary`, `clean`, `filter`, `verify` — riêng `verify` chỉ đọc và xuất báo cáo) và `clarify` (hỏi lại, không thực thi). Mọi công thức được sinh từ template cố định và đối soát độc lập trong native Excel Desktop.
7. **Tự động dọn dẹp file tạm:** Hàm `cleanup_stale_work_dirs()` tự động dọn sạch các thư mục tạm trong `.work/` khi ứng dụng khởi động.

## Kiểm tra và mã nguồn

Danh sách các suite offline (không cần Excel, 100% stdlib) được quản lý tập trung tại `tests_offline.txt` và dùng chung cho cả `run_all_tests.ps1` lẫn `.github/workflows/tests.yml`:

```powershell
powershell -NoProfile -File .\run_all_tests.ps1 -SkipExcel -SkipBenchmark  # 53 suite: 47 offline + secret_scan --working-tree + 2 Windows DPAPI + test_local_server.py + test_real_data_headless.py + test_server_ps1.ps1
powershell -NoProfile -File .\run_all_tests.ps1                            # Chạy đủ cả Nhóm 3 (Excel Desktop COM + GUI), kiểm tra examples/ sạch và Excel mồ côi
powershell -NoProfile -File .\run_all_tests.ps1 -Only local_server         # Chạy chọn lọc theo tên suite hoặc nhóm
python -X utf8 test_local_server.py                                        # 98 check tích hợp & bảo mật Local Server (auth, IDOR, F1/F3/F2a/F2b/F4/F6/F6b + row_previews, sample, output_preview, formula_cells, selected_columns list[str], Ollama & Cloud PII-preview gate, templates JSON, PDF, XLSX, claim fencing, cache SHA-256, web_ui.html)
python -X utf8 test_real_data_headless.py                                  # 16 check end-to-end headless trên toàn bộ 21 tệp examples/ (52/52 CURATED kế hoạch, 0 COM, SHA-256 nguyên vẹn)
powershell -NoProfile -File .\test_server_ps1.ps1                          # 7 check tự động cho server.ps1 (status/start/backup/cleanup/stop trên cổng tạm)
python -X utf8 qa/server_soak.py                                           # Kiểm thử tải/đồng thời Local Server (CSV 20k dòng, XLSX 10k dòng, batch 25 file, 4 luồng, phục hồi crash)
python -X utf8 test_cto_m1_edges.py                                        # 24 check điều kiện biên M1 + ghi nguyên tử CSV/JSON & selected_columns chứa ,/;
python -X utf8 secret_scan.py --working-tree                               # Quét mẫu bí mật cây làm việc (chạy không tham số để quét cả lịch sử git)
```

`run_all_tests.ps1` chia 4 nhóm rõ ràng: **1-offline** (đọc từ `tests_offline.txt` + `benchmark_python_stages.py` + `secret_scan.py --working-tree`), **2-windows** (`test_router.py`, `test_security_privacy.py` với DPAPI thật), **2b-server** (`test_local_server.py`, `test_server_ps1.ps1`), và **3-excel** (tất cả test gọi Excel Desktop COM/GUI như `test_headers.py`, `test_single_file_filter.py`, `test_diverse_scenarios_e2e.py`, `test_batch_processing.py`, `test_app.py --integration`, `test_real_excel_v16.py`...). Script trả exit code 1 nếu có suite lỗi, nếu `examples/` bị sửa đổi hoặc còn tiến trình Excel do bridge tạo. Dùng `-SkipExcel`, `-SkipServer`, `-SkipGui`, `-SkipBenchmark` để bỏ bớt nhóm tương ứng. Log từng suite nằm trong `.work/qa-logs/`.

Bộ dữ liệu giống thật Q4 nằm trong `examples/real_like/` (9 workbook tổng hợp, 6 loại bảng nguồn). `test_real_like_plans.py` đo **53/55 = 96,4%** kế hoạch đúng ngay lần đầu; 50 kế hoạch curated được chạy đầy đủ qua Excel, kết quả **49 thành công, 1 từ chối đúng vì ô `#N/A`, 0 lỗi**. Chi tiết và giới hạn lịch sử ở `cycles/CYCLE-07.md`.

Q6 tách tiếp phần dễ bảo trì mà không đổi hành vi: `_filter_plan` 226 → 121 dòng, `gui()` 713 → 23 dòng, `App.__init__` 213 → 16 dòng. Chi tiết lịch sử ở `cycles/CYCLE-09.md`.

### Bảng kiểm phát hành nhanh

Trước khi đóng gói hoặc phát hành bản mới:
1. Chạy đủ `powershell -NoProfile -ExecutionPolicy Bypass -File .\run_all_tests.ps1 -SkipBenchmark` (gồm `1-offline`, `2-windows`, `2b-server`, `3-excel`, `examples/` sạch và `0` `EXCEL.EXE` mồ côi).
2. Chạy kiểm thử tải & đồng thời `python -X utf8 qa/server_soak.py` và đối xứng Python–Rust `python -X utf8 rust-core/plan_equivalence.py`.
3. Chạy `python -X utf8 secret_scan.py --working-tree` đảm bảo `0` phát hiện ngoài allowlist.
4. Sao lưu SQLite đang chạy trước khi nâng cấp bằng `powershell -NoProfile -ExecutionPolicy Bypass -File .\server.ps1 backup`.

### CI trên GitHub Actions

`.github/workflows/tests.yml` gồm 2 job chạy trên cả `windows-latest` và `ubuntu-latest` (không dùng Excel, không gọi cloud, không dùng khóa thật):

- **`offline`:** chạy toàn bộ **47 suite offline** từ `tests_offline.txt` (chỉ Python stdlib, gồm `test_merge.py` 38 check); trên Windows chạy thêm `test_router.py` và `test_security_privacy.py`.
- **`local-server`:** cài `fonts-dejavu-core` (trên Ubuntu) + `requirements-server.txt` và chạy `test_local_server.py` (101 check) và `test_real_data_headless.py` (17 check).

Các test cần Excel Desktop/GUI chỉ chạy cục bộ qua `run_all_tests.ps1` trên Windows có Microsoft Excel.

Các file kết quả kiểm tra và benchmark nằm trong thư mục `results/`. `test_app.py` ghi theo chế độ chạy để các lần chạy không ghi đè lẫn nhau: `results/test-results-unit.json` (chỉ logic), `results/test-results.json` (đủ integration Excel), `results/test-results-ai.json` (có thêm AI cục bộ). Mỗi file ghi từng phép kiểm tra đã chạy. Đây không phải bằng chứng về mọi loại workbook hay khả năng chống mọi tấn công. Kết quả là dữ liệu giả, đáp án số học được tính độc lập.

Hiệu năng đo lại 2026-11-02 bằng 5 lần, lấy trung vị (`results/benchmark-q3-summary.json`): ở 20.000 dòng, đọc nguồn 5,1s, đọc danh mục 4,8s, đối chiếu 19,9s, tổng hợp 16,8s, làm sạch 12,0s; ở 5.000 dòng là 10,7s / 9,4s / 7,0s. Đây là số đo trên một máy Windows cụ thể, có 2 lần Excel treo tạm thời 253–262s (đã ghi trong `cycles/CYCLE-06.md`), không phải cam kết tốc độ cho mọi máy.

Lượt triển khai 0.1 có **79 kiểm tra đạt**, được giữ ở `results/test-results-v0.1.json`. Kết quả nghiệm thu 0.2 và số đo hiệu năng nằm trong `results/acceptance-v0.2.json`, `results/test-results.json`, `results/gui-test-results.json`, `results/cli-test-results.json` và các file `results/benchmark-*.json` (lưu ý: các benchmark này đo trên mã nguồn cũ hơn, xem UPGRADE_LOG vòng 8). Các phép kiểm tra giao diện/CLI dùng mock ở bước thực hiện để xác nhận cổng chấp nhận; bộ integration riêng chạy Excel desktop thật. Xem `release-notes-0.2.md` để biết lỗi đã vá, số đo và giới hạn của phép đo.

Mã nguồn chính: `app.py` (lõi + Desktop GUI/CLI, 100% stdlib); `local_server.py` + `web_ui.html` (Local Workspace Server headless); `server.ps1` (vận hành server cục bộ); `ai_client.py` (API AI chỉ lập đề xuất); `excel_bridge.ps1` (bridge Excel Desktop); `setup-runtime.ps1` (chuẩn bị Ollama local); `start.cmd` (mở giao diện Desktop).

Tài liệu tham chiếu: [Ollama Windows](https://docs.ollama.com/windows), [Structured outputs](https://docs.ollama.com/capabilities/structured-outputs), [Ollama local-only](https://docs.ollama.com/faq), [Microsoft Workbooks.Open](https://learn.microsoft.com/en-us/office/vba/api/excel.workbooks.open).

## API AI và chấp nhận trên CLI

`ai_client.request_plan(prompt, source_columns, reference_columns)` trả JSON đề xuất và không mở/ghi workbook. Động cơ được dùng tùy lựa chọn của người dùng và cấu hình: **mặc định là Ollama local (chỉ loopback)**; heuristic cục bộ (không gọi mạng) khi bạn chọn; hoặc Smart Router gọi lần lượt các nhà cung cấp cloud đã cấu hình khóa (Gemini → Groq → OpenAI → OpenRouter/endpoint tùy chỉnh) **chỉ khi bạn tự bật chế độ cloud**, lỗi thì rơi xuống Ollama nếu `auto_fallback` bật. Một tùy chọn số học: trong Cài đặt AI, `vn_dot_thousands` (mặc định BẬT) quy định số dạng `500.000` (một dấu chấm + đúng 3 chữ số) ở chế độ đọc số nới lỏng được hiểu là 500 nghìn thay vì 500 thập phân. `app.ai_plan` kiểm tra đề xuất theo tên cột và các thao tác được hỗ trợ (lookup, summary, clean, filter; clarify chỉ để hỏi lại). `app.preview_plan` tính mẫu và số liệu dự kiến trong bộ nhớ. `app.execute` yêu cầu token khớp bản xem trước hiện tại; giao diện chỉ truyền token sau khi bạn bấm chấp nhận.

Các đề xuất trùng yêu cầu và tên cột được cache tối đa 16 mục trong RAM; mỗi lượt vẫn kiểm tra runtime/model. Cache không ghi xuống đĩa. Dữ liệu hàng không gửi vào model.

CLI mặc định in JSON với `status: awaiting_approval`, chưa tạo kết quả:

```powershell
python -X utf8 app.py --source "examples/ho-so-mau.xlsx" --reference "examples/danh-muc-mau.xlsx" --ai-prompt "Đối chiếu Mã hồ sơ, lấy Họ tên."
```

Sau khi kiểm tra JSON, lưu đúng đối tượng `preview.plan` thành `plan.json`. Chạy lại cùng nguồn/sheet/hàng tiêu đề và tùy chọn PDF, dùng `--plan plan.json --approve TOKEN`, với TOKEN là `preview.approval_token` đã xem. Thay đổi bất kỳ thành phần được chấp nhận sẽ bị từ chối và cần xem trước lại. `--ref-header-row` hỗ trợ hàng tiêu đề riêng cho danh mục.

Khởi động nhanh Web Workspace bằng `Mo-Web-App.cmd` (hoặc `powershell -NoProfile -File .\server.ps1 start`), hoặc mở Desktop GUI bằng `start.cmd` / `python app.py` để sử dụng **v2.6**.
