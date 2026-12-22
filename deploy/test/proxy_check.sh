#!/usr/bin/env sh
# Verifies which client address the API records (rate limits and the audit log depend on it), with real distinct
# client addresses: once behind the stack's own proxy (TRUSTED_PROXY_HOPS=1) and once with a second proxy in front
# standing in for a load balancer (TRUSTED_PROXY_HOPS=2). Uses project "ragproxy" and removes it afterwards.
set -eu
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
ENVF=deploy/test/.proxy.env  # inside the project: Docker on Windows cannot read /tmp paths
EMAIL=proxy-admin@example.test; PASSWORD=$(openssl rand -hex 12)
printf 'JWT_SECRET=%s\nPOSTGRES_PASSWORD=%s\nBOOTSTRAP_ADMIN_EMAIL=%s\nBOOTSTRAP_ADMIN_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" "$EMAIL" "$PASSWORD" > "$ENVF"
BASEFILES="-f docker-compose.yml -f deploy/test/compose.ci.yml"
dc() { docker compose -p ragproxy --env-file "$ENVF" $BASEFILES "$@"; }
cleanup() { [ -n "${KEEP:-}" ] || dc down -v >/dev/null 2>&1 || true; rm -f "$ENVF"; }
trap cleanup EXIT
HOSTT=$(cd deploy/test && (pwd -W 2>/dev/null || pwd))
client() { docker run --rm --network ragproxy_default -v "$HOSTT:/t:ro" -e MODE=addr -e BASE="$1" -e EMAIL="$EMAIL" -e PASSWORD="$PASSWORD" -e EXPECT_OTHER="${2:-}" alpine/curl:8.11.1 sh /t/client_checks.sh; }

echo "--- one proxy (the shipped configuration)"
HTTP_PORT=127.0.0.1:0 dc up -d --build --wait --wait-timeout 900
# a long-lived client keeps its address while a second one is given another
docker run -d --rm --name ragproxy-holder --network ragproxy_default alpine/curl:8.11.1 sleep 300 >/dev/null
FIRST=$(docker exec -e MODE=addr -e BASE=http://proxy -e EMAIL="$EMAIL" -e PASSWORD="$PASSWORD" ragproxy-holder sh -c "$(cat deploy/test/client_checks.sh)" | tee /dev/stderr | sed -n 's/^ADDRESS //p')
client http://proxy "$FIRST"
docker rm -f ragproxy-holder >/dev/null

echo "--- a load balancer in front (TRUSTED_PROXY_HOPS=2)"
BASEFILES="$BASEFILES -f deploy/test/compose.lb.yml"
dc up -d --wait --wait-timeout 600
client http://lb
echo "PROXY CHECK PASSED"
