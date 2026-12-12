# Changelog

## v1.0.0 — first release

Evidline: full-population transaction testing, cited findings, and mandatory human sign-off.

**Product**
- Document ingestion and embedding; hybrid (keyword + semantic) search with citations.
- Anomaly scan (Benford, duplicate payment, split/threshold, round-dollar) and explainable risk scoring.
- Vendor resolution and a Neo4j knowledge graph, with an interactive 3D network explorer.
- Findings with a four-eyes confirmation rule, hash-chained audit trail, reports.
- Dashboards (KPI strip, animated trend / heat / vendor charts), command palette with live data search.
- Ray assistant and investigation agents (require `ANTHROPIC_API_KEY`).

**Platform**
- Production-style stack: `docker-compose.prod.yml` + Caddy (automatic HTTPS), BFF-signed RS256 tokens,
  Postgres row-level security, no host ports except the proxy.
- `scripts/deploy/`: `setup-env.sh`, `bootstrap.sh`, `seed-demo.sh`, `backup.sh` (restore-tested).
- Runbook: `docs/DEPLOYMENT.md`. Selling guide: `docs/SELLING_EVIDLINE.md`.

**Known limitations**
- No SOC 2 / ISO certification. Legal pages not lawyer-reviewed.
- Ray / agents need an AI model key; without it they report "AI model not connected".
- Accepted dependency advisories are listed in `docs/DEPLOYMENT.md`.
- Mobile layout and dark mode have not had a full visual pass. No Playwright/axe suite yet.
