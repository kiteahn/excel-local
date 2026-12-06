# CTO Brief — Intelligence Upgrade (heuristic router) — 2026-11-28

## Context for a fresh session
Project "Excel Local Lazy" (Windows app, pure Python stdlib). Roles: user = PO, you = CTO, Muse = developer. The PO ordered an intelligence upgrade round, working with you. The app's "intelligence" front door is a deterministic Vietnamese heuristic router (`infer_smart_plan`) that maps free-text requests to plan JSON for 8 actions (lookup, summary, clean, filter, verify, scan, split, dedupe); when it returns None, the request falls to an LLM. It is also the offline/no-AI path, so its accuracy is the product's floor.

## Measured baseline (new harness qa/intel_eval.py, 57 realistic requests)
- Overall: **63.2%** correct routing.
- Full diacritics: 84.4% (27/32). Typos/mixed: 100% (6/6, small n).
- **No diacritics: 15.8% (3/19)** — the router is effectively blind when users type Vietnamese without diacritics, an extremely common typing style in Vietnam. Nearly every no-diacritics request falls through to the LLM (or fails offline).

## Defects found (independent of diacritics)
1. Removal phrasing stolen by scan: "xóa các dòng trùng nhau theo mã sinh viên" routes to scan (read-only report) instead of clean (the removal action), because scan's markers include "dòng trùng" and scan runs before clean in the chain. A user asking to DELETE duplicates gets a report instead.
2. Verify marker gaps: "so sánh file này với file đối chiếu xem có lệch không" routes to lookup; "đối soát điểm giữa hai file" routes nowhere. "đối soát" and the so-sánh+lệch combination are missing.
3. Filter gap: "liệt kê nhân viên phòng kế toán" (list staff of a department) routes nowhere.
4. One debatable case: "vẽ biểu đồ điểm theo lớp" returns a clarify plan from the QA handler instead of None — we count it as a miss in the harness but believe clarify is defensible product behavior for out-of-scope requests; your call.

## Proposal — INTEL-1: diacritic-insensitive second pass + targeted fixes
Architecture (designed to protect existing guarantees):
- **Pass 1 unchanged.** The current chain runs exactly as today on the original prompt. Rust plan-engine equivalence (3072/3072) is defined over pass-1 behavior and must not move.
- **Pass 2, only when pass 1 returns None:** fold the prompt (đ→d map + NFD + strip combining marks, lowercase) and re-run the SAME chain with folded markers and folded column names. Plan fields that name columns are translated back to the ORIGINAL column names via a fold→original map. If two distinct columns fold to the same string, those columns are excluded from pass-2 matching (ambiguity refusal) rather than guessed.
- **Targeted marker fixes in pass 1** (diacritic forms, small and explicit): verify += "đối soát" and a (so sánh + lệch/đối chiếu) combination rule; filter += "liệt kê" + column-mention pattern; scan gains a removal-verb guard like dedupe's (if the prompt contains xóa/loại bỏ/làm sạch, scan does not claim duplicate phrasing — clean decides).
- **Parity stance:** pass 2 is Python-only (same recorded stance as the scan/split/dedupe heuristics). The equivalence harness will be re-run; if any corpus case shifts, pass 2 moves behind the public `infer_smart_plan` wrapper so the measured reference stays pass-1 — we will report which arrangement the evidence supports.
- **Gate:** qa/intel_eval.py becomes a regression gate. Targets: no-diacritics ≥ 85%, full-diacritics ≥ 95% (from 84.4%), zero regressions in the existing 46-file suite and in test_scan/test_dedupe routing locks (S-23, D-26, D-28).

## Explicitly out of scope
No changes to sanitize/validate strictness, no new actions, no LLM prompt changes in this round (a follow-up INTEL-2 could evaluate live-model plan quality with the same harness shape if you want it).

## Asks
1. Approve INTEL-1 as designed, or condition it.
2. Ruling on defect 4: is clarify the desired outcome for out-of-scope requests (harness expectation updated), or should they fall through to the model (None)?
3. Are the accuracy targets the right gate, or do you want a larger corpus first?
