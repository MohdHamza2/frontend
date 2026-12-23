#!/bin/sh
# Runs INSIDE a client container on the stack's network (started by tls_check.sh and proxy_check.sh), where this client
# has an address of its own. MODE=tls checks HTTPS; MODE=addr checks which address the API records for this client.
set -eu
fail() { echo "CHECK FAILED: $*" >&2; exit 1; }
field() { sed -n "s/.*\"$1\" *: *\"\{0,1\}\([^\",}]*\).*/\1/p" | head -n 1; }
ME=$(hostname -i | awk '{print $1}')

if [ "$MODE" = tls ]; then
  i=0  # the certificate is requested when the proxy starts; give the challenge a moment
  until curl -sS --cacert /ca/root.pem -o /dev/null https://rag.test/health 2>/dev/null; do
    i=$((i + 1)); [ "$i" -gt 60 ] && { curl -sS --cacert /ca/root.pem https://rag.test/health || true; fail "no certificate that chains to the test authority after 2 minutes"; }
    sleep 2
  done
  echo "ok: https://rag.test presents a certificate issued over ACME by the test authority"
  curl -sS --cacert /ca/root.pem -o /dev/null -w '%{ssl_verify_result} %{http_code}\n' https://rag.test/health | grep -q '^0 200$' || fail "HTTPS health check"
  curl -sS -o /dev/null https://rag.test/health 2>/dev/null && fail "the certificate is trusted without the test authority (not the one we asked for)"
  [ "$(curl -sS -o /dev/null -w '%{http_code} %{redirect_url}' http://rag.test/login)" = "308 https://rag.test/login" ] || fail "HTTP is not redirected to HTTPS"
  echo "ok: HTTP redirects to HTTPS"
  H=$(curl -sS --cacert /ca/root.pem -o /dev/null -D - https://rag.test/login)
  echo "$H" | grep -qi '^strict-transport-security: max-age=31536000' || fail "no HSTS header"
  echo "$H" | grep -qi '^content-security-policy:' || fail "no Content-Security-Policy"
  echo "$H" | grep -qi '^x-content-type-options: nosniff' || fail "no nosniff"
  echo "$H" | grep -qi '^server:' && fail "the proxy names its software"
  echo "ok: HSTS, CSP and nosniff are sent, no Server header"
  curl -sS --cacert /ca/root.pem --tls-max 1.1 -o /dev/null https://rag.test/health 2>/dev/null && fail "TLS 1.1 is accepted"
  curl -sS --cacert /ca/root.pem --tlsv1.3 -o /dev/null https://rag.test/health || fail "TLS 1.3 is refused"
  echo "ok: TLS 1.3 works, TLS 1.1 is refused"
  C=$(curl -sS --cacert /ca/root.pem -o /dev/null -D - -X POST https://rag.test/api/v1/auth/login --data-urlencode "username=$EMAIL" --data-urlencode "password=$PASSWORD" | grep -i '^set-cookie:')
  echo "$C" | grep -qi '; *secure' || fail "the session cookie is not marked Secure"
  echo "$C" | grep -qi 'httponly' || fail "the session cookie is not HttpOnly"
  echo "ok: the session cookie is Secure and HttpOnly"
  echo "TLS CHECK PASSED"
else
  # sign in with a forged X-Forwarded-For; the audit log must show this container's own address instead
  TOKEN=$(curl -sS -H 'X-Forwarded-For: 203.0.113.9' -X POST "$BASE/api/v1/auth/login" --data-urlencode "username=$EMAIL" --data-urlencode "password=$PASSWORD" | field access_token)
  [ -n "$TOKEN" ] || fail "sign-in returned no token"
  SEEN=$(curl -sS -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/admin/audit?limit=1&action=auth.login" | field ip)
  [ "$SEEN" = "$ME" ] || fail "the API recorded $SEEN for a client at $ME"
  echo "ok: recorded $SEEN, this client's address, not the forged 203.0.113.9 and not a proxy's"
  if [ -n "${EXPECT_OTHER:-}" ]; then  # a second client must not share this one's per-address budget
    [ "$SEEN" != "$EXPECT_OTHER" ] || fail "two clients were recorded under one address"
    echo "ok: differs from the other client's $EXPECT_OTHER"
  fi
  echo "ADDRESS $SEEN"
fi
