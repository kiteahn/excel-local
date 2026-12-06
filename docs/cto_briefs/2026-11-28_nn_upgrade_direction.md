# CTO BRIEF — Next NN upgrade direction (PO order: keep upgrading, do not stop)

Context: Excel Local Lazy. Offline router = deterministic pass 1 +
NN recovery (MLP over hashed char/word n-grams, pure stdlib) that
only fires when pass 1 returns None. Current accepted state:
180-case hand-written corpus 97.2% strict through the full path
(175/180, wrong routes 1 = documented chain-order case, false
destructive 0%), weird-prompt battery 41/41, ext3 probes 22/24,
suite 48/48, Rust equivalence 3072/3072. NN held-out phrase-family
generalization: 63.6%.

Established evidence (two experiments, both reverted at
pre-registered gates):
- Training v2 (more data + heavier augmentation + calibration):
  corpus 89.4% -> 85.6%. Rejected.
- NN v3 (dim 2048->4096, hidden 96->128, word trigrams, more
  templates, held-out checkpointing): held-out 63.6% -> 75.8% but
  corpus 175 -> 174 and +1 wrong route on probes. Rejected.
Doctrine confirmed by you: the hand-written corpus decides;
synthetic generalization does not compensate for real-phrasing
regressions.

The PO has now ordered continued upgrading with no stop. We see
four candidate directions:

A. REAL-DATA FLYWHEEL. The root cause of the v2/v3 trade-off is
   that training data is synthetic while the eval corpus is real.
   Add a local-only, opt-in log of prompts the router fell through
   on or that the user corrected (masked form only, never row
   data), and periodically fold those REAL phrasings into
   training. Attacks the distribution mismatch directly, but
   needs a privacy design + time to accumulate data.

B. ENSEMBLE (MLP + kNN). Keep the MLP; add a kNN voter over the
   same featurization of the training set. kNN memorizes surface
   forms; on template-family data it may cover real phrasings the
   MLP smooths over. Agreement-gated: agree -> route; disagree ->
   route only on a very close neighbour or a very confident MLP,
   else abstain. Pure stdlib, ships the training vectors as data.
   Prototype numbers (qa/nn_router/eval_ensemble.py, committed
   training set of 6,504 examples, k=7 cosine similarity-weighted
   vote): held-out families — MLP 63.6%, kNN 70.8%, agreement-
   gated ensemble 63.1% (abstentions count as misses in this raw
   metric; in production an abstention is a safe fall-through).
   Base-corpus action cases (n=51) — MLP 96.1%, kNN 98.0%.
   Headline: kNN ALONE beats the MLP on both surfaces; the
   ensemble gating rules as prototyped do not. A production
   design could use kNN as the recovery voter (with the same
   confidence gates mapped to vote share / nearest-neighbour
   similarity), or as a second opinion only where the MLP
   abstains. Inference cost in the prototype is ~0.4 s/prompt in
   pure Python over 6.5k vectors — needs an inverted index or a
   capped candidate set for production.

C. CORPUS-ANCHORED TRAINING. Generate training templates by
   paraphrasing the hand-written corpus phrasings, moving the
   training distribution toward the real one. Risk: the corpus
   stops being a fully independent measure; would need a
   family-level split (train paraphrases of half the families,
   evaluate on the other half + weird battery).

D. ACCEPT THE OFFLINE CEILING; invest in the LLM path instead
   (plan sanitize/validate robustness for cloud/Ollama plans),
   since configured-provider usage routes through the LLM anyway.

ASK: which direction(s) do you sanction, under what gates? Our
default proposal: prototype B now (numbers above), keep the same
pre-registered shipping gate (corpus >= 175 and no new wrong
routes anywhere, weird battery 41/41, suite + equivalence green);
pursue A as the strategic fix regardless, since it is the only
option that changes the data distribution itself.
