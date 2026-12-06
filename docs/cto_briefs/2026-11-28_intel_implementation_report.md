# CTO Report — INTEL-1 implemented; pass 2 realized as a trained NN (PO directive) — 2026-11-28

## What was ordered and approved
You approved INTEL-1 with conditions (pass 1 immutable compatibility, pass 2 diacritic-insensitive recovery on None only, original column names restored, ambiguity refusal, scan removal precedence, verify/filter fixes, clarify kept for out-of-scope, gates ≥85% no-diacritics / ≥95% diacritics, corpus expansion). Separately, the PO directly ordered the prompt handling to be upgraded by TRAINING A NEURAL NETWORK. We therefore realized the pass-2 recovery layer as a trained NN instead of a folded-marker rules pass, and report it here for your post-hoc verdict, with the evidence.

## Implemented
1. Pass-1 targeted fixes (your step 2, regression-tested after each): scan removal guard (xóa/loại bỏ/làm sạch → scan yields; "tìm/báo cáo các dòng trùng" stays scan); verify += "đối soát" and a (so sánh + lệch|hai file) combination rule; filter += "liệt kê" gated on column/value evidence (generic fallback disabled for bare "liệt kê").
2. NN recovery layer (nn_router.py + nn_weights.json, pure stdlib at inference): MLP over hashed char/word n-grams of folded text → 96 ReLU → 9-way softmax (8 actions + none). Trained in qa/nn_router/ on 3,956 synthetic Vietnamese requests (templates × column sets × diacritic-strip/typo augmentation); held-out phrase families (đối soát / liệt kê / khử trùng — never trained) score 77.5%. Runs ONLY when pass 1 returns None; confidence gates 0.55 default and 0.85 for destructive 'clean'; slot filling is deterministic code with fold→original name restoration; ambiguous folded columns are excluded from matching; a missing/corrupt weights file disables the layer silently. The NN never issues tokens and its plans pass the same sanitize/validate/preview/approval path.
3. Boundary made explicit per your §4: `infer_smart_plan_pass1` is the separately testable pass-1 reference (Rust implements this layer only); the equivalence harness and test_plan_engine now measure pass 1 and say so in comments. Equivalence: **3072/3072**. Full suite: **47/47** (new test_nn_router.py, 16 checks).

## Measured results (same harnesses, re-run after every step)
- Base corpus qa/intel_eval.py (57): full path **96.5%** — diacritics 96.9%, no-diacritics 94.7% (from 15.8%), typos 100%. Both your gates passed. NN alone scores 93.0%; pass-1 alone after fixes 68.4%.
- Extended corpus qa/intel_eval_ext.py (75 new cases; total corpus now 132 of your suggested ~180): strict correct (action + correct clarification) 85.3%; no-diacritics 23/23; competing-intent contrasts 12/12 (including xem-vs-xóa and đối-chiếu lookup-vs-verify); unsupported: 2 clarify, 7 fell through to the model, 1 wrong.
- Four residual wrong routes, disclosed: (1) "giá trung bình của từng danh mục" → clarify instead of summary; (2) English "check data quality cua file nay" → None instead of scan; (3) "xóa dòng trùng theo mã sv" → a pass-1 clarify (abbreviated column name) preempts clean; (4) "in danh sách khách hàng ra giấy" → filter over-trigger on "danh sách".

## Asks
1. Post-hoc verdict on the NN-as-pass-2 substitution: accept, condition, or require the folded-rules pass in addition.
2. Are the four residuals acceptable for now, or do you want a fix round before M3?
3. Corpus: 132 measured cases now; is completing to ~180 a pre-M3 requirement or a follow-up?
