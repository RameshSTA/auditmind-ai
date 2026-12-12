# Deploying Evidline

One server, Docker Compose, automatic HTTPS. Everything below was run and verified on a clean
machine (`docker-compose.prod.yml`, project name `evidline`).

## What runs

| Service | Role | Exposed? |
|---|---|---|
| **caddy** | HTTPS reverse proxy, auto Let's Encrypt | **80 / 443 only** |
| web | Next.js app + BFF (signs sessions, mints API tokens) | private |
| api, worker | FastAPI + background jobs | private |
| agent-orchestrator | Ray / LangGraph service | private |
| postgres (pgvector), neo4j, redis | data | private |
| otel-collector, prometheus | metrics | private |

## Server sizing

Minimum **4 vCPU / 8 GB RAM / 40 GB disk** (the embedding model alone needs ~2 GB; the API peaked at
~1.7 GB while loading it). Region: pick the one closest to your users (e.g. Sydney for Australia).
Open **only** ports 80 and 443 (plus SSH) in the firewall.

## First deploy

1. Point a DNS **A record** for your domain (e.g. `app.example.com`) at the server's IP.
2. Install Docker + the compose plugin; clone the repo.
3. Generate secrets (random DB passwords, session secret, RSA signing key) — never reuse dev values:
   ```bash
   scripts/deploy/setup-env.sh app.example.com     # writes .env.prod (mode 600)
   ```
4. Start everything:
   ```bash
   docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build
   ```
5. Create the shared workspace that signups join (once):
   ```bash
   scripts/deploy/bootstrap.sh "Your Organisation"
   ```
6. Open `https://app.example.com`, create your account.
7. **Private deployment?** Set `SELF_SIGNUP_ENABLED=false` in `.env.prod` and re-run step 4, otherwise
   anyone who finds the URL can create an account in your workspace.

Optional demo data (sales demos / pilots only — never on a client's real workspace):
`scripts/deploy/seed-demo.sh https://app.example.com` loads 18 documents, 170 transactions, findings and a dashboard
and writes two demo logins to `.demo-credentials`.

Optional: set `ANTHROPIC_API_KEY` in `.env.prod` to enable Ray's AI answers and the investigation agents, then
`docker compose -f docker-compose.prod.yml --env-file .env.prod up -d agent-orchestrator`. Without it, Ray shows
"AI model not connected" and everything else keeps working.

## Run it locally on a Mac first

```bash
scripts/deploy/setup-env.sh http://localhost
sed -i '' 's/^HTTP_PORT=80/HTTP_PORT=8080/' .env.prod
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build
scripts/deploy/bootstrap.sh
open http://localhost:8080
```

Docker Desktop needs **≥ 4 GB RAM** (Settings → Resources); first start downloads the embedding model.

## How sign-in works (production)

The API's login (password + optional TOTP/passkey/SSO) authenticates the person. The web BFF then holds
a **signed** session cookie and, per request, mints a 10-minute access token signed with its own RSA key
(`BFF_SIGNING_KEY`). The API and agent verify it against the BFF's public key at
`http://web:3000/api/auth/jwks` — reachable only on the private network (Caddy returns 404 for it
publicly). The web process refuses to start in production without `SESSION_SECRET` (≥ 32 chars) and a
valid `BFF_SIGNING_KEY`. Dev-auth is rejected outside development by both web and API.

## Operations

- **Backup** (Postgres + evidence files; restore-tested): `scripts/deploy/backup.sh` — schedule it daily
  with cron and copy `backups/` off the server. Restore command is in the script header. The Neo4j graph is
  derived data and is rebuilt from Postgres.
- **Update:** `git pull && docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build`
  (migrations run automatically before the API starts).
- **Logs:** `docker compose -p evidline logs -f api` (rotated, 10 MB × 5 per service).
- **Health:** `docker compose -p evidline ps` — all long-running services should show `healthy`.
- **Rotate secrets:** edit `.env.prod`, re-run `up -d`. Changing `SESSION_SECRET` or `BFF_SIGNING_KEY`
  signs everyone out; changing DB passwords requires also altering the DB role (don't, unless needed).

## Known, accepted risks (review before going public)

- **PostCSS advisories** (build-time only; the app processes its own CSS). Clearing them needs the Next 16 major.
- **Starlette 0.46** advisories (static files on Windows, multipart/form limits, Host-header path
  injection) — low exposure here; Caddy fronts all traffic. Fix requires a FastAPI major upgrade that
  changed webhook behaviour, so it was deliberately not taken blind.
- **python-jose / ecdsa** have no upstream fix; JWT algorithms are pinned to RS/ES so the HS256
  key-confusion issue is not reachable.
- Signup is a single shared workspace (see step 7). Multi-tenant onboarding is not built.
- No trademark clearance has been done for the name "Evidline".
