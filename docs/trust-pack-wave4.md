# AuditMind AI — Wave 4: Trust Pack (SOC 2, Model Cards, Eval Reports)

Wave 4 adds the trust artefacts a security reviewer actually gates on: a
tracked SOC 2 readiness checklist, per-model cards generated from registry
+ eval data, published quarterly eval reports, a sub-processor list with
data-residency statements, the Privacy Act automated-decision disclosure
(due 10 Dec 2026), and the ISA 240 / ASA 240 reliance note. Everything
below is verified by unit tests; the live proof that still needs a machine
with Docker is listed at the end.

## The honesty rules (enforced in code, not just documented)

1. **SOC 2 Type II is not claimed.** The Type II observation window is
   3–12 months and cannot be compressed. The checklist's Type II row is
   seeded `not_started` with no observation dates, the Trust Centre shows
   the clock as "Not started", and the row cannot be flipped to
   `in_progress` / `implemented` by a status edit — starting the window
   means recording `observation_started_at`, which no endpoint does.
2. **No report is faked.** A SOC 2 report request is only ever *recorded*
   (status `requested` → `under_nda`). Moving one to `fulfilled` is
   refused while no Type II report exists — fulfilling would claim a
   report was sent that nobody can produce.
3. **Publish measured numbers or publish nothing.** An eval report
   publishes only from real champion-mode standing runs. With no measured
   runs the publish call refuses (422); a model with no measured eval run
   reports no scores on its card, never a hand-written claim. No generic
   "accuracy %" appears anywhere.
4. **Prices are INDEX.** Every price on a model card is labelled INDEX
   (secondary aggregators, Nov–Dec 2026) with its source; re-check the
   vendor rate card before budgeting against it. An unpriced model reports
   cost as unknown, never `0.0`.
5. **Do not cite a revised ISA 500 as current.** It does not exist yet
   (exposure drafts only, comments close 15 Dec 2026). The reliance note
   says so in plain text.

## SOC 2 readiness checklist

`trust.soc2_controls` (migration `f6a70001ce01`), seeded with 18 controls
mapped to Trust Services Criteria families (CC6 / CC7 / CC8, Processing
Integrity, Confidentiality). Each row names the repo feature that backs it
(`evidence_link` is a repo path) and carries a status
(`not_started` / `in_progress` / `implemented`) that is honest about the
repo at Wave 4:

- Implemented where the feature exists and is tested: passkeys + TOTP MFA,
  OIDC SSO (buttons stay disabled until the firm's own app registrations
  exist — the row says so), engagement RBAC, RLS on every engagement
  table, per-device sessions + rotating refresh tokens, least-privilege DB
  role, hash-chained audit trail, standing-eval gate, model registry with
  promotion gate + tested rollback, prompt versioning, retrieval grounding
  with citations + abstention, PII redaction, per-tenant isolation, and
  the sub-processor list itself.
- In progress where part of it exists: output monitoring (citation
  verifier + guardrails live; continuous output-monitoring dashboard not
  yet shipped) and drift monitoring (PSI metric computed on demand;
  scheduled drift alerting not yet wired).
- Not started where the work has not begun: the Type II observation window
  itself, and formal vendor assessments for every LLM sub-processor (the
  list is published; the assessments are not done).

Status changes are Admin-only (a caller holding the Admin engagement role
on some engagement — there is no global admin role) and are written to the
hash-chained audit trail.

## Model cards

`GET /v1/trust/model-cards` — one card per alias in the Wave 1 registry
(`agent.llm_model_versions`), the prod champion where one exists, else
the alias's latest version. Each card carries intended use (the alias's
configured role), measured eval scores (the version's recorded
`eval_scores` with the `eval_run_id` that measured them), known limits,
data handling, residency (with the Wave 1 residency note), and INDEX
pricing. An unmeasured version reports `eval_scores: null`.

## Published eval reports

`POST /v1/engagements/{id}/trust/eval-reports` (Compliance Manager / CAE
only) publishes the quarter's report (`YYYY-QN`, defaulting to the
current quarter) from the engagement's latest champion-mode standing runs
— one row per measured model alias, citing the run id behind every
number: citation precision/recall, abstention rate, false-positive rate
(rule engine's rate on the labelled sample population, `null` when the
run had no labels), cost/task, latency p50/p95, case/pass counts. The
report is a snapshot (method, golden-set description and known limits are
stored on the row), so what a reader saw stays published as new runs
land. Publishing a period again supersedes the previous report for that
period. With no measured runs, publication refuses.

The golden set is the standing set v2: 8 questions over the sample
engagement's documents (6 answerable + 2 canary, which pass only on
abstention). The known-limits section states that no audit-specific
public benchmark exists and vendor benchmarks are directional only.

## Sub-processors + data residency

`trust.sub_processors`, seeded with the four LLM providers behind the
Wave 1 registry (Anthropic, OpenAI, Google, Mistral) plus Xero
(accounting sync — not an LLM, included because it receives customer
data). Each row states purpose, data handled, whether it trains on
customer data (`false` where the vendor's published commercial terms say
so, `null` where the question does not apply), retention, and residency
per the Wave 1 labelling (direct Claude API US/global only; OpenAI AU
storage, not AU processing; Bedrock `au.` route unverified; Mistral
EU-resident endpoints / self-host). Every read repeats the basis note:
vendor terms as published Dec 2026 — the signed DPA governs. The
per-tenant isolation statement is served with the list.

## Disclosures

- **Privacy Act automated decisions** (`GET /v1/trust/disclosures/automated-decisions`,
  also wired into the privacy page and the per-engagement disclosure):
  APP 1.7–1.9, effective 10 Dec 2026 — the four decision types (risk
  scoring/flagging, AI-drafted findings, PBC prescreen verdicts, Ray
  answers that flag an issue), the kinds of personal information used
  (TFN/BSB redacted before any model call), and how to ask for a human
  review. Notes honestly that the small-business <$3m exemption was NOT
  removed.
- **ISA 240 (Revised) / ASA 240 reliance note** (effective for periods
  beginning on/after 15 Dec 2026): what an auditor can rely on
  (full-population testing, journal-population completeness evidence,
  hash-chained trail) and what it cannot (the tool is not a certifier;
  findings are exceptions requiring investigation; scores are not audit
  evidence on their own).

## Auth, audit logging, RLS

- Firm-level reads need engagement membership somewhere; edits need
  Admin on some engagement; engagement eval-report reads need
  `CAN_READ_FINDINGS`, publication needs `CAN_APPROVE_REPORTS`.
- The append-only trail is engagement-scoped (`engagement_id` NOT NULL),
  but the checklist, sub-processors and report requests are firm-level.
  A global admin act is therefore anchored to the acting admin's
  engagement (the first engagement where they hold Admin), and the
  event's `after_state` names the trust subject — the anchor is visible,
  not hidden. Engagement-scoped acts anchor to their own engagement.
- RLS: global tables use the `USING (true)` global policy (same as
  `risk.model_versions`); `eval_reports` carries engagement-member RLS;
  `report_requests` has a member INSERT policy and Admin-only
  SELECT/UPDATE policies. Least-privilege grants per table
  (`soc2_controls`: SELECT/UPDATE; `sub_processors`: SELECT;
  `report_requests`, `eval_reports`: SELECT/INSERT/UPDATE).
- Model cards and eval-report rows read `agent.llm_model_versions` and
  `agent.eval_runs` by raw SQL (the same cross-schema read pattern as
  reporting's `PostgresEvalSummaryLookup`) — both tables grant SELECT to
  the app role, so the reads see exactly what the caller may see.

## Frontend

Trust Centre at `/trust-centre` (global nav, light + dark via the shared
design system): checklist with the Type II banner and Admin-only status
editor, model cards, eval reports with an engagement picker and a publish
button (approver roles only), sub-processors, disclosures, and the report
request form. The privacy page carries the automated-decision summary
with a link to the Trust Centre. BFF routes under `/api/bff/trust/*` and
`/api/bff/engagements/[engagementId]/trust/*` proxy the API one-to-one.

## Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/trust/soc2-checklist` | Checklist + Type II clock |
| `PATCH` | `/v1/trust/soc2-checklist/{control_id}` | Admin-only status change |
| `GET` | `/v1/trust/sub-processors` | Sub-processors + isolation statement |
| `GET` | `/v1/trust/model-cards` | Generated cards, INDEX pricing labelled |
| `GET` | `/v1/trust/disclosures/automated-decisions` | Privacy Act APP 1.7–1.9 disclosure |
| `GET` | `/v1/trust/disclosures/reliance-note` | ISA 240 / ASA 240 reliance note |
| `GET` / `POST` | `/v1/trust/report-requests` | Admin list / record a request (201) |
| `PATCH` | `/v1/trust/report-requests/{request_id}` | Admin status change (fulfilment refused) |
| `GET` / `POST` | `/v1/engagements/{id}/trust/eval-reports` | List / publish (201) |
| `GET` | `/v1/engagements/{id}/trust/eval-reports/{report_id}` | One published report |
| `GET` | `/v1/engagements/{id}/trust/disclosure` | Per-engagement disclosure |

## Tests

- `apps/api/tests/unit/test_trust_domain.py` — quarter periods, the
  rule false-positive rate, report-row and card generation (recorded
  scores preferred, run fallback, unmeasured → null), disclosure wording
  (dates, ISA 500 non-claim, small-business note, Type II honesty).
- `apps/api/tests/unit/test_trust_service.py` — Type II clock honesty and
  the flip guard, report-request transitions + fulfilment refusal,
  publish-refuses-without-runs, supersede-on-republish, champion
  preference on cards.
- `apps/api/tests/unit/test_trust_router.py` — routes, membership and
  Admin gating, approver-role gating on publish.
- `apps/web/tests/trust-centre.test.tsx` — the panel renders all six
  sections and the honesty lines.

## Live proof still needed (on the user's Mac — Docker is not installed here)

- `make migrate` (migration `f6a70001ce01` creates the `trust` schema,
  seeds 18 controls + 5 sub-processors) and confirm the seed rows read
  back via `GET /v1/trust/soc2-checklist` and `/v1/trust/sub-processors`.
- `GET /v1/trust/model-cards` against a registry with a prod champion
  and a recorded eval run — the card must show the measured scores and
  the run id.
- Run the standing eval on an engagement, then publish its eval report
  and confirm the numbers match the run's aggregate.
- `make check`, `make agent-check`, web `npm test` + `tsc --noEmit` +
  `npm run build` — all green here (see the pass/fail list in the Wave 4
  completion report), re-run after the migration lands.
