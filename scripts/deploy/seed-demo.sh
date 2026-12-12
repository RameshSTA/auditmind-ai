#!/usr/bin/env bash
# Loads the demo workspace (18 documents, 170 transactions, vendor graph, risk scores, a confirmed
# finding and a report) into a RUNNING production-style stack, through the real API — the same path a
# user's upload takes. Creates two demo accounts (an Auditor and a Fraud Analyst reviewer: the
# four-eyes rule means the person who drafts a finding cannot confirm it) and saves their logins to
# .demo-credentials (mode 600, git-ignored).
#   scripts/deploy/seed-demo.sh [web-url]        default http://localhost:8080
set -euo pipefail
cd "$(dirname "$0")/../.."
WEB="${1:-http://localhost:8080}"
envval() { grep -E "^$1=" .env.prod | head -1 | cut -d= -f2-; }
BFF_SIGNING_KEY="$(envval BFF_SIGNING_KEY)"; BFF_ISSUER="$(envval BFF_ISSUER)"; BFF_AUDIENCE="$(envval BFF_AUDIENCE)"
CRED=.demo-credentials
umask 077
if [ ! -f "$CRED" ]; then
  printf 'AUDITOR_EMAIL=demo.auditor@example.com\nAUDITOR_PASSWORD=%s\nREVIEWER_EMAIL=demo.reviewer@example.com\nREVIEWER_PASSWORD=%s\n' \
    "$(openssl rand -base64 18 | tr -d '/+=')Aa1!" "$(openssl rand -base64 18 | tr -d '/+=')Aa1!" > "$CRED"
fi
. "./$CRED"

subject_for() {  # email password role name -> prints the account's token subject
  local jar; jar="$(mktemp)"
  curl -s -o /dev/null -c "$jar" -H 'content-type: application/json' \
    -d "{\"email\":\"$1\",\"password\":\"$2\",\"display_name\":\"$4\",\"role\":\"$3\"}" "$WEB/api/auth/register" || true
  curl -s -o /dev/null -c "$jar" -H 'content-type: application/json' \
    -d "{\"email\":\"$1\",\"password\":\"$2\"}" "$WEB/api/auth/login"
  curl -s -b "$jar" "$WEB/api/bff/session" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'
  rm -f "$jar"
}
AUD="$(subject_for "$AUDITOR_EMAIL" "$AUDITOR_PASSWORD" Auditor "Demo Auditor")"
REV="$(subject_for "$REVIEWER_EMAIL" "$REVIEWER_PASSWORD" FraudAnalyst "Demo Reviewer")"
echo "Accounts ready. Seeding (the first run downloads/loads the embedding model; allow a few minutes)…"
docker run --rm --network evidline_default \
  -v "$PWD/scripts:/scripts:ro" -v "$PWD/sample-data:/sample-data:ro" \
  -e AUDITMIND_API_URL=http://api:8000 \
  -e "AUDITMIND_SEED_SIGNING_KEY=$BFF_SIGNING_KEY" \
  -e "AUDITMIND_SEED_ISSUER=${BFF_ISSUER:-auditmind-bff}" -e "AUDITMIND_SEED_AUDIENCE=${BFF_AUDIENCE:-auditmind-api}" \
  -e "AUDITMIND_SEED_AUDITOR_SUBJECT=$AUD" -e "AUDITMIND_SEED_REVIEWER_SUBJECT=$REV" \
  --entrypoint python evidline-api /scripts/seed_sample_data.py
echo
echo "Demo workspace loaded. Sign in at $WEB with the logins in $CRED"
