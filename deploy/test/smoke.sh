#!/usr/bin/env sh
# Smoke test of a running stack, through its public entry point: health, sign-in, upload, indexing by a worker,
# a cited answer, and that internals are not exposed. Needs only sh and curl.
#   BASE=http://localhost:3000 EMAIL=admin@example.com PASSWORD=... deploy/test/smoke.sh
# KEEP_DOC=1 leaves the uploaded document in place; EXPECT_DOC=<name> also requires an earlier run's document to exist
# (used to check that data survives a restart). CURL_OPTS passes extra curl options, e.g. "--cacert root.crt".
set -eu
BASE=${BASE:-http://localhost:3000}
c() { curl -sS ${CURL_OPTS:-} "$@"; }
field() { sed -n "s/.*\"$1\" *: *\"\{0,1\}\([^\",}]*\).*/\1/p" | head -n 1; }
has() { grep "$@" >/dev/null; }  # reads to the end, unlike grep -q, so curl is not cut off mid-response
fail() { echo "SMOKE FAILED: $*" >&2; exit 1; }

i=0
until [ "$(c -o /dev/null -w '%{http_code}' "$BASE/health" 2>/dev/null || true)" = 200 ]; do
  i=$((i + 1)); [ "$i" -gt 150 ] && fail "no healthy answer from $BASE/health after 5 minutes"
  sleep 2
done
echo "ok: $(c "$BASE/health")"

TOKEN=$(c -X POST "$BASE/api/v1/auth/login" --data-urlencode "username=$EMAIL" --data-urlencode "password=$PASSWORD" | field access_token)
[ -n "$TOKEN" ] || fail "sign-in returned no token"
auth() { c -H "Authorization: Bearer $TOKEN" "$@"; }
echo "ok: signed in"

if [ -n "${EXPECT_DOC:-}" ]; then
  auth "$BASE/api/v1/documents?q=$EXPECT_DOC" | has "\"filename\": *\"$EXPECT_DOC\"" || fail "$EXPECT_DOC is gone"
  echo "ok: $EXPECT_DOC is still there"
fi

RUN=$(date +%s)
NAME="smoke-$RUN.txt"
UP=$(printf 'The smoke test pump SP-%s is inspected every 30 days by the facilities team.\n' "$RUN" | auth -F "file=@-;filename=$NAME;type=text/plain" "$BASE/api/v1/documents/upload-doc")
TASK=$(echo "$UP" | field task_id); DOC=$(echo "$UP" | field document_id)
[ -n "$TASK" ] || fail "upload was refused: $UP"
i=0
while :; do
  JOB=$(auth "$BASE/api/v1/documents/task/$TASK")
  STATE=$(echo "$JOB" | sed -n 's/^{ *"status" *: *"\([A-Z]*\)".*/\1/p')  # the first status: the details carry a second one
  [ "$STATE" = SUCCESS ] && break
  [ "$STATE" = PROGRESS ] || fail "indexing ended as $STATE: $JOB"
  i=$((i + 1)); [ "$i" -gt 150 ] && fail "indexing did not finish in 5 minutes (is a worker running?)"
  sleep 2
done
echo "ok: $NAME indexed"

ANSWER=$(auth -N -H 'Content-Type: application/json' -d "{\"query\": \"How often is the smoke test pump SP-$RUN inspected?\"}" "$BASE/api/v1/chat/ask")
echo "$ANSWER" | has "\"filename\": *\"$NAME\"" || fail "the answer does not cite $NAME"
echo "$ANSWER" | has '"type": *"final"' || fail "the answer stream did not finish"
echo "ok: answered with a citation to $NAME"

if c "$BASE/metrics" | has '^# HELP'; then fail "/metrics is reachable from outside"; fi
if c --path-as-is "$BASE/api/v1/../../metrics" | has '^# HELP'; then fail "/metrics is reachable through a path that climbs out of /api/v1"; fi
if c --path-as-is "$BASE/api/v1/%2e%2e/%2e%2e/metrics" | has '^# HELP'; then fail "/metrics is reachable through an encoded path"; fi
c -o /dev/null -D - "$BASE/login" | has -i '^content-security-policy:' || fail "the proxy sends no Content-Security-Policy"
[ "$(c -o /dev/null -w '%{http_code}' "$BASE/api/v1/documents")" = 401 ] || fail "the document list is readable without signing in"
echo "ok: metrics are internal, security headers are sent, the API requires a session"

if [ -z "${KEEP_DOC:-}" ]; then
  [ "$(auth -o /dev/null -w '%{http_code}' -X DELETE "$BASE/api/v1/documents/$DOC")" = 200 ] || fail "could not delete $NAME"
  echo "ok: $NAME deleted"
else
  echo "kept: $NAME"
fi
echo "SMOKE PASSED"
