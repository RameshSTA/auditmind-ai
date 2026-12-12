"use client";

/**
 * Notebook panel — notebooks with executable cells (Phase 3).
 *
 * Cells are markdown / query / hybrid_search / agent / chart. Running a cell
 * persists its result as a `CellRun`, so a notebook re-opened later shows what
 * its cells actually returned. An agent cell renders its execution as
 * plan → tool calls → cited evidence; a chart cell draws its query rows as bars.
 * Markdown cells are rendered, never run.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { bffDelete, bffGet, bffPatch, bffPost } from "@/lib/client-api";
import { chartBars, contentString } from "@/lib/notebook";
import type {
  CellRun,
  Notebook,
  NotebookCell,
  NotebookCellKind,
} from "@/lib/types";

const CELL_KINDS: readonly NotebookCellKind[] = [
  "markdown",
  "query",
  "hybrid_search",
  "agent",
  "chart",
];

export function NotebookPanel({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [newTitle, setNewTitle] = useState("");

  const notebooksQuery = useQuery({
    queryKey: ["notebooks", engagementId],
    queryFn: () =>
      bffGet<Notebook[]>(`/api/bff/engagements/${engagementId}/notebooks`),
  });
  const notebookQuery = useQuery({
    queryKey: ["notebook", engagementId, selectedId],
    queryFn: () =>
      bffGet<Notebook>(`/api/bff/engagements/${engagementId}/notebooks/${selectedId}`),
    enabled: selectedId !== null,
  });

  const create = useMutation({
    mutationFn: (title: string) =>
      bffPost<Notebook>(`/api/bff/engagements/${engagementId}/notebooks`, { title }),
    onSuccess: (notebook) => {
      void queryClient.invalidateQueries({ queryKey: ["notebooks", engagementId] });
      setSelectedId(notebook.id);
      setNewTitle("");
      toast.show(`Notebook "${notebook.title}" created.`);
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) =>
      bffDelete(`/api/bff/engagements/${engagementId}/notebooks/${id}`),
    onSuccess: (_data, id) => {
      void queryClient.invalidateQueries({ queryKey: ["notebooks", engagementId] });
      if (selectedId === id) setSelectedId(null);
    },
  });

  if (notebooksQuery.isLoading) return <SkeletonCards count={1} />;
  if (notebooksQuery.error) return <ErrorNotice error={notebooksQuery.error} />;

  const notebooks = notebooksQuery.data ?? [];
  const notebook = notebookQuery.data ?? null;

  return (
    <div className="panel-stack">
      <div>
        <h2>Notebooks</h2>
        <p className="muted">
          {notebooks.length} notebook{notebooks.length === 1 ? "" : "s"} in this engagement.
          Cells run against the real data and keep their results — a notebook is a record
          of work done, not a fresh guess each time it opens.
        </p>
      </div>

      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (newTitle.trim() !== "") create.mutate(newTitle.trim());
        }}
      >
        <label>
          New notebook
          <input
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            placeholder="e.g. Q4 anomaly review"
            aria-label="New notebook title"
          />
        </label>{" "}
        <button type="submit" disabled={create.isPending}>
          Create notebook
        </button>
      </form>
      {create.isError && <ErrorNotice error={create.error} />}

      <table className="data" aria-label="Notebooks">
        <thead>
          <tr>
            <th scope="col">Title</th>
            <th scope="col">Updated</th>
            <th scope="col">Actions</th>
          </tr>
        </thead>
        <tbody>
          {notebooks.map((n) => (
            <tr
              key={n.id}
              onClick={() => setSelectedId(n.id)}
              className={selectedId === n.id ? "row-selected" : undefined}
              style={{ cursor: "pointer" }}
            >
              <td>{n.title}</td>
              <td>{n.updated_at ? new Date(n.updated_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—"}</td>
              <td>
                <button
                  type="button"
                  disabled={remove.isPending}
                  onClick={(e) => {
                    e.stopPropagation();
                    remove.mutate(n.id);
                  }}
                >
                  Delete
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {selectedId !== null && (
        <NotebookDetail
          engagementId={engagementId}
          notebook={notebook}
          isLoading={notebookQuery.isLoading}
          error={notebookQuery.error}
        />
      )}
    </div>
  );
}

function NotebookDetail({
  engagementId,
  notebook,
  isLoading,
  error,
}: {
  engagementId: string;
  notebook: Notebook | null;
  isLoading: boolean;
  error: unknown;
}) {
  const queryClient = useQueryClient();
  const [newKind, setNewKind] = useState<NotebookCellKind>("markdown");

  const addCell = useMutation({
    mutationFn: (body: { kind: NotebookCellKind; content: Record<string, unknown> }) =>
      bffPost<NotebookCell>(
        `/api/bff/engagements/${engagementId}/notebooks/${notebook?.id}/cells`,
        body,
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["notebook", engagementId, notebook?.id],
      });
    },
  });

  if (isLoading) return <SkeletonCards count={1} />;
  if (error) return <ErrorNotice error={error} />;
  if (notebook === null) return null;

  const defaultContent = (kind: NotebookCellKind): Record<string, unknown> => {
    switch (kind) {
      case "markdown":
        return { text: "Notes…" };
      case "query":
        return { template_key: "findings_by_status", params: {} };
      case "hybrid_search":
        return { q: "", limit: 5 };
      case "agent":
        return { question: "" };
      case "chart":
        return { template_key: "findings_by_status", params: {}, x_key: "status", y_key: "finding_count" };
    }
  };

  return (
    <section aria-label={`Notebook: ${notebook.title}`}>
      <h3>{notebook.title}</h3>
      {(notebook.cells ?? []).length === 0 && (
        <p className="muted">No cells yet — add one below.</p>
      )}
      {(notebook.cells ?? []).map((cell) => (
        <CellView key={cell.id} engagementId={engagementId} notebookId={notebook.id} cell={cell} />
      ))}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          addCell.mutate({ kind: newKind, content: defaultContent(newKind) });
        }}
      >
        <label>
          Add cell
          <select
            value={newKind}
            onChange={(e) => setNewKind(e.target.value as NotebookCellKind)}
            aria-label="New cell kind"
          >
            {CELL_KINDS.map((kind) => (
              <option key={kind} value={kind}>
                {kind}
              </option>
            ))}
          </select>
        </label>{" "}
        <button type="submit" disabled={addCell.isPending}>
          Add cell
        </button>
      </form>
      {addCell.isError && <ErrorNotice error={addCell.error} />}
    </section>
  );
}

function CellView({
  engagementId,
  notebookId,
  cell,
}: {
  engagementId: string;
  notebookId: string;
  cell: NotebookCell;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState(JSON.stringify(cell.content, null, 2));
  const [lastRun, setLastRun] = useState<CellRun | null>(null);

  const runsQuery = useQuery({
    queryKey: ["cell-runs", engagementId, cell.id],
    queryFn: () =>
      bffGet<CellRun[]>(
        `/api/bff/engagements/${engagementId}/notebooks/cells/${cell.id}/runs`,
      ),
  });
  const save = useMutation({
    mutationFn: (content: Record<string, unknown>) =>
      bffPatch<NotebookCell>(
        `/api/bff/engagements/${engagementId}/notebooks/cells/${cell.id}`,
        { content },
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["notebook", engagementId, notebookId],
      });
    },
  });
  const run = useMutation({
    mutationFn: () =>
      bffPost<CellRun>(
        `/api/bff/engagements/${engagementId}/notebooks/cells/${cell.id}/run`,
      ),
    onSuccess: (cellRun) => {
      setLastRun(cellRun);
      void queryClient.invalidateQueries({
        queryKey: ["cell-runs", engagementId, cell.id],
      });
    },
  });
  const remove = useMutation({
    mutationFn: () =>
      bffDelete(`/api/bff/engagements/${engagementId}/notebooks/cells/${cell.id}`),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["notebook", engagementId, notebookId],
      });
    },
  });

  const storedRun = (runsQuery.data ?? [])[0] ?? null;
  const shownRun = lastRun ?? storedRun;

  const saveDraft = () => {
    try {
      save.mutate(JSON.parse(draft) as Record<string, unknown>);
    } catch {
      // Invalid JSON is a user error, not a server error — the button does nothing
      // rather than sending a body the API would reject.
    }
  };

  return (
    <article aria-label={`${cell.kind} cell`} className="panel-stack">
      <div>
        <strong>{cell.kind}</strong>{" "}
        <span className="muted">cell {cell.position + 1}</span>
      </div>

      {cell.kind === "markdown" ? (
        <MarkdownCellEditor
          engagementId={engagementId}
          notebookId={notebookId}
          cell={cell}
          onDeleted={() => remove.mutate()}
          deleteDisabled={remove.isPending}
        />
      ) : (
        <>
          <label>
            Content (JSON)
            <textarea
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              rows={4}
              aria-label={`${cell.kind} cell content`}
            />
          </label>
          <div>
            <button type="button" disabled={save.isPending} onClick={saveDraft}>
              Save cell
            </button>{" "}
            <button type="button" disabled={run.isPending} onClick={() => run.mutate()}>
              {run.isPending ? "Running…" : "Run cell"}
            </button>{" "}
            <button type="button" disabled={remove.isPending} onClick={() => remove.mutate()}>
              Delete cell
            </button>
          </div>
          {(save.isError || run.isError || remove.isError) && (
            <ErrorNotice
              error={save.isError ? save.error : run.isError ? run.error : remove.error}
            />
          )}
        </>
      )}

      {shownRun !== null && <CellRunResult run={shownRun} />}
      {runsQuery.data !== undefined && (runsQuery.data ?? []).length > 1 && (
        <p className="muted">
          {(runsQuery.data ?? []).length - 1} earlier run
          {(runsQuery.data ?? []).length - 1 === 1 ? "" : "s"} saved.
        </p>
      )}
    </article>
  );
}

function MarkdownCellEditor({
  engagementId,
  notebookId,
  cell,
  onDeleted,
  deleteDisabled,
}: {
  engagementId: string;
  notebookId: string;
  cell: NotebookCell;
  onDeleted: () => void;
  deleteDisabled: boolean;
}) {
  const queryClient = useQueryClient();
  const [text, setText] = useState(contentString(cell.content, "text"));
  const save = useMutation({
    mutationFn: (content: Record<string, unknown>) =>
      bffPatch<NotebookCell>(
        `/api/bff/engagements/${engagementId}/notebooks/cells/${cell.id}`,
        { content },
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["notebook", engagementId, notebookId],
      });
    },
  });

  return (
    <div className="panel-stack">
      <p style={{ whiteSpace: "pre-wrap" }}>{contentString(cell.content, "text")}</p>
      <label>
        Edit text
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={3}
          aria-label="Markdown cell text"
        />
      </label>
      <div>
        <button
          type="button"
          disabled={save.isPending}
          onClick={() => save.mutate({ text })}
        >
          Save cell
        </button>{" "}
        <button type="button" disabled={deleteDisabled} onClick={onDeleted}>
          Delete cell
        </button>
      </div>
      {save.isError && <ErrorNotice error={save.error} />}
    </div>
  );
}

function CellRunResult({ run }: { run: CellRun }) {
  const result = run.result;
  const kind = typeof result.kind === "string" ? result.kind : "";
  return (
    <div>
      <p className="muted">
        Last run: <span className={`status-${run.status}`}>{run.status}</span> in{" "}
        {run.duration_ms} ms
        {run.created_at ? ` · ${new Date(run.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}` : ""}
        {run.error ? ` — ${run.error}` : ""}
      </p>
      {run.status === "succeeded" && kind === "query" && (
        <QueryResultTable
          columns={Array.isArray(result.columns) ? (result.columns as string[]) : []}
          rows={Array.isArray(result.rows) ? (result.rows as Record<string, unknown>[]) : []}
        />
      )}
      {run.status === "succeeded" && kind === "chart" && (
        <ChartResult result={result} />
      )}
      {run.status === "succeeded" && kind === "hybrid_search" && (
        <ul>
          {(
            (Array.isArray(result.results)
              ? (result.results as Record<string, unknown>[])
              : []) as Record<string, unknown>[]
          ).map((hit) => (
            <li key={String(hit.chunk_id)}>
              <code>[chunk:{String(hit.chunk_id)}]</code> {String(hit.text ?? "")}
              <span className="muted">
                {" "}
                · rank {typeof hit.fused_score === "number" ? hit.fused_score.toFixed(4) : "—"}
              </span>
            </li>
          ))}
        </ul>
      )}
      {run.status === "succeeded" && kind === "agent" && (
        <div>
          <ol>
            {(
              (Array.isArray(result.steps)
                ? (result.steps as Record<string, unknown>[])
                : []) as Record<string, unknown>[]
            ).map((step, index) => (
              <li key={index}>
                <strong>{String(step.name)}</strong> — {String(step.detail)}
                <div className="muted">{String(step.result_summary)}</div>
              </li>
            ))}
          </ol>
          <p>{typeof result.answer === "string" ? result.answer : ""}</p>
        </div>
      )}
    </div>
  );
}

function QueryResultTable({
  columns,
  rows,
}: {
  columns: string[];
  rows: Record<string, unknown>[];
}) {
  if (rows.length === 0) return <p className="muted">No rows returned.</p>;
  return (
    <table className="data" aria-label="Cell query results">
      <thead>
        <tr>
          {columns.map((column) => (
            <th scope="col" key={column}>
              {column}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, index) => (
          <tr key={index}>
            {columns.map((column) => (
              <td key={column}>{String(row[column] ?? "—")}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ChartResult({ result }: { result: Record<string, unknown> }) {
  const rows = Array.isArray(result.rows) ? (result.rows as Record<string, unknown>[]) : [];
  const xKey = typeof result.x_key === "string" ? result.x_key : "";
  const yKey = typeof result.y_key === "string" ? result.y_key : "";
  const bars = chartBars(rows, xKey, yKey);
  if (bars.length === 0) {
    return <p className="muted">Nothing to chart — the {yKey} column has no numeric values.</p>;
  }
  return (
    <svg role="img" aria-label="Chart cell bar chart" width={420} height={bars.length * 36 + 16}>
      {bars.map((bar, index) => (
        <g key={index}>
          <text x={0} y={index * 36 + 22} fontSize={12} fill="var(--hatch-widget-muted)">
            {bar.label}
          </text>
          <rect
            x={140}
            y={index * 36 + 8}
            width={Math.max(2, bar.fraction * 220)}
            height={20}
            fill="var(--hatch-widget-accent)"
          />
          <text x={140 + Math.max(2, bar.fraction * 220) + 6} y={index * 36 + 22} fontSize={12} fill="var(--hatch-widget-text)">
            {bar.value}
          </text>
        </g>
      ))}
    </svg>
  );
}
