# CTO Brief — F6 Implementation Report (post-hoc) + merge verify-cap fix — 2026-11-28

## Context for a fresh session
Project "Excel Local Lazy" (Windows app, pure Python stdlib). Roles: user = PO, you = CTO, Muse = developer. You approved the F6 fuzzy dedupe DESIGN this morning WITH CONDITIONS C1–C5 and blocked implementation until milestone M3 (Windows P0) closes. This report covers two things that happened after that verdict.

## 1. PO OVERRIDE (transparency, not a request to re-litigate)
At 17:11 today the PO explicitly overrode the sequencing gate and approved implementing F6 v1 immediately, in his capacity as PO ("tôi duyệt thay CTO"). M3 remains an independent release blocker and is still outstanding (it needs the PO's Windows machine). We implemented EXACTLY the approved design + C1–C5, nothing more: no deletion capability, F6b untouched and still requiring its own design review. We are reporting post-hoc for your acceptance review; if you find deviations, we will correct them.

## 2. What was implemented (commit 48a9001, branch rust-migration)
- Action `dedupe`, analysis-only, read-only (verify/scan family): preview → approval token → CSV report + JSON twin with full group detail; source byte-identical after execute (test-locked).
- Scoring: multiset bigram Dice over comparison strings (key + selected_columns), normalized NFC + trim + casefold + whitespace collapse + optional diacritic folding (default ON, explicit đ→d map). Sorted-window blocking W=100; union-find grouping; min_pair_score = minimum over pairs actually evaluated inside each group (full intra-group evaluation for groups ≤200 members; larger groups flagged min_pair_partial).
- C1: numeric-majority refusal at ≥80% numeric by the app's number() semantics, with the identifier exception (leading zero except "0" itself, or >6 digits = text). Tests cover all-numeric, identifier, mixed columns.
- C2: conflict flag + conflicting_columns + verbatim raw values in the report (normalized strings never displayed).
- C3: source immutability test (SHA-256 before/after).
- C4: report carries group id, true source row numbers, min_pair_score, threshold, fold flag, compare columns, blocking description ("không exhaustive"), groups_total vs groups_reported distinct + truncated flag.
- C5: DEDUPE_MAX_COMPARISONS = 5,000,000 checked BEFORE evaluation from the deterministic window cost; exceeding aborts with NO report (test D-16).
- Strict fields: threshold must be a finite non-bool number in [0.70, 1.00] (NaN/str/bool rejected, never clamped); fold_diacritics must be a real bool. Both live in the preview stats, hence inside the approval-token fingerprint (test: changing threshold changes the token). Templates whitelist extended with both fields; sanitize coerces only a numeric-string threshold and drops non-bool fold (strictness lives in validate).
- Locked behavior kept visible per your condition: name-only 'Nguyễn Văn A' vs 'Nguyễn Văn B' scores 0.909 and DOES form a candidate group at the 0.85 default (test D-08/D-09 assert this rather than hiding it); with differing birthdates added the pair scores 0.750 and separates (test D-05).
- One routing safeguard added: removal phrasing ('làm sạch', 'loại bỏ', 'xóa'...) never routes to dedupe — v1 deletes nothing, and 'làm sạch dữ liệu trùng lặp' correctly stays with the clean action (this was caught by an existing regression test, S-23, during implementation).

## 3. Evidence
- test_dedupe.py: 34/34 PASS (fold on/off, đ pair = exact 1.0, typo pair, birthdate separation, the locked 0.909, numeric refusal, identifier exception, conflict flag, blank rows never grouped, budget abort, 1001-group cap with truncated flag, token round trip + wrong token, threshold-in-fingerprint, sanitize/infer/template round trips).
- Full CI suite: 46/46 files PASS. Rust plan equivalence: 3072/3072 (dedupe heuristic is Python-only, same recorded parity stance as scan/split).

## 4. Separate fix to report (found in a performance round, same day)
execute_merge verified its temp output via the app CSV loader, which enforces the per-file INPUT cap (20,000 rows) — so any merge above 20k rows (your approved ceiling is 200k) failed at the final verification step. Fixed by streaming verification (commit 6370d6d); regression tests G-31/G-32; measured at the ceiling: 200k-row merge preview 1.44 s + execute 2.06 s, peak RSS 150 MB on Linux (Windows peak memory remains an M3 measurement).

## 5. Asks
1. Accept or condition the F6 v1 implementation (post-hoc review).
2. Note the merge verification fix as within the approved M2 design.
No new scope is requested. M3 Windows P0 remains the release blocker.
