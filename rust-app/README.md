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

## Current scope

The crate contains domain validation/normalization and proposal sanitization, verify reconciliation,
CSV/XLSX reading and preflight, the read-only inspect CLI, and a Rust
PrivacyGuard matched against the Python 212-case synthetic corpus. UI/AI
providers, DPAPI, preview/approval-token/execute, output writing, Excel
verification, batch, reports, and usage dashboard are not ported yet. Those
gates and parity rules are tracked in `../cycles/CYCLE-11.md`.
