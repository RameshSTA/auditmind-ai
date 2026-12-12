# System design standards

The 25 concepts every backend engineer is expected to know, each with the rule we follow in AuditMind AI and where the code stands today. A pull request that touches one of these areas ticks the matching line in the PR checklist (`docs/engineering/templates/pull_request_template.md`).

Status words: **In place** (built and used), **Partial** (exists, with a known limit), **Not yet** (we should build it), **Not needed** (deliberately skipped at our scale, revisit when the trigger in "Use it when" is real).

## The 25 concepts

| # | Concept | Use it when | Our standard | Status |
|---|---|---|---|---|
| 1 | Caching | Same data is read again and again | Cache only expensive or read-heavy lookups. Every cache has a TTL and a named invalidation rule. Never keep a per-process cache of data that can differ between replicas. | **In place.** `shared/cache.py` has a TTL cache with in-memory and Redis versions (`AUDITMIND_CACHE_BACKEND`), and a Redis outage is a miss, not an error. The gold-marts analytics endpoint uses it (30 seconds, per engagement). Wrap other read-heavy lookups in `get_or_set`. |
| 2 | Load balancer | Too much traffic for one server | API and web are stateless and sit behind Container Apps ingress (1 to 3 replicas in `main.bicep`). Nothing may rely on sticky sessions or in-process state. | **In place**, with the in-memory rate limiter and in-memory idempotency store as the exceptions (see 12 and 24). |
| 3 | CDN | Users are far from your server | Static web assets go through a CDN once users are outside Australia. Data stays in AU (`docs/engineering/AU_HOSTING.md`). | **Not yet.** Not needed while all users are in AU. |
| 4 | Database index | Slow queries on a big table | Every foreign key and every filter or sort column in a hot query is indexed. Check with `EXPLAIN` before merging a new query on a large table. | **In place.** Indexes are defined across models and migrations. |
| 5 | Read replicas | Too many database reads | Add one only when dashboards or reports measurably slow the primary. Then route read-only endpoints to it. | **Not needed** yet. |
| 6 | Sharding | Data too big for one database | Not before a single Postgres is the proven bottleneck. `engagement_id` is the natural shard key, so it stays on every table. | **Not needed.** |
| 7 | Consistent hashing | Spreading keys across servers | Only if we run our own cache cluster or partitioned workers. | **Not needed.** |
| 8 | Message queue | Slow work blocks requests | Work over about 2 seconds runs as a job with a status, retries with backoff, and is safe to run twice. | **In place, not yet fully used.** `shared/jobs.py` is a Postgres `SKIP LOCKED` queue (leases, backoff, dead state, dedupe key); run `scripts/run_worker.py` and set `AUDITMIND_JOB_BACKEND=queue` to move embedding jobs onto it. Ingestion and ETL runs still execute inside the request. |
| 9 | Pub / Sub | One event, many listeners | Use when more than one consumer needs the same event. Publish through a transactional outbox so an event is never lost or sent for a rolled-back change. | **In place.** `shared/outbox.py` plus migration `fd200003ce01`: `add_event` in the caller's transaction, a relay that publishes with Postgres LISTEN/NOTIFY, at-least-once, catch-up read. Verified live. The ETL and ingestion workers write `etl.run_finished` and `ingestion.document_processed` in the same transaction as their results; the worker container runs the relay. |
| 10 | Stream processing | Millions of live events | Batch Spark ETL exists (`scripts/prove_spark_etl.py`). Add streaming only for a real live feed. | **Not needed.** |
| 11 | WebSockets | Real-time updates | Prefer Server-Sent Events for one-way progress. Use WebSockets only for two-way traffic. | **In place.** SSE for pipeline run events (`ingestion/interface/router.py`, BFF passthrough). |
| 12 | Rate limiting | Too many requests from one user | Limits per IP, user and engagement. Respond 429 with `Retry-After`. The counter must live in a shared store once there is more than one replica. | **In place.** Set `AUDITMIND_RATE_LIMIT_BACKEND=redis` and `AUDITMIND_REDIS_URL` for a shared sliding window. It falls back to the in-memory limiter if Redis is down. The default stays in-memory. The API and the agent service both support it. `infra/azure/main.bicep` now declares Azure Cache for Redis (TLS only) and passes the connection strings to the apps through Key Vault secrets; it has not been compiled or deployed yet, so run `az deployment group what-if` first. |
| 13 | API gateway | One entry point for all services | The browser talks only to the Next.js BFF. The BFF talks to the API and agent service. The agent service has no public ingress. | **In place.** |
| 14 | Circuit breaker | One failing service breaks the rest | Every call to something we do not control has a timeout, bounded retries with jitter, and a circuit breaker. Retry inside the breaker. Use `shared/resilience.py`. | **Partial.** Retry plus breaker applied to Xero, MYOB and QuickBooks. The LLM path already has retries, fallbacks and cooldown through LiteLLM (`config/litellm.yaml`). The agent's calls to the API retry transient failures, and Neo4j has retry plus a breaker. |
| 15 | Replication | Server dies, data must survive | Production Postgres has high availability and point-in-time restore, with a written RPO and RTO. | **Partial.** Managed Postgres Flexible Server is used. HA and backup retention settings need to be confirmed in `main.bicep`. |
| 16 | Leader election | Pick one leader among servers | Anything that must run once across replicas (scheduler, retention) takes a Postgres advisory lock first. | **In place for the scheduler.** `scripts/run_scheduler.py` takes a Postgres advisory lock (`shared/leader_lock.py`), so a second instance skips its pass. |
| 17 | CAP theorem | Network split: consistent or available | We choose consistency for audit data. Writes go to one Postgres primary, and the audit trail is a hash chain. During a partition we reject writes instead of risking divergence. | **Decision recorded here.** |
| 18 | SQL transactions | Money and strict consistency | One request is one transaction (`get_db_session` commits or rolls back). Audit chain writes lock with `FOR UPDATE`. | **In place.** |
| 19 | NoSQL | Huge scale, flexible schema | Neo4j holds graph relationships only. Postgres stays the system of record. | **In place.** |
| 20 | Saga pattern | One transaction across many services | A workflow that spans the API and the agent service defines a compensation for each step and is driven from the outbox. | **In place.** `shared/saga.py` runs steps with reverse compensation. The upload path uses it, so a failed database write deletes the stored blob. It is in-process; a crash mid-saga needs the steps driven from jobs. |
| 21 | Object storage | Images, videos and files | Documents and generated reports live in object storage, not in database rows. | **Partial.** Local disk and an Azure Files share are used. Azure Blob is not. |
| 22 | Search index | Find any word in huge text | Semantic search with pgvector plus reranking, with keyword search for exact terms. | **In place.** `query/infrastructure/hybrid_search.py`, `retrieval/`. |
| 23 | Bloom filter | Check if a key exists, cheaply | Not needed: duplicate documents are caught by a content hash with a database lookup. | **Not needed.** |
| 24 | Idempotency key | Double payments on retry | Every mutating endpoint accepts `Idempotency-Key`. Background jobs are safe to run twice. | **Partial.** Middleware and stores added (`shared/idempotency.py`). Production must set `AUDITMIND_IDEMPOTENCY_BACKEND=postgres`. Agent service not covered yet. |
| 25 | Monitoring | Know when it breaks | Structured logs with a trace id, OpenTelemetry traces and metrics, `/healthz` and `/readyz`, dashboards, and alerts that page someone. | **Partial.** Logs, OTel, Prometheus, Grafana and probes are in place. No alert rules found in the repo. |

## How to use the new building blocks

**Calling an outside system** (`shared/resilience.py`):

```python
breaker = CircuitBreaker("myob", is_failure=lambda e: isinstance(e, MyobUnavailableError))

async def fetch() -> Page:
    return await retry_async(
        lambda: client.get_page(...),
        policy=RetryPolicy(max_attempts=3),
        retry_on=(httpx.TransportError,),
    )

page = await breaker.call(fetch)
```

Count only "the other side is down" (transport errors, 5xx) as breaker failures. A 4xx or a 429 means the other side answered. Never retry a call that is not idempotent unless it carries an idempotency key.

**Making a retry safe** (`shared/idempotency.py`): the client sends `Idempotency-Key: <unique value>` on POST, PUT, PATCH or DELETE.

| Situation | Result |
|---|---|
| First request with the key | Runs normally, response stored |
| Same key, same request | Stored response replayed, header `Idempotent-Replayed: true` |
| Same key, first still running | 409 with `Retry-After: 1` |
| Same key, different method, path, query or body | 422 |
| First attempt ended in 5xx or crashed | Key released, retry runs again |

Keys are scoped to the caller, expire after 24 hours, and requests with a body over 1 MiB skip idempotency (uploads already deduplicate by content hash).

## Production settings checklist

| Setting | Value | Why |
|---|---|---|
| `AUDITMIND_IDEMPOTENCY_BACKEND` | `postgres` | The in-memory store is per replica |
| `AUDITMIND_DB_STATEMENT_TIMEOUT_MS` | `30000` | One runaway query must not hold a connection forever. Default `0` keeps the old behaviour. Check ETL and report queries first. |
| `AUDITMIND_DB_POOL_SIZE`, `AUDITMIND_DB_MAX_OVERFLOW` | Size so that replicas times (pool plus overflow) stays under Postgres `max_connections` | Defaults are 5 and 10 per replica |
| Migration `fd200001ce01` | Applied | Creates `platform.idempotency_keys` |

## Engineering quality gates

| Gate | Where it runs | State |
|---|---|---|
| ruff (`E,F,I,UP,B,S`) | pre-commit, CI | Enforced for API and agent service. `S` (security rules) is new. |
| mypy `--strict` | pre-commit, CI | Enforced. |
| import-linter (layering and context boundaries) | pre-commit, CI | Enforced. |
| Unit and integration tests | CI | Enforced. Integration tests use real Postgres and Neo4j. |
| Web lint, typecheck, unit tests, build | CI (`ci-web.yml`) | New. Typecheck was failing (missing `CopilotMessage` type) and is fixed. |
| Dependency scan (`pip-audit`, `npm audit`) | CI | Advisory only. Triage the baseline, then make it blocking. |
| Coverage threshold | CI, `make test-unit` | `fail_under = 65` in `pyproject.toml` (unit tests measure about 69%). Raise it as coverage grows, never lower it to pass a build. |

## Burn-down list (existing findings, do not add to these)

Silenced in `pyproject.toml` so CI stays green, and to be removed from the ignore list as each is fixed. S608, S314, S110 and S112 are fixed and enforced (swallowed exceptions now log at debug level): the 11 remaining string-built SQL sites were reviewed (table names come from constant allow-lists, values are bound) and carry `# noqa: S608`; uploaded .docx XML now goes through `defusedxml`.

Open items: the web production build and the Bicep template have not been compiled here (the Docker run that would do it was not permitted). `test_telemetry` cannot be collected in the sandbox. There is no Redis exporter, so Redis is not alerted on. The cache is used by one endpoint (gold-marts), the outbox by the ETL and ingestion workers, the saga by the upload path; other paths can adopt them as needed.

Size guideline: a source file over about 600 lines is a prompt to split it. The largest today are `agent_orchestrator/main.py` (about 1,980 lines), `risk/application/services.py` (about 1,790), `web/src/lib/types.ts` (about 2,440), and several 1,000-line services and components.

## Rule engine accuracy

`docs/engineering/RULE_BENCHMARK.md` reports precision and recall for the fraud and anomaly
rules on a seeded synthetic population with planted core cases, evasion cases and hard
negatives. `tests/unit/test_rule_benchmark.py` gates regressions and pins known gaps.
Regenerate with `python scripts/run_benchmark.py`. This complements the 170-row sample
eval; it is synthetic, so treat it as a regression guard and not as proof of real-world accuracy.
