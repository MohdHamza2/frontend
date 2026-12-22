#!/usr/bin/env sh
# Backs up the compose stack: the PostgreSQL database, the vector index and the stored files.
#   ENV_FILE=backend/data/compose.env deploy/backup.sh [output-dir]
# The API and the vector store are stopped for the copy (about a minute) so the three parts agree with each other.
# Keep JWT_SECRET and STORAGE_ENCRYPTION_KEY with the backup: files encrypted with a lost key cannot be read again.
set -eu
OUT=${1:-backups/$(date +%Y%m%d-%H%M%S)}
mkdir -p "$OUT"
HOSTDIR=$(cd "$OUT" && (pwd -W 2>/dev/null || pwd))
export MSYS_NO_PATHCONV=1  # Git Bash on Windows would rewrite the container paths below
dc() { docker compose ${ENV_FILE:+--env-file "$ENV_FILE"} "$@"; }
trap 'dc up -d' EXIT  # the stack comes back even when a step below fails
dc stop proxy frontend backend
dc exec -T db pg_dump -U rag -Fc rag > "$OUT/db.dump"
dc stop qdrant
docker run --rm --volumes-from "$(dc ps -aq qdrant)" -v "$HOSTDIR:/backup" alpine tar czf /backup/qdrant.tgz -C /qdrant/storage .
# the downloaded models are a cache, not data
docker run --rm --volumes-from "$(dc ps -aq backend)" -v "$HOSTDIR:/backup" alpine tar czf /backup/files.tgz -C /data --exclude=./models .
echo "backup written to $OUT"
