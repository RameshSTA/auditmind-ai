#!/usr/bin/env bash
# One command to start AuditMind AI: ./run.sh   (stop: ./run.sh stop, restart only the web UI: ./run.sh web)
set -e
cd "$(dirname "$0")"
C="docker compose -f docker-compose.yml -f docker-compose.dev-auth.yml"

if [ "$1" = "stop" ]; then
  docker rm -f auditmind-web-dev 2>/dev/null || true
  $C down
  exit 0
fi

if [ "$1" != "web" ]; then
  $C up -d --build
  $C run --rm migrate
fi

docker rm -f auditmind-web-dev 2>/dev/null || true
docker run -d --name auditmind-web-dev -p 3100:3000 \
  -v "$PWD/apps/web:/src:ro" \
  -e AUDITMIND_API_BASE_URL=http://host.docker.internal:8000 \
  -e AUDITMIND_AGENT_API_BASE_URL=http://host.docker.internal:8001 \
  -e AUDITMIND_DEV_AUTH=1 -e NODE_ENV=development \
  -e NODE_OPTIONS=--max-old-space-size=1536 -e NEXT_TELEMETRY_DISABLED=1 \
  node:22.14.0-alpine sh -c 'mkdir /app && cd /src && tar cf - --exclude=node_modules --exclude=.next . | tar xf - -C /app && cd /app && npm ci && npx next dev -H 0.0.0.0 -p 3000'

echo
echo "Web is installing packages (about 1 minute). Then open:"
echo "http://localhost:3100/engagements/00000000-0000-0000-0000-0000000000e1"
