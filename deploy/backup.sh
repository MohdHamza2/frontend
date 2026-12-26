#!/usr/bin/env sh
# Backs up the compose stack: the PostgreSQL database, the vector index and the stored files.
#   ENV_FILE=backend/data/compose.env deploy/backup.sh [output-dir]
# The API, the workers and the vector store are stopped for the copy (about a minute) so the three parts agree with each other.
# BACKUP_KEEP=14 also deletes all but the newest 14 timestamped backups next to this one (off by default).
# Schedule it from cron on the host, for example nightly at 02:30:
#   30 2 * * *  cd /srv/rag && ENV_FILE=prod.env BACKUP_KEEP=14 deploy/backup.sh >> /var/log/rag-backup.log 2>&1
# Keep JWT_SECRET and STORAGE_ENCRYPTION_KEY with the backup: files encrypted with a lost key cannot be read again.
set -eu
umask 077  # the dump holds password and key hashes, the archive the documents: readable by the owner only
OUT=${1:-backups/$(date +%Y%m%d-%H%M%S)}
mkdir -p "$OUT"
HOSTDIR=$(cd "$OUT" && (pwd -W 2>/dev/null || pwd))
export MSYS_NO_PATHCONV=1  # Git Bash on Windows would rewrite the container paths below
dc() { docker compose ${ENV_FILE:+--env-file "$ENV_FILE"} "$@"; }
# One backup or restore of a stack at a time: two at once would stop and start the same services under each other.
# The lock is in the project folder (not /tmp, where any local user could hold it) and named after the stack.
STACK=$(dc config 2>/dev/null | sed -n 's/^name: *//p' | head -n 1)
[ -n "$STACK" ] || { echo "cannot read the compose project (is ENV_FILE right?)" >&2; exit 1; }
LOCK="$PWD/.rag-stack-$STACK.lock"
mkdir "$LOCK" 2>/dev/null || { echo "another backup or restore of this stack is running (remove $LOCK if that run died)" >&2; exit 1; }
trap 'exit 130' INT TERM HUP  # sh runs the EXIT trap on a signal only when the signal makes it exit
trap 'rmdir "$LOCK"; dc up -d' EXIT  # the stack comes back even when a step below fails
dc stop proxy frontend backend worker
dc exec -T db pg_dump -U rag -Fc rag > "$OUT/db.dump"
dc stop qdrant
docker run --rm --volumes-from "$(dc ps -aq qdrant)" -v "$HOSTDIR:/backup" alpine tar czf /backup/qdrant.tgz -C /qdrant/storage .
# the downloaded models are a cache, not data
docker run --rm --volumes-from "$(dc ps -aq backend | head -n 1)" -v "$HOSTDIR:/backup" alpine tar czf /backup/files.tgz -C /data --exclude=./models .
for f in db.dump qdrant.tgz files.tgz; do [ -s "$OUT/$f" ] || { echo "backup incomplete: $OUT/$f is missing or empty" >&2; exit 1; }; done
gzip -t "$OUT/qdrant.tgz" "$OUT/files.tgz"
date -u +"%Y-%m-%dT%H:%M:%SZ" > "$OUT/complete"  # written last: a directory without it is a backup that did not finish
echo "backup written to $OUT"
# A backup on the same disk does not survive the disk. BACKUP_COPY_CMD is run with the folder as its last argument;
# tools that want the destination last (rclone, aws s3 sync) go in a small script of yours:
# BACKUP_COPY_CMD=/srv/rag/copy-off-host.sh. A failed copy fails the run, so cron reports it.
if [ -n "${BACKUP_COPY_CMD:-}" ]; then
  $BACKUP_COPY_CMD "$OUT" || { echo "BACKUP NOT COPIED OFF THE HOST: '$BACKUP_COPY_CMD $OUT' failed" >&2; exit 1; }
  echo "backup copied with $BACKUP_COPY_CMD"
fi
# only directories this script names (YYYYMMDD-HHMMSS) and has marked complete are ever removed
if [ -n "${BACKUP_KEEP:-}" ]; then
  ls -1d "$(dirname "$OUT")"/[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9] 2>/dev/null | sort -r | tail -n +"$((BACKUP_KEEP + 1))" | while read -r old; do
    # an `if`, not `&&`: a skipped folder must not become the exit status of the whole backup
    if [ -f "$old/complete" ]; then rm -rf "$old"; echo "removed old backup $old"; fi
  done
fi
