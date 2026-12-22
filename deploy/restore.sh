#!/usr/bin/env sh
# Restores a backup made by deploy/backup.sh into the compose stack, replacing what is there.
#   ENV_FILE=backend/data/compose.env deploy/restore.sh <backup-dir>
# Use the same JWT_SECRET, POSTGRES_PASSWORD and STORAGE_ENCRYPTION_KEY as the stack that was backed up.
# A backup does not know what was revoked after it was taken, so a restore ends every session and revokes every API key:
# people sign in again and keys are issued again. KEEP_API_KEYS=1 keeps the keys (moving to a new host, nothing revoked since).
# Passwords changed after the backup are back to their older value: reset them.
set -eu
IN=${1:?usage: restore.sh <backup-dir>}
HOSTDIR=$(cd "$IN" && (pwd -W 2>/dev/null || pwd))
export MSYS_NO_PATHCONV=1
dc() { docker compose ${ENV_FILE:+--env-file "$ENV_FILE"} "$@"; }
# Everything below replaces live data, so a missing or cut-off backup has to be found first.
for f in db.dump qdrant.tgz files.tgz; do [ -s "$IN/$f" ] || { echo "missing or empty: $IN/$f" >&2; exit 1; }; done
gzip -t "$IN/qdrant.tgz" "$IN/files.tgz"
dc up -d --no-start
dc stop proxy frontend backend worker qdrant  # files must not change under a running service
dc start db
until dc exec -T db pg_isready -U rag -d rag >/dev/null 2>&1; do sleep 1; done
dc exec -T db pg_restore --list < "$IN/db.dump" > /dev/null
# into an empty database: tables added since the backup must not survive next to the older schema version
dc exec -T db dropdb -U rag --if-exists --force rag
dc exec -T db createdb -U rag rag
dc exec -T db pg_restore -U rag -d rag --no-owner --exit-on-error < "$IN/db.dump"
dc exec -T db psql -U rag -d rag -q -c "UPDATE users SET token_version = token_version + 1" \
  && echo "all sessions ended: everyone signs in again" || echo "could not end sessions (a backup from before sessions were revocable)" >&2
if [ -z "${KEEP_API_KEYS:-}" ]; then
  dc exec -T db psql -U rag -d rag -q -c "UPDATE api_keys SET revoked = true WHERE NOT revoked" && echo "all API keys revoked: issue new ones"
fi
docker run --rm --volumes-from "$(dc ps -aq qdrant)" -v "$HOSTDIR:/backup:ro" alpine sh -c "find /qdrant/storage -mindepth 1 -delete && tar xzf /backup/qdrant.tgz -C /qdrant/storage"
docker run --rm --volumes-from "$(dc ps -aq backend)" -v "$HOSTDIR:/backup:ro" alpine sh -c "rm -rf /data/files /data/tables && tar xzf /backup/files.tgz -C /data"
dc up -d
echo "restored from $IN"
