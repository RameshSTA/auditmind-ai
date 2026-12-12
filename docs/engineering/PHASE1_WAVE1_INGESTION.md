# Phase 1, Wave 1 — Ingestion hardening + Xero/MYOB/CSV ingestion (AP / vendor payments)

Date: 3 Dec 2026. Scope: items 1 and 9 of the Phase 1 roadmap (powerful-product
plan, §5.2). Goal: make the existing ingestion components provably correct on
ONE engagement type — AP / vendor payments.

## 1. Ingestion hardening

### 1.1 Two-path PDF precedence (documented, tested)

1. **Native-PDF text layer first** — `PyPdfParser` extracts the embedded text
   (`ingestion/infrastructure/parsers.py`, unchanged behaviour).
2. **Scan / image-only PDF** — pages are rendered (pypdfium2) and OCR'd via
   the injected `OcrTextExtractor` (Tesseract).
3. **Missing OCR backend** — a loud `OcrUnavailableError` (HTTP 422,
   `ocr-unavailable`), never a silently empty document. Verified: the
   `tesseract` binary is **not installed in this environment**, so the
   default router raises `OcrUnavailableError` on an image-only PDF here;
   in the Docker image (which installs `tesseract-ocr`) the same input runs
   OCR and fails only if no text is found on any page.

Tests: `tests/unit/test_parsers.py::TestPdfOcrPrecedence` (native text never
touches OCR; OCR fallback is used for image-only PDFs; loud failure without a
backend).

### 1.2 Per-field confidence routing

`ingestion/application/extraction.py` — deterministic regex/layout extraction
(no LLM): vendor, invoice number, date, total, subtotal, tax/surcharge, line
items. Each field carries a confidence and its evidence (the matched label /
line), so a reviewer can re-perform the extraction by hand.

Routing thresholds (the plan's cutoffs): **≥ 0.95 auto-post, 0.80–0.95
review, < 0.80 (or a missing required field) reject**. The document-level
routing is the *worst* routing among the required fields (vendor, invoice
number, invoice date, total) — one uncertain field holds the whole document
for review. Line items are not required fields: some invoices (the sample
Meridian pair) list services with no per-line amounts.

One honest consequence: the vendor comes from a first-line layout heuristic
at 0.90, so a real invoice routes to **review** until the vendor is matched
against master data (which lifts it). That is the safe direction, and it is
why the vendor-master check exists.

The routing decision is recorded on the persisted `ExtractionRecord`
(`ingestion.extractions`, one row per document, upserted on re-run) — never
just returned in memory.

### 1.3 Arithmetic reconciliation (deterministic validation lattice)

`reconcile_invoice()` runs five checks; a check that cannot run is recorded
as **skipped**, never as a pass:

| Check | What it proves |
|---|---|
| `line_sum` | Line items sum to the subtotal (or the total when no subtotal) |
| `tax` | Tax/surcharge = rate × base, where a rate and a base are present |
| `subtotal_plus_tax` | Subtotal + tax = total (or subtotal = total when no tax line) |
| `vendor_master` | Vendor is in the engagement's master data (skipped when none supplied) |
| `invoice_date` | Invoice date is not in the future |

A reconciliation **failure blocks the document from `verified` status**:
`verified` is true only when routing is `auto_post` AND every applicable
check passes. The failure details are recorded on the extraction record; the
document itself still parses and chunks (the evidence is never lost, only
gated).

Wiring: `IngestionService` runs extraction after a successful parse when the
text is invoice-like (`is_invoice_text`), and persists the record through
`PostgresExtractionRepository`. No vendor master data is wired at the service
layer yet, so the vendor check is recorded as skipped there; the EEA harness
passes the manifest's vendor list explicitly. Read endpoint:
`GET /v1/engagements/{id}/documents/{doc_id}/extraction` (member-gated,
`CAN_READ_FINDINGS`).

### 1.4 SHA-256 dedupe — verified, not re-implemented

Dedupe already existed (hash check before parse/store, plus the
`uq_documents_engagement_sha256` unique constraint closing the race). It is
covered by `tests/unit/test_ingestion_service.py::
test_ingest_document_returns_existing_document_on_exact_duplicate` (same
engagement returns the original; a different engagement is a distinct
document). Nothing was re-implemented.

### 1.5 EEA — measured, honestly

**EEA (end-to-end extraction accuracy)** = share of labelled documents where
*every* labelled required field is extracted exactly correctly AND every
applicable reconciliation check passes.

- Labels: `sample-data/extraction-labels.json` — created by the contributor
  from the sample set itself on 3 Dec 2026 (stated in the file's `_note`
  field); they were **not** supplied with the sample data.
- Measurement: `scripts/measure_eea.py` (run: `python scripts/measure_eea.py`
  from the repo root) and `tests/unit/test_extraction_eea.py`, which
  re-measures on every run.
- **Measured result: invoice EEA 100% (3/3 exact); every labelled field
  100%** (vendor, invoice number, invoice date, total, subtotal, tax, line
  items — 3/3 each). The Meridian pair reconciles (6.5% × $2,180.00 =
  $141.70; subtotal + tax = total); the Acme invoice reconciles
  ($4,200 + $600 + $200 = $5,000).
- **Honest limit: the sample is 3 labelled invoices.** The plan's ≥ 98% EEA
  target is specified against a 200-document held-out set, which does not
  exist yet — 100% on 3 documents is the measured fact, not a general
  accuracy claim. Other sample document types (memos, policies, contracts,
  emails) carry no invoice fields, so EEA is not applicable to them
  (reported as n/a, not 0). A second EEA test proves the metric is strict:
  with Acme removed from the vendor master, the Acme invoice fails vendor
  reconciliation and EEA drops to 2/3.

## 2. Xero + MYOB + CSV/Excel ingestion

### 2.1 CSV/Excel — the working path

`POST /v1/engagements/{id}/transactions/import-file` (multipart; engagement-
member gated, `CAN_AUTHOR_FINDINGS`, audit-logged as
`risk.transaction_file_imported`, OpenAPI documented via its docstring).

- Required columns: `vendor`, `invoice_no`, `date`, `amount`,
  `bank_account` (case-insensitive, common aliases accepted). Optional:
  `currency` (default `USD`), `description`. Legacy `.xls` is refused
  with a clear message (convert to `.xlsx` first).
- Rows map onto the existing `Transaction` model and import through the
  **same** `RiskService.import_transactions` path as the JSON endpoint — same
  data-quality checks, same persisted DQ report.
- **Per-row rejection, not whole-batch rejection:** a bad row is reported
  with its 1-based row number and reason; the valid rows still import.
- **Dedupe against existing rows:** a row whose (vendor, invoice number,
  amount, date) already exists in the engagement is rejected as a duplicate,
  so re-importing the same export is a no-op for rows already present.
  Within-batch duplicates are still imported (the DQ check warns, and the
  duplicate-payment rule is meant to see them).
- Response: `{filename, total_rows, imported_count, rejected_rows:
  [{row_number, reason}]}`.

UI: BFF route `POST /api/bff/engagements/{id}/transactions/import-file`
forwards the multipart upload, and the Risk & Anomalies tab's Transactions
section has an "Import transactions from file (CSV or Excel)" card next to
the JSON paste, showing the import summary and a rejected-rows table. The
section lede now states CSV/Excel is the working path and Xero/MYOB live
sync is not wired yet.

### 2.2 Xero + MYOB — implemented, NOT live-synced

**Live sync is NOT wired.** No Xero/MYOB OAuth credentials exist in this
repo, no sandbox account is available here, and no access token is persisted
anywhere in the codebase. What is implemented, for real:

| Piece | Xero | MYOB |
|---|---|---|
| Authorise URL | `https://login.xero.com/identity/connect/authorize` | `https://secure.myob.com/oauth2/account/authorize` (`prompt=consent` — required to get `businessId` back) |
| Token exchange | `POST https://identity.xero.com/connect/token` (Basic auth) | `POST https://secure.myob.com/oauth2/v1/authorize` |
| Data endpoint | `GET https://api.xero.com/api.xro/2.0/Invoices` (`where=Type=="ACCPAY"`, `xero-tenant-id` header; tenants via `GET https://api.xero.com/connections`) | `GET https://api.myob.com/accountright/{businessId}/Purchase/Bill[/Item\|/Service]` (`x-myobapi-key` + `x-myobapi-version: v2` headers) |
| Scopes | `offline_access openid profile email accounting.transactions.read accounting.contacts.read` | `sme-company-file sme-purchase sme-contact` (granular post-March-2025 scopes; legacy `CompanyFile` is deprecated) |
| Payload mapping | `invoices_to_transaction_records` (handles Xero `/Date(ms)/` dates; skips non-ACCPAY / dateless / total-less invoices) | `bills_to_transaction_records` (prefers `SupplierInvoiceNumber`; `TotalAmount`; currency defaults to `AUD` — MYOB bills carry no per-bill currency) |

API surface verified against the providers' public docs on 3 Dec 2026
(Xero via the xero-python SDK docs; MYOB via developer.myob.com /
apisupport.myob.com, including the March 2025 scope change and the Sep 2026
endpoint changes).

- **Config-gated:** all three settings (`AUDITMIND_<PROVIDER>_CLIENT_ID`,
  `_CLIENT_SECRET`, `_REDIRECT_URI`) must be set; otherwise the connector
  refuses with `ConnectorNotConfiguredError` (HTTP 503) naming the missing
  env vars. Secrets are in `VAULT_SECRET_MAPPING` for Key Vault.
- **Connect flow:** `POST .../integrations/{xero|myob}/connect` returns the
  real authorisation URL + a `state` value; `POST .../integrations/{provider}/
  callback` exchanges the code against the real token endpoint — then
  **discards the tokens** and returns only `{status: "token_exchanged",
  token_persisted: false}`. The exchange is real (a bad code fails loudly,
  502), which proves the flow up to the storage step that is still missing.
- **Sync:** `POST .../integrations/{provider}/sync` always refuses in this
  phase — 503 when unconfigured, 409 (`ConnectorNotConnectedError`) when
  configured but no token is stored.
- **Status:** `GET .../integrations/accounting` reports `configured` and
  `live_sync: "not_wired"` per provider, plus the working CSV/Excel path.
- **Honest gap:** `state` is issued by connect but accepted unverified by
  callback — verification needs a short-lived store, which does not exist
  yet (a follow-up, alongside token persistence + refresh and
  tenant/company-file selection persistence).

## 3. What was NOT verified live

- **No live database:** Docker is not installed here, so the new Alembic
  migration (`7f3a1c9e2b84`, `ingestion.extractions`) has **not** been applied
  to a real Postgres, the RLS policy on the new table has not been exercised
  against a live database, and no integration test was run. The migration
  follows the existing ingestion migration's pattern exactly (same grants /
  membership-check RLS), and `alembic heads` confirms it is the single head.
  Integration tests are the existing suite's live-DB gate and were not run
  for this reason.
- **No live Xero/MYOB calls:** no credentials, no sandbox account. The
  token exchange and data calls are implemented against the documented
  endpoints and tested only through httpx `MockTransport`.
- **No live OCR run:** the `tesseract` binary is absent in this environment,
  so the scan path was verified through a fake OCR extractor and through the
  loud-failure path, not through a real Tesseract run.
- **No live LLM / Neo4j:** untouched by this wave; nothing here depends on
  them.
- **EEA sample size is 3 documents** (see §1.5).

## 4. Verification (this wave)

- `make check` (ruff + import-linter + mypy `--strict` + API unit tests):
  green — **412 API unit tests passed, 2 skipped** (was 347 at HEAD).
- `make agent-check`: green — **219 agent-orchestrator unit tests passed**
  (untouched by this wave; count unchanged from HEAD).
- Web (touched: RiskPanel + BFF route + types): `npm test` 69 passed,
  `npx tsc --noEmit` clean, `npm run build` green.
- `python scripts/measure_eea.py`: invoice EEA 100% (3/3), all fields 100%.

## 5. Files changed

| File | Change |
|---|---|
| `apps/api/src/auditmind_api/ingestion/application/extraction.py` | NEW — invoice field extraction, confidence routing, reconciliation lattice, record builder |
| `apps/api/src/auditmind_api/ingestion/domain/entities.py` | `ExtractionRouting`, `ExtractionRecord` |
| `apps/api/src/auditmind_api/ingestion/domain/ports.py` | `ExtractionRepository` port |
| `apps/api/src/auditmind_api/ingestion/application/services.py` | Runs extraction on invoice uploads; `get_extraction` |
| `apps/api/src/auditmind_api/ingestion/infrastructure/models.py` | `ExtractionModel` (`ingestion.extractions`, JSONB) |
| `apps/api/src/auditmind_api/ingestion/infrastructure/repository.py` | `PostgresExtractionRepository` (upsert by document) |
| `apps/api/migrations/versions/7f3a1c9e2b84_ingestion_extractions.py` | NEW migration (RLS + grants) |
| `apps/api/src/auditmind_api/ingestion/interface/router.py` | `GET .../documents/{id}/extraction`; Xero/MYOB integration endpoints |
| `apps/api/src/auditmind_api/ingestion/interface/dependencies.py` | Wires extraction repo + Xero/MYOB connectors |
| `apps/api/src/auditmind_api/ingestion/application/exceptions.py` | `ConnectorNotConfiguredError` (503), `ConnectorNotConnectedError` (409), `ConnectorError` (502) |
| `apps/api/src/auditmind_api/ingestion/infrastructure/connectors/__init__.py` | NEW — connector config + honest-status doc |
| `apps/api/src/auditmind_api/ingestion/infrastructure/connectors/xero.py` | NEW — Xero client + invoice mapper |
| `apps/api/src/auditmind_api/ingestion/infrastructure/connectors/myob.py` | NEW — MYOB client + bill mapper |
| `apps/api/src/auditmind_api/risk/application/file_import.py` | NEW — CSV/XLSX parsing, column validation, per-row rejection |
| `apps/api/src/auditmind_api/risk/application/services.py` | `import_transaction_file` (parse → DQ → dedupe → import → audit-log) |
| `apps/api/src/auditmind_api/risk/application/exceptions.py` | `TransactionFileImportError` |
| `apps/api/src/auditmind_api/risk/interface/router.py` | `POST .../transactions/import-file` |
| `apps/api/src/auditmind_api/shared/settings.py` | Xero/MYOB settings + Key Vault mapping |
| `apps/api/pyproject.toml` | `openpyxl` dependency; mypy override for it |
| `sample-data/extraction-labels.json` | NEW — ground-truth labels (created from the sample set) |
| `scripts/measure_eea.py` | NEW — EEA measurement script |
| `apps/api/tests/unit/test_extraction.py` | NEW — 24 tests |
| `apps/api/tests/unit/test_extraction_eea.py` | NEW — EEA measurement pinned |
| `apps/api/tests/unit/test_ingestion_service.py` | Extraction-recording tests |
| `apps/api/tests/unit/test_parsers.py` | OCR precedence / loud-failure tests |
| `apps/api/tests/unit/test_transaction_file_import.py` | NEW — CSV/XLSX parse + service tests |
| `apps/api/tests/unit/test_transaction_file_import_router.py` | NEW — import-file route wiring |
| `apps/api/tests/unit/test_accounting_connectors.py` | NEW — Xero/MYOB clients + mappers |
| `apps/api/tests/unit/test_accounting_connectors_router.py` | NEW — integration route wiring |
| `apps/web/src/app/api/bff/engagements/[engagementId]/transactions/import-file/route.ts` | NEW BFF route |
| `apps/web/src/components/RiskPanel.tsx` | CSV/Excel upload card + updated lede |
| `apps/web/src/lib/types.ts` | `TransactionFileImportResult` types |
| `README.md` | Test counts updated |
