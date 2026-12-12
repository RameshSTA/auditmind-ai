# Wave E — SOC 2 Type II readiness tracker

Date: 3 Dec 2026. Status: built and unit-verified here. **Not verified live** — no Docker, no
live Postgres, no live LLM calls in this environment (see "Live proof still needed" below). No
push to GitHub; HEAD is local only.

## 1. What changed

The Trust Centre already had an 18-control SOC 2 checklist whose Type II row sat at
`not_started` with the note "3–12 months, cannot be compressed". Wave E adds the tracker that
records the actual work of getting to Type II — eight steps, in the order the work happens:

| # | Step code | Done means |
| --- | --- | --- |
| 1 | `auditor-selection` | A licensed audit firm is engaged — owner + engagement-letter link recorded. |
| 2 | `observation-window-start` | A start date and a 3–12 month length are recorded; this sets the Type II control clock. |
| 3 | `evidence-collection` | An evidence index exists and no control (other than the Type II clock) is still not started. |
| 4 | `control-testing` | The auditor's operating-effectiveness test results are linked. |
| 5 | `exceptions-remediation` | The exception log is linked — including when it records zero exceptions. |
| 6 | `type-i-report` | The auditor's Type I report reference is recorded. |
| 7 | `type-ii-observation` | The window has actually ended — the completion date must be on or after the clock's end date. |
| 8 | `type-ii-report` | The auditor's Type II report reference is recorded. |

New table `trust.type_ii_readiness_steps` (migration `fe100001ce01`, revises `fd100001ce01`):
seeded with the eight steps, all `not_started`. Columns: `owner`, `started_at`, `completed_at`,
`evidence_link`, `notes`, `report_reference`, `observation_months` (3–12, window-start step
only). Global RLS policy `USING (true)` — the same firm-level pattern as `trust.soc2_controls` —
with `SELECT, UPDATE` granted to `auditmind_app` only. Steps are seeded, never inserted or
deleted by the application.

## 2. Honesty rules (enforced in the service, not just documented)

- **Order.** A step may only be marked complete once every earlier step is complete.
- **Evidence per step.** Each completion rule names the missing piece in its refusal
  (`_check_step_complete` in `trust/application/services.py`): owner + evidence link for
  auditor selection; a start date + 3–12 months for the window start; an evidence index and
  no not-started controls for evidence collection; an evidence link for testing and for the
  exception log; a report reference for both reports.
- **The calendar is the evidence.** The observation period cannot complete before the clock's
  end date (`observation_ends_at` on the Type II control row). A status flip before then is
  refused with the end date named.
- **No certified flag without a report.** `type_ii.certified` is true only when the final step
  is complete *with* a report reference. The Trust Centre reads "not certified — no report
  exists yet" until then.
- **The clock moves only through the tracker.** Starting the window sets the SOC 2 Type II
  control row to `in_progress` with real start/end dates (calendar months, via `add_months` —
  31 January + 1 month is 28 February, not 3 March). Completing the final step with a report
  reference is the **one** path that flips that control to `implemented`; reopening the final
  step flips it back to `in_progress`. The old `PATCH /v1/trust/soc2-checklist/{id}` endpoint
  still refuses to flip the clock row by a bare status edit.
- **Reopening is ordered.** A completed step can only be reopened (to `in_progress`) once every
  later completed step has been reopened first. There is no path from `complete` to
  `not_started` — completed work stays on the record.
- **Dates are stamped, never left blank.** Moving to `in_progress` stamps `started_at` and
  moving to `complete` stamps `completed_at` when the caller gives no real dates — except the
  window-start step, whose start date must be supplied by the caller, never defaulted.
  `completed_at` before `started_at` is refused.

## 3. Report-request fulfilment now checks the tracker

`PATCH /v1/trust/report-requests/{id}` to `fulfilled` used to refuse outright ("no report
exists"). It now allows fulfilment **only** when the Type II report step is complete with a
report reference recorded. Fulfilling still means a report was actually sent — the service
checks the record instead of assuming.

## 4. API

| Route | Gate | Notes |
| --- | --- | --- |
| `GET /v1/trust/soc2-type-ii-readiness` | engagement member | Steps in order, `overall_status`, live `evidence_coverage` read from the checklist (not duplicated), `type_ii` with `certified` + `report_reference` + note. |
| `PATCH /v1/trust/soc2-type-ii-readiness/{step_code}` | Admin **or** Compliance Manager (`require_trust_editor`) | Partial update: `status`, `owner`, `evidence_link`, `notes`, `report_reference`, `started_at`, `completed_at`, `observation_months` (3–12, window-start step only). At least one field is required. Every change is audit-logged (`trust.readiness_step_updated`, anchored to the editor's engagement). |

Every new endpoint follows the standing rules: authN, authZ (role + engagement membership in DB,
never trusted from the token), validation, audit logging, OpenAPI docs (FastAPI route docstrings).

Role note: the tracker edit gate is deliberately wider than the checklist edit gate. The
Compliance Manager runs the firm's compliance work, so they edit the tracker alongside the
Admin; Auditors, Fraud Analysts and the CAE read it but do not move it. The SOC 2 checklist
itself and the report-request list stay Admin-only, as before.

## 5. Frontend

- BFF: `GET /api/bff/trust/soc2-type-ii-readiness`, `PATCH
  /api/bff/trust/soc2-type-ii-readiness/[stepCode]` (passthrough, same pattern as the
  checklist routes).
- Trust Centre: a "SOC 2 Type II readiness tracker" section after the checklist, with the
  eight steps, overall status, live evidence coverage, and the certified / not-certified
  banner. Editors (Admin or Compliance Manager on some engagement) get a per-step form:
  status, owner, evidence link, report reference (report steps only), started / completed
  dates, and window months (window-start step only). Saving invalidates both the tracker
  and the checklist queries, since starting the window moves the clock.
- Types: `TrustReadinessStep`, `TrustReadinessTracker`, `TrustReadinessStepStatus` in
  `apps/web/src/lib/types.ts`.

## 6. Tests

- `apps/api/tests/unit/test_trust_service.py` (+15 tests): the tracker starts all
  `not_started` and uncertified; `add_months` clamps and rolls the year; overall-status
  derivation; status / step / empty-update validation; illegal transitions; auditor
  selection needs owner + evidence; the window start sets the Type II clock (6 months from
  1 Dec 2026 ends 1 Jun 2027); bad months and the wrong-step months field are refused;
  steps complete in order; evidence collection is refused while a control is not started
  (and passes once it moves to `in_progress`); the observation period cannot complete
  before the window ends; the Type II report needs a reference and flips the control to
  `implemented`; reopening rules (including the control flipping back); report fulfilment
  unblocks only with a Type II report recorded; the audit event is recorded.
- `apps/api/tests/unit/test_trust_router.py` (+4 tests): the tracker reads uncertified;
  membership is required; Auditor and CAE get 403 on edit while Compliance Manager and
  Admin succeed; `observation_months: 2` is a 422.
- `apps/web/tests/trust-centre.test.tsx` (+1 test): the panel renders the tracker heading,
  the eight-step intro, the report-reference wording and the Admin / Compliance Manager
  note.

## 7. Live proof still needed

On the Mac (`~/Desktop/auditmind-ai`, Docker installed):

1. `make dev`, then `make migrate` (API migration `fe100001ce01` creates
   `trust.type_ii_readiness_steps` and seeds the eight steps).
2. Open the Trust Centre: the tracker shows eight `not_started` steps and "not certified —
   no report exists yet".
3. As a Compliance Manager, move `auditor-selection` to `in_progress` with an owner; confirm
   the change appears in the audit trail and an Auditor cannot make the same edit (403).
4. Start the window (start date + 6 months) and confirm the SOC 2 checklist's Type II row
   moves to `in_progress` with the matching end date.
5. Confirm the Type II report step refuses `complete` with no report reference, and that
   the observation period refuses `complete` before the window ends.
