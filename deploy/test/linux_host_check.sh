#!/usr/bin/env sh
# Deploys the last commit on a clean Linux Docker engine and checks the documented path end to end:
# build from nothing, health checks, migrations, a cited answer, a crashed API container, a host reboot, a killed worker.
# The "host" is a docker-in-docker container (Alpine, its own engine, no images, no volumes, no bind mounts to this
# machine), so it shares this machine's kernel: it is a clean engine and filesystem, not a separate server.
#   deploy/test/linux_host_check.sh        (KEEP=1 leaves the host container "raglinux" running)
set -eu
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
H=raglinux
cleanup() { [ -n "${KEEP:-}" ] || docker rm -fv "$H" >/dev/null 2>&1 || true; }
trap cleanup EXIT
engine() { i=0; until docker exec "$H" docker info >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -gt 90 ] && { echo "the engine did not start" >&2; exit 1; }; sleep 1; done; }
docker rm -fv "$H" >/dev/null 2>&1 || true
# no DOCKER_TLS_CERTDIR override: the engine then listens with TLS only, not in the clear on the Docker network
docker run -d --privileged --name "$H" docker:27-dind >/dev/null
engine
docker exec "$H" sh -c 'apk add --no-cache curl openssl >/dev/null && mkdir -p /srv/rag'
git archive HEAD | docker exec -i "$H" tar x -C /srv/rag
docker exec "$H" sh -c 'echo "host: $(sed -n "s/^PRETTY_NAME=//p" /etc/os-release), kernel $(uname -r), engine $(docker version --format "{{.Server.Version}}"), compose $(docker compose version --short), $(docker images -q | wc -l) images, $(docker volume ls -q | wc -l) volumes, commit '"$(git rev-parse --short HEAD)"'"'

docker exec -i "$H" sh -eu <<'INNER'
set -o pipefail
cd /srv/rag
PASSWORD=$(openssl rand -hex 12)
printf 'JWT_SECRET=%s\nPOSTGRES_PASSWORD=%s\nBOOTSTRAP_ADMIN_EMAIL=linux-admin@example.test\nBOOTSTRAP_ADMIN_PASSWORD=%s\nWORKER_REPLICAS=2\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" "$PASSWORD" > prod.env
cat > /srv/env.sh <<E
export EMAIL=linux-admin@example.test PASSWORD=$PASSWORD BASE=http://localhost:3000
export COMPOSE="docker compose --env-file prod.env -f docker-compose.yml -f deploy/test/compose.ci.yml"
E
. /srv/env.sh
T0=$(date +%s)
$COMPOSE up -d --build --wait --wait-timeout 2400 > /tmp/up.log 2>&1 || { tail -n 60 /tmp/up.log; $COMPOSE ps; $COMPOSE logs --tail 60 backend worker; exit 1; }
echo "ok: built and healthy from nothing in $(( $(date +%s) - T0 )) s"
$COMPOSE ps --format '    {{.Service}}: {{.Status}}'
echo "ok: migrations at $($COMPOSE exec -T db psql -U rag -d rag -At -c 'SELECT version_num FROM alembic_version')"
KEEP_DOC=1 sh deploy/test/smoke.sh | tee /srv/smoke.log || { $COMPOSE logs --tail 40 worker; exit 1; }

echo "--- the API process is killed (not stopped): the restart policy must bring it back"
kill -9 "$(docker inspect -f '{{.State.Pid}}' "$($COMPOSE ps -q backend)")"
sleep 2; T0=$(date +%s)
i=0; until [ "$(curl -s -o /dev/null -w '%{http_code}' $BASE/health || true)" = 200 ]; do i=$((i + 1)); [ "$i" -gt 120 ] && { echo "CHECK FAILED: the API did not come back"; $COMPOSE ps; exit 1; }; sleep 1; done
echo "ok: the API answered again after $(( $(date +%s) - T0 )) s, restarts: $(docker inspect -f '{{.RestartCount}}' "$($COMPOSE ps -q backend)")"
INNER

echo "--- the host is rebooted (the engine is restarted with everything running)"
T0=$(date +%s)
docker restart "$H" >/dev/null
engine
docker exec -i "$H" sh -eu <<'INNER'
set -o pipefail
cd /srv/rag; . /srv/env.sh
DOC="$(sed -n 's/^kept: //p' /srv/smoke.log)"; [ -n "$DOC" ] || { echo "CHECK FAILED: the name of the document uploaded before the reboot was lost"; exit 1; }
EXPECT_DOC="$DOC" sh deploy/test/smoke.sh
$COMPOSE ps --format '    {{.Service}}: {{.Status}}'
echo "--- a worker is killed while indexing"
i=0; until [ "$($COMPOSE ps worker --format '{{.Health}}' | grep -c '^healthy$')" -eq 2 ]; do i=$((i + 1)); [ "$i" -gt 90 ] && { echo "CHECK FAILED: two healthy workers expected"; $COMPOSE ps; exit 1; }; sleep 2; done
sh deploy/test/worker_failover.sh
INNER
echo "ok: the stack came back by itself after the reboot, with its data (checked $(( $(date +%s) - T0 )) s after the reboot began)"
echo "LINUX HOST CHECK PASSED"
