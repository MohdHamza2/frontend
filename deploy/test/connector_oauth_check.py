"""Runs the connector sign-in (authorization code with PKCE, then the refresh-token grant) against a real OAuth server.

    cd backend && python ../deploy/test/connector_oauth_check.py        (needs Docker; takes about a minute)

Keycloak stands in for the cloud service: the Dropbox connector's two sign-in addresses are pointed at it, nothing else
is changed. It shows that the redirect, the state and PKCE checks, the code exchange, the encrypted storage of the
refresh token and its later use all work against a server that enforces them. It does not show that Google, Microsoft
or Dropbox accept the same requests: connector_probe.py covers their addresses, a real account covers the rest.
"""
import html
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import httpx

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).resolve().parents[2] / "backend")]
from sso_check import wait  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
IDP, API, NAME = "http://localhost:8085", "http://localhost:8012", "ragconn-idp"
OIDC = IDP + "/realms/rag/protocol/openid-connect"


def main():
    password, secret, admin_pw = secrets.token_urlsafe(12), secrets.token_urlsafe(24), secrets.token_urlsafe(12)
    realm = {"realm": "rag", "enabled": True,
             "users": [{"username": "owner", "email": "owner@example.test", "emailVerified": True, "enabled": True, "firstName": "Drive", "lastName": "Owner",
                        "credentials": [{"type": "password", "value": password, "temporary": False}]}],
             "clients": [{"clientId": "rag-connector", "secret": secret, "publicClient": False, "standardFlowEnabled": True,
                          "redirectUris": [API + "/api/v1/connectors/oauth/callback"], "attributes": {"pkce.code.challenge.method": "S256"}}]}
    tmp = Path(tempfile.mkdtemp(prefix="ragsso-", dir=ROOT / "deploy" / "test"))
    (tmp / "realm.json").write_text(json.dumps(realm), encoding="utf-8")
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    try:
        subprocess.run(["docker", "run", "-d", "--name", NAME, "-p", "127.0.0.1:8085:8080", "-v", f"{tmp / 'realm.json'}:/opt/keycloak/data/import/realm.json:ro",
                        "quay.io/keycloak/keycloak:26.0", "start-dev", "--import-realm"], check=True, capture_output=True)
        wait(IDP + "/realms/rag/.well-known/openid-configuration", 240, "Keycloak")
        os.environ.update(DATA_DIR=str(tmp / "data"), PUBLIC_URL=API, BOOTSTRAP_ADMIN_EMAIL="admin@example.test", BOOTSTRAP_ADMIN_PASSWORD=admin_pw,
                          DATABASE_URL="", QDRANT_URL="", REDIS_URL="")
        import uvicorn
        from app import connectors
        from app.db import Connector, SessionLocal
        from app.main import app
        connectors.OAUTH["dropbox"] = {"auth": OIDC + "/auth", "token": OIDC + "/token", "scope": "openid", "extra": {"prompt": "login"}}
        threading.Thread(target=lambda: uvicorn.run(app, port=8012, log_level="warning"), daemon=True).start()
        wait(API + "/health", 120, "the API")

        c = httpx.Client(timeout=30, follow_redirects=True)
        assert c.post(API + "/api/v1/auth/login", data={"username": "admin@example.test", "password": admin_pw}).status_code == 200
        cid = c.post(API + "/api/v1/connectors", json={"kind": "dropbox", "name": "drive", "config": {"client_id": "rag-connector", "client_secret": secret}}).json()["id"]
        start = c.post(API + f"/api/v1/connectors/{cid}/oauth/start").json()["url"]
        page = c.get(start)  # Keycloak's sign-in page
        assert page.url.port == 8085 and "code_challenge" in start, page.url
        for cookie in c.cookies.jar:  # Keycloak marks its cookies Secure; browsers still send those to http://localhost
            cookie.secure = False
        last = c.post(html.unescape(re.search(r'<form[^>]+action="([^"]+)"', page.text).group(1)), data={"username": "owner", "password": password})
        assert str(last.url) == API + "/connectors?connected=1", f"landed on {last.url}"
        me = [x for x in c.get(API + "/api/v1/connectors").json() if x["id"] == cid][0]
        assert me["connected"] is True, me
        print("ok: signed in at Keycloak, came back through the callback, the connector reports connected")
        with SessionLocal() as db:
            row = db.get(Connector, cid)
            stored = connectors.unseal(row.secret)
            assert stored["refresh_token"] not in row.secret
            token = connectors._token("dropbox", row.config, stored)
        assert httpx.get(OIDC + "/userinfo", headers={"Authorization": f"Bearer {token}"}).json()["email"] == "owner@example.test"
        print("ok: the stored refresh token is encrypted, and Keycloak exchanges it for an access token it accepts")

        # a callback replayed with the same state but without the browser's cookie stores nothing
        state = re.search(r"state=([^&]+)", start).group(1)
        fresh = httpx.Client(timeout=30, follow_redirects=False)
        fresh.post(API + "/api/v1/auth/login", data={"username": "admin@example.test", "password": admin_pw})
        r = fresh.get(API + "/api/v1/connectors/oauth/callback", params={"code": "stolen", "state": state})
        assert "error=sign_in_expired" in r.headers["location"], r.headers
        print("ok: the callback refuses a state that did not start in this browser")
        print("CONNECTOR OAUTH CHECK PASSED")
    finally:
        subprocess.run(["docker", "rm", "-fv", NAME], capture_output=True)
        subprocess.run([sys.executable, "-c", "import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)", str(tmp)])


if __name__ == "__main__":
    main()
