"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { bffGet, bffPost } from "@/lib/client-api";
import type {
  ExternalMcpServer,
  McpCallLogEntry,
  McpServerSummary,
} from "@/lib/types";
import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";

/**
 * MCP servers / clients management (Wave 5): the built-in servers
 * (ledger, documents, knowledge-graph — read-only first, writes
 * approval-gated), the allow-list of external MCP servers (a
 * client's SharePoint/Drive), and the call log — the audit evidence
 * that every MCP call happened.
 *
 * Adding or disabling an external server is an admin act: the form and the
 * Disable button are shown to every member, but the API enforces the admin
 * gate and a non-admin gets an honest error instead of a silent no-op.
 */
export function McpPanel({
  engagementId,
  initialServers,
  initialExternalServers,
  initialCallLog,
}: {
  engagementId: string;
  initialServers?: McpServerSummary[];
  initialExternalServers?: ExternalMcpServer[];
  initialCallLog?: McpCallLogEntry[];
}) {
  const serversQuery = useQuery({
    queryKey: ["mcp-servers"],
    queryFn: () => bffGet<McpServerSummary[]>("/api/bff/mcp/servers"),
    initialData: initialServers,
  });
  const externalQuery = useQuery({
    queryKey: ["mcp-external-servers"],
    queryFn: () =>
      bffGet<ExternalMcpServer[]>("/api/bff/mcp/external/servers"),
    initialData: initialExternalServers,
  });
  const logQuery = useQuery({
    queryKey: ["mcp-call-log", engagementId],
    queryFn: () =>
      bffGet<McpCallLogEntry[]>(
        `/api/bff/engagements/${engagementId}/mcp/call-log`,
      ),
    initialData: initialCallLog,
  });

  const servers = serversQuery.data ?? [];
  const externalServers = externalQuery.data ?? [];
  const entries = logQuery.data ?? [];

  const queryClient = useQueryClient();
  const toast = useToast();
  const [newName, setNewName] = useState("");
  const [newUrl, setNewUrl] = useState("");

  const addExternal = useMutation({
    mutationFn: () =>
      bffPost<ExternalMcpServer>("/api/bff/mcp/external/servers", {
        name: newName.trim(),
        url: newUrl.trim(),
      }),
    onSuccess: (server) => {
      toast.show(`External MCP server "${server.name}" added to the allow-list.`);
      setNewName("");
      setNewUrl("");
      void queryClient.invalidateQueries({ queryKey: ["mcp-external-servers"] });
    },
    onError: (err) => toast.show(`Could not add server: ${err.message}`),
  });

  const disableExternal = useMutation({
    mutationFn: (serverId: string) =>
      bffPost<{ status: string }>(
        `/api/bff/mcp/external/servers/${serverId}/disable`,
        {},
      ),
    onSuccess: () => {
      toast.show("External MCP server disabled — it can no longer be called.");
      void queryClient.invalidateQueries({ queryKey: ["mcp-external-servers"] });
    },
    onError: (err) => toast.show(`Could not disable server: ${err.message}`),
  });

  return (
    <div className="panel-stack">
      <section>
        <h2>MCP tools</h2>
        <p className="lede mt-1">
          AuditMind&apos;s tools, exposed over the Model Context Protocol.
          Built-in servers are read-only first — the only writes are a
          draft finding (which waits for human sign-off) and an approval
          request (which never executes the write itself). Every call is
          logged below and in the hash-chained audit trail.
        </p>
      </section>

      <section>
        <h3>Built-in servers</h3>
        {serversQuery.isLoading ? <SkeletonCards count={1} /> : null}
        {serversQuery.error ? <ErrorNotice error={serversQuery.error} /> : null}
        <div className="grid gap-3">
          {servers.map((server) => (
            <article key={server.name} className="card">
              <strong>{server.name}</strong>
              <p className="mb-1 mt-1">{server.description}</p>
              <p className="muted text-sm">Tools: {server.tools.join(", ")}</p>
            </article>
          ))}
        </div>
      </section>

      <section>
        <h3>External servers — allow-list</h3>
        <p className="muted">
          External MCP servers (a client&apos;s SharePoint/Drive) are only
          reachable when they are on this allow-list and active. Adding
          one is an admin act; credentials are supplied per call and never
          stored. URLs must be https (http is allowed only for localhost).
        </p>
        <form
          className="mt-3 flex flex-wrap gap-2.5"
          onSubmit={(e) => {
            e.preventDefault();
            if (newName.trim() && newUrl.trim()) addExternal.mutate();
          }}
        >
          <input
            className="field max-w-[220px]"
            placeholder="Server name"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            aria-label="External server name"
          />
          <input
            className="field max-w-[420px]"
            placeholder="https://…"
            value={newUrl}
            onChange={(e) => setNewUrl(e.target.value)}
            aria-label="External server URL"
          />
          <button
            className="btn btn-primary"
            type="submit"
            disabled={addExternal.isPending || !newName.trim() || !newUrl.trim()}
          >
            Add to allow-list
          </button>
        </form>
        {externalQuery.isLoading ? <SkeletonCards count={1} /> : null}
        {externalQuery.error ? <ErrorNotice error={externalQuery.error} /> : null}
        {externalServers.length === 0 && !externalQuery.isLoading ? (
          <p className="muted">No external MCP servers allow-listed.</p>
        ) : null}
        <div className="grid gap-3">
          {externalServers.map((server) => (
            <article key={server.id} className="card">
              <div className="flex items-center gap-2">
                <strong>{server.name}</strong>
                <span
                  className={
                    server.status === "active"
                      ? "status-confirmed"
                      : "status-rejected"
                  }
                >
                  {server.status}
                </span>
                {server.status === "active" ? (
                  <button
                    type="button"
                    className="btn ml-auto"
                    onClick={() => disableExternal.mutate(server.id)}
                    disabled={disableExternal.isPending}
                  >
                    Disable
                  </button>
                ) : null}
              </div>
              <p className="muted mt-1 text-sm">{server.url}</p>
            </article>
          ))}
        </div>
      </section>

      <section>
        <h3>Call log</h3>
        {logQuery.isLoading ? <SkeletonCards count={1} /> : null}
        {logQuery.error ? <ErrorNotice error={logQuery.error} /> : null}
        {entries.length === 0 && !logQuery.isLoading ? (
          <p className="muted">No MCP calls recorded for this engagement yet.</p>
        ) : null}
        {entries.length > 0 ? (
          <table className="data" aria-label="MCP call log">
            <thead>
              <tr>
                <th>Server</th>
                <th>Tool</th>
                <th>Status</th>
                <th>Duration</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((entry) => (
                <tr key={entry.id}>
                  <td className="mono text-xs">{entry.server_name}</td>
                  <td className="mono text-xs">{entry.tool_name}</td>
                  <td>
                    <span className={`status-${entry.status}`}>
                      {entry.status}
                    </span>
                  </td>
                  <td className="text-xs">{entry.duration_ms} ms</td>
                  <td className="text-xs">
                    {entry.result_summary ?? entry.error ?? "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </section>
    </div>
  );
}
