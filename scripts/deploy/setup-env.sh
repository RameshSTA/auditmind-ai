#!/usr/bin/env bash
# Generates .env.prod with strong random secrets. Safe to re-run: refuses to overwrite.
#   scripts/deploy/setup-env.sh [site-address]      e.g. app.example.com   (default: http://localhost)
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT=.env.prod
if [ -e "$OUT" ]; then echo "$OUT already exists — refusing to overwrite (delete it to regenerate)." >&2; exit 1; fi
SITE="${1:-http://localhost}"
RP_ID="$(echo "$SITE" | sed -E 's#^https?://##; s#[:/].*##')"
case "$SITE" in http*) ORIGIN="$SITE" ;; *) ORIGIN="https://$SITE" ;; esac
rand() { openssl rand -hex 24; }
KEY="$(openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 2>/dev/null | awk 'NF{printf "%s\\n",$0}')"
umask 077
cat > "$OUT" <<EOF
# Evidline production secrets — generated $(date -u +%FT%TZ). NEVER commit this file.
SITE_ADDRESS=$SITE
HTTP_PORT=80
HTTPS_PORT=443
POSTGRES_PASSWORD=$(rand)
APP_DB_PASSWORD=$(rand)
NEO4J_PASSWORD=$(rand)
SESSION_SECRET=$(openssl rand -base64 48 | tr -d '\n')
BFF_SIGNING_KEY=$KEY
BFF_ISSUER=auditmind-bff
BFF_AUDIENCE=auditmind-api
# Self-service signup joins ONE shared workspace. true = anyone with the URL can create an account;
# set false for a private deployment once your people have accounts.
SELF_SIGNUP_ENABLED=true
# Skills library, MLOps experiments/model registry and sub-agents (the sidebar links to them).
# Set false to hide those surfaces; their pages will then show "not available".
EXPERIMENTAL_FEATURES=true
# Passkeys bind to your domain: set to the bare domain and its exact https origin.
WEBAUTHN_RP_ID=$RP_ID
WEBAUTHN_ORIGIN=$ORIGIN
# Optional: Anthropic API key for Ray and the agents. Leave empty to run without AI answers
# (everything else — uploads, risk scoring, findings, reports — works without it).
ANTHROPIC_API_KEY=
EOF
echo "Wrote $OUT (mode 600). Site address: $SITE"
