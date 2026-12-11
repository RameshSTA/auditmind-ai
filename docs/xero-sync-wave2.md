# Xero Sync — Wave 2 (live sync, read-first) + Continuous Monitoring

> **Status: built, not yet live.** The connector, OAuth2 flow, incremental sync,
> reconciliation proof, continuous monitoring, exception queue, weekly digest,
> scheduled jobs and the frontend are all implemented and tested. **No Xero
> developer credentials exist in this environment, and no live sync has ever
> run.** Until the credentials are created (steps below) and the first live
> connect + sync runs on a machine with Docker/Postgres, the product honestly
> reports `live_sync: "not_wired"`. Do not claim a live Xero sync exists.

## What it is

A new bounded context, `xero_sync`, in `apps/api` (`auditmind_api/xero_sync`),
plus a frontend page (`/engagements/[engagementId]/xero-sync`) and BFF routes.
It reads an engagement's Xero organisation and feeds the existing Risk rule
engine — it never writes back to Xero.

- **OAuth2 authorisation-code flow with PKCE S256**, tenant selection when a
  Xero account has several organisations, and the granular read-only scopes
  from April 2026 (`offline_access`, `openid`, `profile`, `email`,
  `accounting.contacts.read`, `accounting.transactions.read`,
  `accounting.accounts.read`, `accounting.reports.read`,
  `accounting.attachments.read`).
- **Tokens encrypted at rest** (Fernet, `AUDITMIND_XERO_TOKEN_ENCRYPTION_KEY`),
  access token 30 minutes, refresh token 60 days with rotation, refreshed
  5 minutes early. `invalid_grant` deletes the tokens and marks the
  connection `NEEDS_RECONNECT`. Token material is never returned by any API.
- **Read-first incremental sync** — contacts, accounts, invoices (`ACCREC`),
  bills (`ACCPAY`), bank transactions, trial balance. Deltas via
  `If-Modified-Since` + per-resource watermarks; **never a full re-pull**
  (egress is billed). Webhooks enqueue a sync job (5-second validation
  window); the webhook handler itself only verifies the HMAC signature and
  enqueues — it never imports data directly.
- **Reconciliation proof on every sync run** — stored per resource
  (Xero count vs stored count, imported vs skipped) plus a trial-balance
  debit/credit check. A run is only "balanced" when both agree.
- **Continuous monitoring** — every sync automatically re-runs the Risk rule
  engine on the newly imported transactions. New anomalies land in a
  **risk-ranked exception queue** (triage-first: one-click "not an issue +
  reason" via the existing disposition endpoint, which feeds the judge).
- **Weekly digest, not a live firehose** — at most 25 exceptions shown, the
  rest counted. **Cost of waiting** on each alert uses the ACFE 2024 figures
  (median fraud 12 months undetected, $9,900/month, $145,000 median loss) and
  is labelled as an ACFE benchmark, never a prediction.
- **Scheduled jobs** — sync (24h), monitoring re-scan (after every sync),
  digest (weekly). Fixed-interval job table with retry backoff
  (2^retries minutes, capped 60) and 5 failures → FAILED + audit event. No
  new scheduler service: the deployment wires its own cron to
  `POST /v1/engagements/{id}/xero/jobs/run-due`.

## What it deliberately does NOT do

- **Journals endpoint is never called.** It is a premium/Advanced-tier
  endpoint; the client has no code path that builds a `/Journals` URL, and
  the tier is operator-declared (Xero exposes no tier on its API) — `UNKNOWN`
  defaults to the conservative 1,000/day budget, and a premium tier never
  enables Journals either.
- **Bank reconciliation stays inside Xero** — AuditMind never claims to
  reconcile a bank account.
- **Lock dates are respected and surfaced** — `PeriodLockDate` /
  `EndOfYearLockDate` are read from the Organisation endpoint and shown on the
  connection; locked periods are never written to (and nothing is written
  anywhere — this is read-first).
- **Write-never** — no postings without human approval. There is no code path
  that posts to Xero.
- **No live sync is faked.** The Phase 1 ingestion connector still reports
  `live_sync: "not_wired"` and stays untouched until a real sync runs.

## Verified Xero limits (developer.xero.com/faq/limits, checked 2026-12-03)

| Limit | Value |
|---|---|
| Concurrent requests | 5 |
| Per minute per organisation | 60 |
| Per day per organisation (Starter / free) | 1,000 |
| Per day per organisation (higher plans) | 5,000 |
| Per minute per app | 10,000 |
| Pagination | max 1,000 records/page |
| Batch | ~50 nodes/request |

429 responses honour `Retry-After` (clamped 1–300s, otherwise exponential
backoff capped at 60s). The `X-DayLimit-Remaining` header is reconciled
against the locally tracked daily budget after every call.

## Architecture

```
apps/api/src/auditmind_api/xero_sync/
  domain/        entities (connection, tokens, sync run, monitoring run/digest, job)
                 rate_limits, monitoring (ACFE math), sync (mapping + reconciliation),
                 ports (XeroApiClient, TokenCipher, repository, sinks), webhook (HMAC)
  application/   XeroSyncService (connect / sync / monitoring / digest / jobs / webhooks)
  infrastructure/ HttpxXeroApiClient (PKCE, refresh, 429 retry, IMS, pagination),
                 Fernet token cipher, SQLAlchemy models + repository
  interface/     router (16 endpoints), schemas, dependencies
apps/api/src/auditmind_api/composition/xero_risk_bridges.py
                 Risk bridges (TransactionSink, RuleScan, AnomalyReader) — the ONLY
                 place xero_sync meets risk. import-linter forbids any context
                 importing another, even transitively, so the bridges live here
                 and main.py wires them via dependency_overrides.
apps/api/migrations/versions/f4a70001ce01_xero_sync_monitoring.py
                 schema xero_sync, 8 tables, FORCE RLS + engagement-member policies
apps/web/src/components/XeroSyncPanel.tsx   connection / sync runs / queue / digest / jobs
apps/web/src/app/engagements/[engagementId]/xero-sync/page.tsx
apps/web/src/app/api/bff/engagements/[engagementId]/xero/...   13 BFF routes
```

**Cross-context boundary (do not re-litigate without cause).** import-linter
puts all 12 contexts in one layer — no context may import another, not even
transitively. The Risk bridges therefore live in
`auditmind_api/composition/xero_risk_bridges.py`; `main.py` `create_app()`
wires them via `app.dependency_overrides[get_xero_sync_service]`. The
context's own factory builds the service with bridges `None`, failing closed
with `XeroBridgeNotWiredError` (503) if a sync or monitoring step is attempted
without them — a deployment misconfiguration raises, it never records a
partial run.

**Sync semantics.** Resources sync in order: contacts, accounts, invoices,
bills, bank transactions, trial balance. Invoices/bills/bank transactions map
to risk transactions via `RiskService.import_transactions` (DQ-checked) and
are deduplicated by Xero id in `raw_payload`; updated invoices refresh their
snapshot only. Monitoring runs automatically after every sync; a monitoring
failure never fails the sync. A sync already running for the engagement is
rejected (409-style validation error).

**OAuth state.** The state parameter is stored in the DB, expires after
10 minutes, and is single-use — a failed callback attempt burns the state and
the flow must restart from `POST /xero/connect`.

## API endpoints (all under `/v1/engagements/{engagement_id}/xero/...`)

Engagement routes require engagement membership + role (`CAN_READ_FINDINGS`
for reads, `CAN_AUTHOR_FINDINGS` for connect/sync/monitoring/jobs — CAE is
rejected). Every endpoint validates input, audit-logs, and is documented in
OpenAPI. The webhook is public but HMAC-verified.

| Method | Path | Description |
|---|---|---|
| `GET` | `/xero/connection` | Connection state (configured / connected / tenant / token health / tier / lock dates / daily budget). Honest `live_sync` field. |
| `POST` | `/xero/connect` | Starts the OAuth2 flow (PKCE S256); returns the authorisation URL. 503 when unconfigured. |
| `POST` | `/xero/callback` | Completes the flow (`code` + `state` + optional `tenant_id`). |
| `POST` | `/xero/disconnect` | Deletes tokens, disables jobs, keeps history. |
| `PATCH` | `/xero/tier` | Sets the operator-declared tier (`unknown` / `starter` / `standard` / `premium`). |
| `POST` | `/xero/sync` | Incremental sync + monitoring pass; returns the run with its reconciliation proof. |
| `GET` | `/xero/sync-runs` | Sync-run history (newest first). |
| `GET` | `/xero/sync-runs/{run_id}` | One run (404 when it belongs to another engagement). |
| `POST` | `/xero/monitoring/run` | Standalone monitoring re-scan. |
| `GET` | `/xero/monitoring/runs` | Monitoring-run history. |
| `GET` | `/xero/monitoring/queue` | Risk-ranked open exception queue with cost of waiting. |
| `GET` | `/xero/monitoring/digests` | Weekly digest history. |
| `POST` | `/xero/monitoring/digests` | Generates the weekly digest. |
| `GET` | `/xero/jobs` | Scheduled-job queue with retry state. |
| `POST` | `/xero/jobs/run-due` | Executes the due jobs for this engagement (deployment cron target). |
| `GET` | `/xero/setup` | Setup checklist: what is configured here vs what the operator must create in the developer portal. |
| `POST` | `/v1/xero/webhooks` | Public, HMAC-SHA256 (`x-xero-signature`) verified; enqueues a sync job only. 401 on a bad signature. |

## What the user must create in the Xero developer portal

The exact steps (also returned by `GET /xero/setup`):

1. Go to **https://developer.xero.com/** → sign in with the Xero account that
   owns the organisation.
2. **My Apps → New app** → app type **Web app** (OAuth 2.0 authorisation-code
   flow). Give it a name (e.g. "AuditMind").
3. **Redirect URI** — set to the value of `AUDITMIND_XERO_REDIRECT_URI`
   (the deployment's public callback URL, e.g.
   `https://<host>/api/bff/engagements/<engagement-id>/xero/callback` — the
   exact value is the one configured in the deployment; `GET /xero/setup`
   reports it).
4. **Scopes** — request exactly these read-only scopes:
   `offline_access openid profile email accounting.contacts.read
   accounting.transactions.read accounting.accounts.read
   accounting.reports.read accounting.attachments.read`.
5. **Plan note** — Xero's Core plan is A$35/month (per the research report);
   the free/Starter daily limit is 1,000 calls per organisation, higher plans
   5,000. AuditMind defaults to the conservative 1,000/day budget until the
   operator declares a tier in the UI.
6. **Webhooks** — in the app's webhook settings, set the delivery URL to
   `https://<host>/v1/xero/webhooks` and copy the webhook key into
   `AUDITMIND_XERO_WEBHOOK_KEY`.
7. Copy the **Client ID** and **Client Secret** into the deployment.

### Environment variables (all deployment-side, never in the repo)

| Variable | Purpose |
|---|---|
| `AUDITMIND_XERO_CLIENT_ID` | Xero app client id |
| `AUDITMIND_XERO_CLIENT_SECRET` | Xero app client secret |
| `AUDITMIND_XERO_REDIRECT_URI` | Public OAuth2 redirect URI (must match the portal exactly) |
| `AUDITMIND_XERO_TOKEN_ENCRYPTION_KEY` | Fernet key for tokens at rest (generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) |
| `AUDITMIND_XERO_WEBHOOK_KEY` | Webhook HMAC key from the Xero developer portal |

Key Vault mappings (if using Azure Key Vault): `xero-token-encryption-key`,
`xero-webhook-key`.

## Runbook (on the user's Mac, after credentials exist)

1. `alembic upgrade head` — applies `f4a70001ce01` (schema `xero_sync`,
   8 tables, FORCE RLS). Verify it is the single alembic head.
2. Set the five environment variables above; restart the API.
3. `GET /xero/setup` — every item should report configured.
4. In the UI, Xero Sync → **Connect to Xero** → authorise in the Xero tab →
   pick the tenant if several organisations are offered.
5. **Run sync now** — first run imports contacts, accounts, invoices, bills,
   bank transactions and the trial balance; check the reconciliation proof
   reads "balanced".
6. Open the **exception queue** — triage one item (confirm or dismiss with a
   reason) to prove the disposition loop.
7. **Generate this week's digest** — check the 25-item cap and overflow count.
8. Wire the deployment cron to `POST /v1/engagements/{id}/xero/jobs/run-due`
   (daily is enough; the sync job itself is 24h, the digest weekly).
9. Force a 429 once (e.g. by running the sync repeatedly) and confirm the
   client backs off on `Retry-After` instead of hammering Xero.

## Tests (all green at delivery)

- `apps/api/tests/unit/test_xero_sync_domain.py` — 18 passed (rate limits,
  ACFE math, mapping, reconciliation, PKCE, webhook HMAC).
- `apps/api/tests/unit/test_xero_sync_client.py` — 12 passed (MockTransport:
  token exchange/refresh, 429 + Retry-After retry, pagination + IMS headers,
  lock dates, daily-budget header, Journals never called).
- `apps/api/tests/unit/test_xero_sync_service.py` — 20 passed (connect flow,
  tenant choice, refresh rotation, `invalid_grant` → `NEEDS_RECONNECT`,
  sync + reconciliation proof + automatic monitoring, digest cap, job
  retry/backoff, webhook enqueue, fail-closed without bridges).
- `apps/api/tests/unit/test_xero_sync_router.py` — 14 passed (honest states,
  503 unconfigured, callback 422, token material never leaked, 404
  cross-engagement, webhook 401, CAE forbidden).
- `apps/web/tests/xero-sync.test.tsx` — 2 passed (panel headings + honest
  states).
- Full suites at delivery: API **608 passed, 2 skipped**; agent-orchestrator
  **342 passed**; web **121 passed**; web `tsc --noEmit` + `next build` clean;
  `make check` + `make agent-check` green.

Docker is not installed in this environment, so `make dev`, live migrations
and live Xero calls were **not** run here — the first live proof is the
runbook above.
