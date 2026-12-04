# Phase B research — Python orchestration profiling (2026-11-27)

Status: RESEARCH ONLY (CTO-authorised). No production code changed.
Question from R4.4: where does the ≈1.7 s of shared orchestration at
20,000 rows actually go? Method: call counting + timing wrappers
around app functions during a real `execute_batch` run (1 source file,
deterministic fixture seed 42, ~10% mismatched cells), plus a cProfile
pass for structure. Unprofiled wall times below; profiler-inflated
numbers were used only qualitatively.

## Decomposition — Python engine, 20,000 rows (wall ≈2.6–2.9 s)

| Component | Calls | Time | Note |
|---|---|---|---|
| inspect_file (src + ref) | 2 | 0.23 s | includes CSV parse 0.22 s |
| preview_plan | 2 | 1.60–1.83 s | each preview runs a FULL verify |
| run_verify | **3** | 2.29–2.58 s | ≈0.76–0.86 s each |
| file_hash | 11 | 0.012 s | negligible — hashing is NOT a bottleneck |
| validate_plan | 3 | ~0 s | negligible |

At 2,000 rows the same structure holds (run_verify ×3, 0.22 s of a
0.256 s wall).

## Decomposition — Rust engine, 20,000 rows (wall ≈2.19 s)

| Component | Calls | Time |
|---|---|---|
| preview_plan (Python) | 2 | 1.58 s |
| run_verify (Python, inside the previews) | 2 | 1.52 s |
| _rust_verify_report (the actual Rust call) | 1 | 0.345 s |
| inspect + rest | — | ≈0.3 s |

**On the Rust path, ~70% of the wall time is Python computing the
verify twice for previews.** The engine the user selected does 0.35 s
of the work.

## Why verify runs 3 times (call-site map)

1. `execute_batch` (app.py:1838) calls `preview_plan` per file to issue
   the approval token; for verify plans, `preview_plan` (app.py:1421)
   computes the full `run_verify` to produce preview statistics.
2. `_execute_impl` (app.py:1647) re-checks the token by calling
   `preview_plan` AGAIN and comparing tokens — recomputing the whole
   verify just to compare a token string.
3. `_execute_impl` (app.py:1665) then runs the execution verify itself
   (Python `run_verify`, or the Rust call when the flag is on).

## Proposals (changeset candidates, NOT implemented)

### P1-a — Token recheck without recomputation
Make the token a cheap deterministic function of its real inputs
(plan + source/reference snapshot hashes + export options) and let the
_execution_ recheck recompute only the token, not the full preview.
Saves 1 run_verify per file (≈0.8 s at 20k) on BOTH engine paths.
Safety: token semantics and inputs unchanged; the existing per-file
hash re-checks in _execute_impl still run before execution, so a file
changed after preview is still caught. Approval boundary untouched.

### P1-b — Reuse the preview verify result inside one batch run
Cache the checked result of the batch preview keyed by (source hash,
reference hash, plan fingerprint); the Python execution path reuses it
ONLY after its existing hash re-check passes (identical bytes +
identical plan ⇒ identical deterministic result; run_verify is pure).
Saves the execution run_verify on the Python path (≈0.86 s at 20k).
Does NOT apply to the Rust path: with the flag on, execution must
still be produced by the selected engine. Cache lifetime: a single
execute_batch invocation only — never across user operations, never
persisted. Do NOT drop execute_batch's fresh inspect (it is a
freshness feature), do NOT skip validate_plan.

### P1-c — run_verify internal hot spots (separate approval; engine internals)
cProfile shows per-cell overheads that multiply across every verify:
`format_at` called once per key cell (480k calls at 20k rows) although
cell formats are virtually always 'General'; regex patterns passed as
strings into re.fullmatch/sub inside per-cell helpers (1.7M re._compile
calls under the profiler — mostly cache hits, still overhead);
`parse_lenient_number` 109k calls. A 'General'-fast-path and hoisted
compiled patterns could cut each run_verify by an estimated 20–40%.
Any such change must prove byte-identical outputs via the existing
equivalence suites (R0 62/62, matrix, diff_fuzz) and verify tests.

## Expected combined effect (estimates from measured components)

| Path, 20k rows | Today (R4.4 p50) | After P1-a | After P1-a + P1-b |
|---|---|---|---|
| Python E2E | 2.62 s | ≈1.8 s | ≈1.0 s (−62%) |
| Rust E2E | 2.17 s | ≈1.35 s (−38%) | (P1-b n/a) |

Estimates, to be confirmed by the R4.4 harness re-run (before/after,
same fixtures) as part of any approved changeset.

## What this research deliberately did not do

No production code, execution semantics, token format, or validation
was changed. No snapshot is reused anywhere today. The freshness
argument for P1-b rests on hash re-checks that already exist in
_execute_impl (validate → token check → per-snapshot file_hash
re-check → verify); the changeset must re-prove them with the
file-changed-between-preview-and-execute test (test_safety_limits
L-06 class) plus a new changed-between-batch-preview-and-execute case.
