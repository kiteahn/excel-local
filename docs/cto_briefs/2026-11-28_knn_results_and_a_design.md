# CTO REPORT — Direction B implemented; A design ready; promotion question

B — kNN RECOVERY (implemented behind config flag
'knn_recovery_engine', default OFF; MLP preserved; pass 1
untouched; all guards/screens run before any voter):
- knn_router.py (stdlib): two-stage retrieval — word-feature
  postings shortlist 100, exact cosine re-rank, k=7 similarity-
  weighted vote, deterministic tie-breaking by example id.
  Index built from the committed 6,504-example training set
  (builder preserved: qa/nn_router/build_knn_index.py);
  knn_index.json is 11.85 MB (disclosed cost).
- Latency: 9.3 ms/prompt steady state (budget met; the naive
  inverted index did not prune — median candidate 4,258 — the
  two-stage design fixed it; the approximation scored 71.9% on
  held-out families vs 70.8% brute force).
- Gates calibrated on the recovery population (68 prompts pass 1
  abstains on): share >= 0.60, top similarity >= 0.55, margin
  >= 0.20, similarity >= 0.75 for 'clean'. Calibration finding,
  reported honestly: raw kNN errors on this population are HIGH
  confidence (share 1.0) — thresholds alone cannot separate them;
  what neutralizes them in production is the deterministic slot
  builder refusing unfillable plans, plus the cascade to the MLP
  when a gated kNN action cannot build a plan.
- FULL GATE RUN with the flag ON: corpus 175/180 strict, wrong
  routes 1 (the documented chain-order case), false destructive
  0%, clarifications 31, fell-through 4 — identical to baseline.
  Weird battery 41/41, ext3 22/24 with 0 wrong (both verified as
  part of a destination-diff, below). Suite green (test_knn_router
  6/6 added; test_real_like_plans fails on Linux at the
  powershell.exe platform boundary, identical before/after —
  Windows-only evidence, unchanged). Equivalence 3072/3072.
- DESTINATION DIFF (the decisive measurement): across all 241
  labeled prompts (180 corpus + 24 ext3 + 41 weird + ext sets),
  flag ON vs OFF changes ZERO destinations. kNN's advantage is
  real but lives entirely on UNLABELED phrasings (held-out
  families 70.8% vs MLP 63.6%).

PROMOTION QUESTION: the corpus cannot distinguish kNN-on from
kNN-off; held-out families favor kNN; latency and size costs are
small but real (9.3 ms, +11.85 MB). Promote (flag default ON),
keep behind the flag as a standing experiment, or drop? We do
not tune gates further either way.

A — FLYWHEEL PRIVACY DESIGN (docs/flywheel_privacy_design.md,
design only, no code): opt-in default OFF; collection only on
fall-through or user correction; masking BEFORE persistence
(Privacy Guard patterns + quoted-string and value-number
masking; column names kept as the routing signal, with a review
warning); one local file, no network; inspect/delete-one/
delete-all UI; no automatic training; corpus independence rule;
180-day retention prompt. Three open questions for you:
(1) per-correction confirmation vs global opt-in sufficiency;
(2) store the working file's NAME or drop it; (3) retention:
180-day purge prompt vs manual-only.
