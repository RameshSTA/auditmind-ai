# AuditMind AI — Wave 1: Governed Multi-Model Router

Wave 1 replaces the single-model gateway (GPT-4o primary) with a governed multi-model
router: app-level aliases decoupled from vendor deployments, a Postgres model registry with
a promotion gate, per-model evaluation and A/B, per-model cost/latency tracking with a hard
budget cap, AU-residency routing, portable prompts, per-task model choice, and cost shown
next to each finding. Everything below is verified by unit tests; the live proof that still
needs a machine with Docker and API keys is listed at the end.

## The lineup (config-driven — `services/agent-orchestrator/config/litellm.yaml`)

| Alias | Vendor model | Use |
|---|---|---|
| `audit-primary` | Claude Sonnet 5.5 | Primary agentic / RAG |
| `audit-escalation` | Claude Opus 5.5 | Escalation / adjudication |
| `audit-long-doc` | Gemini 3.1 Pro | Long-document / multimodal second opinion |
| `audit-cheap` | Haiku 5.5 + GPT-6 Luna | High-volume classification |
| `audit-openai-fallback` | GPT-6 Sol | OpenAI fallback |
| `audit-sovereign` | Mistral Large 3 | Self-host / sovereignty |
| `gpt-4o-legacy` | GPT-4o | Deprecated legacy alias, never the default |

Compat aliases `primary-model` → Sonnet and `fast-model` → Haiku keep older configs working.
Fallbacks are in-order with **separate** content-policy and context-window chains; retries
inside a group (`num_retries: 3`), `allowed_fails: 3` + 300 s cooldown, `simple-shuffle`
routing by default (least-busy / latency / usage / cost-based are supported by the Router).
Cross-provider fallback never silently drops reasoning: `encrypted_content_affinity` is
enabled as a pre-call check, and a fallback is labelled in the usage ledger, provenance,
audit trail and UI.

### Prices are INDEX data, not verified facts

The `pricing:` section in `litellm.yaml` (and the registry's `index_pricing`) comes from
secondary aggregators (Nov–Dec 2026) and is volatile. Every surface that shows a price
labels it as an index figure. **Re-check the vendor rate card before budgeting against
them** — a cost shown as `$0.007` is a priced estimate from those figures, and an unpriced
model reports cost as unknown, never `0.0`.

## Credentials needed (none exist in this environment)

Set these in the deployment environment; the gateway fails fast naming the exact variable
when one is missing:

| Variable | For |
|---|---|
| `ANTHROPIC_API_KEY` | Claude aliases (`audit-primary`, `audit-escalation`, `audit-cheap` Haiku leg) |
| `OPENAI_API_KEY` | OpenAI aliases (`audit-openai-fallback`, `audit-cheap` Luna leg, `gpt-4o-legacy`) |
| `GEMINI_API_KEY` | Gemini alias (`audit-long-doc`) |
| `MISTRAL_API_KEY` | Mistral alias (`audit-sovereign`) |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | Bedrock `au.` route only (see below) |

## AU residency

- Direct Claude API is **US/global only**; OpenAI API is **AU storage, not AU processing**.
  The UI and the gateway config say so plainly.
- The only documented Claude-in-Australia route is Bedrock's `au.` inference profile
  (Sydney + Melbourne). A commented-out Bedrock deployment exists in `litellm.yaml` — it is
  **unverified**: the profile id must be confirmed in the Bedrock console before enabling
  it, and the `au.` alias must be added to the registry with `residency: "au"`.
- An engagement with `data_residency: "au-only"` is served only by `au` deployments: the
  gateway builds a separate AU-only Router and refuses the call (503) when no AU deployment
  exists. **A fallback across a residency boundary is never taken** — the gateway config
  validator rejects any AU alias whose fallback chain reaches a global alias.

## Model registry and the promotion gate

`agent.llm_model_versions` (migration `e2a70001de01`) holds one row per version: pinned
vendor model id + date, alias, Champion/Challenger role, status (`dev`/`staging`/`prod`/
`archived`), prompt version, eval scores, approver, deployed-at, rollback target. One prod
champion per alias (partial unique index). RLS is global-by-role, like `prompt_versions`.

Promotion (`POST /v1/models/{id}/promote`, UI: Models → LLM registry) requires:

1. A recorded eval run whose **citation precision ≥ 0.80, citation recall ≥ 0.80,
   abstention rate ≥ 0.80, cost/task ≤ $1.00, latency p95 ≤ 60 s** — measured on the
   held-out golden set (the standing set, version 2, includes two canary questions that
   only pass when the model abstains).
2. A named human approver.

The gate governs the **first** promotion only; re-promoting a previously-serving version
(rollback) skips it — a rollback restores a known-good version, not a new release.
Rollback is one alias update (`POST /v1/models/{id}/rollback`, or the UI's Roll back
button); the previous champion is recorded as the rollback target at promotion time.

Flow: register a challenger (dev, 0% traffic) → stage it → record an eval run → canary it
at 5% (shadow results are logged, not shown) → promote to Champion. Production callers
load the **alias**, never a version.

## Evaluation and A/B

The standing set (`services/agent-orchestrator/tests/eval/standing_cases.json`, version 2)
is now 8 cases: 6 answerable + 2 canary (unanswerable) questions. A canary passes only
when the model abstains — an abstention makes no claim, so it is not scored for citations.
Each run records `model_alias`, `eval_mode` (`champion` / `shadow` / `canary`), citation
precision/recall, abstention rate, cost per task and latency p50/p95. The A/B comparison
is `GET /v1/engagements/{id}/evals/by-model` (UI: Evaluation → per-model table). Only a
champion-mode run under the configured primary model clears the config's `eval_pending`
flag, so the published numbers are always the ones measured under the current settings.

## Cost, latency and the hard budget cap

- `agent.llm_usage` records every call with the serving alias, token counts, latency and
  the fallback flag (`fallback_used`, `fallback_model` = the alias asked for). OpenTelemetry
  instruments `auditmind.llm.calls`, `auditmind.llm.latency_ms` and `auditmind.llm.spend_usd`
  (per model / engagement) are recorded at `UsageService.flush`.
- The **hard cap**: an engagement's `daily_budget_usd` is enforced per model call by
  `BudgetGuardedLlmClient` (and up front for standing evals). Once the trailing-24h spend
  exceeds the budget, the next call is refused with `BudgetExceededError` before any
  provider is contacted. Unknown cost fails closed by default (a missing gateway price is a
  config mistake); graph runs keep the earlier allow-and-log policy for unpriced models.
- Findings carry the cost of the single drafting call (`ai_model_alias`, `ai_cost_usd`,
  `ai_fallback_used` on `reporting.findings`, migration `f2a70001ce01`) — the UI shows the
  model and cost next to each finding, with a fallback badge when a fallback served it.

## Per-task models and prompts

AI settings (per engagement) choose a model per task — RAG drafting, investigation
orchestration, classification/extraction, adjudication, report writing — from the registry
aliases. Empty means the task default (primary for RAG/orchestration/report, fast for
classification, `audit-escalation` for adjudication). Any change flags the eval as pending
until re-run.

Prompts are portable skeletons (Role+Scope / Refusal+Escalation / Tool guidance / strict
JSON output contract / numbered rules) rendered per provider family: Claude XML tags +
top-level system, OpenAI flat sections + developer message, Gemini `systemInstruction`
(question last), Mistral flat sections. Audit temperature is 0.0. Model JSON is validated
server-side (`application/json_validation.py`, stdlib only) — the eval judge asks for
strict JSON `{"score", "reason"}` and a malformed-JSON judge is unavailable, never a 0.0.

## Runbook

- **Register a challenger:** Models → LLM registry → Register a challenger version
  (alias, pinned vendor model id with date, provider, residency).
- **Stage → eval → canary → promote:** as above; the promote form requires the approver's
  name.
- **Roll back:** the version's Roll back button (or `POST /v1/models/{id}/rollback`).
- **Change a task model:** Evaluation → AI settings → per-task pickers → Save (marks the
  eval pending) → re-run the standing evaluation.
- **Set a budget:** AI settings → Daily AI spend limit; exceeding it refuses new model
  calls with a 429 until the window rolls.
- **AU-only engagement:** AI settings → Data residency → AU-only (requires the Bedrock
  `au.` deployment to be enabled first; otherwise calls fail closed with a 503 naming the
  missing deployment).

## Live proof still needed (on the Mac — Docker is not installed here, no API keys exist)

1. Run the migrations on live Postgres: agent `e2a70001de01`–`e2a70004de04`, API `f2a70001ce01`
   (`alembic upgrade head` in each service; both chains currently have a single head).
2. Set the API keys above, then make one live LiteLLM Router call per alias and force a
   fallback (e.g. stop the primary) — confirm the fallback is labelled in the usage ledger
   and the UI.
3. Confirm the Bedrock `au.` inference profile id in the console, enable the commented-out
   deployment, and run one AU-only call; confirm an AU-only engagement refuses a global
   fallback.
4. Run a live standing eval (`POST .../evals/standing/run`) and confirm the per-model
   numbers and the canary abstention rate.
5. UI click-paths: registry promote/rollback, per-task picker save + eval-pending flag,
   finding cost + fallback badge, provenance fallback counts.
