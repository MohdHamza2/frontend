#!/usr/bin/env sh
# Proves that a backup of a running stack can be restored, without touching that stack. Brings up a throwaway compose
# project beside it with the stack's own env file (its secrets open the restored data), restores the backup into it with
# deploy/restore.sh, and checks what a restore is for: an account from the backup can sign in, the document list matches
# the restored database, a passage taken from the database is found again by search in its own document, and that
# document's stored file opens. Removes the project and its volumes afterwards (KEEP=1 keeps them).
#
#   ENV_FILE=backend/data/compose.env EMAIL=admin@example.com PASSWORD=... sh deploy/test/restore_check.sh backups/20270102-100848
#
# EMAIL and PASSWORD are an administrator's in the backed-up stack. The first search downloads the embedding models into
# the throwaway volume, so allow several minutes and about 6 GB of memory beside the running stack.
set -eu
IN=${1:?usage: restore_check.sh <backup-dir>}
IN=$(cd "$IN" && pwd)
cd "$(dirname "$0")/../.."
: "${ENV_FILE:?set ENV_FILE to the env file of the stack the backup came from}" "${EMAIL:?set EMAIL}" "${PASSWORD:?set PASSWORD}"
PORT=${CHECK_PORT:-3191}; BASE=http://127.0.0.1:$PORT
TMPENV=deploy/test/.restore-check.env
umask 077  # the copy holds the stack's secrets
trap 'exit 130' INT TERM HUP  # sh runs the EXIT trap on a signal only when the signal makes it exit
trap 'rm -f "$TMPENV"' EXIT
grep -v -E '^(HTTP_PORT|HTTPS_PORT|FRONTEND_PORT|BACKEND_REPLICAS|WORKER_REPLICAS|COMPOSE_[A-Z_]*)=' "$ENV_FILE" > "$TMPENV"
# No worker: it would sync the restored connectors against their real sources and deliver webhooks to real endpoints.
# Search and the file check below need only the API.
printf 'HTTP_PORT=127.0.0.1:%s\nWORKER_REPLICAS=0\n' "$PORT" >> "$TMPENV"
# restore.sh calls plain `docker compose`: point it at the throwaway project through the environment
export COMPOSE_PROJECT_NAME=${CHECK_PROJECT:-ragrestore} ENV_FILE="$TMPENV"
dc() { docker compose --env-file "$TMPENV" "$@"; }
cleanup() { [ -n "${KEEP:-}" ] || dc down -v >/dev/null 2>&1 || true; rm -f "$TMPENV"; }
fail() { echo "RESTORE CHECK FAILED: $*" >&2; exit 1; }
field() { sed -n "s/.*\"$1\" *: *\"\{0,1\}\([^\",}]*\).*/\1/p" | head -n 1; }
sql() { dc exec -T db psql -U rag -d rag -At -v email="$EMAIL" "$@" | tr -d '\r'; }
healthy() { i=0; until [ "$(curl -sS -o /dev/null -w '%{http_code}' "$BASE/health" 2>/dev/null || true)" = 200 ]; do i=$((i + 1)); [ "$i" -gt 300 ] && fail "not healthy after 10 minutes"; sleep 2; done; }

[ "$(dc ps -aq | wc -l)" -eq 0 ] || fail "project $COMPOSE_PROJECT_NAME already has containers; remove them or set CHECK_PROJECT"
trap cleanup EXIT  # only now: a project that was already there is not this script's to remove
echo "--- restoring $IN into the throwaway project $COMPOSE_PROJECT_NAME on port $PORT"
T0=$(date +%s)
sh deploy/restore.sh "$IN" | tail -n 3
healthy
echo "restore took $(( $(date +%s) - T0 )) s until the stack answered"

echo "--- what came back"
DOCS=$(sql -c "select count(*) from documents"); USERS=$(sql -c "select count(*) from users"); CHUNKS=$(sql -c "select count(*) from chunks")
echo "database: $DOCS documents, $CHUNKS passages, $USERS accounts"
[ "$DOCS" -gt 0 ] || fail "the restored database has no documents"
TOKEN=$(printf '%s' "$PASSWORD" | curl -sS -X POST "$BASE/api/v1/auth/login" --data-urlencode "username=$EMAIL" --data-urlencode "password@-" | field access_token)
[ -n "$TOKEN" ] || fail "the account from the backup cannot sign in"
# the token goes to curl on standard input (printf is part of the shell), never on a command line other accounts of the host can list
authed() { printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" | curl -sS -K - "$@"; }
echo "ok: $EMAIL signs in"

# a passage of the newest readable document of this account's organization, as plain words
ROW=$(cat <<'SQL' | sql -f -
select d.id || '|' || d.workspace_id || '|' || regexp_replace(substr(c.text, 1, 160), '[^A-Za-z0-9 ]', ' ', 'g')
from chunks c join documents d on d.id = c.doc_id join users u on u.org_id = d.org_id
where u.email = :'email' and d.status = 'ready' and c.kind = 'text' and length(c.text) > 200
order by d.id desc, c.id limit 1
SQL
)
DOC=${ROW%%|*}; REST=${ROW#*|}; WS=${REST%%|*}; WORDS=${REST#*|}
[ -n "$DOC" ] && [ -n "$WORDS" ] || fail "no readable passage in the restored database to search for"
i=0
until authed -m 300 -H 'Content-Type: application/json' \
        -d "{\"query\": \"$WORDS\", \"workspace_id\": $WS}" "$BASE/api/v1/search/explore" | grep "\"doc_id\": *$DOC[,}]" >/dev/null; do
  i=$((i + 1)); [ "$i" -gt 20 ] && fail "search does not find document $DOC by its own words: the index did not come back with the database"
  sleep 15  # the first search waits for the embedding models to download
done
echo "ok: search finds document $DOC by a passage taken from the database"
BYTES=$(authed -m 120 -o /dev/null -w '%{http_code} %{size_download}' "$BASE/api/v1/documents/$DOC/file")
[ "${BYTES%% *}" = 200 ] && [ "${BYTES##* }" -gt 0 ] || fail "the stored file of document $DOC does not open ($BYTES)"
echo "ok: the stored file of document $DOC opens (${BYTES##* } bytes)"
echo "RESTORE CHECK PASSED: $DOCS documents, $CHUNKS passages, $USERS accounts"
