# Multimodal Parsing — Wave 7

Layout-aware ingestion for AuditMind: reading order, tables with per-cell
bounding boxes and confidence, a vision second reader for low-confidence
pages, the source snippet beside every extracted value, and a human review
queue for everything that may not auto-post. Built on Waves 1–6 (the
governed multi-model router, confidence routing, and the ingestion
pipeline); it replaces nothing that worked, it adds a layout layer in
front of extraction.

Source of truth: `~/workspace/research_notes/auditmind-more-powerful-multi-model-20261203-0000/report.md`,
Q2e (multimodal document understanding), Rankings #7.

## What it does

| Task item | Where it lives |
| --- | --- |
| Layout-aware parsing (reading order, tables, merged headers, empty cells, per-cell bounding boxes + confidence) | `apps/api/.../ingestion/infrastructure/layout_parsers.py` (`LocalLayoutParser` — native PDF text layer via pypdfium2 character boxes, scanned/image pages via Tesseract word-level OCR) |
| Handwriting flagged low-confidence, never silently accepted | `layout.py` — `HandwritingStatus`; `route_layout_value` floors any handwriting value to REVIEW |
| Charts as queryable tables where possible; axis-estimated values flagged as estimates | `LayoutCell.is_chart_estimate`; the UI labels them "estimate — not a fact" |
| Vision second reader for low-confidence pages | `infrastructure/vision_reader.py` (`GatewayVisionSecondReader`); aliases `audit-long-doc` (Gemini 3.1 Pro) then `audit-primary` (Sonnet 5.5 vision) |
| Readings compared, disagreements flagged for human review; vision labelled a second reading, never ground truth | `application/layout.py` (`compare_readings`, `compare_field_values`); `VisionReading.is_second_reading` |
| Source snippet beside every extracted value; citations carry page + bounding box, not just a chunk id | `ExtractionRecord.field_sources`; `field_sources` on the extraction response and the UI table |
| Per-field confidence routing extended to layout (≥0.95 auto-post, 0.80–0.95 review, <0.80 reject) | `route_layout_value`; handwriting and chart estimates are always REVIEW regardless of score |
| Parser vendor abstraction, config-driven | `infrastructure/vendor_parsers.py`; `layout_parser_for_backend` |
| Review queue UI | `apps/web/src/components/MultimodalPanel.tsx`, mounted in `EvidencePanel` |

## Parser backends — what enables each one

The shipped default is `local`: native PDF text layer first, Tesseract OCR
for scanned/image pages, Docling optional. It needs no key and no extra
install beyond what the repo already pins. A misconfigured vendor backend
never blocks an upload — ingestion degrades to the local parser and the
status endpoint reports the misconfiguration.

| Backend | Status in this build | To enable |
| --- | --- | --- |
| `local` | Shipped default. Works with what is already installed. | Nothing. `MULTIMODAL_PARSER_BACKEND=local` (the default). |
| `llamaparse` | Real client, implemented. **Not verified against a live call** — no key exists in this environment. | Set `AUDITMIND_LLAMAPARSE_API_KEY`, then `MULTIMODAL_PARSER_BACKEND=llamaparse`. Upload → poll → JSON result against `https://api.cloud.llamaindex.ai`. |
| `docling` | Real client, implemented, lazily imported. **Not verified against a live call** — Docling is not installed here. | `pip install docling`, then `MULTIMODAL_PARSER_BACKEND=docling`. If Docling is absent the parser raises a 503 naming the install step. |
| `landingai` | Not implemented in this build — the parser raises a `DocumentParsingError` with the exact setup. | Set `AUDITMIND_LANDINGAI_API_KEY` (LandingAI Agentic Document Extraction), then build the client against the agentic-document-analysis endpoint, which reports handwriting, checkmarks, and charts as queryable tables with per-word bounding boxes. |
| `textract` | Not implemented in this build. | Configure AWS credentials with `textract:AnalyzeDocument` permission (`AUDITMIND_AWS_ACCESS_KEY_ID` / `AUDITMIND_AWS_SECRET_ACCESS_KEY`, region `ap-southeast-2`), then build the client around AnalyzeDocument FORMS + TABLES + handwriting detection. |
| `document_ai` | Not implemented in this build. | Configure a Google Cloud service account with a Document AI processor (`AUDITMIND_DOCUMENT_AI_PROCESSOR_ID`, `AUDITMIND_GOOGLE_APPLICATION_CREDENTIALS`), then build the client around the processor's form-parser / layout-parser output. |

Settings (all env, all in `shared/settings.py`):

- `MULTIMODAL_PARSER_BACKEND` — default `local`.
- `MULTIMODAL_VISION_THRESHOLD` — default `0.80`; pages below it are routed to the vision second reader.
- `MULTIMODAL_VISION_ALIAS` — default `audit-long-doc`; fallback is `audit-primary`.
- `MULTIMODAL_VISION_ENABLED` — default `false`.
- `MULTIMODAL_VISION_GATEWAY_URL` — default empty; the gateway must expose the vision leg below.

## Vision second reader — endpoint contract (implemented in Wave 8)

The ingestion service does not call a model directly. `GatewayVisionSecondReader`
POSTs to `{MULTIMODAL_VISION_GATEWAY_URL}/v1/vision/second-read` with the
first reading's text, a base64 page image, and the router alias, and expects
`{"second_text": ..., "model_alias": ...}` back. **The endpoint now exists**
— `POST /v1/vision/second-read` was implemented in the agent orchestrator
in Wave 8 (`application/vision_service.py`, `VisionSecondReadService`),
against the Wave 1 aliases (`audit-long-doc`, fallback `audit-primary`),
with authN + engagement membership, validation, audit logging, and the
same config-driven no-fake behaviour (disabled → 503 `vision-not-configured`).
The reader forwards the caller's bearer token when one is present. **No
live call has been made** — no key exists in this environment. Until one
is made, the reader reports
`NOT_CONFIGURED` (disabled or no gateway URL) or `UNAVAILABLE` (non-200 or
unexpected payload) and the ingestion never fabricates a reading: a failed
second reading is recorded as unavailable, and the page waits in the review
queue instead.

Vision model routing uses the Wave 1 aliases: `audit-long-doc` (Gemini 3.1
Pro, the long-document / multimodal alias) first, `audit-primary` (Sonnet
5.5 vision) as the fallback second reader. AU-residency rules from Wave 1
apply unchanged — an AU-only engagement must never fall back across a
residency boundary.

## Confidence routing (layout)

- ≥0.95 — auto-post.
- 0.80–0.95 — human review.
- <0.80 — reject.
- Handwriting and chart-estimated values — human review **regardless of
  score**. A chart estimate is labelled an estimate in the UI and in
  citations; it is never cited as a fact.

## Pilot honesty — handwriting

Handwriting accuracy has no credible published audit-grade rate. **No
handwriting accuracy figure is published anywhere in AuditMind** — not in
the UI, not in this doc, not in any report. Before promising accuracy to a
client, run a pilot on the client's own worst scans and measure it there.
The UI and the parser-backend status carry exactly that sentence.

## API

All routes are under an engagement, require a signed-in user, check role +
engagement membership, and are audit-logged on resolve.

- `GET /v1/engagements/{id}/documents/{doc_id}/layout` — the layout parse (pages, blocks, tables, per-cell boxes + confidence).
- `GET /v1/engagements/{id}/documents/{doc_id}/vision-readings` — vision second readings (`is_second_reading: true`).
- `GET /v1/engagements/{id}/parse-review-queue` — pending review items.
- `POST /v1/engagements/{id}/parse-review-queue/{item_id}/resolve` — resolve one item with a human decision (`{"resolution": "..."}`; empty resolution is rejected; already-resolved items cannot be re-resolved).
- `GET /v1/engagements/{id}/parser-backends` — backend + vision configuration status (leaks no secrets).
- The extraction response (`GET .../documents/{doc_id}/extraction`) now also carries `field_sources`.

A layout-parse failure never fails the upload: it is recorded on the
layout-parse row and the plain-text parse proceeds.

## Database

Migration `f9a70001ce01` (head after Wave 6's `f8a70001ce01`) adds
`layout_parses`, `vision_readings`, `parse_review_items`, and
`extractions.field_sources` (JSONB). Vision readings are append-only;
review-item resolutions are audit-logged (`ingestion.parse_review_item_resolved`).

## What was NOT run here (live proof still needed)

Docker is not installed in this environment, so none of this ran live:

1. Run migrations on live Postgres, including `f9a70001ce01`, and re-run the full API suite — expect only the pre-existing `test_readiness_reports_ready` environmental failure to clear.
2. One live LlamaParse parse with a real `AUDITMIND_LLAMAPARSE_API_KEY` (upload → poll → result), and one live Docling parse after `pip install docling`.
3. Implement `POST /v1/vision/second-read` in the agent orchestrator, then one live vision second reading on a low-confidence page (verify the disagreement path, not just the happy path).
4. Pilot on the client's own worst scans before any handwriting accuracy promise.
5. Confirm AU-residency behaviour is unchanged for the new vision leg (no fallback across a residency boundary).
