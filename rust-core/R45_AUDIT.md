# R4.5 — Dependency audit & residual risk register (2026-11-27)

Scope: `rust-core` (excel-core 0.1.0), the only Rust crate in the
project. Method: Cargo.toml/Cargo.lock inventory, `cargo tree`,
license fields from the registry copies of each locked package,
RustSec advisory-db scan (cloned 2026-11-27) with manual version-range
verification, crates.io API for maintenance status, and
`--locked` reproducibility builds. No dependency was changed.

## A. Inventory

Direct dependencies — 4, all `=`-pinned in Cargo.toml, all verified in
use in `src/` (serde: Serialize derives; serde_json: protocol;
unicode-normalization: NFC/casefold support; sha2: file hashing):

| Direct | Locked | crates.io newest | Status |
|---|---|---|---|
| serde | 1.0.229 | 1.0.229 | current |
| serde_json | 1.0.154 | 1.0.154 | current |
| unicode-normalization | 0.1.26 | 0.1.26 | current |
| sha2 | 0.10.9 | 0.11.2 (new series) | latest of the 0.10 line |

Transitive: 19 more packages (23 total in the lock): block-buffer,
cfg-if, cpufeatures, crypto-common, digest, generic-array, itoa, libc,
memchr, proc-macro2, quote, serde_core, serde_derive, syn, tinyvec,
typenum, unicode-ident, version_check, zmij. No duplicate versions of
any crate (`cargo tree -d` empty). No dev-dependencies. No unused
direct dependencies. `zmij` is serde_json 1.0.154's float-formatting
backend (replaces ryu in this series).

Notes: generic-array 0.14.7 is a legacy line held by digest 0.10 (the
sha2 0.10 stack); it cannot move without a coordinated sha2/digest
series migration, and it is patched against its only advisory (below).
sha2 0.11 exists as a new series; migrating is a deliberate future
decision with full equivalence re-verification, not an audit fix.

## B. Security (RustSec)

Two advisories exist for packages in the tree; NEITHER applies:

| Advisory | Package | Analysis |
|---|---|---|
| RUSTSEC-2020-0146 | generic-array | `arr!` macro lifetime unsoundness. Patched ranges include ">= 0.13.3"; locked 0.14.7 is patched. The vulnerable macro is also not used by this crate or by digest's hashing path. NOT AFFECTED. |
| RUSTSEC-2021-0100 | sha2 | AVX2 backend miscomputed hashes in v0.9.7 only (patched >= 0.9.8, unaffected < 0.9.7). Locked 0.10.9 is a different series. NOT AFFECTED. |

No other advisories (vulnerability or informational/unmaintained)
exist in the database for any of the 23 locked packages.
**Applicable known vulnerabilities: 0.**

## C. Licenses

All permissive; no copyleft anywhere in the tree. Mostly
MIT OR Apache-2.0 dual licenses; exceptions: generic-array (MIT),
zmij (MIT), memchr (Unlicense OR MIT), tinyvec (Zlib OR Apache-2.0
OR MIT), unicode-ident and unicode-normalization ((MIT OR Apache-2.0)
AND Unicode-3.0 for the Unicode data tables). Compatible with any
project license the PO chooses; the project's own LICENSE decision
remains open with the PO and is unaffected by these.

## D. Supply chain & reproducibility

- Every locked package source is the crates.io registry; every entry
  carries a checksum in Cargo.lock. No git or path dependencies.
- `cargo build --release --locked` PASS; `cargo test --locked` 4/4
  PASS; Cargo.lock byte-identical after both (git-verified).
- Cargo.toml pins direct deps with `=`; transitives are locked.

## E. Action list

1. No dependency changes required by this audit.
2. Re-run this audit when: the sha2/digest series migration is ever
  proposed, a new direct dependency is proposed, or a RustSec advisory
  names a locked package.
3. Optional future decision (not a fix): sha2 0.10 → 0.11 series
  migration, only with the full equivalence battery re-run.

## Residual risk register

| # | Risk | Status | Evidence / note |
|---|---|---|---|
| 1 | No Windows evidence for the Rust line | OPEN | windows-validate.bat (11 steps) awaits a Windows run with rustup; the whole R4 cycle is Linux-verified only |
| 2 | UTF-16 / malformed CSV handling | Monitored | Classified corpus (matrix, 146 cases) green; new shapes enter via the corpus first |
| 3 | cp1258 combining sequences may decode differently in Rust | Residual | Byte sweep 128/128 agreed; no real-world mismatch observed; no fixture proves impact |
| 4 | Unsupported dialect axes (escapechar, QUOTE_NONNUMERIC) | Guarded | Sidecar refuses with `unsupported_dialect`; Python engine remains the fallback authority when the flag is off |
| 5 | Python orchestration overhead (~1.7 s at 20k rows, shared by both engines) | Candidate P1 | Measured in R4.4; CTO recorded as candidate backlog, not yet a changeset; any optimisation must prove no TOCTOU/approval regression |
| 6 | Sidecar lifecycle on Windows | OPEN | Linux soak 1,000 calls clean (R4.3); no Windows soak harness yet (Linux harness depends on /proc) |
| 7 | Rust engines default OFF | Intentional | Release constraint until Windows evidence exists |
| 8 | Approval boundary | Locked | Tokens issued/checked only by Python; unchanged through R0–R4.5 |
| 9 | P1 unknown: ~4-minute delay once seen in test_real_like_plans on Windows | OPEN (pre-Rust) | Needs a Windows run with the [TIMING] log; unrelated to the sidecar (predates it) but still unexplained |
| 10 | CI on main: windows-latest failed in 22 s on ddd0a64 | OPEN | Log never read; cause unknown until the PO pushes and the log is inspected |
