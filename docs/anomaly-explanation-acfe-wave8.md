# Anomaly Explanation + ACFE Benchmarking — Wave 8 (FINAL)

The last wave of the Power Plan: every flagged anomaly explains itself in
plain language from engine-produced facts only; high-risk findings are
cross-checked by a second model; and the engagement is measured against the
ACFE 2024 benchmark — as a benchmark, never as a prediction. Built on
Waves 1–7 (the governed multi-model router, confidence routing, Xero
continuous monitoring, the Wave 5 adjudicator, and the Wave 7 vision
gateway); it replaces nothing that worked.

Source of truth: `~/workspace/research_notes/auditmind-more-powerful-multi-model-20261203-0000/report.md`,
Q2g (anomaly explanation), Q2h (ACFE 2024), Rankings #8.

## What it does

| Task item | Where it lives |
| --- | --- |
| Deterministic anomaly explanations — summary, engine drivers with numbers, source links, counter-evidence, confidence + "why not higher/lower" note | `apps/api/.../risk/application/anomaly_explanations.py` (`build_anomaly_explanation`, `verbalise_explanation`, `validate_verbalisation`); `RiskService.anomaly_explanation` |
| LLM may only verbalise engine drivers, citing `[driver:<id>]`; a citation to a driver the engine did not produce is a defect | `validate_verbalisation` (regex on `[driver:...]`); tested in `tests/unit/test_anomaly_explanations.py` (invented `[driver:shell_company]` is rejected) |
| Cost of waiting per alert (months undetected × $9,900/month, ACFE benchmark) on every anomaly + every monitoring alert | `cost_of_waiting_for_anomaly` (risk) and `cost_of_waiting_for_transaction` (xero_sync, Wave 2); the exception queue and the anomaly list/explanation responses carry it |
| Second-model challenge on high-risk findings: challenger (`audit-long-doc`, a different model from the drafter) over the same drivers; disagreement routes to the adjudicator (`audit-escalation`) | `services/agent-orchestrator/.../application/subagents.py` (`SubagentService.challenge_finding`, `CHALLENGER` prompt, `SubagentRole.CHALLENGER`); endpoints `POST/GET /v1/engagements/{id}/findings/{finding_id}/challenge(s)` |
| ACFE benchmarking view: median loss for firms of this size, revenue at risk (5%), the three most common schemes, detection mix, open alerts vs the ACFE median | `apps/api/.../xero_sync/application/benchmarking.py`; `XeroSyncService.benchmark`; `GET /v1/engagements/{id}/xero/benchmarks` |
| Explanation panel per anomaly (drivers + numbers + counter-evidence + confidence) | `apps/web/src/components/AnomalyExplanationPanel.tsx`, mounted in the Xero exception queue |
| Second-model challenge display + run button (high/critical only) | `apps/web/src/components/FindingChallengePanel.tsx`, mounted in `FindingCard` |
| ACFE benchmarking view (industry/size selector, comparison, scheme ranking, cost of waiting per alert) | `apps/web/src/components/AcfeBenchmarkPanel.tsx`, mounted in `XeroSyncPanel` above the queue |
| Vision second-read endpoint (Wave 7 prerequisite fix) | `POST /v1/vision/second-read` in the agent orchestrator (`application/vision_service.py`); see "Vision second reader" below |

## The explanation rule — engine scores, LLM only verbalis

The ML/rule engine produces the score and the factual drivers; the LLM
only verbalises those drivers and must cite them — it never invents a
reason. In this build the verbalisation returned by the API is the
deterministic one (`verbalise_explanation`: summary + each driver text +
`[driver:<id>]`); no LLM is involved in producing it, so no reason can be
invented at all. When an LLM verbalisation is added later, it must pass
`validate_verbalisation` against the engine's driver ids before it is
stored or shown — a verbalisation citing a driver the engine did not
produce is rejected, and the test suite asserts that rejection.

Every explanation carries:

- **Plain-language summary** — e.g. "This $6,200 payment to Vendor X is
  5.9× the vendor's median, posted on a Sunday, 1 day before period end".
  (The baseline is the engagement's own vendor population, labelled as
  such — the data is engagement-only, not a 12-month median.)
- **Numbers** — amount, vendor median/mean/count, multiple, z-score,
  percentile, engagement median, peer multiple, weekday, days before
  period end, risk score/version.
- **Source links** — the flagged transaction, the duplicate-of transaction,
  the risk score.
- **Counter-evidence** — what would disprove it (e.g. "Check whether the
  payment matches a legitimate invoice"), at most three prompts, drawn
  deterministically from the drivers present.
- **Confidence + "why not higher/lower"** — high only with a strong driver
  and a high/critical severity; the note always names the gaps (vendor
  n<5, no risk score, no source document linked, no strong driver).

## Second-model challenge

A high/critical finding is cross-checked by a second model via the Wave 1
router: the draft (e.g. Sonnet) is challenged by `audit-long-doc`
(Gemini 3.1 Pro) over the same engine-produced drivers. Agreement,
disagreement and the challenge's reasoning summary are stored with the
finding as subagent activities and shown in the finding's challenge panel.
A `CHALLENGE` verdict routes to the adjudicator (`audit-escalation`,
reason `disagreement`); an `ABSTAIN` (unparseable challenge) never
adjudicates. The gate is the same shape as the Wave 5 adjudicator's: only
`high` / `critical` severity, only with at least one driver — a challenge
with no drivers to check against is not a challenge.

## ACFE benchmarking — the caveat, and two honest limits

Figures are from *Occupational Fraud 2024: A Report to the Nations*
(1,921 cases, 138 countries, >$3.1bn total): median loss $145,000/case
($141,000 for organisations under 100 employees), average $1.7m,
organisations lose 5% of revenue/year, median duration 12 months,
$9,900/month, asset misappropriation 89% / $120,000, corruption 48% /
$200,000, financial-statement fraud 5% / $766,000, detection by tips 43%,
internal audit 14%, external audit 3%.

**ACFE is a survey of investigated cases, not a population sample — every
figure here is a benchmark for comparison, never a prediction for this
client.** That caveat is attached to every derived number in the API
response and shown in the UI; the cost-of-waiting label says the same.

Two limits are built in, not documented away:

- **ACFE 2024 does not publish per-industry scheme rates**, so the scheme
  ranking is the ACFE *overall* ranking (asset misappropriation, corruption,
  financial-statement fraud), labelled as such. The `industry` input is the
  client's context, echoed back; it never changes a number, because no
  published number exists for it to change.
- **Size changes one number only**: organisations under 100 employees have
  their own ACFE median ($141,000 vs the $145,000 overall median). An
  employee count under 100 selects that band when no explicit size band is
  given.

The comparison itself is deliberately narrow — open-alert counts and
benchmark cost of waiting against the ACFE median loss — because those are
the two things the engagement's own data can actually say.

## Cost of waiting

Months undetected × $9,900/month, from the ACFE median duration and
monthly loss. On anomaly responses it is measured from the transaction
date to detection; on monitoring alerts from the transaction date to the
monitoring run. Population-level anomalies (e.g. Benford) have no
per-alert cost — the response says so instead of inventing one. The Xero
exception queue's per-alert line now states the total after N months
undetected (it previously read as a monthly figure — a labelling fix in
this wave).

## Vision second reader — endpoint now exists (Wave 7 prerequisite fix)

`POST /v1/vision/second-read` is implemented in the agent orchestrator
(`application/vision_service.py`, `VisionSecondReadService`): the Wave 7
contract — `{document_id, engagement_id, page_number, first_text,
page_image_base64, model_alias}` in, `{"second_text", "model_alias"}`
out — against the Wave 1 aliases (`audit-long-doc`, fallback
`audit-primary`), with the same config-driven, no-fake behaviour: disabled
(`AGENT_VISION_ENABLED=false`, the default) → 503 `vision-not-configured`;
no gateway key → 503 naming both missing keys; image over 10 MB, empty or
oversize text, unknown alias → 422; the kill-switch halts it like any
other LLM call. AuthN + engagement membership (Auditor / FraudAnalyst /
ComplianceManager) + audit logging + OpenAPI docs, as for every endpoint.
The API-side reader (`GatewayVisionSecondReader`) now forwards the
caller's bearer token when one is present.

**Not verified against a live call** — no key exists in this environment,
and no vision call has been made. On the Mac: set `AGENT_VISION_ENABLED=true`
with the router keys, enable `AUDITMIND_MULTIMODAL_VISION_ENABLED` with a
gateway URL pointing at the orchestrator, and upload a low-confidence
scanned page; the second reading should appear in the vision readings and
a disagreement should land in the review queue.

## API

All routes are under an engagement, require a signed-in user, check role +
engagement membership, and are audit-logged where they write.

- `GET /v1/engagements/{id}/anomalies/{anomaly_id}/explanation` — the
  explanation (any member may read).
- `POST /v1/engagements/{id}/findings/{finding_id}/challenge` — run a
  second-model challenge (Auditor / FraudAnalyst / ComplianceManager;
  high/critical only; 201 with `{challenge, adjudication,
  routed_to_adjudicator}`).
- `GET /v1/engagements/{id}/findings/{finding_id}/challenges` — the
  challenge history for one finding (any member).
- `GET /v1/engagements/{id}/xero/benchmarks?industry=&size_band=&annual_revenue_usd=&employees=`
  — the ACFE benchmarking view (any member; read-only, needs no Xero
  connection; unknown size band → 422).
- `POST /v1/vision/second-read` — the vision second reader (agent
  orchestrator; Auditor / FraudAnalyst / ComplianceManager; see above).
- The anomaly list / scan / get responses now also carry `cost_of_waiting`
  per anomaly.

No migration in this wave: the benchmark view is stateless (query
parameters only), explanations are computed on read from the stored
anomaly + risk data, and challenges are stored as subagent activities
(Wave 5's table).

## Tests

- `apps/api/tests/unit/test_anomaly_explanations.py` — explanation drivers,
  numbers and confidence; cost math; the verbalisation defect test
  (invented driver rejected); ACFE figures agree with the monitoring module.
- `apps/api/tests/unit/test_benchmarking.py` — published ACFE figures,
  scheme ranking and detection mix, small-firm median, 5% revenue at risk,
  industry recorded but never changing a number, caveat on every derived
  number.
- `apps/api/tests/unit/test_xero_sync_service.py` — `benchmark` measures
  open alerts against the ACFE median over the real exception queue.
- `apps/api/tests/unit/test_xero_sync_router.py` — benchmarks endpoint
  shape, caveat, and 422 on an unknown size band.
- `services/agent-orchestrator/tests/unit/test_finding_challenge.py` —
  challenger is a different model from the drafter; agreement routes
  nowhere; disagreement routes to the adjudicator; medium severity and
  driver-less challenges are refused before any model call; unparseable
  challenges abstain and never adjudicate.
- `services/agent-orchestrator/tests/unit/test_routes_challenge.py` — the
  201 challenge response, the GET history, the 422, the kill-switch halt.
- `services/agent-orchestrator/tests/unit/test_vision_second_read.py` +
  `test_routes_vision.py` — the vision endpoint (disabled fails closed,
  primary/fallback labelling, both-unconfigured error naming both keys,
  image validation, kill-switch).
- `apps/web/tests/wave8-panels.test.tsx` — the three panels' presentational
  views (drivers/numbers/counter-evidence/confidence; challenge verdicts
  and adjudicator routing; benchmark comparison, scheme order, per-alert
  cost of waiting, caveat).

## Honest limits (live proof still needed on the Mac)

- No live LLM call has been made in this environment: the challenge →
  adjudication path, the vision second reading, and the disagreement path
  are all verified against scripted fakes only. Live proof: a high-risk
  finding challenged end-to-end (agree + disagree cases), and a
  low-confidence scanned page through the vision reader.
- The LLM verbalisation leg is wired (Wave B) but not live-proven: the
  orchestrator serves `POST /v1/verbalise/anomaly-explanation` through
  `audit-primary`, apps/api calls it through the gateway leg behind the
  per-engagement toggle (`risk.verbalisation_settings`, default off, every
  change flags `eval_pending`), and both sides re-validate — invented
  drivers rejected by `validate_verbalisation`, invented numbers rejected
  by `validate_verbalisation_numbers` — with abstention + deterministic
  fallback. Live proof: enable the toggle on a test engagement, request
  an explanation with `?llm=true`, and confirm a model-written text (with
  model + cost + prompt version) plus an abstention case.
- ACFE figures are the published 2024 survey numbers; they are a benchmark,
  never a prediction — and the per-industry ranking the UI cannot show is
  a real gap until ACFE publishes per-industry scheme rates.
- Docker is not installed here: `make dev`, live migrations and the
  `test_readiness_reports_ready` integration check cannot run in this
  environment (that one test fails for the missing Postgres only, and is
  pre-existing, not from this wave).
