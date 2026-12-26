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
# One backup or restore of a stack at a time: two at once would stop and start the same services under each other.
# The lock is in the project folder (not /tmp, where any local user could hold it) and named after the stack.
STACK=$(dc config 2>/dev/null | sed -n 's/^name: *//p' | head -n 1)
[ -n "$STACK" ] || { echo "cannot read the compose project (is ENV_FILE right?)" >&2; exit 1; }
LOCK="$PWD/.rag-stack-$STACK.lock"
mkdir "$LOCK" 2>/dev/null || { echo "another backup or restore of this stack is running (remove $LOCK if that run died)" >&2; exit 1; }
trap 'exit 130' INT TERM HUP  # sh runs the EXIT trap on a signal only when the signal makes it exit
trap 'rmdir "$LOCK"' EXIT
dc up -d --no-start
dc stop proxy frontend backend worker qdrant  # files must not change under a running service
dc start db
until dc exec -T db pg_isready -U rag -d rag >/dev/null 2>&1; do sleep 1; done
dc exec -T db pg_restore --list < "$IN/db.dump" > /dev/null
# into an empty database: tables added since the backup must not survive next to the older schema version
dc exec -T db dropdb -U rag --if-exists --force rag
dc exec -T db createdb -U rag rag
dc exec -T db pg_restore -U rag -d rag --no-owner --exit-on-error < "$IN/db.dump"
# A session is valid while its version equals the user's. The backup holds an older version number, so adding one could land
# on a number that was issued and then revoked after the backup (a password change, an earlier restore). Jump to a value
# no session ever carried: the clock, in 4-second steps (fits the 32-bit column until 2242).
revoke() {  # the data is restored at this point; if access cannot be revoked the stack must not come back as if it had been
  dc exec -T db psql -U rag -d rag -q -v ON_ERROR_STOP=1 -c "$1" && return 0
  echo "RESTORE STOPPED: $2 could not be revoked, so the stack was left stopped." >&2
  echo "Put a new JWT_SECRET in the env file (that ends every session), revoke API keys by hand in the api_keys table, then run: docker compose up -d" >&2
  exit 1
}
revoke "UPDATE users SET token_version = GREATEST(token_version + 1, (extract(epoch from now()) / 4)::int)" "sessions"
echo "all sessions ended: everyone signs in again"
if [ -z "${KEEP_API_KEYS:-}" ]; then
  revoke "UPDATE api_keys SET revoked = true WHERE NOT revoked" "API keys"
  echo "all API keys revoked: issue new ones"
fi
docker run --rm --volumes-from "$(dc ps -aq qdrant)" -v "$HOSTDIR:/backup:ro" alpine sh -c "find /qdrant/storage -mindepth 1 -delete && tar xzf /backup/qdrant.tgz -C /qdrant/storage"
docker run --rm --volumes-from "$(dc ps -aq backend | head -n 1)" -v "$HOSTDIR:/backup:ro" alpine sh -c "rm -rf /data/files /data/tables && tar xzf /backup/files.tgz -C /data"
dc up -d
echo "restored from $IN"
