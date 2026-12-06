# excel-core — Rust processing engine (sidecar)

Rust engine for Excel Local Lazy, developed on the `rust-migration` branch
under the CTO-approved hybrid architecture: Rust does pure computation,
Python keeps the GUI, workflow, approvals, Excel COM bridge, DPAPI and the
AI client. The binary speaks a versioned JSON protocol over stdin/stdout
(stdout carries ONLY the JSON response; exit 0 = ok, 1 = processing error,
2 = malformed request). Python remains the approval authority — this
binary never issues or checks approval tokens.

## R2: infer_plan — the heuristic plan engine, ported

`src/plan.rs` ports `ai_client.infer_smart_plan` (all six heuristic
families plus fuzzy column matching, the synonym table and a
reimplemented difflib SequenceMatcher; Python regexes are hand-rolled
state machines — the `regex` crate is outside the approved set).
Protocol action `infer_plan` takes {prompt, source_columns,
reference_columns} and returns {plan}. Equivalence is proven by
`plan_equivalence.py`: 3072/3072 cases (42 golden + the qa fuzz
generator at seed 20261126 + targeted edge cases). Python routes here
only when config `rust_plan_engine` is true (default false); inference
is pure, so any sidecar failure falls back to Python safely.
Declared boundaries: strip_accents approximates the Unicode Mn table
with the principal combining blocks (Vietnamese uses U+0300..U+036F,
fully covered); difflib autojunk never engages at column-name lengths.
Integration evidence: `../test_plan_engine.py` (8 checks).

## Status: R0 accepted; R1 integrated behind a feature flag

R1 (app.py on this branch): when config `rust_verify_engine` is true
(default false) and both inputs are CSV files inspected with header
row 1, `execute()` routes the computation to this binary after the
approval-token check, passing the snapshots' SHA-256 hashes which the
binary re-verifies before reading (error code `source_changed`).
Python validates the response (protocol, request_id echo, summary
consistency against its own snapshots) before accepting it. Fallback
to the Python engine happens ONLY when the binary is missing before
anything ran; timeouts, non-zero exits and invalid responses fail the
file as an uncertain execution — never a silent second run. Config
`rust_core_path` overrides the binary location. Integration evidence:
`../test_rust_engine.py` (13 checks). Windows build/run: not yet verified.

## Status: R0 pilot — verify_csv

Action `verify_csv` reproduces the Python `run_verify` reconciliation for
CSV inputs: same summary, same issues, and a byte-identical report CSV
(BOM, CRLF, minimal quoting). Equivalence is proven by `equivalence.py`
against the Python implementation (62 checks: business fixtures, Unicode
NFC/NFD + casefold edges, lenient numbers with vn_dot_thousands on/off,
semicolon delimiter, UTF-16 BOM, quoted fields with embedded newlines,
allow_dates, ragged rejection, protocol errors, input hashes unchanged).

## Build (Linux)

```sh
export PATH="$HOME/.cargo/bin:$PATH"   # if cargo is not on PATH
cd rust-core
cargo build --release                  # binary: target/release/excel-core
cargo test --release                   # unit tests (normalization, numbers)
python3 equivalence.py                 # full Python<->Rust equivalence
```

Dependencies are pinned with `=` versions and `Cargo.lock` is committed:
serde 1.0.229, serde_json 1.0.154, unicode-normalization 0.1.26,
sha2 0.10.9 (verifies the source/reference hashes Python passes in).
Python gains no dependencies.

## R0 scope boundaries (documented, deliberate)

- CSV inputs only, header row = 1, no auto-heal — the standard GUI path.
  XLSX stays on the Python/PowerShell bridge.
- Encoding chain mirrors Python's (utf-8-sig → utf-16 → utf-8 → cp1252);
  Python additionally tries cp1258 before cp1252 — the two code pages
  differ in a few code points, so a cp1258-encoded file without BOM is
  the one known decode divergence. App guidance is UTF-8 / UTF-16 BOM.
- Date patterns accept ASCII digits (Python's \d also matches other
  Unicode decimal digits in key_value's date branch).
- Delimiter sniffing is a deterministic approximation of csv.Sniffer
  over the same candidates (`,` `;` tab); identical on all fixtures.
