# QA harness — tái lập kết quả vòng lặp tự chủ (chu kỳ 5)

Mọi lệnh chạy từ thư mục gốc của repo, bằng Python 3.12+ thuần stdlib
(không cần Excel, không cài thêm dependency):

```bash
python3 -X utf8 qa/lookup_golden.py  > /tmp/lookup_now.json
diff qa/lookup_before.json /tmp/lookup_now.json        # phải không khác gì

python3 -X utf8 qa/prepare_golden.py > /tmp/prepare_now.json
diff qa/prepare_before.json /tmp/prepare_now.json      # phải không khác gì

python3 -X utf8 qa/fuzz_plans.py
python3 -X utf8 test_helper_contracts.py
python3 -X utf8 test_cleanroom_config.py
```

Kết quả kỳ vọng (đối chiếu báo cáo chu kỳ 5 trong `UPGRADE_LOG.md`):

- `lookup_golden.py`: 42 ca qua `infer_smart_plan` (27+ lookup, clarify,
  filter, verify, summary, clean) — file JSON phải identical với
  `lookup_before.json` chừng nào hành vi suy luận chưa đổi. Khi refactor
  đụng vào `_lookup_plan`/các helper của nó: chạy harness TRƯỚC và SAU,
  hai bản phải identical.
- `prepare_golden.py`: 11 ca qua `prepare_sheets` phủ cả 4 thao tác —
  identical với `prepare_before.json` khi hành vi chuẩn bị sheet chưa đổi.
- `fuzz_plans.py`: seed cố định `20261126` — kỳ vọng
  `iterations=3000 actionable_plans=1252 designed_value_errors=339 findings=0`.
  `findings > 0` nghĩa là có crash ngoài thiết kế: giữ lại traceback trong
  output và biến ca đó thành test hồi quy cố định trước khi sửa.
- `test_helper_contracts.py`: 20/20. `test_cleanroom_config.py`: 6/6.

Lưu ý: các harness ghi file tạm vào thư mục hệ thống và thư mục tạm riêng;
chúng không đọc/ghi `config.json` thật cạnh mã nguồn (đã chuyển hướng
sang thư mục tạm) và không tạo dữ liệu nhạy cảm.

## diff_fuzz.py — differential fuzz (R4.1)
`python -X utf8 qa/diff_fuzz.py [--cases 300] [--seed 20261127]` — generates
seeded random CSV pairs and compares Python run_verify against the Rust
verify_csv sidecar (summary, issues, extra keys, report bytes). Both engines
rejecting a case counts as agreement. Divergences save replayable fixtures +
a JSON record under qa/diff_fuzz_failures/ and exit 1. Skips cleanly (exit 0)
when the Rust binary is not built. This harness found the CRLF delimiter bug
fixed in v0.7.1 (13 divergences at seed 20261127 before the fix, 0 after).

## diff_fuzz_matrix.py — classified parser corpus (R4.2)
`python -X utf8 qa/diff_fuzz_matrix.py` — 146 fixed byte-level fixtures,
each pre-classified: V (valid; engines must agree completely), I (invalid;
both must reject), D (permitted divergence, recorded), F (known finding
pending a CTO decision; keeps the exit code at 1 so it cannot be
forgotten). Covers UTF-16 LE/BE with and without BOM, UTF-8 BOM, escaped
quotes, quoted delimiter/CRLF fields, unbalanced quotes, truncated
UTF-16, and a full sweep of high bytes 0x80-0xFF in a cell.

R4.2 results (Linux): 144 PASS, 1 RECORDED (byte 0x81: engines agree),
1 FINDING:
- F1 — characters after a closing quote (`"An"xyz`). RESOLVED by
  dialect propagation (CTO-approved changeset): inspect_file stores
  the sniffed dialect on the snapshot, _rust_verify_report passes it
  as optional source_dialect/reference_dialect params, and the Rust
  parser honours delimiter/quotechar/quoting/doublequote/
  skipinitialspace exactly (escapechar and QUOTE_NONNUMERIC are
  refused as unsupported_dialect, never silently mis-parsed). The
  matrix now runs in integrated mode (dialects passed) and the case
  is a V case; test_dialect_propagation.py covers the app path, the
  pre-F1 request shape, per-file dialects, QUOTE_NONE and
  skipinitialspace against Python-oracle parses. Standalone sidecar
  use without dialect params keeps the previous approximation, and
  the R0 equivalence harness (no dialect params) proves pre-F1
  requests behave exactly as before.
- The byte sweep settled R0 divergence #1 for single bytes: the Python
  decode chain (cp1258 -> cp1252 -> latin1) and the Rust chain agree on
  all 128 high bytes. Residual theoretical corner: multi-byte cp1258
  combining sequences, untested and vanishingly rare in CSV exports.
- BOM-less UTF-16LE is valid on both engines (bare 'utf-16' codec
  defaults to LE); BOM-less UTF-16BE is rejected by both.

## sidecar_soak.py — sidecar lifecycle (R4.3)
`python -X utf8 qa/sidecar_soak.py` — 1,000 sequential verify_csv calls
(the app's one-subprocess-per-execution pattern) with per-group
p50/p95/p99 latency, child-process/zombie/FD/RSS hygiene on the caller,
a kill -9 mid-request check, and a parent-death check (the sidecar must
exit on stdin EOF). Linux result (2026-11-27): 1,000/1,000 calls OK in
3.8 s on a 200-row fixture; p50 flat at 3.4–3.7 ms across all ten
groups (no drift); no leftover or zombie processes; FDs stable; peak
child RSS ~14 MB; killed and orphaned sidecars both clean up.
