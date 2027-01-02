#!/usr/bin/env sh
# Cuts off and kills the worker that is indexing a document and checks that another worker finishes the job.
# Run against a stack with at least two workers:  BASE=... EMAIL=... PASSWORD=... COMPOSE="docker compose ..." deploy/test/worker_failover.sh
set -eu
BASE=${BASE:-http://localhost:3000}
COMPOSE=${COMPOSE:-docker compose}
c() { curl -sS ${CURL_OPTS:-} "$@"; }
field() { sed -n "s/.*\"$1\" *: *\"\{0,1\}\([^\",}]*\).*/\1/p" | head -n 1; }
fail() { echo "FAILOVER TEST FAILED: $*" >&2; exit 1; }
TOKEN=$(c -X POST "$BASE/api/v1/auth/login" --data-urlencode "username=$EMAIL" --data-urlencode "password=$PASSWORD" | field access_token)
[ -n "$TOKEN" ] || fail "sign-in returned no token"
auth() { c -H "Authorization: Bearer $TOKEN" "$@"; }

# a document large enough to still be indexing when its worker is killed
fixture() { i=0; while [ "$i" -lt 6000 ]; do i=$((i + 1)); echo "Paragraph $i of the failover fixture: storage bay $i holds calibration set $((i * 7)) for line $((i % 40))."; echo; done; }
UP=$(fixture | auth -F "file=@-;filename=failover-$(date +%s).txt;type=text/plain" "$BASE/api/v1/documents/upload-doc")
TASK=$(echo "$UP" | field task_id); DOC=$(echo "$UP" | field document_id)
[ -n "$TASK" ] || fail "upload was refused: $UP"

owner() { $COMPOSE exec -T db psql -U rag -d rag -At -c "SELECT locked_by FROM jobs WHERE id = '$TASK' AND status = 'running'"; }
i=0; FIRST=""
while [ -z "$FIRST" ]; do
  FIRST=$(owner); i=$((i + 1)); [ "$i" -gt 60 ] && fail "no worker took the job"
  [ -n "$FIRST" ] || sleep 0.5
done
CID=${FIRST%-*}  # worker name is <container host name>-<pid>
# Cut it off the network first: a host that loses power sends no goodbye, so the database has to notice the dead session
# by itself (TCP keepalive, set by the application on every connection) before its row locks are released.
for net in $(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$CID"); do docker network disconnect -f "$net" "$CID"; done
docker rm -f "$CID" >/dev/null  # killed and removed: left behind, it would be restarted with no network and never work again
echo "cut off and killed worker $FIRST while it was indexing"

i=0
while :; do
  STATE=$(auth "$BASE/api/v1/documents/task/$TASK" | sed -n 's/^{ *"status" *: *"\([A-Z]*\)".*/\1/p')  # the first status: the details carry a second one
  [ "$STATE" = SUCCESS ] && break
  [ "$STATE" = PROGRESS ] || fail "the job ended as $STATE"
  i=$((i + 1)); [ "$i" -gt 240 ] && fail "the job was not finished within 8 minutes of the kill"
  sleep 2
done
SECOND=$($COMPOSE exec -T db psql -U rag -d rag -At -c "SELECT locked_by || ' attempts=' || attempts FROM jobs WHERE id = '$TASK'")
[ "${SECOND% attempts=*}" != "$FIRST" ] || fail "the job claims to have been finished by the killed worker"
echo "finished by $SECOND"
[ "$(auth -o /dev/null -w '%{http_code}' -X DELETE "$BASE/api/v1/documents/$DOC")" = 200 ] || fail "could not delete the fixture"
echo "FAILOVER TEST PASSED"
