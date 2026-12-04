# ML lab — model zoo for the pass-2 recovery router (2026-11-29)

PO directive 2026-11-29: train/tune stronger model families
(Logistic Regression, Random Forest, XGBoost, LightGBM) to
optimize the LOCAL AI routing capability.

## Hard constraints (project invariants, unchanged)

- These libraries are TRAINING-SIDE ONLY (like numpy for the
  MLP). Production inference must remain pure Python stdlib:
  a winning model is exported to JSON (weights / tree arrays)
  and served by a hand-written stdlib inference module.
- The model remains a pass-2 RECOVERY voter: it runs only when
  pass 1 returns None, behind the existing guards, and can
  never issue tokens or override pass 1.
- The hand-written 180-case corpus is the deciding metric
  (CTO doctrine); held-out template families are diagnostic.

## PRE-REGISTERED GATE (fixed before any training)

Classifier level (necessary, not sufficient):
- held-out family accuracy must BEAT the production MLP;
- corpus-180 action-level accuracy must not be below the MLP;
- false-'clean' predictions on the corpus must be 0
  (predicting the destructive class for a non-clean request).

Full path (decisive — winner wired behind a flag, MLP path
untouched):
- corpus strict >= 175/180, wrong routes <= 1;
- weird battery 41/41; ext3 >= 22/24 with 0 wrong;
  ext4 no worse than the current 3 documented wrongs;
- full suite green; Rust equivalence 3072/3072;
- per-prompt latency measured and reported.

If no model passes, the MLP stays and the negative result is
recorded — no metric substitution after the fact.
