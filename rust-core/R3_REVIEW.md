# R3 — Cross-platform Validation & Architecture Review

Scope set by the CTO when closing R2: no new Rust production code.
Validate on Windows, benchmark honestly, and assess whether
prepare_sheets should ever be ported. Linux-side results below;
Windows items are packaged for the owner (windows-validate.bat).

## Benchmark (Linux VM, 2026-11-26, rust-core/benchmark.py)

| Workload | Python | Rust sidecar (end-to-end) | Verdict |
|---|---|---|---|
| verify 2,000 rows | 52.4 ms median | 25.4 ms median | Rust ~2.1× faster |
| verify 20,000 rows | 526.4 ms median | 266.2 ms median | Rust ~2.0× faster |
| sidecar spawn + protocol | — | 1.52 ms per call | fixed cost of the design |
| infer, 42 golden cases | 1.03 ms/call in-process | 2.15 ms/call per-call subprocess | Rust slower end-to-end |

Notes on fairness: the Python verify figure is `run_verify` on
already-inspected snapshots (file reading excluded), while the Rust
figure includes reading and parsing both CSVs from disk — Rust wins
despite doing more inside the timed window. The infer figure is the
opposite lesson: the heuristic itself costs ~1 ms, less than the
1.5 ms spawn+protocol cost, so per-call subprocess routing cannot pay
for infer. It remains valuable as a proven-equivalent port behind a
flag, but nobody should enable it expecting speed. A persistent
sidecar (one process, many requests) would change this arithmetic;
that is a new architecture decision, not an R3 task.

## Should prepare_sheets be ported? No — evidence

- Cost: prepare_sheets for a 20,000-row lookup measures ~269 ms
  in-process. Its output is a payload for the Excel bridge; on Windows
  the bridge then starts Excel via COM and writes the workbook, which
  dwarfs the preparation cost. Porting could only shave part of the
  269 ms while adding a process boundary.
- Position: prepare_sheets consumes the APPROVED plan and produces the
  exact sheet payload the user approved (formulas from fixed
  templates, preservation checks). It sits inside the approval trust
  boundary the R1 design deliberately kept in Python. Moving it into
  the sidecar widens that surface for no measured benefit.
- The genuinely compute-heavy, approval-free stages are already the
  ones ported: verify reconciliation (R0/R1) and plan inference (R2).

Recommendation: keep prepare_sheets and the execute engine in Python.
Revisit only if Windows profiling shows a pure-compute hotspot above
~1 s in normal use, or if a persistent-sidecar design is approved.

## Windows validation package (owner-run)

`windows-validate.bat` (repo root of this branch) runs, in order:
cargo build --release, cargo test, the R0 equivalence harness (62
checks), the R2 plan-equivalence harness (3,072 checks),
test_rust_engine.py (13 checks), test_plan_engine.py (8 checks) and
test_batch_verify.py (13 checks) — covering the binary itself,
subprocess invocation from Python, UTF-8 handling, CSV newlines and
Windows paths. A full PASS summary is the Windows evidence the CTO's
P0/P1 require; Rust flags stay OFF by default until it exists.
