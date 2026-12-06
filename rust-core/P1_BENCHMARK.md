# P1 benchmark — full R4.4 harness re-run after P1-a + P1-b (2026-11-27)

Same harness (rust-core/benchmark_r44.py), same fixtures (seed 42,
~10% mismatched cells), 5 warm-ups discarded, 100 warm runs per
configuration, equivalence gate (summary + report bytes) before
timing. Raw data: bench_r44_raw.json (this run) and
bench_r44_raw_pre_p1.json (the R4.4 run, preserved). Combined effect
of P1-a + P1-b measured as a whole, per CTO instruction — not a sum
of per-changeset estimates.

## End-to-end (execute_batch, 1 file), p50

| Fixture | Engine | R4.4 (pre-P1) | After P1-a+P1-b | Change |
|---|---|---|---|---|
| 2,000 rows | Python | 292.3 ms | 122.8 ms | −58% |
| 2,000 rows | Rust | 222.3 ms | 142.7 ms | −36% |
| 20,000 rows | Python | 2,622.3 ms | 1,198.6 ms | −54% |
| 20,000 rows | Rust | 2,168.4 ms | 1,443.0 ms | −33% |

p95/p99 (20k): Python 1,289.2 / 1,313.3 ms; Rust 1,516.2 / 1,557.0 ms.
Cold (fresh process, median of 5; execute-inside): Python 20k 1.108 s,
Rust 20k 1.375 s; Python 2k 0.120 s, Rust 2k 0.144 s.

## Components (p50, unchanged engines — consistency check)

| Component | R4.4 | Now |
|---|---|---|
| py parse 20k | 160.3 ms | 146.3 ms |
| py verify+render 20k | 532.5 ms | 550.0 ms |
| rs call (full) 20k | ~269 ms | 262.5 ms |
| spawn+IPC baseline | 1.56 ms | 1.76 ms |
| inspect both 20k | ~187 ms | 186.8 ms |

The engines themselves did not move — all E2E gains are orchestration
(run_verify per file: 3 → 1 on the Python batch path; token recheck
no longer recomputes on either path).

## Observation the CTO should see

After P1, **Rust E2E is now slower than Python E2E at both sizes** in
the batch flow (20k: 1,443.0 vs 1,198.6 ms). Reason: preview_plan
always computes the verify in Python (its stats and status text are
Python-computed by design), so the Rust path pays the Python preview
verify (~550 ms at 20k) PLUS its own engine call (~263 ms), while the
Python path now pays the verify once and reuses it for execution.
This is not a regression — Rust E2E improved 33% in absolute terms —
but the flag's E2E advantage in the batch flow is gone. Any follow-up
(e.g. preview computed by the selected engine) would change preview
semantics and needs its own approval; it is NOT part of P1 and P1-c
remains deferred.
