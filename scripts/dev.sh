#!/usr/bin/env bash
#
# One-command local dev startup (macOS and Linux). Brings up Postgres + Neo4j + the API and the
# agent-orchestrator (with the dev-auth overlay so the frontend's dev sign-in actually
# authenticates), seeds the fixed demo engagement and personas, then runs the frontend dev
# server in the foreground and opens it in the browser.
#
# Usage: ./scripts/dev.sh
# Stop:  Ctrl+C stops the frontend; run ./scripts/stop.sh to also stop the Docker services.
#
# Prerequisites: Docker (Desktop on macOS, Engine on Linux) running, Node.js + npm, Python
# 3.12 (only needed to seed the demo engagement — `make setup` creates the venv for it).
# No OpenAI/API key is needed for the core flow (upload → search → scan → findings →
# report): embeddings are local BGE-M3 and the rule engine + ML ensemble run in-process.
# An `AGENT_LLM_API_KEY` in the shell or a gitignored root `.env` is only needed for the
# AI Copilot and investigation-agent LLM calls; without it those return a clear typed
# error and everything else still works.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

BOLD='\033[1m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
RED='\033[0;31m'
RESET='\033[0m'

info()  { echo -e "${BOLD}==>${RESET} $1"; }
ok()    { echo -e "${GREEN}✓${RESET} $1"; }
warn()  { echo -e "${YELLOW}!${RESET} $1"; }
fail()  { echo -e "${RED}✗${RESET} $1"; exit 1; }

# --- 1. Preflight ---
info "Checking Docker..."
if ! docker info > /dev/null 2>&1; then
  fail "Docker isn't running. Start Docker Desktop, then re-run this script."
fi
ok "Docker is running"

command -v npm > /dev/null 2>&1 || fail "npm not found — install Node.js first (https://nodejs.org)."

# --- 2. Backend: Postgres, Neo4j, migrations, API + agent-orchestrator ---
# The agent service IS started here (it used to be skipped on the grounds that no UI was wired
# to it — that is no longer true: the Copilot panel and Investigations workspace both call it,
# and its HITL resume path is part of the product). Compose orders it after agent-migrate,
# which itself waits for the apps/api migration (FKs into identity.*). No LLM key is needed
# for it to boot — without AGENT_LLM_API_KEY it starts and every non-LLM step still works.
info "Starting backend services (Postgres, Neo4j, API, agent-orchestrator)..."
docker compose -f docker-compose.yml -f docker-compose.dev-auth.yml up -d \
  postgres neo4j migrate agent-migrate api agent-orchestrator

info "Waiting for the API to be ready..."
for i in $(seq 1 30); do
  if curl -sf http://localhost:8000/readyz > /dev/null 2>&1; then
    ok "API is ready (http://localhost:8000)"
    break
  fi
  if [ "$i" -eq 30 ]; then
    fail "API did not become ready in time. Run 'docker compose logs api' to see why."
  fi
  sleep 2
done

info "Waiting for the agent-orchestrator to be ready..."
agent_ready=0
for i in $(seq 1 30); do
  if curl -sf http://localhost:8001/readyz > /dev/null 2>&1; then
    ok "Agent-orchestrator is ready (http://localhost:8001)"
    agent_ready=1
    break
  fi
  sleep 2
done
if [ "$agent_ready" -eq 0 ]; then
  # Warn-only, not fatal: the core flow (upload → search → scan → findings → report) does
  # not need the agent service. Copilot and Investigations will fail until it is up — see
  # its logs with `docker compose logs agent-orchestrator`.
  warn "Agent-orchestrator did not become ready — continuing without it (Copilot and Investigations will be unavailable)."
  warn "Check: docker compose -f docker-compose.yml -f docker-compose.dev-auth.yml logs agent-orchestrator"
fi

# --- 3. Seed demo data (idempotent — safe to run every time) ---
# Needs a Python with `bcrypt` (an apps/api dependency, so its venv has it) and `psycopg`
# or `psycopg2` (NOT an apps/api dependency — nothing in `make setup` installs it, which
# is why the seed used to fail on a fresh machine with only a warning). Install the
# binary psycopg wheel into the venv as seed-only tooling when it is missing, so the
# seed step actually works instead of silently leaving the demo engagement unseeded
# (and sign-in broken) behind a warn-only log line.
if [ -x "apps/api/.venv/bin/python3" ]; then
  SEED_PYTHON="apps/api/.venv/bin/python3"
elif command -v python3.12 > /dev/null 2>&1; then
  info "apps/api/.venv not found — creating it once (needed to seed demo data)..."
  make setup > /tmp/auditmind_setup.log 2>&1 || fail "Setup failed — see /tmp/auditmind_setup.log"
  SEED_PYTHON="apps/api/.venv/bin/python3"
else
  warn "No apps/api/.venv and no python3.12 found — skipping demo data seed."
  warn "Install Python 3.12, then run: make setup && ./scripts/dev.sh"
  SEED_PYTHON=""
fi

if [ -n "$SEED_PYTHON" ]; then
  if ! "$SEED_PYTHON" -c "import psycopg" 2> /dev/null \
    && ! "$SEED_PYTHON" -c "import psycopg2" 2> /dev/null; then
    info "Installing psycopg (seed tooling only) into apps/api/.venv..."
    "$SEED_PYTHON" -m pip install -q "psycopg[binary]>=3.2,<4.0" > /tmp/auditmind_psycopg.log 2>&1 \
      || warn "Could not install psycopg — see /tmp/auditmind_psycopg.log (seed will fail with a clear error, not silently)"
  fi
fi

if [ -n "$SEED_PYTHON" ]; then
  info "Seeding demo engagement + personas..."
  AUDITMIND_SEED_DATABASE_URL="postgresql://auditmind:auditmind_local_dev_only@localhost:5433/auditmind" \
    "$SEED_PYTHON" apps/web/scripts/seed_dev.py > /tmp/auditmind_seed.log 2>&1 \
    && ok "Demo data seeded" \
    || warn "Seed script reported an issue — see /tmp/auditmind_seed.log (often harmless if data already exists)"
fi

# --- 4. Frontend deps ---
if [ ! -d "apps/web/node_modules" ]; then
  info "Installing frontend dependencies (first run only)..."
  (cd apps/web && npm install)
fi

# --- 5. Open the browser once the frontend is up, then run the dev server in the foreground ---
# `open` is macOS; `xdg-open` is the Linux equivalent; with neither, print the URL and move on.
open_url() {
  if command -v open > /dev/null 2>&1; then
    open "$1"
  elif command -v xdg-open > /dev/null 2>&1; then
    xdg-open "$1" > /dev/null 2>&1
  else
    echo "Open $1 in your browser."
  fi
}
(
  for i in $(seq 1 30); do
    if curl -sf http://localhost:3000 > /dev/null 2>&1; then
      open_url "http://localhost:3000"
      break
    fi
    sleep 1
  done
) &

echo ""
ok "Backend is up. Starting the frontend — this terminal will show its logs."
echo -e "   ${BOLD}http://localhost:3000${RESET} will open automatically in a moment."
echo -e "   Press ${BOLD}Ctrl+C${RESET} to stop the frontend. Run ${BOLD}./scripts/stop.sh${RESET} to also stop the backend."
echo ""

cd apps/web
AUDITMIND_DEV_AUTH=1 npm run dev
