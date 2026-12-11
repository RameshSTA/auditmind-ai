#!/usr/bin/env bash
# One-time (idempotent) first-run setup: creates the tenant + the shared workspace engagement that
# self-service signup joins. Without it, signup fails on a fresh database (nothing to join).
#   scripts/deploy/bootstrap.sh ["Workspace name"]
set -euo pipefail
cd "$(dirname "$0")/../.."
NAME="${1:-Evidline Workspace}"
ENG="00000000-0000-0000-0000-0000000000e1"      # AUDITMIND_DEFAULT_ENGAGEMENT_ID default
TEN="00000000-0000-0000-0000-0000000000a1"
docker compose -p evidline --env-file .env.prod -f docker-compose.prod.yml exec -T postgres \
  psql -v ON_ERROR_STOP=1 -U auditmind -d auditmind -v name="$NAME" <<SQL
INSERT INTO identity.tenants (id, name) VALUES ('$TEN', 'Evidline') ON CONFLICT (id) DO NOTHING;
INSERT INTO identity.engagements (id, tenant_id, name) VALUES ('$ENG', '$TEN', :'name')
  ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name;
SQL
echo "Workspace ready: $NAME ($ENG)"
