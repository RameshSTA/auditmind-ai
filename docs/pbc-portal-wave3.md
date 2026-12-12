# AuditMind AI — Wave 3: PBC Client Portal with AI Prescreen

Wave 3 adds the client evidence-request (PBC) portal: structured request
lists per engagement, free client seats via magic links (no forced login),
secure upload with an AI prescreen on arrival, per-request comments,
reminder scheduling, live completeness, roll-forward templates, and accepted
uploads feeding the RAG corpus. Everything below is verified by unit tests;
the live proof that still needs a machine with Docker is listed at the end.

## What it is

The daily pain in every audit is chasing documents by email. The portal
replaces that with a dynamic request list: each item names the document
type expected, the client it is assigned to, a due date, a priority, and a
status (`requested` / `received` / `overdue` / `waived`). A client sees
only the items assigned to their own email — enforced in the service, in
the API routes, and again in the database (RLS, below). The auditor sees
the whole list, the live completeness, and a prescreen review queue.

## Client access — magic links, no forced login

- A client needs **no account, no engagement membership, and no paid seat**.
  The auditor creates a magic link (`POST .../pbc/magic-links`) for an
  assignee email; the link is `GET /portal/{token}` and lives 7 days by
  default (`AUDITMIND_PBC_MAGIC_LINK_TTL_HOURS`).
- Only the **SHA-256 hash** of the token is stored. The plaintext token is
  returned exactly once, at creation, and never logged, never stored, never
  returned again. Revocation is one call
  (`POST .../pbc/magic-links/{id}/revoke`).
- An unknown, expired, or revoked token is a single 401 message — the token
  space cannot be probed by distinguishing the cases.
- The portal resolves the link and scopes every read/write to the link's
  assignee email. A client asking for another client's request gets a 404,
  not the row. Portal requests also bind `app.pbc_token_hash` so the RLS
  policies apply to them (see below).

## AI prescreen on upload

On arrival, every upload is checked before a human opens it:

1. **Right document?** The filename and extracted text are matched against
   the expected document type (bank statement, trial balance, general
   ledger, invoice, payroll, tax return, financial statements, board
   minutes, contract, insurance).
2. **Complete?** Page markers (`Page 1 of 3`) are checked for missing
   pages; expected fields (period end, total amount, dates, account
   numbers, ABN) are searched for in the text.
3. **Extract + match.** Every extracted field is returned with the exact
   **source snippet** it came from (the DataSnipper pattern from the
   research report) — the reviewer verifies the value in one glance,
   without opening the file.

Verdicts: `match` / `wrong_document` / `incomplete` / `unreadable` /
`needs_review`. A confident `match` (confidence ≥ 0.70, the
`AUDITMIND_PBC_PRESCREEN_CONFIDENCE_THRESHOLD`) is auto-accepted **only
when the ingestion bridge is wired** — otherwise it waits in the review
queue like everything else. Low-confidence prescreens and every other
verdict go to the human review queue and are **never auto-accepted**. Every
prescreen result is written to the audit trail
(`pbc.prescreen_completed`, `pbc.prescreen_accepted` /
`pbc.prescreen_rejected`).

### Which classifier runs — stated honestly

The shipped classifier is the **deterministic heuristic**
(`pbc/infrastructure/prescreener.py`): pypdf text extraction + the pure
rules in `pbc/domain/prescreen.py`. No LLM is called, no network, no cost —
and every result says `llm_used: false` with model alias `audit-cheap`, so
a heuristic verdict is never presented as an LLM verdict. This is the
correct default here: no API keys exist in this environment and Docker is
not installed, so no live LLM call can run.

The LLM leg is the same port (`PrescreenClassifier`): set
`AUDITMIND_PBC_AGENT_GATEWAY_URL` to the agent-orchestrator gateway and
wire an LLM-backed implementation that calls the Wave 1 `audit-cheap`
alias (Haiku 5.5 / GPT-6 Luna) for classification. Until then the setup
endpoint (`GET .../pbc/setup`) reports
`prescreen_mode: "heuristic (no LLM gateway configured …)"` and the UI
shows the same. The LLM leg must keep the same contract: return a verdict,
a confidence, extracted fields **with source snippets**, and gaps — and
never auto-accept below the threshold.

## File versioning

Uploads are versioned per request: v2 replaces v1 as the current version
(`is_current`), the old row and its prescreen stay retrievable
(`GET .../uploads?include_superseded=true`, and the portal's upload list
always shows all versions). The trail is never rewritten. A waived request
accepts no uploads. Uploads are capped at 25 MB
(`AUDITMIND_MAX_UPLOAD_SIZE_BYTES`, shared setting) and to PDF /
spreadsheet / CSV / text / image.

## Accepted uploads feed the RAG corpus

Accepting a prescreen (auto or human) ingests the upload through the real
ingestion pipeline (`IngestionService.ingest_document`, wired by the
composition root in `composition/pbc_bridges.py`) — chunked, embedded,
searchable — and stores the returned `document_id` on the upload row, so
the evidence is immediately citable in Ray and in findings. Accepting
fails closed (503) when the ingestion bridge is not wired, instead of
silently skipping the feed. Staged file bytes live in blob storage under
the upload's `storage_uri` until acceptance, so a human accept from the
queue re-reads the exact bytes the client uploaded.

## Comments, reminders, completeness

- **Comments:** a per-request thread both sides can write to
  (`POST .../requests/{id}/comments`; portal: same under the token).
  Auditor comments are labelled with the auditor's name, client comments
  with the assignee's name.
- **Reminders:** creating a request auto-schedules a due-soon nudge (3 days
  before the due date, 09:00 UTC). Extra reminders can be scheduled
  (`POST .../requests/{id}/reminders`), and `POST .../reminders/run-due`
  executes the due ones. **Honest limit:** with no mail service configured
  (`AUDITMIND_PBC_REMINDER_MAIL_CONFIGURED` unset), run-due lists the due
  reminders and leaves them `scheduled` — they are never marked sent for
  mail that never went out. Wiring mail means: an SMTP or provider-API
  sender, a template per reminder kind, and setting the flag; the service
  then marks sent only after that step runs.
- **Completeness:** `GET .../pbc/completeness` (and the portal's copy) is
  live: total / received / outstanding / overdue / waived + `% complete`.
  Overdue is computed from the due date on read (a still-requested item
  past its due date *is* overdue — no job has to run to re-label it).
  Waived items count as done; overdue is a subset of outstanding.

## Roll-forward templates

`POST .../pbc/templates` saves a period's request list as a template;
`POST .../pbc/templates/{id}/roll-forward` copies it into a new period as
draft requests. Drafts carry the template's titles, document types and
priorities, with the assignee blank — the auditor sets the client for each
request before the client ever sees them.

## Email-forwarded uploads (config-driven hook)

Clients will email files anyway. The deployment's mail service forwards
attachments to `POST /v1/pbc/inbound-email` with the raw body signed by
HMAC-SHA256 (`x-pbc-signature`, key `AUDITMIND_PBC_INBOUND_EMAIL_KEY`).
What the deployment must provide:

1. A mailbox at `AUDITMIND_PBC_INBOUND_EMAIL_ADDRESS` (e.g.
   `pbc@auditmind.example`) that clients forward files to.
2. A mail service (or small forwarder) that takes the attachment, base64s
   it, and POSTs `{request_id, from_email, filename, mime_type,
   content_base64}` with the HMAC header. The `request_id` comes from the
   request list the client was sent (or the forwarder matches it by subject
   line — that matching lives in the forwarder, not in this API).
3. The HMAC key in `AUDITMIND_PBC_INBOUND_EMAIL_KEY` (Key Vault secret
   `pbc-inbound-email-key`).

Until the key is set, every delivery is rejected (401) and the setup
endpoint reports `inbound_email_configured: false`. The hook accepts only
forwards from the request's assignee — anything else is rejected, not
filed. Accepted forwards go through the same upload + prescreen path as
portal uploads (they arrive with `uploaded_via: "email"`).

## Database, RLS, and least privilege

Migration `f5a70001ce01` creates schema `pbc` with seven tables
(`requests`, `uploads`, `prescreens`, `comments`, `reminders`,
`magic_links`, `templates`), all `FORCE` RLS:

- **Member policy** (all tables): the caller is an engagement member
  (`identity.engagement_members` + `app.current_user_id`), the same
  subquery pattern as the earlier contexts.
- **Magic-link policy** (`requests`, `uploads`, `prescreens`, `comments`):
  a live, unrevoked link whose token hash matches `app.pbc_token_hash`
  and whose assignee email matches the request's assignee (joined through
  `requests` for the child tables). `magic_links` itself is readable by
  members, or by the token hash itself — that is how a portal request
  resolves its own link.
- Grants are least-privilege per table (`SELECT, INSERT, UPDATE` on
  requests/uploads/prescreens/reminders/magic_links; `SELECT, INSERT` on
  comments/templates — comments and templates are append-only).

Every `op.execute` in the migration is a single SQL statement.

## API surface

Auditor routes (membership + role; writes need Auditor / Fraud Analyst /
Compliance Manager):

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/engagements/{id}/pbc/setup` | Setup checklist (inbound email, prescreen mode, ingestion, mail) |
| `GET`/`POST` | `/v1/engagements/{id}/pbc/requests` | List / create requests |
| `GET` | `/v1/engagements/{id}/pbc/requests/{request_id}` | One request (with `effective_status`) |
| `POST` | `.../requests/{request_id}/waive` | Waive (not after receipt) |
| `GET` | `/v1/engagements/{id}/pbc/completeness` | Live completeness |
| `POST` | `.../requests/{request_id}/upload` | Multipart upload + prescreen |
| `GET` | `.../requests/{request_id}/uploads` | Versions (`?include_superseded=true`) |
| `GET` | `/v1/engagements/{id}/pbc/prescreens/review-queue` | Human review queue |
| `POST` | `.../prescreens/{id}/accept` | Human accept → ingest → request received |
| `POST` | `.../prescreens/{id}/reject` | Human reject (reason recorded) |
| `GET`/`POST` | `.../requests/{request_id}/comments` | Comment thread |
| `GET`/`POST` | `/v1/engagements/{id}/pbc/templates` | List / save a period as a template |
| `POST` | `.../templates/{id}/roll-forward` | Copy a template into a new period |
| `GET`/`POST` | `/v1/engagements/{id}/pbc/magic-links` | List / create (token returned once) |
| `POST` | `.../magic-links/{id}/revoke` | Revoke |
| `GET` | `/v1/engagements/{id}/pbc/reminders` | Scheduled reminders |
| `POST` | `.../requests/{request_id}/reminders` | Schedule a reminder |
| `POST` | `/v1/engagements/{id}/pbc/reminders/run-due` | Run due reminders |

Portal routes (magic-link token only, no login):

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/pbc/portal/{token}/requests` | The client's own items only |
| `GET` | `/v1/pbc/portal/{token}/completeness` | The client's completeness |
| `GET`/`POST` | `/v1/pbc/portal/{token}/requests/{id}/comments` | Comment thread |
| `GET` | `/v1/pbc/portal/{token}/requests/{id}/uploads` | All versions |
| `POST` | `/v1/pbc/portal/{token}/requests/{id}/upload` | Multipart upload + prescreen |

Public hook: `POST /v1/pbc/inbound-email` (HMAC `x-pbc-signature`).

## Frontend

- **Auditor view** — `/engagements/{id}/pbc`: request list builder,
  completeness dashboard, prescreen review queue (accept/reject, extracted
  fields with source snippets beside them), roll-forward, magic links,
  reminders, setup checklist.
- **Client portal view** — `/portal/{token}` (no login): the client's own
  items, upload dropzone, status, comments. The BFF routes live under
  `/api/bff/portal/{token}/...` (public, token-gated) and
  `/api/bff/engagements/{id}/pbc/...` (session-gated).
- Both in the Google AI design system of the real repo, responsive, light
  + dark.

## Live proof still needed (on the Mac — Docker is not installed here, no API keys exist)

1. Run the migration on live Postgres: `alembic upgrade head` in
   `apps/api` (new head `f5a70001ce01`); confirm the seven `pbc.*` tables
   and their RLS policies exist, and that a non-member query returns no
   rows.
2. Create a request, a magic link, and open `/portal/{token}` as a client
   with no login; upload a real bank statement and confirm the prescreen
   verdict, the extracted fields with source snippets, and the review
   queue entry; accept it and confirm the document appears in the RAG
   corpus (searchable in Ray, citable in a finding).
3. Upload a second version of the same file and confirm v1 stays
   retrievable; upload a wrong document and confirm the
   `wrong_document` flag appears immediately.
4. Confirm a second client's link cannot see the first client's items
   (404), and a revoked link is a 401.
5. Roll a period forward and confirm the new period's drafts appear with
   blank assignees.
6. Wire the mail service + inbound-email key and confirm a forwarded
   email files against the right request; wire reminder mail and confirm
   a due reminder is marked sent only after mail goes out.
7. UI click-paths: request builder, completeness dashboard, review queue
   accept/reject, roll-forward, magic-link create/revoke, client portal
   upload + comments, light + dark.
