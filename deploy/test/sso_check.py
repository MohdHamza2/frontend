"""Single sign-on against a real identity provider: Keycloak in Docker, this repository's API started locally.

    backend/.venv/Scripts/python deploy/test/sso_check.py        (python on Linux/macOS; needs Docker)

Plays the browser: starts the sign-in at the API, fills in Keycloak's login form, follows the redirect back, and checks
that the API has issued a session for the right person with the right role. Also checks that a person whose email the
provider has not verified is refused. Everything it creates (realm, users, passwords, data folder) is thrown away.
"""
import html
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
IDP, API, NAME = "http://localhost:8085", "http://localhost:8012", "ragsso-idp"
ISSUER = IDP + "/realms/rag"


def wait(url: str, seconds: int, what: str):
    for _ in range(seconds):
        try:
            if httpx.get(url, timeout=3).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit(f"SSO CHECK FAILED: {what} did not answer at {url}")


def sign_in(username: str, password: str) -> httpx.Client:
    """The browser's part of the flow. -> the client after the last redirect, with whatever cookies it was given."""
    c = httpx.Client(timeout=30, follow_redirects=True)
    page = c.get(API + "/api/v1/auth/sso/login")  # redirected to Keycloak's login page
    assert page.url.host == "localhost" and page.url.port == 8085, f"expected Keycloak's login page, got {page.url}"
    action = html.unescape(re.search(r'<form[^>]+action="([^"]+)"', page.text).group(1))
    for cookie in c.cookies.jar:  # Keycloak marks its cookies Secure; browsers still send those to http://localhost, this client would not
        cookie.secure = False
    c.last = c.post(action, data={"username": username, "password": password})  # Keycloak redirects to the API's callback, which redirects home
    return c


def main():
    password, secret = secrets.token_urlsafe(12), secrets.token_urlsafe(24)
    user = lambda name, verified: {"username": name, "email": f"{name}@example.test", "emailVerified": verified, "enabled": True, "firstName": "Sso",  # noqa: E731
                                   "lastName": name.title(), "credentials": [{"type": "password", "value": password, "temporary": False}]}
    realm = {"realm": "rag", "enabled": True, "users": [user("verified", True), user("unverified", False)],
             "clients": [{"clientId": "rag-app", "secret": secret, "publicClient": False, "standardFlowEnabled": True,
                          "redirectUris": [API + "/api/v1/auth/sso/callback"], "attributes": {"pkce.code.challenge.method": "S256"}}]}
    tmp = Path(tempfile.mkdtemp(prefix="ragsso-", dir=ROOT / "deploy" / "test"))  # inside the project: Docker Desktop can mount it
    (tmp / "realm.json").write_text(json.dumps(realm), encoding="utf-8")
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    api = None
    try:
        subprocess.run(["docker", "run", "-d", "--name", NAME, "-p", "127.0.0.1:8085:8080", "-v", f"{tmp / 'realm.json'}:/opt/keycloak/data/import/realm.json:ro",
                        "quay.io/keycloak/keycloak:26.0", "start-dev", "--import-realm"], check=True, capture_output=True)
        wait(ISSUER + "/.well-known/openid-configuration", 240, "Keycloak")
        env = {**os.environ, "DATA_DIR": str(tmp / "data"), "PUBLIC_URL": API, "OIDC_ISSUER": ISSUER, "OIDC_CLIENT_ID": "rag-app", "OIDC_CLIENT_SECRET": secret, "OIDC_ALLOWED_DOMAINS": "example.test",
               "BOOTSTRAP_ADMIN_EMAIL": "admin@example.test", "BOOTSTRAP_ADMIN_PASSWORD": secrets.token_urlsafe(12), "DATABASE_URL": "", "QDRANT_URL": "", "REDIS_URL": ""}
        api = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8012", "--log-level", "warning"], cwd=ROOT / "backend", env=env)
        wait(API + "/health", 120, "the API")
        cfg = httpx.get(API + "/api/v1/auth/sso/config").json()
        assert cfg["enabled"] is True and cfg["label"] == "Sign in with SSO", cfg

        c = sign_in("verified", password)
        said = " ".join(re.sub(r"<[^>]+>", " ", c.last.text).split())[:300]
        assert str(c.last.url).rstrip("/") == API, f"expected to land on the app, got {c.last.url.copy_with(query=None)} saying: {said}"
        me = c.get(API + "/api/v1/auth/me").json()
        assert me["email"] == "verified@example.test" and me["role"] == "viewer", me
        print(f"ok: signed in through Keycloak as {me['email']}, role {me['role']}, with a normal session")
        assert c.get(API + "/api/v1/documents").status_code == 200 and c.post(API + "/api/v1/apikeys", json={"name": "x", "scopes": ["write"]}).status_code == 403
        print("ok: the session reads documents and cannot grant itself more than a viewer has")

        c = sign_in("verified", password)  # an existing account signs in again: same user, no second account
        assert c.get(API + "/api/v1/auth/me").json()["id"] == me["id"]
        print("ok: a second sign-in is the same account")

        c = sign_in("unverified", password)
        assert str(c.last.url) == API + "/login?sso_error=email_unverified", c.last.url
        assert c.get(API + "/api/v1/auth/me").status_code == 401
        print("ok: a person whose email Keycloak has not verified is sent back to the sign-in page without a session")

        c = sign_in("verified", "not-the-password")
        assert c.last.url.port == 8085 and c.get(API + "/api/v1/auth/me").status_code == 401
        print("ok: a wrong password never leaves Keycloak")
        print("SSO CHECK PASSED")
    finally:
        if api:
            api.terminate()
            api.wait(timeout=20)
        subprocess.run(["docker", "rm", "-fv", NAME], capture_output=True)
        subprocess.run([sys.executable, "-c", "import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)", str(tmp)])


if __name__ == "__main__":
    main()
