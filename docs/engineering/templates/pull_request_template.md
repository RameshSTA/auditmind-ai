## What and why

<!-- One or two sentences. Link the issue or ADR if there is one. -->

## Checks

- [ ] `make check` (API) and `make agent-check` (agent service) pass locally; `npm run lint && npm run typecheck && npm test` pass for web changes
- [ ] New behaviour has a test; a bug fix has a test that fails without the fix
- [ ] No secrets, tokens or customer data in code, fixtures, logs or this description

## System design checklist

Tick what applies and write "n/a" for the rest. The reasoning for each line is in
`docs/engineering/SYSTEM_DESIGN_STANDARDS.md`.

- [ ] **Retries are safe**: a mutating endpoint a client may retry accepts `Idempotency-Key`; a background job is safe to run twice
- [ ] **Calls to other systems** (LLM, Xero, MYOB, Neo4j, HTTP) have a timeout, bounded retries and a circuit breaker (`shared/resilience.py`)
- [ ] **Slow work** (more than about 2 seconds) is not done inside the request
- [ ] **New query** on a large table has an index that serves it (`EXPLAIN` checked), and list endpoints are paginated
- [ ] **Multi-step writes** are one transaction, or have a defined compensation if they cannot be
- [ ] **Multi-replica safe**: no state kept in process memory that must be shared (caches, counters, locks)
- [ ] **Observable**: new failure modes log with the trace id and the important paths emit a metric
- [ ] **Migrations** are reversible, safe to run while the old version is serving, and grant the app role only what it needs
