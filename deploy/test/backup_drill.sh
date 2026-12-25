#!/usr/bin/env sh
# Backup and restore drill on a throwaway stack (project "ragdrill", stand-in model): takes real backups with
# deploy/backup.sh, loses data, restores with deploy/restore.sh, and checks what a restore promises:
# the data and the search index are back, old sessions and API keys stop working (or keys are kept on request),
# old backups are pruned and nothing else is, and a damaged backup is refused before anything is replaced.
# Prints how long each restore took until the stack answered again. Removes the project afterwards (KEEP=1 keeps it).
set -eu
cd "$(dirname "$0")/../.."
PORT=${DRILL_PORT:-3190}; BASE=http://localhost:$PORT
ENVF=deploy/test/.drill.env; OUT=deploy/test/.drill-backups
EMAIL=drill-admin@example.test; PASSWORD=$(openssl rand -hex 12)
printf 'JWT_SECRET=%s\nPOSTGRES_PASSWORD=%s\nBOOTSTRAP_ADMIN_EMAIL=%s\nBOOTSTRAP_ADMIN_PASSWORD=%s\nHTTP_PORT=127.0.0.1:%s\nWORKER_REPLICAS=2\n' \
  "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" "$EMAIL" "$PASSWORD" "$PORT" > "$ENVF"
# the backup and restore scripts call plain `docker compose`: point them at this project through the environment
export COMPOSE_PROJECT_NAME=ragdrill COMPOSE_PATH_SEPARATOR=: COMPOSE_FILE=docker-compose.yml:deploy/test/compose.ci.yml ENV_FILE="$ENVF"
export EMAIL PASSWORD BASE
dc() { docker compose --env-file "$ENVF" "$@"; }
cleanup() { [ -n "${KEEP:-}" ] || dc down -v >/dev/null 2>&1 || true; rm -rf "$ENVF" "$OUT"; }
trap cleanup EXIT
has() { grep "$@" >/dev/null; }  # reads to the end, unlike grep -q, so curl is not cut off mid-response
fail() { echo "DRILL FAILED: $*" >&2; exit 1; }
field() { sed -n "s/.*\"$1\" *: *\"\{0,1\}\([^\",}]*\).*/\1/p" | head -n 1; }
code() { curl -sS -o /dev/null -w '%{http_code}' "$@"; }
healthy() { i=0; until [ "$(code "$BASE/health" 2>/dev/null || true)" = 200 ]; do i=$((i + 1)); [ "$i" -gt 150 ] && fail "not healthy after 5 minutes"; sleep 2; done; }
login() { curl -sS -X POST "$BASE/api/v1/auth/login" --data-urlencode "username=$EMAIL" --data-urlencode "password=$PASSWORD" | field access_token; }
cites() { curl -sS -N -H "Authorization: Bearer $1" -H 'Content-Type: application/json' -d "{\"query\": \"How often is the smoke test pump SP-$RUN inspected?\"}" "$BASE/api/v1/chat/ask" | has "\"filename\": *\"$NAME\""; }

rm -rf "$OUT"; mkdir -p "$OUT"
dc up -d --build --wait --wait-timeout 900
NAME=$(KEEP_DOC=1 sh deploy/test/smoke.sh | tee /dev/stderr | sed -n 's/^kept: //p')
[ -n "$NAME" ] || fail "the smoke test left no document"
RUN=${NAME#smoke-}; RUN=${RUN%.txt}
TOKEN=$(login)
KEY=$(curl -sS -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"name": "drill"}' "$BASE/api/v1/apikeys" | field key)
[ "$(code -H "X-API-Key: $KEY" "$BASE/api/v1/workspaces")" = 200 ] || fail "the new API key does not work"

echo "--- backups, keeping the newest 2"
mkdir -p "$OUT/20200101-000000" "$OUT/keep-me"  # an unfinished backup and somebody else's folder: neither may be pruned
for n in 1 2 3; do
  # the off-host copy command fails the first time: the run must fail and say so, with the backup itself finished
  if [ $n = 1 ]; then COPY=false; else COPY="test -d"; fi
  LOG=$(BACKUP_KEEP=2 BACKUP_COPY_CMD="$COPY" sh deploy/backup.sh "$OUT/$(date +%Y%m%d-%H%M%S)" 2>&1) && RC=0 || RC=$?
  echo "$LOG" | tail -n 2
  if [ $n = 1 ]; then { [ $RC -ne 0 ] && echo "$LOG" | grep -q "NOT COPIED"; } || fail "a failed off-host copy did not fail the backup run"
  else { [ $RC -eq 0 ] && echo "$LOG" | grep -q "backup copied"; } || fail "the off-host copy command was not run"; fi
  healthy
done
[ "$(ls -1d "$OUT"/2*/complete | wc -l)" -eq 2 ] || fail "expected 2 finished backups, found: $(ls "$OUT")"
[ -d "$OUT/20200101-000000" ] && [ -d "$OUT/keep-me" ] || fail "pruning removed a folder that was not a finished backup"
LATEST=$(dirname "$(ls -1d "$OUT"/2*/complete | sort | tail -n 1)")
echo "ok: 3 backups taken, the oldest was pruned, the unfinished one and the foreign folder were left alone; a failing copy command failed its run"
echo "    newest: $(du -sh "$LATEST" | cut -f1) in $(ls "$LATEST" | tr '\n' ' ')"

echo "--- a second backup or restore is refused while one is running"
LOCKDIR="$PWD/.rag-stack-$COMPOSE_PROJECT_NAME.lock"; mkdir "$LOCKDIR"
if sh deploy/restore.sh "$LATEST" >/dev/null 2>&1 || sh deploy/backup.sh "$OUT/never" >/dev/null 2>&1; then rmdir "$LOCKDIR"; fail "a backup or restore ran beside another one"; fi
[ -d "$LOCKDIR" ] || fail "a refused run removed the other run's lock"
rmdir "$LOCKDIR"; [ ! -e "$OUT/never/db.dump" ] || fail "a refused backup wrote a dump"; rm -rf "$OUT/never"
healthy; cites "$TOKEN" || fail "a refused run changed the running stack"
echo "ok: both refused, the stack is untouched"

echo "--- a damaged backup is refused before anything is replaced"
cp -r "$LATEST" "$OUT/damaged"; head -c 2000 "$LATEST/qdrant.tgz" > "$OUT/damaged/qdrant.tgz"
if sh deploy/restore.sh "$OUT/damaged" >/dev/null 2>&1; then fail "a truncated backup was restored"; fi
healthy; cites "$TOKEN" || fail "the refused restore changed the running stack"
echo "ok: refused, the stack is untouched and the old session still works"

echo "--- lose the document, then restore keeping API keys (a move to a new host)"
DOC=$(curl -sS -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/documents?q=$NAME" | sed -n 's/^\[{"id": *\([0-9]*\).*/\1/p')
[ "$(code -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/documents/$DOC")" = 200 ] || fail "could not delete $NAME"
if cites "$TOKEN"; then fail "the deleted document is still cited"; fi
T0=$(date +%s); KEEP_API_KEYS=1 sh deploy/restore.sh "$LATEST" | tail -n 3; healthy
echo "restore took $(( $(date +%s) - T0 )) s until the stack answered"
[ "$(code -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/workspaces")" = 401 ] || fail "a session from before the restore still works"
[ "$(code -H "X-API-Key: $KEY" "$BASE/api/v1/workspaces")" = 200 ] || fail "KEEP_API_KEYS=1 did not keep the key"
TOKEN=$(login); [ -n "$TOKEN" ] || fail "cannot sign in after the restore"
cites "$TOKEN" || fail "the restored document is not found by search"
echo "ok: document and index are back, the old session is refused, the key was kept, sign-in works"

echo "--- restore again with the defaults"
T0=$(date +%s); sh deploy/restore.sh "$LATEST" | tail -n 3; healthy
echo "restore took $(( $(date +%s) - T0 )) s until the stack answered"
[ "$(code -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/workspaces")" = 401 ] || fail "a session issued after the first restore survived the second"
[ "$(code -H "X-API-Key: $KEY" "$BASE/api/v1/workspaces")" = 401 ] || fail "an API key from the backup still works"
[ "$(dc ps -q worker | wc -l)" -eq 2 ] || fail "the restore did not bring back both workers"
EXPECT_DOC=$NAME sh deploy/test/smoke.sh | tail -n 1
echo "BACKUP DRILL PASSED"
