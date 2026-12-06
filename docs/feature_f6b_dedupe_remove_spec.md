# F6b — Controlled duplicate removal (DESIGN — CTO APPROVED WITH CONDITIONS 2026-11-28)

Status: design approved with conditions by the CTO on
2026-11-28 (all five questions decided as proposed; six
mandatory conditions A–F folded into §7 below). Implementation
has NOT started; it begins on the CTO's implementation
go-ahead against this technical design. **No code exists for
F6b yet.**

## 1. Purpose and non-negotiables

Let the user act on F6 candidate groups: choose, per group,
which row survives, and produce a NEW output file without the
unchosen rows. Inherited invariants:

- The source file is **never modified in place** (hash-checked
  before and after, like every read-only-family action).
- Nothing is removed without an explicit per-group decision
  (see §3) bound into the approval token.
- Preview → token → execute → independent verification, the
  same discipline as verify/scan/split/merge.
- Product language stays honest: the tool "creates a new file
  without the rows the user chose to drop from each similar
  group" — never "automatically removes duplicates".

## 2. Flow

1. **Analyze** — the existing F6 `dedupe` analysis runs
   (threshold, fold_diacritics, compare columns). It is
   deterministic for a given (source bytes, threshold, fold,
   columns), so group identity is reproducible: a group id is
   the sorted list of its source row numbers, content-addressed
   by the source hash.
2. **Decide** — the user reviews the analysis report and records
   a keeper per group: `keep[group_id] = row_number`. A bulk
   decision ("keep the first row in every group") is allowed
   but is itself an explicit decision, recorded as
   `decision_source: 'bulk_first'` vs `'per_group'`.
3. **Preview** — a NEW plan action `dedupe_remove` carries
   {source, key, selected_columns, threshold, fold_diacritics,
   keep: {group_id: row}}. Preview re-runs the analysis,
   verifies every group_id in `keep` exists in the fresh
   analysis and every keeper row belongs to its group, then
   reports: rows in, rows to remove, groups resolved,
   groups unresolved, per-group removal list.
4. **Approve** — the approval token fingerprints the full plan
   INCLUDING the keep map and the source hash (P1-a registry
   discipline). Changing any keeper invalidates the token.
5. **Execute** — writes `<timestamp>_deduped_<token8>.csv`
   (source rows minus removed rows, original order and values
   preserved verbatim) + a JSON report twin listing every
   removed row (row number, group id, keeper row, pair scores)
   and the unresolved groups left untouched.
6. **Verify** — independent re-read of the output: row count ==
   rows_in − rows_removed; every keeper row present verbatim;
   for every resolved group exactly one survivor in the output;
   source hash unchanged. Any mismatch → the execute reports
   failure and the output is not presented as success (merge's
   report_error honesty rule applies).

## 3. Unresolved groups

A group with no keeper decision keeps **all** its rows. There
is no default removal. The preview states the unresolved count
in the same size type as the removal count — a user who
approves with unresolved groups gets exactly what the preview
showed.

## 4. Scope limits (v1)

- Single file, CSV in / CSV out (matches split/merge v1
  discipline; workbook output is a later decision).
- Only groups inside F6's detailed-report cap (1,000 groups)
  can be acted on; if the analysis truncated, preview says so
  and groups beyond the cap are untouchable in this run.
- The numeric-column refusal (C1), comparison budget (C5) and
  all other F6 guards are inherited unchanged — the removal
  plan re-runs the same analysis code path, not a copy.
- No cross-file dedupe, no automatic keeper heuristics
  ("most complete row") in v1 — a possible v2, separately
  reviewed, because "completeness" is a judgment the tool
  must not smuggle in.

## 5. Plan validation rules

- `dedupe_remove` gets a dedicated validate branch before the
  generic key gate (established pattern).
- `keep` must be a dict {str group_id: int row}; group ids must
  parse as the canonical row-number list form; unknown or
  malformed ids → ValueError at validate time, and again at
  preview time against the fresh analysis.
- threshold/fold validation identical to F6 (strict types,
  [0.70, 1.00], never clamped).

## 6. Questions for the CTO

1. Unresolved-group semantics: keep-all (proposed) vs refuse
   to execute until every group is resolved?
2. Is a separate `dedupe_remove` action right, or should the
   removal ride on the F6 plan with an execution mode? (We
   propose separate: F6 must never gain execution rights by
   accretion — your own F6 condition.)
3. CSV-only v1 — agreed?
4. Bulk "keep first everywhere": acceptable as an explicit
   decision, or per-group only in v1?
5. Must execute re-run the FULL analysis even for large files
   (budget-bounded by C5), or may it trust a cached analysis
   keyed by source hash + parameters? (We propose re-run:
   determinism makes it cheap enough and removes a trust gap.)

CTO answers (2026-11-28): Q1 keep-all — yes. Q2 separate
action — yes, mandatory. Q3 CSV-only — yes. Q4 bulk keep-first
— yes with conditions (explicit invocation; "first" = earliest
source row; the generated map records every group individually;
counts displayed; per-group override possible; bulk never
resolves groups beyond the detailed cap). Q5 full re-run — yes.

## 7. Technical design (conditions A–F incorporated)

### 7.1 Lifecycle (single code path in app.py, verify-family shape)

- `preview_dedupe_remove(source, plan)` → hash source → run
  `run_dedupe` (the F6 implementation itself, never a copy) →
  validate the keep map against the fresh groups → return
  preview dict + token. Preview states: groups total,
  groups eligible, groups excluded by truncation, groups
  resolved, groups unresolved, rows to remove, rows guaranteed
  to remain.
- `execute_dedupe_remove(source, plan, approval_token)` →
  recompute token (authoritative, P1-a philosophy) → hash
  source → re-run analysis → revalidate keep map → write
  outputs (§7.3) → independent verification (§7.4) → recheck
  source hash → return result or `report_error`-style failure.

### 7.2 Token fingerprint (condition F)

sha256 over the canonical JSON of: action identity
`dedupe_remove` + execution version `v1`, source sha256,
key, selected_columns, threshold, fold_diacritics, the
complete keep map (group ids sorted), and the resolved output
directory. Any change to source, parameters, any single
keeper, the actionable group set (it is a function of the
source + parameters), or the version invalidates the token.

### 7.3 Atomic output (condition A) + source safety (condition B)

- Output basename `<timestamp>_deduped_<token8>_<rand4>` in the
  output directory (merge's collision lesson applied).
- Write CSV to a temp sibling, flush + fsync, verify (§7.4),
  then `os.replace` into place; write the JSON report twin the
  same way. If report publish fails after the CSV is published,
  execute returns `report_error` with the CSV authoritative —
  never a fake full success, never delete the output (merge's
  ruled semantics).
- The resolved output path must never equal the source path
  (canonical-path comparison, `os.path.samefile` where
  available) → ValueError before anything is written. The
  source is opened read-only throughout.

### 7.4 Independent verification (condition C)

Re-reads the WRITTEN CSV from disk (never the in-memory rows):
(1) output data-row count == rows_in − rows_removed;
(2) every keeper row present verbatim (parsed-field level);
(3) exactly one survivor per resolved group; (4) all rows of
unresolved groups survive; (5) no other rows missing — the
survivor multiset equals the expected survivor multiset;
(6) original relative order preserved; (7) source sha256
unchanged. Any failure → execute reports failure and does not
present the output as a successful deduplication.

### 7.5 Row numbering (condition D — one deliberate deviation, flagged)

F6b inherits **F6's existing numbering exactly**: file row
numbers where the header line is row `header_row` and the
first data row is `header_row + 1` (CSV: header = 1, first
data row = 2). The CTO's generic recommendation (header
excluded from numbering) is NOT adopted here, deliberately:
keeper decisions are made by reading F6's report, so two
numberings across F6/F6b would be a safety hazard. Group ids
are F6's (`G001`, …) within a run, and the keep map binds
group id → member row list → keeper row, all revalidated
against the fresh analysis at preview and execute, so an id
can never silently point at different rows.

### 7.6 Truncation boundary (condition E)

Only groups in F6's detailed report (≤1,000) are actionable.
A keep entry naming a group outside the fresh detailed set →
ValueError. Preview surfaces groups_total / groups_eligible /
groups_excluded_by_truncation / groups_unresolved as separate
numbers.

### 7.7 Values verbatim (Q3 condition)

Output rows are the loader's parsed field values re-serialized
with the app's standard CSV writer (utf-8-sig, csv defaults) —
the same value-level preservation rule merge v1 uses; no
trimming, no numeric/date reformatting is introduced by F6b.

### 7.8 Router/GUI surface

- `dedupe_remove` is a plan action; chat phrasing for removal
  continues to hit the designed refusal/clarify (removal is a
  GUI-driven decision flow over an analysis report, not a
  one-line chat command — the keep map cannot be expressed in
  a prompt). The infer layer does not generate dedupe_remove
  plans in v1.
- sanitize/validate: the dedicated branch validates the keep
  map's shape; templates may store parameters (threshold,
  fold, columns) but NEVER a keep map (a keep map is bound to
  one source's hash — F5's token-isolation lesson generalized).
