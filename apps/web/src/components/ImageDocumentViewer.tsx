"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet } from "@/lib/client-api";
import type {
  DocumentExtraction,
  DocumentLayout,
  ImageAsset,
  LayoutBoundingBox,
} from "@/lib/types";
import { ErrorNotice } from "@/components/ui";

/**
 * Wave A — image document viewer: renders an image document's preview
 * with zoom/pan, and overlays the citation bounding boxes from its
 * layout parse (per-block boxes) and its extraction field sources, so a
 * reviewer can see exactly where each cited value sits on the page.
 * Boxes are normalised (0..1), so they scale with the zoom.
 */
export function ImageDocumentViewer({
  engagementId,
  documentId,
}: {
  engagementId: string;
  documentId: string;
}) {
  const [zoom, setZoom] = useState(1);
  const [showBoxes, setShowBoxes] = useState(true);

  const assetQuery = useQuery({
    queryKey: ["document-image", engagementId, documentId],
    queryFn: () =>
      bffGet<ImageAsset>(
        `/api/bff/engagements/${engagementId}/documents/${documentId}/image`,
      ),
  });
  const layoutQuery = useQuery({
    queryKey: ["document-layout", engagementId, documentId],
    queryFn: () =>
      bffGet<DocumentLayout>(
        `/api/bff/engagements/${engagementId}/documents/${documentId}/layout`,
      ),
  });
  const extractionQuery = useQuery({
    queryKey: ["document-extraction", engagementId, documentId],
    queryFn: () =>
      bffGet<DocumentExtraction>(
        `/api/bff/engagements/${engagementId}/documents/${documentId}/extraction`,
      ),
  });

  const asset = assetQuery.data ?? null;
  const layout = layoutQuery.data ?? null;
  const extraction = extractionQuery.data ?? null;

  const previewUrl = `/api/bff/engagements/${engagementId}/documents/${documentId}/preview?kind=preview`;

  const fieldBoxes: { name: string; bbox: LayoutBoundingBox }[] = [];
  if (extraction) {
    for (const [name, source] of Object.entries(extraction.field_sources)) {
      if (source.bbox && source.page_number === 1) {
        fieldBoxes.push({ name, bbox: source.bbox });
      }
    }
  }
  const layoutBoxes =
    layout?.pages[0]?.blocks
      .filter((block) => block.confidence < 0.8)
      .map((block) => block.bbox) ?? [];

  return (
    <div className="card mt-4">
      <div className="kicker">Image viewer</div>
      {assetQuery.isLoading ? (
        <p className="muted mt-1.5">Loading image…</p>
      ) : assetQuery.error ? (
        <div className="mt-2">
          <ErrorNotice error={assetQuery.error} />
        </div>
      ) : asset ? (
        <>
          <p className="muted mt-1.5">
            {asset.width} × {asset.height} {asset.image_format}
            {asset.photo_of_document ? " · photo of a paper document" : ""}
            {asset.deskew_applied ? " · deskewed" : ""}
            {asset.ocr_mean_confidence !== null
              ? ` · OCR confidence ${(asset.ocr_mean_confidence * 100).toFixed(0)}%`
              : ""}
            {Object.keys(asset.exif).length > 0
              ? ` · ${Object.entries(asset.exif)
                  .slice(0, 3)
                  .map(([key, value]) => `${key}: ${value}`)
                  .join(", ")}`
              : ""}
          </p>
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn"
              onClick={() => setZoom((old) => Math.max(0.5, old - 0.25))}
              disabled={zoom <= 0.5}
            >
              Zoom out
            </button>
            <span className="mono" aria-live="polite">
              {(zoom * 100).toFixed(0)}%
            </span>
            <button
              type="button"
              className="btn"
              onClick={() => setZoom((old) => Math.min(3, old + 0.25))}
              disabled={zoom >= 3}
            >
              Zoom in
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => setZoom(1)}
              disabled={zoom === 1}
            >
              Reset
            </button>
            <label className="ml-2 flex items-center gap-1.5 text-[13px]">
              <input
                type="checkbox"
                checked={showBoxes}
                onChange={(event) => setShowBoxes(event.target.checked)}
              />
              Show citation boxes
            </label>
          </div>
          <div
            className="mt-2.5 overflow-auto rounded border"
            style={{ maxHeight: 560 }}
            aria-label="Image preview, scroll to pan"
          >
            <div
              className="relative inline-block"
              style={{ width: `${zoom * 100}%`, minWidth: "100%" }}
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={previewUrl}
                alt="Image evidence preview"
                className="block w-full"
                draggable={false}
              />
              {showBoxes ? (
                <>
                  {fieldBoxes.map(({ name, bbox }) => (
                    <div
                      key={`field-${name}`}
                      title={`${name} — cited value`}
                      className="pointer-events-none absolute border-2 border-red-600 bg-red-600/10"
                      style={{
                        left: `${bbox.x0 * 100}%`,
                        top: `${bbox.y0 * 100}%`,
                        width: `${(bbox.x1 - bbox.x0) * 100}%`,
                        height: `${(bbox.y1 - bbox.y0) * 100}%`,
                      }}
                    >
                      <span className="absolute -top-4 left-0 bg-red-600 px-1 text-[10px] text-white">
                        {name}
                      </span>
                    </div>
                  ))}
                  {layoutBoxes.map((bbox, index) => (
                    <div
                      key={`low-conf-${index}`}
                      title="Low-confidence region — routed to review"
                      className="pointer-events-none absolute border border-amber-500 bg-amber-500/10"
                      style={{
                        left: `${bbox.x0 * 100}%`,
                        top: `${bbox.y0 * 100}%`,
                        width: `${(bbox.x1 - bbox.x0) * 100}%`,
                        height: `${(bbox.y1 - bbox.y0) * 100}%`,
                      }}
                    />
                  ))}
                </>
              ) : null}
            </div>
          </div>
          <p className="muted mt-2">
            Red boxes are cited field values (page + bounding box from the
            extraction record); amber boxes are low-confidence regions routed
            to the review queue. Zoom in and scroll to pan across the image.
          </p>
          {layoutQuery.error ? (
            <p className="muted mt-1.5">
              No layout parse for this image — citation boxes are unavailable.
            </p>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
