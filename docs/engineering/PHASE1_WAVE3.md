# Phase 1 Wave 3 — Remaining Phase 1 Items (§5.2 + §4)

Delivered 2026-12-03, six commits on `main` (74a6ffe, 9808755, 3a20b98,
54e2462, b73b0a0, 3981432, plus the frontend commit 085c38c). Nothing
pushed to GitHub; the Mac folder was not touched. Docker is not installed
in this environment, so live migrations, live Neo4j, live LLM calls, and
`make dev` could not be run here — they are listed as unverified below,
not claimed.

## 1. Rules with measured precision (`74a6ffe`)

Six rules in the catalog (`GET /v1/engagements/{id}/risk/rules`), each with
definition, threshold, population, and expected false-positive rate, merged
with measured precision/recall from the standing eval. Two new rules:
**split payment** (≥2 payments to one vendor within 7 days, each below the
$9,500 structuring band, summing ≥ $10,000) and **vendor–employee match**
(bank account shared with an employee on the roster). Approved threshold
overrides live in `risk.rule_configs` (migration `e1a70002ce02`).

Measured on the 170-transaction sample data (computed 2026-12-03, real rule
engine):

| Rule | Precision | Recall |
|---|---|---|
| Duplicate payment | 1.00 | 0.50 (Acme TXN-1169, 42 days apart, is the designed false negative) |
| Threshold structuring | 0.545 (6/11) | 1.00 |
| Round-dollar | 1.00 | 1.00 (definitional) |
| Split payment | — not measurable | — not measurable (no planted scenario; flags TXN-1104) |
| Vendor–employee match | 1.00 | 1.00 (n = 1, TXN-1170 Keystone) |
| Benford deviation | — (observation) | — (MAD 0.0432, HIGH, n = 170) |

Benford is labelled honestly everywhere: population-level, unreliable
under ~1,000 records, never scored as precision/recall. Sample data grew
169 → 170 transactions (TXN-1170, Keystone Procurement Services,
$12,480.00, vendor created by and approved by J. Alvarez, bank account
shared with employee J. Alvarez).

## 2. ML ensemble explanations + feedback loop (`9808755`)

- `GET /v1/engagements/{id}/risk-scores/{score_id}/ml-explanation` — top-3
  plain-English contributing features per flag (vendor z-score, shared
  bank account, vendor newness, IF score, HDBSCAN noise, round-dollar,
  near-threshold, rule severity, deviation). Never padded: a single honest
  line when nothing stands out.
- Disposition (confirm/dismiss) now **requires a reason on dismissal**;
  the reason is stored on the anomaly and written to the audit trail.
- `GET .../risk/feedback-summary` — per-rule confirmed/dismissed/open
  counts and false-positive rates, plus threshold suggestions. `POST
  .../risk/feedback-suggestions/approve` — a human approves one live
  suggestion (the service recomputes it and refuses stale values); the
  approved value is written to `risk.rule_configs` and honoured by the
  next scan and standing eval. **Thresholds never auto-adjust.**

## 3. Knowledge-graph tests (`3a20b98`)

Three pre-built tests (`GET/POST .../knowledge-graph/tests[/run]`):
(a) vendor shares bank account with employee, (b) vendor created by its
own approver, (c) new vendor + large first payment (≥ $10,000) then
dormant (no payment 30 days after, data extending ≥ 60 days past first
payment). Verdicts are `exception` / `no_exception` / `no_data` — never a
pass on empty input. Each exception carries the citable graph path
(`Vendor X → bank account …2017 ← Employee Y`); only the last four of a
bank account ever appears. Vendor identities come from Neo4j with a
Postgres fallback, honestly labelled per test; vendor *attributes* come
from transaction payloads (Neo4j Vendor nodes do not carry them yet — a
documented gap). With `create_findings`, exceptions become draft findings
with the path in the description. Runs are audit-logged as
`kg.graph_tests_run`.

## 4. Reports blocked until signed (`54e2462`)

`generate_report` used to silently compile only confirmed findings. Now
it **raises 409 `unsigned-findings-block-report`** naming every unsigned
(draft) finding while any exists; a rejected finding does not block (it
was dispositioned). Each finding renders with its evidence bundle plus
disposition history (confirmed by + time + reason) in Markdown **and**
PDF, plus the Wave 2 AI-evaluation section (the PDF previously had none)
and a mandatory **Limitations** section: what was NOT tested, sample vs
population (rule numbers measured on the labelled sample; Benford
population-level, unreliable under ~1,000 records), and known model
limits. Generation itself is now audit-logged
(`reporting.report_generated`).

## 5. Hash-chained audit trail (`b73b0a0`)

The trail was **not** hash-chained; now it is. Each entry's SHA-256 covers
its content plus the previous entry's hash, per engagement, computed
identically by both writers (the audit-trail repository and the shared
raw-SQL recorder every other context writes through), with a `FOR UPDATE`
read of the latest entry serializing concurrent writers. `GET
.../audit-trail/verify` re-computes the chain and reports intact/broken
with the first failing entry; legacy pre-chaining rows are counted
separately, never as broken. Retention is a persisted per-engagement
setting — default **7 years**, configurable 1–10 (Compliance Manager /
CAE only) via `GET/PUT .../audit-trail/retention`. Migration
`e1a70003ce03` (single Alembic head). Coverage added:
`reporting.report_generated`, `kg.graph_tests_run`. **Known gap:** the
agent orchestrator's own runs are not in this trail — its traces live in
the agent service (LangGraph checkpoints, eval runs); a bridge recording
`agent.run_completed` via the API does not exist yet.

## 6. AU hosting readiness (`3981432`)

- Sydney defaults: `location = 'australiaeast'` set explicitly in
  `infra/azure/main.bicepparam`, documented in `infra/azure/README.md`
  and `docs/engineering/AU_HOSTING.md` (AWS equivalent `ap-southeast-2`
  recorded for a future port). No Azure subscription exists here, so the
  template has never been deployed — the Sydney default is a
  configuration fact, not a verified deployment.
- `docs/engineering/DPA_TEMPLATE.md` — data processing addendum template
  (template, not legal advice; counsel review required before use).
- PII redaction: verified wired — `GuardedLlmClient` wraps the LLM client
  at all four construction sites and redacts before every model call
  (proven by unit tests asserting the inner client never sees the raw
  token). Wave 3 adds grouped-TFN (3-3-3) and dashed-BSB patterns, with
  tested ordering (phones before TFN, TFN before BSB). Documented gaps:
  bare 9-digit TFN and Medicare numbers are not covered; strict mode is
  the recommendation for engagements where they may appear.
- SSO hooks: documented in `AU_HOSTING.md` — the API's Entra ID JWT
  validation is real (JWKS, issuer, audience, expiry); the web login's
  Google/Microsoft buttons are disabled with an honest note (no OAuth
  flow exists). **No fake SSO login was built.**

## Frontend (`085c38c`)

BFF routes for every new endpoint; EvaluationPanel rule-performance table;
RiskPanel feedback loop + ML explanations in the score breakdown (and the
Dismiss flow now asks for the required reason — the old one-click Dismiss
failed with 422 since item 2); FraudDetectionPanel per-row "Why flagged?";
KnowledgeGraphPanel graph-test runner; ReportsPanel unsigned-findings
block warning; GovernancePanel hash-chain verification + retention
setting.

## Verification (2026-12-03, this environment)

| Suite | Result |
|---|---|
| `make check` (API: ruff + import-linter + mypy strict + unit tests) | 506 passed, 2 skipped |
| `make agent-check` (agent: ruff + mypy + unit tests) | 262 passed |
| Web `npm test && npx tsc --noEmit && npm run build` | 100 passed, tsc + build clean |
| Alembic heads | single head `e1a70003ce03` |

**Not verified here (no Docker / live services):** `alembic upgrade head`
against a real Postgres, live Neo4j graph-test runs, live LLM calls,
integration tests (132 API + 11 agent, skipped without a database),
`make dev`, any Azure deployment.
