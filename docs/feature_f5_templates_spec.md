# Spec F5 — Mẫu thao tác (plan templates) (Muse spec, PO ủy quyền, 27/11/2026)

Lưu một plan đã chốt thành mẫu có tên, nạp lại trên file khác.
Pha này làm TẦNG ENGINE (kiểm chứng trọn trên Linux); nút bấm GUI
để vòng Windows cùng các kiểm chứng giao diện khác.

## Nguyên tắc an toàn (bất biến)
- Mẫu chỉ lưu PLAN (trường trong whitelist bên dưới) — không lưu dữ
  liệu dòng, không lưu đường dẫn file, và TUYỆT ĐỐI không lưu
  approval token. Nạp mẫu vẫn phải qua xem trước → token mới → thực
  thi như plan thường; mẫu không phải đường tắt qua cổng duyệt.
- Mẫu không vừa file mới (thiếu cột) → validate_plan báo lỗi như
  plan thường; không tự ý nới lỏng.

## Lưu trữ
- File `.work/plan-templates.json` (cùng thư mục usage log), ghi
  nguyên tử (file tạm + os.replace). File hỏng/không đọc được →
  coi như trống, không sập app (tiền lệ get_config).
- Whitelist trường lưu: action, key, value, ref_key, ref_value,
  selected_columns, agg, message, allow_dates, lenient_numbers,
  clean_output. Giá trị chỉ nhận kiểu JSON nguyên thủy
  (str/bool/int/float/None); trường lạ bị loại.
- Tên mẫu: chuỗi đã trim, 1–80 ký tự. Plan 'clarify' bị từ chối.

## API (app.py)
- `load_templates()` → dict tên → {plan, action, saved_at}.
- `save_template(name, plan)` → bản ghi đã lưu (raise ValueError
  khi tên/plan không hợp lệ).
- `delete_template(name)` → bool.
- `list_template_names()` → danh sách đã sắp xếp.
- `apply_template(name, source, reference=None)` → plan đã qua
  validate_plan trên snapshot mới (KeyError rõ ràng khi tên lạ).

## Tiêu chí nghiệm thu (test_templates.py)
- Lưu/nạp khớp từng trường; trường lạ + token giả bị loại khỏi bản
  lưu; file lưu không chứa dữ liệu dòng của fixture.
- Từ chối: tên rỗng/quá dài, plan clarify, plan không phải dict.
- File store hỏng → load_templates trả {} và save vẫn ghi lại được.
- Xoá mẫu; nạp tên lạ → KeyError.
- Luồng tái dùng trọn vòng: lưu mẫu scan từ file A, nạp trên file B
  (cùng header) → preview → token mới → execute ra báo cáo đúng;
  nạp trên file C thiếu cột → ValueError.
- Full suite PASS.
