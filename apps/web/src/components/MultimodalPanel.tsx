"use client";

/**
 * Multimodal parsing panel (Wave 7) — the layout-aware ingestion surface.
 *
 * For a selected document: per-page layout (tables rendered as tables,
 * bounding boxes on hover over a page schematic), per-field confidence
 * with the source snippet beside every extracted value, vision
 * second-reader results and disagreements, and the engagement-wide human
 * review queue (low confidence, handwriting, chart estimates, vision
 * disagreements) with one-click resolve. The parser-backend section
 * reports which backends are configured and what each missing one needs.
 *
 * Honesty labels carried throughout: a vision reading is a *second
 * reading, never ground truth*; a chart value is an *estimate, never a
 * fact*; handwriting has no published accuracy figure — the panel says a
 * pilot on the client's own worst scans is required before promising
 * accuracy.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import type {
  DocumentExtraction,
  DocumentLayout,
  DocumentSummary,
  LayoutPage,
  LayoutTable,
  ParseReviewItem,
  ParserBackends,
  VisionReading,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { ImageDocumentViewer } from "@/components/ImageDocumentViewer";

function formatConfidence(confidence: number): string {
  return `${Math.round(confidence * 100)}%`;
}

function reasonLabel(reason: string): string {
  switch (reason) {
    case "low_confidence":
      return "Low confidence";
    case "handwriting":
      return "Handwriting";
    case "chart_estimate":
      return "Chart estimate";
    case "vision_disagreement":
      return "Vision disagreement";
    default:
      return reason;
  }
}

export function PageLayoutView({ page }: { page: LayoutPage }) {
  const [hovered, setHovered] = useState<number | null>(null);
  return (
    <div>
      <h4>
        Page {page.page_number} — {page.source} — mean confidence{" "}
        {formatConfidence(page.mean_confidence)}
        {page.handwriting !== "none" && page.handwriting !== "unsupported"
          ? ` — handwriting: ${page.handwriting}`
          : ""}
        {page.handwriting === "unsupported"
          ? " — handwriting not checked by this parser"
          : ""}
      </h4>
      <div
        className="page-schematic"
        aria-label={`Page ${page.page_number} layout — hover a box to see its text`}
        style={{
          position: "relative",
          width: "100%",
          maxWidth: 420,
          aspectRatio: "1 / 1.414",
          border: "1px solid var(--hatch-widget-border)",
          background: "var(--hatch-widget-surface-muted)",
        }}
      >
        {page.blocks.map((block, index) => (
          <div
            key={index}
            onMouseEnter={() => setHovered(index)}
            onMouseLeave={() => setHovered(null)}
            title={`${block.text} (${formatConfidence(block.confidence)})`}
            style={{
              position: "absolute",
              left: `${block.bbox.x0 * 100}%`,
              top: `${block.bbox.y0 * 100}%`,
              width: `${Math.max((block.bbox.x1 - block.bbox.x0) * 100, 1)}%`,
              height: `${Math.max((block.bbox.y1 - block.bbox.y0) * 100, 0.8)}%`,
              border:
                hovered === index
                  ? "2px solid var(--hatch-widget-accent)"
                  : "1px solid var(--hatch-widget-border)",
              background:
                block.kind === "table"
                  ? "color-mix(in srgb, var(--hatch-widget-accent) 12%, transparent)"
                  : "transparent",
            }}
          />
        ))}
      </div>
      {hovered !== null && page.blocks[hovered] ? (
        <p className="muted">
          {page.blocks[hovered].kind} — “{page.blocks[hovered].text}” —{" "}
          {formatConfidence(page.blocks[hovered].confidence)} — page{" "}
          {page.blocks[hovered].bbox.page_number},{" "}
          {page.blocks[hovered].bbox.x0.toFixed(2)},{" "}
          {page.blocks[hovered].bbox.y0.toFixed(2)}–
          {page.blocks[hovered].bbox.x1.toFixed(2)},{" "}
          {page.blocks[hovered].bbox.y1.toFixed(2)}
        </p>
      ) : (
        <p className="muted">Hover a box to see the text it covers and its confidence.</p>
      )}
      {page.tables.map((table, tableIndex) => (
        <LayoutTableView key={tableIndex} table={table} tableIndex={tableIndex} />
      ))}
    </div>
  );
}

export function LayoutTableView({
  table,
  tableIndex,
}: {
  table: LayoutTable;
  tableIndex: number;
}) {
  return (
    <div className="mt-4">
      <h5>
        Table {tableIndex + 1} — confidence {formatConfidence(table.confidence)}
      </h5>
      <table className="data" aria-label={`Table ${tableIndex + 1}`}>
        <tbody>
          {table.rows.map((row, rowIndex) => (
            <tr key={rowIndex}>
              {row.map((cell) => (
                <td
                  key={cell.col}
                  title={
                    cell.is_empty
                      ? "Empty cell — blank in the source, scored 0%"
                      : `Page ${cell.bbox.page_number}, ` +
                        `${cell.bbox.x0.toFixed(2)}, ${cell.bbox.y0.toFixed(2)}–` +
                        `${cell.bbox.x1.toFixed(2)}, ${cell.bbox.y1.toFixed(2)} — ` +
                        `${formatConfidence(cell.confidence)}`
                  }
                >
                  {cell.is_merged_header ? <strong>{cell.text}</strong> : cell.text || "—"}
                  {cell.is_chart_estimate ? " (estimate — not a fact)" : ""}
                  {cell.is_empty ? " (empty)" : ""}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ExtractionFieldsView({
  extraction,
}: {
  extraction: DocumentExtraction;
}) {
  const fields = Object.entries(extraction.fields);
  return (
    <div>
      <h3>Extracted values — with their source beside each one</h3>
      <p className="muted">
        Routing: {extraction.routing} — {extraction.verified ? "verified" : "not verified"}.
        Every value shows the exact page region it came from, so a reviewer can verify it
        in one glance.
      </p>
      {fields.length === 0 ? (
        <p className="muted">No fields extracted from this document.</p>
      ) : (
        <table className="data" aria-label="Extracted fields with sources">
          <thead>
            <tr>
              <th scope="col">Field</th>
              <th scope="col">Value</th>
              <th scope="col">Confidence</th>
              <th scope="col">Source snippet</th>
            </tr>
          </thead>
          <tbody>
            {fields.map(([name, value]) => {
              const source = extraction.field_sources[name];
              const confidence = extraction.field_confidences[name] ?? 0;
              return (
                <tr key={name}>
                  <td>{name}</td>
                  <td>
                    {typeof value === "object" ? JSON.stringify(value) : String(value)}
                    {source?.is_chart_estimate ? " (estimate — not a fact)" : ""}
                    {source?.is_handwriting ? " (handwriting)" : ""}
                  </td>
                  <td>{formatConfidence(confidence)}</td>
                  <td>
                    {source?.text ? (
                      <>
                        “{source.text}” — page {source.page_number}
                        {source.bbox
                          ? `, ${source.bbox.x0.toFixed(2)}, ${source.bbox.y0.toFixed(2)}–` +
                            `${source.bbox.x1.toFixed(2)}, ${source.bbox.y1.toFixed(2)}`
                          : ""}
                      </>
                    ) : (
                      "No source snippet recorded for this value."
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {extraction.reconciliation_failures.length > 0 && (
        <p className="muted">
          Reconciliation failures: {extraction.reconciliation_failures.join("; ")}
        </p>
      )}
    </div>
  );
}

export function VisionReadingsView({ readings }: { readings: VisionReading[] }) {
  return (
    <div>
      <h3>Vision second reader</h3>
      <p className="muted">
        Low-confidence pages are re-read by a vision model through the Wave 1 router
        alias. A vision result is a second reading, never ground truth — disagreements
        go to human review.
      </p>
      {readings.length === 0 ? (
        <p className="muted">
          No second readings for this document — no page fell below the vision threshold,
          or the reader is not configured.
        </p>
      ) : (
        readings.map((reading) => (
          <div key={reading.id} className="mt-4">
            <h4>
              Page {reading.page_number} — {reading.status} —{" "}
              {reading.model_alias || "no model called"}
              {reading.llm_used ? "" : " (no model was called)"}
            </h4>
            <p className="muted">Second reading — not ground truth. {reading.note}</p>
            {reading.disagreements.length > 0 && (
              <table className="data" aria-label="Vision disagreements">
                <thead>
                  <tr>
                    <th scope="col">Where</th>
                    <th scope="col">First reading</th>
                    <th scope="col">Second reading</th>
                  </tr>
                </thead>
                <tbody>
                  {reading.disagreements.map((disagreement, index) => (
                    <tr key={index}>
                      <td>{disagreement.field_or_region}</td>
                      <td>{disagreement.first_value}</td>
                      <td>{disagreement.second_value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        ))
      )}
    </div>
  );
}

export function ReviewQueueView({
  items,
  onResolve,
  resolvingId,
  imageDocumentIds,
}: {
  items: ParseReviewItem[];
  onResolve: (item: ParseReviewItem, resolution: string) => void;
  resolvingId: string | null;
  /** Wave A — document ids that are image evidence, so low-confidence
   * image extractions are flagged in the queue. */
  imageDocumentIds?: Set<string>;
}) {
  const [resolutions, setResolutions] = useState<Record<string, string>>({});
  const [onlyImages, setOnlyImages] = useState(false);
  const visibleItems = onlyImages
    ? items.filter((item) => imageDocumentIds?.has(item.document_id))
    : items;
  const imageCount = items.filter((item) =>
    imageDocumentIds?.has(item.document_id),
  ).length;
  return (
    <div>
      <h3>Review queue</h3>
      <p className="muted">
        {items.length} item{items.length === 1 ? "" : "s"} waiting for a human decision —
        low confidence, handwriting, chart estimates, and vision disagreements. Resolving
        is a judgement, never an automatic accept.
        {imageCount > 0
          ? ` ${imageCount} item${imageCount === 1 ? " is" : "s are"} from image evidence — a photographed document whose OCR is uncertain.`
          : ""}
      </p>
      {imageCount > 0 ? (
        <label className="mt-2 flex items-center gap-1.5 text-[13px]">
          <input
            type="checkbox"
            checked={onlyImages}
            onChange={(event) => setOnlyImages(event.target.checked)}
          />
          Only show image extractions
        </label>
      ) : null}
      {visibleItems.length === 0 ? (
        <p className="muted">Nothing waiting for review.</p>
      ) : (
        <table className="data" aria-label="Parse review queue">
          <thead>
            <tr>
              <th scope="col">Item</th>
              <th scope="col">Reason</th>
              <th scope="col">Confidence</th>
              <th scope="col">Source</th>
              <th scope="col">Evidence</th>
              <th scope="col">Resolution</th>
              <th scope="col">Actions</th>
            </tr>
          </thead>
          <tbody>
            {visibleItems.map((item) => (
              <tr key={item.id}>
                <td>{item.field_name}</td>
                <td>{reasonLabel(item.reason)}</td>
                <td>{formatConfidence(item.confidence)}</td>
                <td>
                  {item.snippet
                    ? `“${item.snippet.text}” — page ${item.snippet.page_number}`
                    : "—"}
                </td>
                <td>
                  {imageDocumentIds?.has(item.document_id) ? "Image" : "Document"}
                </td>
                <td>
                  <input
                    type="text"
                    value={resolutions[item.id] ?? ""}
                    onChange={(event) =>
                      setResolutions((old) => ({
                        ...old,
                        [item.id]: event.target.value,
                      }))
                    }
                    aria-label={`Resolution for ${item.field_name}`}
                    placeholder="Confirmed / corrected to …"
                  />
                </td>
                <td>
                  <button
                    type="button"
                    disabled={
                      resolvingId === item.id || !(resolutions[item.id] ?? "").trim()
                    }
                    onClick={() =>
                      onResolve(item, (resolutions[item.id] ?? "").trim())
                    }
                  >
                    {resolvingId === item.id ? "Resolving…" : "Resolve"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function ParserBackendsView({ status }: { status: ParserBackends }) {
  return (
    <div>
      <h3>Parser backends</h3>
      <p className="muted">
        The shipped default works with what is already installed. Vendor backends are
        config-driven — the table says exactly what each one needs. No handwriting
        accuracy figure is published anywhere here: a pilot on the client&apos;s own
        worst scans is required before promising accuracy.
      </p>
      <table className="data" aria-label="Parser backends">
        <thead>
          <tr>
            <th scope="col">Backend</th>
            <th scope="col">Active</th>
            <th scope="col">Configured</th>
            <th scope="col">What it needs</th>
          </tr>
        </thead>
        <tbody>
          {status.backends.map((backend) => (
            <tr key={backend.backend}>
              <td>
                <code>{backend.backend}</code>
              </td>
              <td>{backend.active ? "Yes" : "No"}</td>
              <td>{backend.configured ? "Yes" : "No"}</td>
              <td>{backend.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted">
        Vision second reader: {status.vision.enabled ? "enabled" : "disabled"} — alias{" "}
        <code>{status.vision.model_alias}</code> (fallback{" "}
        <code>{status.vision.fallback_alias}</code>), threshold{" "}
        {formatConfidence(status.vision.threshold)}, gateway{" "}
        {status.vision.gateway_configured ? "wired" : "not wired"}. {status.vision.note}
      </p>
    </div>
  );
}

export function MultimodalPanel({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [resolvingId, setResolvingId] = useState<string | null>(null);

  const documentsQuery = useQuery({
    queryKey: ["documents", engagementId],
    queryFn: () =>
      bffGet<DocumentSummary[]>(`/api/bff/engagements/${engagementId}/documents`),
  });
  const queueQuery = useQuery({
    queryKey: ["parse-review-queue", engagementId],
    queryFn: () =>
      bffGet<ParseReviewItem[]>(
        `/api/bff/engagements/${engagementId}/parse-review-queue`,
      ),
  });
  const backendsQuery = useQuery({
    queryKey: ["parser-backends", engagementId],
    queryFn: () =>
      bffGet<ParserBackends>(`/api/bff/engagements/${engagementId}/parser-backends`),
  });

  const documents = documentsQuery.data ?? [];
  const selectedDocId = selectedId ?? documents[0]?.id ?? null;

  const layoutQuery = useQuery({
    queryKey: ["document-layout", engagementId, selectedDocId],
    queryFn: () =>
      bffGet<DocumentLayout>(
        `/api/bff/engagements/${engagementId}/documents/${selectedDocId}/layout`,
      ),
    enabled: selectedDocId !== null,
  });
  const extractionQuery = useQuery({
    queryKey: ["document-extraction", engagementId, selectedDocId],
    queryFn: () =>
      bffGet<DocumentExtraction>(
        `/api/bff/engagements/${engagementId}/documents/${selectedDocId}/extraction`,
      ),
    enabled: selectedDocId !== null,
  });
  const visionQuery = useQuery({
    queryKey: ["document-vision-readings", engagementId, selectedDocId],
    queryFn: () =>
      bffGet<VisionReading[]>(
        `/api/bff/engagements/${engagementId}/documents/${selectedDocId}/vision-readings`,
      ),
    enabled: selectedDocId !== null,
  });

  const resolve = useMutation({
    mutationFn: (args: { item: ParseReviewItem; resolution: string }) =>
      bffPost<ParseReviewItem>(
        `/api/bff/engagements/${engagementId}/parse-review-queue/${args.item.id}/resolve`,
        { resolution: args.resolution },
      ),
    onMutate: (args) => setResolvingId(args.item.id),
    onSettled: () => setResolvingId(null),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["parse-review-queue", engagementId],
      });
      toast.show("Review item resolved — the decision is on the record.");
    },
  });

  if (documentsQuery.isLoading) return <SkeletonCards count={1} />;
  if (documentsQuery.error) return <ErrorNotice error={documentsQuery.error} />;

  const layout = layoutQuery.data ?? null;
  const extraction = extractionQuery.data ?? null;
  const vision = visionQuery.data ?? [];

  return (
    <section aria-label="Multimodal parsing">
      <h2>Multimodal parsing</h2>
      <p className="muted">
        Layout-aware parsing: reading order, tables with per-cell confidence, and the
        source snippet beside every extracted value — plus a vision second reader for
        low-confidence pages and a human review queue for everything that may not
        auto-post.
      </p>

      {documents.length === 0 ? (
        <p className="muted">No documents yet — upload one to see its layout parse.</p>
      ) : (
        <>
          <label>
            Document{" "}
            <select
              value={selectedDocId ?? ""}
              onChange={(event) => setSelectedId(event.target.value || null)}
              aria-label="Select a document"
            >
              {documents.map((doc) => (
                <option key={doc.id} value={doc.id}>
                  {doc.original_filename} ({doc.status})
                </option>
              ))}
            </select>
          </label>

          {layoutQuery.isLoading ? (
            <p className="muted">Loading layout…</p>
          ) : layoutQuery.error ? (
            <ErrorNotice error={layoutQuery.error} />
          ) : layout ? (
            <>
              <p className="muted">
                Parsed with <code>{layout.backend}</code> — overall confidence{" "}
                {formatConfidence(layout.overall_confidence)}
                {layout.has_handwriting ? " — handwriting present" : ""}
                {layout.chart_estimate_count > 0
                  ? ` — ${layout.chart_estimate_count} chart estimate(s)`
                  : ""}
                {layout.error ? ` — parse note: ${layout.error}` : ""}
              </p>
              {layout.pages.map((page) => (
                <PageLayoutView key={page.page_number} page={page} />
              ))}
            </>
          ) : (
            <p className="muted">
              No layout parse for this document — it was ingested before layout parsing
              landed, or no layout parser is wired.
            </p>
          )}

          {extractionQuery.isLoading ? (
            <p className="muted">Loading extraction…</p>
          ) : extractionQuery.error ? (
            <p className="muted">
              No extraction record for this document — it is not an invoice, or it was
              ingested before extraction records existed.
            </p>
          ) : extraction ? (
            <ExtractionFieldsView extraction={extraction} />
          ) : null}

          {visionQuery.isLoading ? (
            <p className="muted">Loading vision readings…</p>
          ) : visionQuery.error ? (
            <ErrorNotice error={visionQuery.error} />
          ) : (
            <VisionReadingsView readings={vision} />
          )}

          {selectedDocId &&
          documents.find((doc) => doc.id === selectedDocId)?.is_image ? (
            <ImageDocumentViewer engagementId={engagementId} documentId={selectedDocId} />
          ) : null}
        </>
      )}

      {queueQuery.isLoading ? (
        <p className="muted">Loading review queue…</p>
      ) : queueQuery.error ? (
        <ErrorNotice error={queueQuery.error} />
      ) : (
        <ReviewQueueView
          items={queueQuery.data ?? []}
          onResolve={(item, resolution) => resolve.mutate({ item, resolution })}
          resolvingId={resolvingId}
          imageDocumentIds={
            new Set(documents.filter((doc) => doc.is_image).map((doc) => doc.id))
          }
        />
      )}
      {resolve.isError && <ErrorNotice error={resolve.error} />}

      {backendsQuery.isLoading ? (
        <p className="muted">Loading parser backends…</p>
      ) : backendsQuery.error ? (
        <ErrorNotice error={backendsQuery.error} />
      ) : backendsQuery.data ? (
        <ParserBackendsView status={backendsQuery.data} />
      ) : null}
    </section>
  );
}
