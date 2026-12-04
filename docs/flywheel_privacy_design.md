# Direction A — Real-Data Flywheel: Privacy Design (DESIGN ONLY)

Status: CTO approved DESIGN on 2026-11-28. **No logging may be
implemented until this design (or its successor) is approved.**
Purpose: close the synthetic-vs-real distribution gap that two
rejected experiments (training v2, NN v3) identified as the root
limit of the offline router, by learning from REAL user phrasings
— without ever turning the user's data into a liability.

## 1. What may be collected (minimization)

Only routing-relevant records, only when the router did NOT
confidently succeed:

- The user's prompt text, **after masking (section 3)**, when:
  (a) pass 1 + recovery both fell through (returned None), or
  (b) the user explicitly corrected a proposed plan's action
      (the record stores: masked prompt, predicted action,
      corrected action — corrections are labeled as corrections,
      never merged with predictions).
- Metadata: timestamp, which layer decided, the final action the
  user actually approved (if any).

Explicitly NEVER collected: spreadsheet cell values, row data,
formulas, workbook contents or file paths beyond the file NAME
the user was working with (and even that is optional), API keys,
or anything from files the prompt merely references.

## 2. Consent and control

- **Opt-in, default OFF.** A first-run dialog explains in plain
  language what is stored, where, and why; declining changes
  nothing about app behavior.
- A settings toggle disables collection at any time (immediate —
  no further records are written from that moment).
- The user can **inspect** every stored record (a simple list
  view), **delete individual records**, and **delete all** —
  deletion is real file deletion, not a flag.
- Records live in ONE local file under the app's work directory
  (`prompt-feedback.jsonl`). **No network transmission, ever.**
  Export happens only if the user manually sends the file.

## 3. Masking BEFORE persistence

Masking runs before anything touches disk (CTO requirement):
the record written is already the masked form. Reuse the existing
Privacy Guard patterns and extend them for free text:

- Emails, phone numbers, long digit runs (IDs, account numbers)
  → placeholders, as the cloud path already does.
- Quoted strings ('...' / "...") → replaced by `<trích dẫn>`
  (they often contain names/values from the user's data).
- Numbers that look like cell values (decimals, currency) →
  `<số>`. (Routing depends on the SHAPE of a request, not its
  values; column NAMES are kept — they are the routing signal —
  and the review UI warns the user that column names are stored.)

Residual risk, stated honestly: masking cannot guarantee a
free-text prompt contains no personal context. That is why
opt-in, inspection and deletion are mandatory, and why records
are never auto-used (section 4).

## 4. Lifecycle and training governance

```
prompt → routing attempt
  ├─ confident route (pass 1 or gated recovery) → NOT logged by default
  └─ fall-through or user correction
       → opt-in? no → nothing stored
       → opt-in? yes → mask → append to prompt-feedback.jsonl
periodic (manual, developer-side):
  user reviews records in-app → deletes anything unwanted
  → user exports the file deliberately
  → records become candidate training examples
  → offline training experiment → FULL shipping gates
    (corpus ≥175/180, zero new wrong routes, weird 41/41, ...)
  → explicit promotion decision (PO/CTO) — never automatic
```

- **No automatic training** from unreviewed logs.
- The hand-written evaluation corpus stays **independent**: real
  examples may enter TRAINING data only; they never enter the
  acceptance corpus. If a real phrasing is also needed as an
  evaluation case, it goes through the normal corpus process as
  a NEW hand-written case, written from the scenario, not copied
  from the log.
- Retention: records older than 180 days are surfaced in the
  review UI with a one-click purge; nothing is silently kept
  forever.

## 5. Threat model (summary)

| Threat | Mitigation |
|---|---|
| Another user of the same machine reads the log | File lives in the user's own app folder; masking before write; review/delete UI |
| Log file leaks (backup, sharing a zip) | Masked form only; no values/paths/keys by construction; export is a deliberate user action |
| Scope creep ("log everything just in case") | Collection triggers are exactly two events (fall-through, correction); confident routes are not logged |
| Training contamination of the benchmark | Corpus independence rule (section 4); family-level separation if real data ever informs eval |
| Silent behavior change | Promotion requires the full gate suite + an explicit decision; the log itself never changes routing |

## 6. CTO rulings on the open questions (2026-11-28) — design APPROVED, implementation AUTHORIZED

1. **Global opt-in is sufficient** — no per-record confirmation.
   Conditions: a visible "collection enabled" indication, records
   inspectable, individual deletion, full disable + delete-all,
   never silently submitted for training, confident routes never
   collected.
2. **Drop the working file's name** — filenames carry identifying
   context and are not needed for the routing signal. Column
   names are kept, with the review-UI warning that they can
   themselves be sensitive.
3. **180-day purge prompt** — actionable (review + purge in the
   prompt flow), never silent extension, never automatic training
   from expired/unreviewed records.

Implementation status: engine + fall-through hook + correction
API + inspect/delete/retention functions are implemented in
ai_client.py with test_feedback_log.py (13/13). The settings
toggle and the in-app review/purge UI are the remaining GUI work,
scheduled with the Windows round (same staging as F5).
