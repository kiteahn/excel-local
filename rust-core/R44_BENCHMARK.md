# R4.4 — Equal-conditions benchmark (Linux, 2026-11-27)

Harness: `rust-core/benchmark_r44.py`. Raw timings: `bench_r44_raw.json`.
Environment: Linux VM (4 vCPU affinity, shared/throttled), Python 3.12.3,
rustc 1.99.1, release build. Fixtures: deterministic seed 42, ~10%
mismatched cells, 4 columns. Warm-up 5 (discarded), 100 warm runs per
config, equivalence gate (summary + report bytes) passed before timing.

## Tier 1 — Core (pure processing; NOT app performance)

| Fixture | Python parse | Python verify+render | Python core total | Rust call (full) | Rust core (est.) |
|---|---|---|---|---|---|
| 2,000 rows | 16.5 ms | 50.5 ms | ≈67.0 ms | 26.4 ms | ≈24.8 ms |
| 20,000 rows | 160.3 ms | 532.5 ms | ≈692.8 ms | 269.4 ms | ≈267.9 ms |

(p50 of 100 warm runs. Rust core estimate = full call minus the
spawn+IPC baseline of 1.56 ms, the median 2-row call over 50 runs.
Rust's number includes writing the report CSV; Python's render is
in-memory — the asymmetry favours Python.)

**Rust core is ≈2.6–2.7× faster than Python core at both sizes.**

## Tier 2 — End-to-end (execute_batch, the real user path)

| Fixture | Python E2E p50 | Rust E2E p50 | Saving |
|---|---|---|---|
| 2,000 rows | 292.3 ms | 222.3 ms | 70.0 ms (≈24%) |
| 20,000 rows | 2,622.3 ms | 2,168.4 ms | 453.9 ms (≈17%) |

Cold (fresh process wall, median of 5): 20k rows — Python 2.766 s,
Rust 2.548 s; 2k rows — Python 0.392 s, Rust 0.344 s.

## Breakdown and the honest conclusion

Spawn + IPC cost is 1.56 ms — irrelevant at these sizes. The engine
delta end-to-end (453.9 ms at 20k) matches the core delta (≈424.9 ms):
the Rust path saves exactly what the core saves, no more.

But both E2E totals carry ≈1.7 s (20k) / ≈0.2 s (2k) of SHARED Python
orchestration on top of inspect + parse + verify: execute_batch
re-inspects, validates, builds a preview (which recomputes verify),
hashes, and serialises large JSON reports. At 20,000 rows that shared
layer costs more than either engine's verify work. **The bottleneck
of the real pipeline is orchestration, not the engine.** Optimising
the preview/orchestration path would benefit both engines more than
the engine swap alone; it is recorded here as an observation, not a
backlog item.

Peak memory: harness VmHWM ≈ 86 MB (in-process Python configs). The
child ru_maxrss figure (86 MB) is dominated by the benchmark's own
cold-run Python subprocesses; the Rust sidecar's own peak RSS was
measured separately in R4.3 at ≈14 MB.

Caveat: a shared, throttled VM — figures support relative comparison
on this machine, not absolute product claims. Windows numbers will
differ and remain pending evidence.
