# Knowledge graph — animated, interactive, real data only

The engagement's vendor/document/transaction/finding graph, drawn as a live
animated SVG network in the web app and served by two read-only endpoints in
`apps/api`'s `kg` context.

## Where it lives in the UI

- **Catalog → Network tab** — the full engagement graph, filterable by node type.
- **Investigations → an open investigation → Network** — the same graph with the
  investigation's working-set items (findings, transactions) ringed, so an
  auditor sees how a case item connects to the rest of the engagement.
- **Knowledge Graph workspace** (the pre-existing vendor panel) — vendor list,
  vendor 360°, resolve-vendors. The animated canvas is a *view* on the same
  data, not a second graph.

## Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/engagements/{engagement_id}/knowledge-graph/graph?limit=200&types=vendor,document` | Nodes + edges as JSON. `limit` 1–200, default 200. `types` is a comma-separated subset of `document,vendor,transaction,finding`; omit for all types. Response: `nodes`, `edges`, `source`, `truncated`, `total_nodes`, `counts`. |
| `GET` | `/v1/engagements/{engagement_id}/knowledge-graph/nodes/{node_type}/{node_id}/lineage` | One node's lineage chain as stages with items (see below). 400 for an unknown node type, 404 for a missing node. |

Both routes require engagement membership (`require_engagement_member(*CAN_READ_FINDINGS)`),
are documented in OpenAPI, and read only — no write endpoint exists.

**Audit logging:** reads are deliberately not audit-logged, following the
codebase convention (the catalog router's docstring: only writes are
audit-logged). The graph payload is a read model over data whose writes are
already audited (document upload, vendor resolution, finding creation).

## Data sources — never invented nodes

Every node and edge comes from real data:

- **Vendors + `paid` edges:** the Neo4j vendor store (`kg` context) — one
  Cypher query returning all `PAID` edges, ordered by vendor name then
  transaction date. Vendor display names are the first raw spelling of the
  same stable `neo4j_entity_id`.
- **Documents, findings, `cited by` edges:** Postgres — `ingestion.documents`,
  `reporting.findings`, and the `reporting.finding_evidence` ↔ chunks citation
  links.
- **Transactions + `flagged in` edges:** `risk.anomalies` (worst severity per
  transaction) joined to `risk.transactions` through the bridge tables
  (`kg.entity_candidates` + `entity_resolution_map`, same stable
  `neo4j_entity_id`).
- **Risk on a node** is derived from real severities: finding severity;
  transaction's worst anomaly; vendor's worst transaction anomaly; document's
  worst citing finding. A node with no severity is unrated (`risk: null`).

**Neo4j fallback:** if Neo4j is unreachable the service logs
`knowledge_graph_neo4j_unavailable` and falls back to the Postgres bridge
pairs for vendor↔transaction edges (`source: "postgres-fallback"` in the
payload, and the UI says so plainly). The graph never fabricates a node to
fill a gap — when the bridge tables have no pairs, the vendor side is empty.

## Lineage chains

`GET …/nodes/{node_type}/{node_id}/lineage` returns the node's real chain:

- **Document:** Document → Chunks → Embeddings → Findings → Reports.
- **Vendor:** Vendor → Transactions → Anomalies.
- **Transaction:** Transaction → Vendor → Anomalies → Latest risk score.
- **Finding:** Finding → Evidence documents → Reports.

## Performance — the cap and the cache

- **Cap:** at most **200 nodes per request** (`limit` 1–200; the UI always
  asks for 200). Node selection under the cap is deterministic: vendors by
  transaction count desc, findings by severity desc, documents by filename,
  transactions by amount desc. When the cap cuts nodes off the payload says
  `truncated: true` with `total_nodes`, and the UI says so plainly and tells
  the auditor to narrow the type filter. Edges whose endpoint was capped out
  are dropped — the graph never draws a dangling edge.
- **Cache:** a 60-second in-memory cache per (engagement, limit, types),
  invalidated on `resolve_vendors` (`invalidate_graph_cache`). It is a
  latency shield for repeated panel renders, not a consistency promise — a
  freshly uploaded document appears in the graph at most 60 seconds later.
  There is no ETag: the payload is small (sample data: tens of nodes) and the
  cap bounds the worst case.
- **SQL row caps:** documents/findings 200 rows, citation links 1,000 rows —
  the endpoint stays fast on the sample data because it never scans more than
  it can draw.

## Frontend

- `apps/web/src/lib/graph.ts` — pure deterministic force-directed layout
  (Fruchterman–Reingold, 140 iterations, seed = hash of sorted node ids), so
  the same engagement draws the same graph on every load. No graph library:
  ≤200 nodes does not justify one. Unit-tested in `tests/graph.test.ts`
  (determinism, bounds, no dangling edges, empty graph).
- `apps/web/src/components/KnowledgeGraphCanvas.tsx` — the animated SVG:
  critical/high-risk nodes pulse red, every edge carries a flowing dot
  (SMIL `animateMotion`, source → target), hover tooltip, click selects a
  node and the inspector below shows its details + lineage, drag nodes,
  pan/zoom (wheel zooms at the cursor without scrolling the page), filter by
  node type (refetches with the `types` param), cap + fallback notices.
  AuditMind design tokens throughout; light + dark via the existing tokens.
  Animation is gated behind `prefers-reduced-motion: no-preference` in
  `globals.css` — a user who asked for reduced motion gets a static graph.
- BFF routes mirror the API under
  `app/api/bff/engagements/[engagementId]/knowledge-graph/…` (graph + lineage).

## Honest limits

- The layout is a static force-directed picture, not a physics simulation —
  nodes do not repel while you drag them.
- The 60-second cache means a just-resolved vendor can take up to a minute to
  appear in the Network tab; the Knowledge Graph workspace's vendor list is
  the live view.
- Integration tests for the graph endpoints exist but need a live Postgres +
  Neo4j (same as the file's other integration tests) — they are skipped
  without Docker, so the live Neo4j path is unit-tested with fakes, not
  proven against a real Neo4j.
