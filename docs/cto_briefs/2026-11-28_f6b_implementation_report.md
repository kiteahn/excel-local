# CTO REPORT — F6b implemented under your authorization

Implemented exactly per technical design §7 (deviation D as
accepted). Structure: a dedicated lifecycle in app.py in the
merge family — preview_dedupe_remove / execute_dedupe_remove —
because the generic workbook execute path must never gain
removal rights; both generic preview_plan and execute() refuse
'dedupe_remove' with a pointer to the dedicated lifecycle.

Conformance notes:
- Analysis reuse: preview and execute both call run_dedupe
  itself (no copy); keep-map membership (group id + full member
  row list + keeper) is revalidated against the FRESH analysis
  at both stages; unknown/out-of-cap groups are refused.
- Validation: the dedupe_remove branch shape-checks the keep
  map, then validates the analysis fields by delegating to the
  dedupe branch via a shadow plan — one implementation of the
  strict threshold/fold rules.
- Token: sha256 over canonical JSON {kind, version 'v1',
  source sha256, key, columns, threshold, fold, complete keep
  map, resolved output dir}. Changing one keeper changes the
  token (test R-05); a source edit after preview makes execute
  refuse (R-09).
- Atomicity: temp sibling + flush + fsync + independent
  verification of the TEMP file + os.replace; report twin the
  same way; report publish failure after CSV publish returns
  report_error with the CSV authoritative (merge semantics).
  Output path is checked against the source path (canonical +
  samefile) before writing.
- Verification: _verify_dedupe_output re-reads the written
  CSV and checks all seven conditions (count arithmetic,
  verbatim survivor equality incl. order, keeper presence,
  exactly one survivor per resolved group, unresolved groups
  intact, no unexpected missing rows, source hash unchanged);
  it returns a problem list and is directly tested against a
  tampered output (R-12b).
- Bulk keep-first: bulk_keep_first(groups) returns a complete
  per-group map as data (earliest source row per group); it is
  fingerprinted like any hand-built map.
- Templates: 'dedupe_remove' may be templated for its analysis
  parameters only — 'keep' is not in the template field
  whitelist, so a template can never carry a keeper map.
- Infer layer: unchanged — chat removal phrasing still hits
  the designed refusal/clarify; no dedupe_remove plans are
  generated from prompts in v1.
- GUI: labels registered (crash-class prevention); the
  decision-flow UI itself is staged for the Windows round,
  like the F5/flywheel GUIs.

Evidence: test_dedupe_remove.py 23/23 (validate refusals,
preview counts, token freshness, wrong-token refusal with
nothing written, happy-path output rows + keeper honored,
source hash unchanged, no temp leftovers, auditable report,
bulk map, collision guard, tamper detection, empty-keep =
full copy). Full suite green; corpus 175/180; weird battery
41/41; ext3 22/24 (0 wrong); Rust equivalence 3072/3072.
