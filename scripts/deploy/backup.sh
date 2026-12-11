#!/usr/bin/env bash
# Backs up Postgres (all data incl. audit trail) and uploaded evidence blobs into ./backups/<ts>/.
#   scripts/deploy/backup.sh
# Restore:  gunzip -c backups/<ts>/postgres.sql.gz | docker compose -p evidline --env-file .env.prod -f docker-compose.prod.yml exec -T postgres psql -U auditmind -d auditmind
# Neo4j (derived graph) is rebuildable from Postgres via POST .../knowledge-graph/resolve, so it is not dumped.
set -euo pipefail
cd "$(dirname "$0")/../.."
C="docker compose -p evidline --env-file .env.prod -f docker-compose.prod.yml"
DEST="backups/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$DEST"; umask 077
$C exec -T postgres pg_dump -U auditmind -d auditmind --no-owner | gzip > "$DEST/postgres.sql.gz"
$C exec -T api tar -C /data -cf - blobs | gzip > "$DEST/blobs.tar.gz"
# Fail loudly on an empty/invalid dump rather than leaving a false sense of safety.
gunzip -t "$DEST/postgres.sql.gz" && [ "$(gunzip -c "$DEST/postgres.sql.gz" | wc -c)" -gt 1000 ]
echo "Backup OK: $DEST ($(du -sh "$DEST" | cut -f1))"
# Keep the 14 most recent.
ls -1d backups/*/ 2>/dev/null | sort -r | tail -n +15 | while read -r old; do rm -rf "$old"; done
