# CTO BRIEF — F6b design review (design only, no code)

Context: Excel Local Lazy. F6 (fuzzy dedupe) shipped as
ANALYSIS-ONLY under your ruling: removal would be F6b, a
separate feature needing its own design approval. The PO's
standing loop continues; this is the F6b design submission.
Full spec: docs/feature_f6b_dedupe_remove_spec.md.

Design in one paragraph: the user reviews F6's candidate
groups and records an explicit keeper row per group; a NEW
plan action 'dedupe_remove' (F6 itself gains no execution
rights) re-runs the deterministic F6 analysis at preview,
validates every keeper against the fresh groups, and its
approval token fingerprints the source hash + parameters +
the full keep map. Execute writes a NEW CSV (source never
modified) with the unchosen rows of resolved groups removed,
plus a JSON report twin listing every removed row; an
independent verification re-reads the output (row arithmetic,
keeper presence verbatim, exactly one survivor per resolved
group, source hash unchanged). Groups with NO keeper decision
keep ALL their rows — there is no default removal. v1 limits:
single file, CSV in/out, only groups inside F6's 1,000-group
detailed cap are actionable, all F6 guards (numeric-column
refusal, comparison budget, strict threshold typing) inherited
by re-running the same analysis code path.

Five questions:
1. Unresolved groups: keep-all (proposed) or refuse execution
   until every group is resolved?
2. Separate 'dedupe_remove' action (proposed) vs an execution
   mode on the F6 plan?
3. CSV-only v1 — agreed?
4. Bulk 'keep first row in every group' as an explicit recorded
   decision — acceptable, or per-group decisions only in v1?
5. Execute re-runs the full analysis (proposed, determinism
   makes it safe) vs trusting a cached analysis keyed by
   source hash + parameters?
