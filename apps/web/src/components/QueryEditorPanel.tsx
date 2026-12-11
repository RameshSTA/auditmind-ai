"use client";

/**
 * Query editor — the parameterised-SQL surface (Phase 3).
 *
 * The editor never offers a free-text SQL box: it lists the code-defined
 * templates from `GET .../query/templates`, renders a form from each template's
 * declared parameters, and runs it via `POST .../query/run`. Results render as
 * a table with a CSV export link; runs are saved as named queries; history
 * shows every run. The "Ask" box is the SQL evidence specialist: a
 * plain-language question routed to one template (or honestly not routed).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { bffDelete, bffGet, bffPost } from "@/lib/client-api";
import type {
  AskResult,
  QueryResult,
  QueryRun,
  QueryTemplate,
  SavedQuery,
} from "@/lib/types";

export function QueryEditorPanel({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [templateKey, setTemplateKey] = useState<string | null>(null);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [saveName, setSaveName] = useState("");
  const [question, setQuestion] = useState("");

  const templatesQuery = useQuery({
    queryKey: ["query-templates", engagementId],
    queryFn: () =>
      bffGet<QueryTemplate[]>(`/api/bff/engagements/${engagementId}/query/templates`),
  });
  const savedQuery = useQuery({
    queryKey: ["saved-queries", engagementId],
    queryFn: () =>
      bffGet<SavedQuery[]>(`/api/bff/engagements/${engagementId}/query/saved`),
  });
  const historyQuery = useQuery({
    queryKey: ["query-history", engagementId],
    queryFn: () =>
      bffGet<QueryRun[]>(`/api/bff/engagements/${engagementId}/query/history`),
  });

  const run = useMutation({
    mutationFn: (body: { template_key: string; params: Record<string, unknown> }) =>
      bffPost<QueryResult>(`/api/bff/engagements/${engagementId}/query/run`, body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["query-history", engagementId] });
    },
  });
  const ask = useMutation({
    mutationFn: (questionText: string) =>
      bffPost<AskResult>(`/api/bff/engagements/${engagementId}/query/ask`, {
        question: questionText,
      }),
    onSuccess: (result) => {
      if (result.routed) {
        void queryClient.invalidateQueries({ queryKey: ["query-history", engagementId] });
      }
    },
  });
  const save = useMutation({
    mutationFn: (body: { template_key: string; name: string; params: Record<string, unknown> }) =>
      bffPost<SavedQuery>(`/api/bff/engagements/${engagementId}/query/saved`, body),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: ["saved-queries", engagementId] });
      toast.show(`Saved query "${saved.name}" created.`);
      setSaveName("");
    },
  });
  const removeSaved = useMutation({
    mutationFn: (id: string) =>
      bffDelete(`/api/bff/engagements/${engagementId}/query/saved/${id}`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["saved-queries", engagementId] });
    },
  });

  if (templatesQuery.isLoading) return <SkeletonCards count={1} />;
  if (templatesQuery.error) return <ErrorNotice error={templatesQuery.error} />;

  const templates = templatesQuery.data ?? [];
  const template = templates.find((t) => t.key === templateKey) ?? null;

  const boundParams = (): Record<string, unknown> => {
    if (!template) return {};
    const bound: Record<string, unknown> = {};
    for (const param of template.params) {
      const raw = paramValues[param.name];
      if (raw === undefined || raw === "") {
        if (param.default !== null && param.default !== undefined) {
          bound[param.name] = param.default;
        }
        continue;
      }
      bound[param.name] =
        param.type === "integer"
          ? Number.parseInt(raw, 10)
          : param.type === "number"
            ? Number.parseFloat(raw)
            : raw;
    }
    return bound;
  };

  const result = run.data ?? null;
  const askResult = ask.data ?? null;
  const exportHref =
    template === null
      ? null
      : `/api/bff/engagements/${engagementId}/query/export?template_key=${encodeURIComponent(template.key)}&params=${encodeURIComponent(JSON.stringify(boundParams()))}`;

  return (
    <div className="panel-stack">
      <div>
        <h2>Query editor</h2>
        <p className="muted">
          Parameterised templates only — there is no free-text SQL box, by design. Pick a
          template, bind its parameters, and run it; every run is recorded in history.
        </p>
      </div>

      <section aria-label="Ask the SQL specialist">
        <h3>Ask in plain language</h3>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (question.trim() !== "") ask.mutate(question.trim());
          }}
        >
          <label>
            Question
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="e.g. Show me the top 5 riskiest transactions"
              aria-label="Ask the SQL specialist"
            />
          </label>{" "}
          <button type="submit" disabled={ask.isPending}>
            {ask.isPending ? "Asking…" : "Ask"}
          </button>
        </form>
        {ask.isError && <ErrorNotice error={ask.error} />}
        {askResult !== null && !askResult.routed && (
          <p className="muted">{askResult.message}</p>
        )}
        {askResult !== null && askResult.routed && (
          <ResultsTable
            columns={askResult.columns ?? []}
            rows={askResult.rows ?? []}
            caption={`Answered by template ${askResult.template_name ?? askResult.template_key} — ${askResult.row_count ?? 0} row(s).`}
          />
        )}
      </section>

      <section aria-label="Templates">
        <h3>Templates</h3>
        <div className="panel-stack">
          {templates.map((t) => (
            <button
              key={t.key}
              type="button"
              onClick={() => {
                setTemplateKey(t.key);
                setParamValues({});
                run.reset();
              }}
              aria-pressed={templateKey === t.key}
            >
              {t.name}
            </button>
          ))}
        </div>
        {template === null ? (
          <p className="muted">Pick a template to see its parameters.</p>
        ) : (
          <form
            className="panel-stack"
            onSubmit={(event) => {
              event.preventDefault();
              run.mutate({ template_key: template.key, params: boundParams() });
            }}
          >
            <p className="muted">{template.description}</p>
            {template.params.map((param) => (
              <label key={param.name}>
                {param.name} ({param.type})
                {param.description ? ` — ${param.description}` : ""}
                <input
                  value={paramValues[param.name] ?? ""}
                  onChange={(e) =>
                    setParamValues((prev) => ({ ...prev, [param.name]: e.target.value }))
                  }
                  placeholder={
                    param.default !== null && param.default !== undefined
                      ? `default: ${String(param.default)}`
                      : ""
                  }
                  inputMode={param.type === "string" ? "text" : "decimal"}
                />
              </label>
            ))}
            <div>
              <button type="submit" disabled={run.isPending}>
                {run.isPending ? "Running…" : "Run query"}
              </button>{" "}
              {exportHref !== null && (
                <a href={exportHref} download>
                  Export CSV
                </a>
              )}
            </div>
          </form>
        )}
        {run.isError && <ErrorNotice error={run.error} />}
        {result !== null && (
          <>
            <ResultsTable
              columns={result.columns}
              rows={result.rows}
              caption={`${result.row_count} row(s) in ${result.duration_ms} ms.`}
            />
            <form
              onSubmit={(event) => {
                event.preventDefault();
                if (template !== null && saveName.trim() !== "") {
                  save.mutate({
                    template_key: template.key,
                    name: saveName.trim(),
                    params: boundParams(),
                  });
                }
              }}
            >
              <label>
                Save this query as
                <input
                  value={saveName}
                  onChange={(e) => setSaveName(e.target.value)}
                  placeholder="e.g. Weekly anomaly check"
                />
              </label>{" "}
              <button type="submit" disabled={save.isPending}>
                Save query
              </button>
            </form>
            {save.isError && <ErrorNotice error={save.error} />}
          </>
        )}
      </section>

      <section aria-label="Saved queries">
        <h3>Saved queries</h3>
        {savedQuery.isLoading ? (
          <p className="muted">Loading saved queries…</p>
        ) : savedQuery.error ? (
          <ErrorNotice error={savedQuery.error} />
        ) : (savedQuery.data ?? []).length === 0 ? (
          <p className="muted">No saved queries yet.</p>
        ) : (
          <table className="data" aria-label="Saved queries">
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col">Template</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {(savedQuery.data ?? []).map((saved) => (
                <tr key={saved.id}>
                  <td>{saved.name}</td>
                  <td>{saved.template_key}</td>
                  <td>
                    <button
                      type="button"
                      onClick={() => {
                        setTemplateKey(saved.template_key);
                        setParamValues(
                          Object.fromEntries(
                            Object.entries(saved.params).map(([k, v]) => [k, String(v)]),
                          ),
                        );
                        run.mutate({
                          template_key: saved.template_key,
                          params: saved.params,
                        });
                      }}
                    >
                      Run
                    </button>{" "}
                    <button
                      type="button"
                      disabled={removeSaved.isPending}
                      onClick={() => removeSaved.mutate(saved.id)}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section aria-label="Query history">
        <h3>History</h3>
        {historyQuery.isLoading ? (
          <p className="muted">Loading history…</p>
        ) : historyQuery.error ? (
          <ErrorNotice error={historyQuery.error} />
        ) : (historyQuery.data ?? []).length === 0 ? (
          <p className="muted">No queries run yet.</p>
        ) : (
          <table className="data" aria-label="Query history">
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Template</th>
                <th scope="col">Rows</th>
                <th scope="col">Duration</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {(historyQuery.data ?? []).map((runRow) => (
                <tr key={runRow.id}>
                  <td>
                    {runRow.created_at ? new Date(runRow.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—"}
                  </td>
                  <td>{runRow.template_key}</td>
                  <td>{runRow.row_count}</td>
                  <td>{runRow.duration_ms} ms</td>
                  <td>
                    <span className={`status-${runRow.status}`}>{runRow.status}</span>
                    {runRow.error ? ` — ${runRow.error}` : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}

function ResultsTable({
  columns,
  rows,
  caption,
}: {
  columns: string[];
  rows: Record<string, unknown>[];
  caption: string;
}) {
  return (
    <div>
      <p className="muted">{caption}</p>
      {rows.length === 0 ? (
        <p className="muted">No rows returned.</p>
      ) : (
        <table className="data" aria-label="Query results">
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
      )}
    </div>
  );
}
