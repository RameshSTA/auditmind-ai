# Governance gaps — verified status (Phase 7, 3 Dec 2026)

This file is the honest record of what governance the codebase actually
enforces, what was closed in Phase 7, and what is still open. Every claim
below was checked against the code or a migration on 3 Dec 2026; nothing
here is asserted from memory. Re-verify before relying on it for an audit.

## Closed / verified present

| Control | Status | Evidence |
| --- | --- | --- |
| Row-level security, engagement-scoped tables | Present. 33 `CREATE POLICY` statements across the API and orchestrator migrations; new tables in Phase 7 all carry the standard member policy (`etl.pipeline_definitions`, `etl.pipeline_runs`, `etl.lineage_edges`, `risk.experiments`, `risk.model_endpoints`, `agent.run_steps`) or the global-governance policy (`agent.kill_switch_events`, same precedent as `agent.prompt_versions`). | `apps/api/migrations/versions/d3a7000a*`, `d3a7000b*`; `services/agent-orchestrator/migrations/versions/d3a70006de06*` |
| Report approval, four-eyes | Present. Only a `draft` can be decided; the reviewer cannot be the report's author (`review_report` in `reporting/application/services.py`). | Unit-tested in `test_reporting_service.py`. |
| Finding disposition, four-eyes | **Closed in Phase 7.** Previously a finding's author could confirm their own draft (only draft-only was enforced). `_disposition_finding` now rejects `reviewed_by == created_by` for both confirm and reject, the same rule as report approval. | `reporting/application/services.py`; test `test_confirm_finding_rejects_its_own_author_four_eyes`; smoke test updated to a distinct reviewer. |
| Finding/report draft-only decisions | Present. A decided finding/report is terminal; correcting it means a new finding/report version. | `reporting/application/services.py`. |
| HITL interrupts | Present. Report generation runs only after human approval; approve/reject/edit with a required reason for reject/edit; reviewer + reason persisted on `agent.hitl_interrupts`. | Orchestrator `main.py` + `test_agent_runs_endpoints.py`. |
| Kill-switch | **Closed in Phase 7.** Admin-only `GET/POST /v1/admin/kill-switch`; engaging halts new agent runs, resumes, Ray turns, and every LLM call through the metered client. Changes are append-only rows in `agent.kill_switch_events` (actor + reason + timestamp) — that table is the audit trail. | `services/agent-orchestrator/.../main.py`, `application/orchestrator.py`, `application/metered_llm_client.py`; tests in `test_phase7_agentic.py`. |
| Access reviews | Present. `POST /v1/engagements/{id}/members/access-review` records one append-only `identity.access_reviewed` audit event per reviewed member; Compliance Manager / CAE only; UI in `GovernancePanel`. | Identity router + `apps/web/.../members/access-review/route.ts`. |
| Catalog ownership / tags | Present. `catalog.dataset_metadata` holds owner, description, tags per dataset per engagement; PATCH endpoint + CatalogPanel UI. No per-dataset *permissions* (read access is engagement membership, not dataset-level ACLs) — see open gaps. | `catalog/` context. |
| PII redaction, Ray | Present. `ray_chat_service` scans outbound content for PII and redacts before forwarding; the redaction is noted on the persisted message. | `application/ray_chat_service.py`, `application/nodes.py` (`redact_pii`, `scan_for_pii`). |
| Guardrails before LLM calls | Present. The graph enters through `guardrail_in` (`START → guardrail_in`) and exits through `guardrail_out`; PII/injection screening runs on the way in and out, and a violation hard-stops the run (`HALTED`). The Playground scores signals through the combiner (no LLM); Ray turns pass the same guardrail service. | `application/graph.py`, `application/guardrail_service.py`. |
| Prompt versioning | Present. Exactly one `ACTIVE` version per role (partial unique index); promote/rollback endpoints; nodes resolve the active version, falling back to hardcoded prompts. | `agent.prompt_versions`, `application/prompt_service.py`. |
| Audit trail | Present. Append-only `audit_trail.events`; every mutation in the API contexts records one. | `shared/audit_recorder.py`. |
| Lineage completeness | Improved in Phase 7. Catalog lineage now includes ETL-produced edges (`etl.lineage_edges`, summed per source → target) alongside document → chunk → embedding/finding and transaction → anomaly edges. | `catalog/infrastructure/repository.py`, `etl/` context. |

## Still open — do not claim these exist

1. **PII redaction at ingestion: absent.** Documents are parsed, chunked, and
   embedded verbatim; no PII scan runs on upload. Redaction today happens
   only when Ray forwards content. Evidence text, chunks, and embeddings
   can therefore contain PII. Fix: run `scan_for_pii`/`redact_pii` (the
   orchestrator's functions, or an API-side equivalent) in the ingestion
   pipeline and record what was redacted — do not claim ingestion is
   PII-clean until then.
2. **Dataset-level permissions: absent.** Catalog datasets have owners and
   tags, but read/write access is engagement membership only. A dataset marked
   restricted is still readable by every engagement member. Fix: a
   per-dataset ACL table + enforcement in the catalog source (and a UI
   affordance) before promising Unity Catalog-style permissions.
3. **Kill-switch force-kill (Wave B — closed).** Engaging the switch now
   force-kills every graph execution mid-flight in the process: the driving
   task is cancelled via the process-wide in-flight registry
   (`application/in_flight_runs.py`), the run is persisted as `killed`
   through the conditional status transition (the race arbiter — a run that
   finished first reports `already_terminal`), its partial step trace is
   preserved with a halted `kill_switch` step, and the kill is reported
   into the audit trail as `agent.run_killed`. A per-run kill endpoint
   (`POST .../agent-runs/{run_id}/kill`) does the same for one run.
   Documented in `AGENTIC_AI.md`.
4. **RLS integration tests for the Phase 7 tables: not written.** The
   policies exist in the migrations, but the `test_*_rls.py` integration
   suites (which need a live Postgres) have no cases for `etl.*`,
   `risk.experiments`, `risk.model_endpoints`, `agent.run_steps`, or
   `agent.kill_switch_events`. They must be added when a database is
   available; the unit suites cannot prove RLS.
5. **Lineage is Postgres-side only.** Neo4j entity-resolution edges
   (vendor → vendor via shared entities) appear in the dashboard vendor
   network but not in the catalog lineage graph. The graph also has no
   column-level lineage (a gold mart column cannot be traced to its bronze
   source column).
6. **No data-retention enforcement beyond pipeline-run retention and the
   audit trail.** There is no retention/expiry policy for documents, chunks,
   or embeddings, and no deletion workflow for an engagement's data. Audit
   events are the exception: `scripts/retention_enforce.py` enforces the
   per-engagement retention setting with a hash-chain truncation marker
   (audit wave, 2026-12-03).
7. **Secrets rotation is not automated.** Key Vault holds the secrets
   (Phase 6), but rotation is manual; there is no rotation schedule or
   alerting on secret age.
