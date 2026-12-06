# Rust port (in progress)

This crate is a parallel implementation of Excel Local Lazy. The Python app is
still the supported application and behavioral reference. Do not switch the
launcher to this crate: feature parity has not been reached.

## Build and run

Install the Rust stable MSVC toolchain, then run from the repository root:

```powershell
cargo test --manifest-path rust-app/Cargo.toml --offline
cargo run --manifest-path rust-app/Cargo.toml -- inspect examples/real_like/bang_luong.xlsx --header-row auto --auto-heal
```

The current CLI reads a CSV/XLSX file and emits a JSON snapshot. XLSX package
preflight rejects unsafe packages and formulas before loading values. The
supported command options are `--sheet`, `--header-row N|auto`, `--lenient`,
and `--auto-heal`.

The `verify` action has a two-step CLI flow. Inspect the preview and copy its
approval token, then pass that token to the matching execute command:

```powershell
excel-local-lazy verify-preview source.xlsx reference.xlsx --key "Mã SV" --ref-key "MSSV" --columns "Họ tên, Điểm" --output-dir .\output
excel-local-lazy verify-execute source.xlsx reference.xlsx --key "Mã SV" --ref-key "MSSV" --columns "Họ tên, Điểm" --output-dir .\output --approve <token>
```

The command rechecks the token and both source hashes before writing its CSV
and JSON reports. A stale or modified preview is rejected.

## Current scope

The crate contains domain validation/normalization and proposal sanitization,
verify reconciliation with a Python-matched preview/token and CSV/JSON report,
clean/filter data preparation and previews with Python-matched approval tokens,
CSV/XLSX reading and preflight, the read-only inspect CLI, and a Rust
PrivacyGuard matched against the Python 212-case synthetic corpus. Clean/filter
do not write XLSX yet. Lookup/summary, UI/AI providers, DPAPI, Excel verification,
batch, XLSX/PDF output, and usage dashboard are not ported yet. Those gates and
parity rules are tracked in `../cycles/CYCLE-11.md`.
