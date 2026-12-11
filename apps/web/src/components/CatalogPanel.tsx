"use client";

/**
 * Catalog panel — the dataset catalog for this engagement (Phase 2).
 *
 * Datasets are the real tables (`ingestion.documents`, `risk.transactions`,
 * `reporting.findings`) seen through a catalog lens: live row counts, schema,
 * a real sample of rows, a status breakdown, and the lineage graph computed from
 * the edges that already exist (document → chunk → finding, transaction →
 * anomaly). Owner / description / tags are the only catalog-owned state, and
 * editing them is audit-logged on the API side.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { GovernedCatalogPanel } from "@/components/GovernedCatalogPanel";
import { KnowledgeGraphCanvas } from "@/components/KnowledgeGraphCanvas";
import { layoutLineageGraph } from "@/lib/catalog";
import type { CatalogTab } from "@/lib/catalog-tab";
import { bffGet, bffPatch } from "@/lib/client-api";
import type { CatalogDataset, DatasetDetail, LineageGraph } from "@/lib/types";

export type { CatalogTab } from "@/lib/catalog-tab";

export function CatalogPanel({
  engagementId,
  initialTab,
  initialGovernedTab,
}: {
  engagementId: string;
  initialTab?: CatalogTab;
  initialGovernedTab?: string;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [tab, setTab] = useState<CatalogTab>(initialTab ?? "datasets");

  const datasetsQuery = useQuery({
    queryKey: ["catalog-datasets", engagementId],
    queryFn: () =>
      bffGet<CatalogDataset[]>(`/api/bff/engagements/${engagementId}/catalog/datasets`),
  });
  const detailQuery = useQuery({
    queryKey: ["catalog-dataset", engagementId, selectedKey],
    queryFn: () =>
      bffGet<DatasetDetail>(
        `/api/bff/engagements/${engagementId}/catalog/datasets/${selectedKey}`,
      ),
    enabled: selectedKey !== null,
  });
  const lineageQuery = useQuery({
    queryKey: ["catalog-lineage", engagementId],
    queryFn: () =>
      bffGet<LineageGraph>(`/api/bff/engagements/${engagementId}/catalog/lineage`),
  });

  if (datasetsQuery.isLoading) return <SkeletonCards count={1} />;
  if (datasetsQuery.error) return <ErrorNotice error={datasetsQuery.error} />;

  const datasets = datasetsQuery.data ?? [];
  const detail = detailQuery.data ?? null;
  const layout = lineageQuery.data ? layoutLineageGraph(lineageQuery.data) : null;

  return (
    <div className="panel-stack">
      <div>
        <h2>Catalog</h2>
        <p className="muted">
          {datasets.length} datasets in this engagement. Row counts, samples and lineage are
          read live from the underlying tables — the catalog cannot drift from the data it
          describes.
        </p>
      </div>

      <div className="flex gap-2" role="tablist" aria-label="Catalog views">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "datasets"}
          className={tab === "datasets" ? "btn btn-primary" : "btn"}
          onClick={() => setTab("datasets")}
        >
          Datasets &amp; lineage
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "network"}
          className={tab === "network" ? "btn btn-primary" : "btn"}
          onClick={() => setTab("network")}
        >
          Network
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "governed"}
          className={tab === "governed" ? "btn btn-primary" : "btn"}
          onClick={() => setTab("governed")}
        >
          Governed catalog
        </button>
      </div>

      {tab === "governed" ? (
        <GovernedCatalogPanel engagementId={engagementId} initialTab={initialGovernedTab} />
      ) : tab === "datasets" ? (
        <>

      <table className="data" aria-label="Datasets">
        <thead>
          <tr>
            <th scope="col">Dataset</th>
            <th scope="col">Rows</th>
            <th scope="col">Owner</th>
            <th scope="col">Tags</th>
          </tr>
        </thead>
        <tbody>
          {datasets.map((dataset) => (
            <tr
              key={dataset.key}
              onClick={() => setSelectedKey(dataset.key)}
              className={selectedKey === dataset.key ? "row-selected" : undefined}
              style={{ cursor: "pointer" }}
            >
              <td>
                <strong>{dataset.name}</strong>
                <div className="muted">{dataset.description ?? dataset.kind}</div>
              </td>
              <td>{dataset.row_count}</td>
              <td>{dataset.owner ?? "—"}</td>
              <td>{dataset.tags.length > 0 ? dataset.tags.join(", ") : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {selectedKey !== null && (
        <DatasetDetailView
          engagementId={engagementId}
          detail={detail}
          isLoading={detailQuery.isLoading}
          error={detailQuery.error}
          onSaved={() => {
            void queryClient.invalidateQueries({ queryKey: ["catalog-datasets", engagementId] });
            void queryClient.invalidateQueries({
              queryKey: ["catalog-dataset", engagementId, selectedKey],
            });
            toast.show("Dataset curation saved.");
          }}
        />
      )}

      <div>
        <h3>Lineage</h3>
        {lineageQuery.isLoading ? (
          <p className="muted">Loading lineage…</p>
        ) : lineageQuery.error ? (
          <ErrorNotice error={lineageQuery.error} />
        ) : layout === null || layout.nodes.length === 0 ? (
          <p className="muted">No lineage yet — upload a document or import transactions.</p>
        ) : (
          <svg
            role="img"
            aria-label="Dataset lineage graph"
            width={layout.width}
            height={layout.height}
            viewBox={`0 0 ${layout.width} ${layout.height}`}
          >
            {layout.edges.map((edge) => (
              <g key={`${edge.source.source}->${edge.source.target}`}>
                <line
                  x1={edge.x1}
                  y1={edge.y1}
                  x2={edge.x2}
                  y2={edge.y2}
                  stroke="var(--hatch-widget-border)"
                  strokeWidth={1.5}
                />
                <text
                  x={edge.labelX}
                  y={edge.labelY}
                  textAnchor="middle"
                  fontSize={11}
                  fill="var(--hatch-widget-muted)"
                >
                  {edge.source.label} ({edge.source.count})
                </text>
              </g>
            ))}
            {layout.nodes.map((node) => (
              <g key={node.id}>
                <rect
                  x={node.x}
                  y={node.y}
                  width={node.width}
                  height={node.height}
                  rx={8}
                  fill="var(--hatch-widget-surface)"
                  stroke="var(--hatch-widget-border)"
                />
                <text
                  x={node.x + 12}
                  y={node.y + 19}
                  fontSize={13}
                  fontWeight={600}
                  fill="var(--hatch-widget-text)"
                >
                  {node.label}
                </text>
                <text
                  x={node.x + 12}
                  y={node.y + 36}
                  fontSize={11}
                  fill="var(--hatch-widget-muted)"
                >
                  {node.count} row{node.count === 1 ? "" : "s"}
                </text>
              </g>
            ))}
          </svg>
        )}
      </div>
        </>
      ) : (
        <section aria-label="Knowledge graph network">
          <h3>Network</h3>
          <p className="muted">
            The engagement&apos;s knowledge graph — vendors, documents, transactions and
            findings, animated. Risk nodes pulse; click a node for its details and lineage.
          </p>
          <div className="mt-2">
            <KnowledgeGraphCanvas engagementId={engagementId} />
          </div>
        </section>
      )}
    </div>
  );
}

function DatasetDetailView({
  engagementId,
  detail,
  isLoading,
  error,
  onSaved,
}: {
  engagementId: string;
  detail: DatasetDetail | null;
  isLoading: boolean;
  error: unknown;
  onSaved: () => void;
}) {
  const [owner, setOwner] = useState("");
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");
  const [editing, setEditing] = useState(false);

  const save = useMutation({
    mutationFn: (body: { owner?: string; description?: string; tags?: string[] }) =>
      bffPatch<CatalogDataset>(
        `/api/bff/engagements/${engagementId}/catalog/datasets/${detail?.key}`,
        body,
      ),
    onSuccess: () => {
      setEditing(false);
      onSaved();
    },
  });

  if (isLoading) return <SkeletonCards count={1} />;
  if (error) return <ErrorNotice error={error} />;
  if (detail === null) return null;

  return (
    <section aria-label={`Dataset detail: ${detail.name}`}>
      <h3>{detail.name}</h3>
      <table className="data" aria-label="Dataset schema">
        <thead>
          <tr>
            <th scope="col">Column</th>
            <th scope="col">Type</th>
            <th scope="col">Meaning</th>
          </tr>
        </thead>
        <tbody>
          {detail.columns.map((column) => (
            <tr key={column.name}>
              <td>
                <code>{column.name}</code>
              </td>
              <td>{column.type}</td>
              <td>{column.description}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <p className="muted">
        Status breakdown:{" "}
        {Object.entries(detail.status_breakdown).length === 0
          ? "no rows yet"
          : Object.entries(detail.status_breakdown)
              .map(([bucket, count]) => `${bucket}: ${count}`)
              .join(", ")}
      </p>

      {detail.sample_rows.length > 0 && (
        <table className="data" aria-label="Sample rows">
          <thead>
            <tr>
              {Object.keys(detail.sample_rows[0] ?? {}).map((key) => (
                <th scope="col" key={key}>
                  {key}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {detail.sample_rows.map((row, index) => (
              <tr key={index}>
                {Object.values(row).map((value, cellIndex) => (
                  <td key={cellIndex}>{String(value ?? "—")}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {editing ? (
        <form
          className="panel-stack"
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate({
              owner: owner.trim() === "" ? undefined : owner.trim(),
              description: description.trim() === "" ? undefined : description.trim(),
              tags: tags.trim() === "" ? [] : tags.split(",").map((t) => t.trim()).filter(Boolean),
            });
          }}
        >
          <label>
            Owner
            <input value={owner} onChange={(e) => setOwner(e.target.value)} placeholder="e.g. Ramesh" />
          </label>
          <label>
            Description
            <input
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="What this dataset is for"
            />
          </label>
          <label>
            Tags (comma-separated)
            <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="q4, bank-feeds" />
          </label>
          <div>
            <button type="submit" disabled={save.isPending}>
              {save.isPending ? "Saving…" : "Save curation"}
            </button>{" "}
            <button type="button" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
          {save.isError && <ErrorNotice error={save.error} />}
        </form>
      ) : (
        <div>
          <p className="muted">
            Owner: {detail.owner ?? "—"} · Tags: {detail.tags.length > 0 ? detail.tags.join(", ") : "—"}
          </p>
          <button
            type="button"
            onClick={() => {
              setOwner(detail.owner ?? "");
              setDescription(detail.description ?? "");
              setTags(detail.tags.join(", "));
              setEditing(true);
            }}
          >
            Edit curation
          </button>
        </div>
      )}
    </section>
  );
}
