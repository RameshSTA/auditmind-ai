# AU Hosting Readiness (Wave 3, item 6)

AuditMind AI is built to be hosted in Australia. This page is the single
place that states the region defaults, the data-residency posture, the PII
controls, and the SSO integration points — with what is verified, what is
documented-only, and what is explicitly not built yet.

## Region defaults — Sydney

| Layer | Default | Where it is set |
| --- | --- | --- |
| Azure resource group + every resource in it | `australiaeast` (Australia East / Sydney) | `infra/azure/main.bicepparam` (`param location = 'australiaeast'`); `main.bicep`'s `location` parameter defaults to the resource group location, so a group created in Sydney keeps everything in Sydney |
| Resource-group creation (bootstrap) | `australiaeast` | `infra/azure/README.md` bootstrap (`az group create --location australiaeast`) |
| AWS equivalent, if the stack is ever ported | `ap-southeast-2` (Sydney) | Not provisioned — there is no AWS template in this repo; the equivalent region is recorded here so a port does not have to re-decide it |

No Azure subscription exists in this environment, so `az deployment group
create` has never run against the template and `az bicep build` has not
been run either (no `az` CLI here) — see `infra/azure/README.md`. The
Sydney default is a configuration fact, not a verified deployment.

## Data residency

All stateful services live inside the one resource group, so inside the
one region: PostgreSQL Flexible Server, Neo4j (Container App, data on an
Azure Files share), the blob storage account, Key Vault, Log Analytics.
Nothing in the template provisions a resource outside the deployment
location. Two caveats, both documented in `infra/azure/README.md`:

- **Postgres firewall** currently allows Azure services (0.0.0.0 rule).
  Replace with VNet integration / a private endpoint before this holds
  production data.
- **Neo4j** runs as a single-replica Container App — a dev-scale topology,
  not a highly available one. Azure has no managed Neo4j service.

## PII redaction before any LLM call

Verified, not assumed. Every model call in the agent orchestrator passes
through `GuardedLlmClient` (`services/agent-orchestrator/src/
agent_orchestrator/application/guarded_llm_client.py`), which screens for
prompt injection and redacts PII with `nodes.redact_pii` **before** the
provider is contacted; `strictness="strict"` (a per-engagement AI setting)
blocks the call instead of redacting-and-continuing. The client is wrapped
at all four construction sites in `interface/dependencies.py`
(orchestrator, judge, standing-eval answerer, Ray router), and the wiring
is proven by unit tests that assert the inner (provider) client never
receives the raw token (`test_wave2_safety.py`,
`test_guarded_client_redacts_pii_before_forwarding`).

Patterns covered (scan and redaction use the same regexes, so they cannot
drift apart):

| Pattern | Shape matched | Placeholder |
| --- | --- | --- |
| Email | standard address | `[email redacted]` |
| AU mobile / intl phone | `04…` mobile, `+` country code | `[phone redacted]` |
| SSN-like | `123-45-6789` | `[ssn redacted]` |
| TFN (Wave 3) | grouped 3-3-3 only, e.g. `123 456 782` | `[tfn redacted]` |
| BSB (Wave 3) | dashed 3-3, e.g. `062-001` | `[bsb redacted]` |
| Card | 13–19 digit run that passes Luhn | `[card redacted]` |

Ordering matters and is tested: phones are redacted before TFNs (a grouped
phone number contains a TFN-shaped group), TFNs before BSBs (a dashed TFN
contains a BSB-shaped substring), so one token is never redacted twice
under two labels.

**Coverage (audit wave, 2026-12-03):** a bare 9-digit TFN is now covered when it
passes the ATO weighted checksum (weights 1, 4, 3, 7, 5, 8, 6, 9, 10; sum mod 11
== 0), and a Medicare number is covered in its 10-digit, 11-digit (with IRN) and
grouped 4-5-1 forms when it passes the Services Australia check (weights 1, 3, 7, 9,
1, 3, 7, 9 over the first 8 digits, mod 10 == 9th digit; first digit 2–6; issue
number ≥ 1). An 11-digit run that passes the ABN checksum is treated as an ABN and
left alone. The residual trade-off is the checksum itself: about one in eleven
random 9-digit runs (one in ten Medicare-shaped runs) passes by chance and is
redacted — the same rate the Luhn gate already accepts for card numbers.

**Known gaps — do not rely on the scan alone:**

- A bare 9-digit TFN that *fails* the ATO checksum is not redacted: it is
  indistinguishable from an invoice or reference number.
- A Medicare number whose check digit fails, or an 8-digit pre-1990s TFN, is
  not covered.
- The scan is a deterministic pattern set, not a classifier: it cannot see
  PII that is not in one of these shapes.

For engagements where TFN/Medicare numbers may appear in documents, use
**strict mode** (`guardrail_strictness: "strict"` in the per-engagement AI
config): any detected PII blocks the call instead of redacting-and-
continuing, and the block is recorded as a guardrail decision.

## SSO hooks — Entra ID / OIDC

What exists today (real, not a stub):

- **API token validation**: the API validates Entra ID (Azure AD) JWTs
  in `apps/api/src/auditmind_api/shared/auth.py` — signature against
  Entra's published JWKS (`JWKSClient`, 1-hour cache with a refresh-on-
  unknown-key retry), issuer, audience, and expiry with clock-skew leeway
  (`jwt_leeway_seconds`, default 30s). Settings:
  `AUDITMIND_ENTRA_TENANT_ID`, `AUDITMIND_ENTRA_CLIENT_ID` (the expected
  audience — this API's app registration), `AUDITMIND_ENTRA_ISSUER`
  (e.g. `https://login.microsoftonline.com/{tenant}/v2.0`),
  `AUDITMIND_ENTRA_JWKS_URI`.
- **Coarse roles from the token, fine scope from the database**: only role
  claims are trusted from the JWT; engagement membership is always
  re-checked against `identity.engagement_members` on every request, so a
  revoked membership takes effect immediately.
- **User provisioning on first sign-in**: a validated token's Entra object
  id (`entra_object_id`) is matched to `identity.users`; unknown users are
  created on first use (local signup is a separate, dev-only path).

What does **not** exist — do not promise it to a customer:

- **No OIDC authorization-code flow in the web app.** The login page's
  "Continue with Google" / "Continue with Microsoft" buttons are disabled
  with an honest note: no OAuth client is registered for the web app and
  no authorization-code exchange is implemented. The API accepts bearer
  tokens issued by Entra; the web app does not yet obtain them.
- **No SCIM / directory sync.** Group-to-role mapping is manual
  (membership rows), not synced from Entra groups.
- **No multi-tenant IdP configuration.** The settings above point at one
  Entra tenant (this platform's own). Per-customer tenants would need a
  per-tenant issuer/JWKS configuration, which is a design decision, not a
  config change.

To onboard a customer on SSO: register an app in the customer's Entra
tenant (or invite their users as guests in this tenant), set the four
settings above to that tenant, and confirm the web login flow is built
before promising it — the API side is ready, the browser side is not.

## Retention

Audit-trail retention is a persisted per-engagement setting, default **7
years**, configurable 1–10 years (Compliance Manager / CAE only) via
`PUT /v1/engagements/{id}/audit-trail/retention`, and enforced by
`scripts/retention_enforce.py` (dry-run by default; `--apply` deletes
expired events under a dedicated maintenance role and writes a
`audit.retention_truncated` marker so chain verification still passes).
Documents, chunks and embeddings have no retention enforcement yet.

## Data Processing Addendum

`docs/engineering/DPA_TEMPLATE.md` is the DPA template to attach to a
customer agreement. It is a template, not legal advice, and it must be
reviewed by counsel before use.
