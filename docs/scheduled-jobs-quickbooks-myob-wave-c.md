# Wave C — Scheduled Jobs Wiring + QuickBooks + MYOB Connectors

## What landed

1. **Scheduled jobs wiring** — the job tables that already existed
   (`xero_sync.sync_jobs`, `accounting_sync.sync_jobs`) are now actually
   executed by a real entry point, and their history is visible in the
   frontend. Nothing claims to be scheduled when it is not.
2. **QuickBooks Online connector** — same pattern as the Xero live sync:
   OAuth2 PKCE, read-first incremental sync (contacts, invoices, bills,
   accounts, bank transactions, trial balance), enforced rate limits,
   reconciliation proof, rule-engine re-run, exception queue, weekly
   digest, scheduled jobs (sync 24h, digest 168h).
3. **MYOB connector** — the same pattern again, against the MYOB Business
   API. The pre-existing Phase 1 MYOB bills-only connector
   (`ingestion/infrastructure/connectors/myob.py`) is unchanged — it is the
   file-import path; the live sync lives in `accounting_sync/`.

## Honest limits (read first)

- **No live sync has ever run from this codebase.** No QuickBooks or MYOB
  developer credentials exist here, no sandbox company is wired, and
  Docker is not installed in this environment, so `make dev`, live
  migrations, live LLM calls, live Neo4j and live provider calls could not
  be run here. Everything below is implemented and unit-tested with mocked
  HTTP — the first live sync happens on the user's Mac, following the
  runbook at the end.
- **No credentials are in the repo.** All provider secrets come from env
  vars (or Azure Key Vault in a real deployment) — never committed.
- **The OAuth callback landing page is not built** (same gap as Xero's
  connect flow): the API accepts `code` + `state` + `tenant_id` at
  `POST /v1/engagements/{id}/accounting/{provider}/callback` and the BFF
  forwards to it, but there is no browser page that receives the provider
  redirect and posts it. Until that page exists, complete the flow by
  copying `code`, `state` and `realmId`/`businessId` out of the redirect
  URL and POSTing them to the BFF callback route. The redirect URI
  registered in the portal must be the deployment's public callback URL;
  `GET /accounting/{provider}/setup` reports the configured value.

## 1. Scheduled jobs — how it actually works

### The queue is the table

Each provider context owns its job table (`xero_sync.sync_jobs`,
`accounting_sync.sync_jobs`): one row per scheduled job (sync every 24h,
digest every 168h, created on connect), with `status`, `next_run_at`,
`retry_count`, `next_attempt_at`, `last_error`, `last_run_at`. A due job
is executed by the service's `run_due_jobs`; a failure is retried with
exponential backoff (2^retries minutes, capped at 60) and, after 5
failures, marked `FAILED` with an audit event (`xero.job_failed` /
`<provider>.job_failed`).

### The entry point

`scripts/run_scheduler.py` is the only unattended process that runs the
queues, plus the weekly retention pass:

```sh
make scheduler-once   # one pass, then exit
make scheduler        # loop: one pass per hour
```

One pass = due Xero jobs + due QuickBooks/MYOB jobs + retention when it is
due (last successful retention run + 168h). Every outcome is recorded in
`schema.scheduler.job_runs` (migration `fc100002ce01`) — the run-history
view the frontend shows. A failure in one runner never kills the pass: the
failure is recorded with its error and the pass continues.

The pass runs as one named user (`AUDITMIND_SCHEDULER_USER_ID`, required):
every job table carries engagement-member RLS (`FORCE`), and the database
enforces "a user can only see their own rows" from the
`app.current_user_id` session setting. An unattended process has no JWT,
so it acts as the operator's own user id, and RLS then limits the pass to
exactly that user's engagements — the same as if that user had pressed
"run due" in the UI. The script refuses to run without the variable: a
scheduler that silently sees zero jobs would report success while doing
nothing.

There is also an authenticated API entry point for the same pass:
`POST /v1/engagements/{id}/scheduler/run-due` (role-gated) — the launchd
job can call it instead of running the CLI, with a service credential.

### Retention

Retention is enforced by `scripts/retention_enforce.py --apply`, which
connects under the dedicated maintenance role `auditmind_retention`
(the application role deliberately has no DELETE grant on
`audit_trail.events`). The scheduler's retention runner shells out to that
script; the script's exit code is the outcome. The retention "job" has no
row in any job table — its schedule is synthetic (interval 168h, next run
= last successful retention run + 168h, or now + 168h when it has never
run), derived from `scheduler.job_runs`, and shown in the jobs view with
source `retention`. When `AUDITMIND_RETENTION_DATABASE_URL` is unset,
retention records a failed run naming the missing variable, and the
sync/digest jobs still run.

### Enabling it on the Mac

1. Apply migrations: `make migrate` (applies `fc100001ce01`
   `accounting_sync` + `fc100002ce01` `scheduler.job_runs`; verify a
   single alembic head: `alembic heads`).
2. Find the operator's user id (a member of the engagements to sync):
   `SELECT id FROM identity.users WHERE email = '<your email>';`
3. Set up the retention role once (as a Postgres superuser) — see
   `scripts/retention_enforce.py`'s header — and note the maintenance DSN.
4. Install the launchd job:
   ```sh
   cp infra/com.auditmind.scheduler.plist ~/Library/LaunchAgents/
   # edit the two paths if the checkout is not at
   # /Users/ramesh/Desktop/auditmind-ai, and replace
   # REPLACE-WITH-OPERATOR-USER-ID and
   # REPLACE-WITH-MAINTENANCE-ROLE-DSN in the plist
   launchctl load ~/Library/LaunchAgents/com.auditmind.scheduler.plist
   launchctl list | grep auditmind   # check it is loaded
   tail -f /tmp/auditmind-scheduler.log   # watch passes
   ```
   It runs `--once` every hour (`StartInterval` 3600) and on load.
   Remove with `launchctl unload ~/Library/LaunchAgents/com.auditmind.scheduler.plist`.
5. Cron equivalent (if launchd is not wanted):
   ```cron
   0 * * * * /Users/ramesh/Desktop/auditmind-ai/apps/api/.venv/bin/python /Users/ramesh/Desktop/auditmind-ai/scripts/run_scheduler.py --once >> /tmp/auditmind-scheduler.log 2>&1
   ```
   with `AUDITMIND_SCHEDULER_USER_ID` and
   `AUDITMIND_RETENTION_DATABASE_URL` exported in the cron environment
   (cron has almost no environment — put them in a wrapper script or the
   crontab's environment, never in the repo).
6. Verify: open the engagement's **Scheduled Jobs** page — the jobs table
   lists sync (24h), digest (168h) and retention (168h) with next runs,
   and the run-history table shows the first pass. `GET
   /v1/engagements/{id}/scheduler/jobs` and `.../scheduler/runs` are the
   API behind it.

### API endpoints (all under `/v1/engagements/{engagement_id}/...`)

| Method | Path | Description |
|---|---|---|
| `GET` | `/scheduler/jobs` | Aggregated scheduled jobs (Xero/QB/MYOB + retention) with status, next run, last error. |
| `GET` | `/scheduler/runs` | Scheduler run history (newest first, incl. global retention runs). |
| `POST` | `/scheduler/run-due` | One scheduler pass for this engagement (role-gated). |

## 2. QuickBooks Online connector

One provider-generic context (`accounting_sync/`) serves both providers;
the QuickBooks half is the `HttpxQuickBooksApiClient` plus the
provider-specific maps in `domain/sync.py`.

### Endpoints (v3 API)

- Authorisation: `GET https://appcenter.intuit.com/connect/oauth2`
  (PKCE S256).
- Token exchange / refresh: `POST
  https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer` (Basic auth;
  refresh rotates both tokens; access 1h).
- Data: `GET https://quickbooks.api.intuit.com/v3/company/{realmId}/query`
  (`SELECT * FROM <Entity> WHERE MetaData.LastUpdatedTime > '...'`,
  `STARTPOSITION` / `MAXRESULTS` up to 1,000) and `GET
  .../reports/TrialBalance`. Sandbox base:
  `https://sandbox-quickbooks.api.intuit.com/v3/company/{realmId}`.
  `minorversion=75` on every call (Intuit treats 1–74 as 75 since 1 Aug 2025).
- Contacts = `Customer` + `Vendor`; invoices = `Invoice`; bills = `Bill`;
  accounts = `Account`; bank transactions = `Purchase` + `Deposit`
  (QuickBooks has no single "bank transactions" entity — the two queries
  together are the bank movement the rule engine reads).
- **Never called:** any `SELECT * FROM JournalEntry` (journals are the raw
  ledger — the trial-balance proof is the balance check, same policy as
  Xero's Journals rule), the `/batch` endpoint, and any POST/PUT/DELETE.
  The client enforces this with an allowlist before any HTTP is made; a
  test asserts a journal query is refused with zero requests sent.

### Rate limits (enforced)

Source: Intuit's own "API call limits and throttling" article
(help.developer.intuit.com) and "QuickBooks Online API Best Practices",
read via search 3 Dec 2026.

| Limit | Value | Enforced as |
|---|---|---|
| Requests / minute / realm | 500 | per-minute tracker; waits for the window |
| Concurrent / second / realm + app | 10 | per-second tracker + 10-slot semaphore |
| Batch / minute / realm | 40, max 30 payloads | not used — the client has no batch path |
| Query results | max 1,000 / response | `MAXRESULTS 1000` + paging |
| Request timeout | 120 s | httpx timeout 30 s (stricter) |
| Throttle response | HTTP 429 (+ `Retry-After`) | retry up to 3× honouring `Retry-After`; Intuit's instruction is to wait 60 s before retrying |
| Report endpoints | 200 / minute | **UNVERIFIED** — reported by several secondary guides but NOT in Intuit's limits article read here; enforced conservatively as `QB_REPORT_CALLS_PER_MINUTE_UNVERIFIED` and labelled unverified in code — re-verify against Intuit's docs before treating it as a guarantee |
| Monthly meter | 500,000 CorePlus calls / month (Builder tier) | **not enforced** — the deployment's tier is unknown; documented here, not silently assumed |

### Scopes

QuickBooks offers **no read-only accounting scope**: the only accounting
scope is `com.intuit.quickbooks.accounting` (read/write). The sync
requests it and never writes — the read-first guarantee is enforced by
the client's allowlist (GET-only, no batch, no journals), not by the
scope, and the code and the setup endpoint say so plainly.

### What the user must create in the QuickBooks developer portal

Also returned by `GET /accounting/quickbooks/setup`.

1. Go to **https://developer.intuit.com/** → sign in (or create a free
   Intuit developer account).
2. **My Apps → Create an app → QuickBooks Online API** (platform:
   "QuickBooks Online"). Name it e.g. "AuditMind".
3. On the app's **Keys & credentials** page, copy the **Client ID** and
   **Client Secret** (production keys; sandbox keys are separate — use the
   sandbox keys while `AUDITMIND_QUICKBOOKS_USE_SANDBOX=true`).
4. **Redirect URI** — in the app's settings, add the redirect URI exactly
   as configured in the deployment (`AUDITMIND_QUICKBOOKS_REDIRECT_URI`,
   e.g. `https://<host>/api/bff/engagements/<engagement-id>/accounting/quickbooks/callback`;
   `GET /accounting/quickbooks/setup` reports the configured value).
   Intuit requires an exact match.
5. **Scopes** — on the app's **Permissions** page, enable
   `com.intuit.quickbooks.accounting` only. Do NOT enable the payments
   scope (`com.intuit.quickbooks.payment`) — this sync never processes
   payments.
6. **Sandbox company** — in the developer portal, create a sandbox company
   (up to 10 per developer account) and connect to it first. The sync
   defaults to the sandbox base URL; production is used only when
   `AUDITMIND_QUICKBOOKS_USE_SANDBOX=false`.
7. **Production** — submit the app for production review in the portal
   when the sandbox flow works; production keys differ from sandbox keys.
8. Copy the client id + secret into the deployment env vars below, and
   generate a Fernet key for tokens at rest.

### Environment variables (all deployment-side, never in the repo)

| Variable | Purpose |
|---|---|
| `AUDITMIND_QUICKBOOKS_CLIENT_ID` | Intuit app client id |
| `AUDITMIND_QUICKBOOKS_CLIENT_SECRET` | Intuit app client secret |
| `AUDITMIND_QUICKBOOKS_REDIRECT_URI` | Public OAuth2 redirect URI (must match the portal exactly) |
| `AUDITMIND_QUICKBOOKS_USE_SANDBOX` | `true` (default) = sandbox base URL; `false` = production |
| `AUDITMIND_QUICKBOOKS_TOKEN_ENCRYPTION_KEY` | Fernet key for tokens at rest (generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) |

Key Vault mappings (if using Azure Key Vault):
`quickbooks-client-secret`, `quickbooks-token-encryption-key`.

## 3. MYOB connector

Same context, `HttpxMyobApiClient` plus the MYOB maps in `domain/sync.py`.

### Endpoints (MYOB Business API)

- Authorisation: `GET https://secure.myob.com/oauth2/account/authorize`
  (PKCE S256; `prompt=consent` is required for the company-file GUID
  (`businessId`) to be returned in the redirect).
- Token exchange: `POST https://secure.myob.com/oauth2/v1/authorize`
  (parameters, not a form body, not Basic auth).
- Data: `GET https://api.myob.com/accountright/{businessId}/...` —
  `/Contact/Customer`, `/Contact/Supplier`, `/Sale/Invoice` (GET-only
  combined endpoint), `/Purchase/Bill`, `/GeneralLedger/Account`,
  `/Banking/SpendMoneyTxn`, `/Banking/ReceiveMoneyTxn`,
  `/GeneralLedger/TrialBalance`. Pagination is OData `$top` / `$skip`
  (page 400); incremental filter is
  `$filter=LastModified gt datetime'...'`. Every data call sends
  `x-myobapi-key: <client_id>` and `x-myobapi-version: v2`.
- **Never called:** `GET /GeneralLedger/JournalTransaction` (journals —
  same policy as above) and any POST/PUT/DELETE. The client enforces this
  with an allowlist before any HTTP is made; a test asserts the journal
  path is refused with zero requests sent.
- **Trial balance caveat:** the `/GeneralLedger/TrialBalance` endpoint is
  documented in MYOB's API reference listings, but MYOB's full reference
  is behind a developer login and could not be read end-to-end here. If a
  company file answers 404, the sync records the trial balance as unknown
  (`balanced: null`), never as balanced — the proof says what it could not
  prove. Verify the endpoint against the live sandbox on first connect.
- **Bank-transaction scope caveat:** the scopes below are the verified
  granular scopes; if a company file answers 403 on the
  SpendMoney/ReceiveMoney endpoints, the deployment may need an additional
  banking scope — verify in the MYOB developer portal. The sync records
  that resource as failed, never silently skipped.

### Rate limits (enforced)

Source: MYOB's own API error documentation
(developer.myob.com/api/myob-business-api/api-overview/error-messages/)
and MYOB community support threads, read via search 3 Dec 2026.

| Limit | Value | Enforced as |
|---|---|---|
| Calls / second / API key | 8 | per-second tracker (8-slot semaphore); waits for the window |
| Calls / day / API key | 1,000,000 | persisted daily counter; overrun raises instead of waiting |
| Throttle signal | HTTP **403** + `RateLimitError` body ("API key has exceeded the per-second rate limit" / "...daily rate limit") — **not 429** | treated as throttled: retry up to 3× honouring `Retry-After`; a 429 is honoured the same way if MYOB ever returns one. A 403 that is NOT a rate-limit error fails immediately as an API error. |

### Scopes (granular, post-March 2025)

`sme-company-file` (required for all access), `sme-general-ledger`,
`sme-sale`, `sme-purchase`, `sme-contact`. The legacy `CompanyFile`
scope is deprecated for new API keys. Only a company-file
**administrator** can approve MYOB OAuth requests (since March 2025).

### What the user must create in the MYOB developer portal

Also returned by `GET /accounting/myob/setup`.

1. Go to **https://my.myob.com.au/** → sign in with the MYOB account that
   owns the company file → **Developer** (developer apps list,
   `my.myob.com.au/au/bd/DevAppList.aspx`) → register a new app. (Full API
   reference: **https://developer.myob.com/**.)
2. Note the **API key** — that is the client id — and the **client
   secret**. MYOB allows at most 2 active API keys at once; creating a
   third silently deactivates one (per MYOB community support), so reuse
   the app's key rather than minting extras.
3. **Redirect URI** — add the redirect URI exactly as configured in the
   deployment (`AUDITMIND_MYOB_REDIRECT_URI`, e.g.
   `https://<host>/api/bff/engagements/<engagement-id>/accounting/myob/callback`;
   `GET /accounting/myob/setup` reports the configured value).
4. **Scopes** — request exactly the five granular scopes above.
5. **Test file** — MYOB has no Intuit-style sandbox: test against a demo
   company file (AccountRight ships a sample/demo file) or a copy of a
   real file in a test environment, authorised by a company-file
   administrator. The connect flow returns the company-file GUID
   (`businessId`) in the redirect — paste it as `tenant_id` when
   completing the callback.
6. Copy the API key + secret into the deployment env vars below, and
   generate a Fernet key for tokens at rest.

### Environment variables (all deployment-side, never in the repo)

| Variable | Purpose |
|---|---|
| `AUDITMIND_MYOB_CLIENT_ID` | MYOB API key (= client id) |
| `AUDITMIND_MYOB_CLIENT_SECRET` | MYOB client secret |
| `AUDITMIND_MYOB_REDIRECT_URI` | Public OAuth2 redirect URI (must match the portal exactly) |
| `AUDITMIND_MYOB_TOKEN_ENCRYPTION_KEY` | Fernet key for tokens at rest (generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) |

Key Vault mappings (if using Azure Key Vault): `myob-client-secret`,
`myob-token-encryption-key`.

## 4. Sync behaviour (both providers)

- **Incremental:** per-resource watermarks (QuickBooks
  `MetaData.LastUpdatedTime`, MYOB `LastModified`); a sync never does a
  full re-pull. A failed import does not advance the watermark past the
  unimported rows.
- **Reconciliation proof:** per-resource provider count vs stored count,
  plus trial-balance debits = credits. An unbalanced trial balance **fails
  the proof** (`balanced: false`, imbalance carried in the proof) — the
  run is recorded, not hidden. A missing trial balance reports
  `balanced: null` (unknown), never a fabricated equality.
- **Monitoring:** after every sync the rule engine re-runs over newly
  synced data; a monitoring failure never fails the sync that already
  proved itself. Exception queue is risk-ranked with ACFE cost of waiting;
  weekly digest is capped at 25 with overflow counted.
- **Jobs:** sync every 24h, digest every 168h, created on connect;
  disconnect deletes tokens and disables the jobs (snapshots and history
  are kept — audit evidence, not credentials).
- **Tokens:** Fernet ciphertext at rest (one key per provider); refresh
  rotates the pair before returning; `invalid_grant` discards the tokens
  and marks the connection `needs_reconnect`.
- **Dedupe:** re-imports are deduped by provider id
  (`quickbooks_id` / `myob_uid` in `risk.transactions.raw_payload`).

## 5. API endpoints (all under `/v1/engagements/{engagement_id}/accounting/...`)

Engagement routes require membership + role (`CAN_READ_FINDINGS` for
reads, `CAN_AUTHOR_FINDINGS` for connect/sync/monitoring/jobs). Every
endpoint validates input, audit-logs, and is documented in OpenAPI.

| Method | Path | Description |
|---|---|---|
| `GET` | `/accounting/{provider}/connection` | Connection state (configured / connected / tenant / token health / sandbox / limits). Honest `live_sync` field. |
| `POST` | `/accounting/{provider}/connect` | Starts the OAuth2 flow (PKCE S256); returns the authorisation URL. 503 when unconfigured. |
| `POST` | `/accounting/{provider}/callback` | Completes the flow (`code` + `state` + `tenant_id`: realm id / businessId). |
| `POST` | `/accounting/{provider}/disconnect` | Deletes tokens, disables jobs, keeps history. |
| `POST` | `/accounting/{provider}/sync` | Incremental sync + monitoring pass; returns the run with its reconciliation proof. |
| `GET` | `/accounting/{provider}/sync-runs` | Sync-run history (newest first). |
| `POST` | `/accounting/{provider}/monitoring/run` | Standalone monitoring re-scan. |
| `GET` | `/accounting/{provider}/monitoring/queue` | Risk-ranked open exception queue with cost of waiting. |
| `GET` | `/accounting/{provider}/monitoring/digests` | Weekly digest history. |
| `POST` | `/accounting/{provider}/monitoring/digests` | Generates the weekly digest. |
| `GET` | `/accounting/jobs` | Scheduled-job queue with retry state (optional `?provider=`). |
| `POST` | `/accounting/jobs/run-due` | Executes the due jobs for this engagement. |
| `GET` | `/accounting/{provider}/setup` | Setup checklist: portal steps, redirect URI, scopes, limits. |

## 6. Runbook (on the user's Mac, after credentials exist)

1. `make migrate` — applies `fc100001ce01` (`accounting_sync`, 8 tables,
   FORCE RLS) and `fc100002ce01` (`scheduler.job_runs`). Verify a single
   alembic head.
2. Set the provider env vars above (+ Fernet keys); restart the API.
3. `GET /accounting/{provider}/setup` — every item should report configured.
4. In the UI, connect QuickBooks (sandbox company first) or MYOB (demo
   file, administrator account) → authorise → complete the callback with
   the `tenant_id` from the redirect.
5. **Run sync now** — first run imports contacts, accounts, invoices,
   bills, bank transactions and the trial balance; check the
   reconciliation proof reads `balanced: true` (or `balanced: null` with
   the reason, never a silent pass).
6. Open the **exception queue** — triage one item to prove the
   disposition loop.
7. **Generate this week's digest** — check the 25-item cap and overflow count.
8. Install the launchd job (section 1) and confirm the first pass appears
   in **Scheduled Jobs → Run history**.
9. Force a throttle once (e.g. run the sync repeatedly) and confirm the
   client backs off instead of hammering the provider (QuickBooks 429 +
   `Retry-After`; MYOB 403 `RateLimitError`).

## 7. Tests (all green at delivery)

- `apps/api/tests/unit/test_accounting_sync_domain.py` — mappers,
  trial-balance extraction, reconciliation (incl. unbalanced proof
  failure), per-provider trackers, `Retry-After` handling.
- `apps/api/tests/unit/test_accounting_sync_client.py` — MockTransport:
  token exchange, QuickBooks 429 + `Retry-After` backoff then success,
  429 persisting after retries, MYOB 403 `RateLimitError` backoff,
  non-rate-limit 403 not retried, JournalEntry / JournalTransaction
  never called, MYOB trial-balance 404 → unknown.
- `apps/api/tests/unit/test_accounting_sync_service.py` — sync with an
  unbalanced trial balance fails the proof; connect refuses when
  unconfigured; job retry with backoff (2 min after 1st failure) then
  terminal `FAILED` after 5 failures.
- `apps/api/tests/unit/test_scheduler_service.py` — pass records every
  outcome, a failing runner never kills the pass, retention runs only
  when due (weekly), retention failure recorded, jobs view aggregates
  readers + synthetic retention job.
- `apps/api/tests/unit/test_accounting_sync_router.py` — router wiring for
  the accounting + scheduler endpoints (membership/roles, honest states,
  unknown provider rejected, run history).

Full suite: `make check` — 923 passed, 2 skipped. `make agent-check` —
442 passed. Web `npm test` — 154 passed; `tsc --noEmit` and `next build`
green.
