#!/usr/bin/env sh
# Verifies TLS end to end without a public host name: starts the stack as project "ragtls" with a local ACME test
# authority, lets the proxy obtain a certificate for rag.test over ACME (HTTP-01), and checks HTTPS, the redirect,
# the security headers, protocol versions and the cookie flags from a client container. Removes the project afterwards.
#   deploy/test/tls_check.sh        (KEEP=1 leaves the project running)
set -eu
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
ENVF=deploy/test/.tls.env; CA=deploy/test/.ca; mkdir -p "$CA"  # inside the project: Docker on Windows cannot read /tmp paths
EMAIL=tls-admin@example.test; PASSWORD=$(openssl rand -hex 12)
printf 'JWT_SECRET=%s\nPOSTGRES_PASSWORD=%s\nBOOTSTRAP_ADMIN_EMAIL=%s\nBOOTSTRAP_ADMIN_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" "$EMAIL" "$PASSWORD" > "$ENVF"
dc() { docker compose -p ragtls --env-file "$ENVF" -f docker-compose.yml -f deploy/test/compose.ci.yml -f deploy/test/compose.tls.yml "$@"; }
cleanup() { [ -n "${KEEP:-}" ] || dc down -v >/dev/null 2>&1 || true; rm -rf "$ENVF" "$CA" deploy/test/.pebble-ca.pem; }
trap cleanup EXIT
# the test authority's own HTTPS certificate is signed by a fixed test root that ships inside its image
ID=$(docker create ghcr.io/letsencrypt/pebble:2.6.0); docker cp "$ID:/test/certs/pebble.minica.pem" deploy/test/.pebble-ca.pem; docker rm "$ID" >/dev/null
dc up -d --build --wait --wait-timeout 900
NET=ragtls_default
HOSTCA=$(cd "$CA" && (pwd -W 2>/dev/null || pwd)); HOSTT=$(cd deploy/test && (pwd -W 2>/dev/null || pwd))
run() { docker run --rm --network "$NET" -v "$HOSTCA:/ca" -v "$HOSTT:/t:ro" -e MODE=tls -e EMAIL="$EMAIL" -e PASSWORD="$PASSWORD" alpine/curl:8.11.1 "$@"; }
# the root that signs issued certificates is generated each time the authority starts
run sh -c 'curl -sS --cacert /t/.pebble-ca.pem https://pebble:15000/roots/0 > /ca/root.pem && grep -q BEGIN /ca/root.pem'
run sh /t/client_checks.sh
