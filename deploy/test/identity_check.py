"""SAML 2.0 and an organization's own OpenID Connect provider against a real identity provider: Keycloak in Docker.

    backend/.venv/Scripts/python deploy/test/identity_check.py        (python on Linux/macOS; needs Docker)

Plays the browser. An admin of the app registers Keycloak twice, as a SAML provider and as an OpenID Connect provider,
and maps a Keycloak group to the editor role. A person then signs in through each: the app must give them a session
with the role their group maps to. A SAML answer used twice, and one altered after signing, must open nothing.
Everything it creates (realm, users, passwords, data folder) is thrown away.
"""
import base64
import html
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from sso_check import API, IDP, ISSUER, NAME, ROOT, wait  # noqa: E402

SSO = API + "/api/v1/auth/sso"
ENTITY, ACS = SSO + "/saml/1/metadata", SSO + "/saml/1/acs"  # the first provider of a new database has id 1


def keycloak_login(c: httpx.Client, start: str, username: str, password: str) -> httpx.Response:
    page = c.get(start)  # redirected to Keycloak's login page
    assert page.url.port == 8085, f"expected Keycloak's login page, got {page.url.copy_with(query=None)}"
    action = html.unescape(re.search(r'<form[^>]+action="([^"]+)"', page.text).group(1))
    for cookie in c.cookies.jar:  # Secure cookies: browsers still send those to http://localhost, this client would not
        cookie.secure = False
    return c.post(action, data={"username": username, "password": password})


def saml_sign_in(username: str, password: str, change=lambda form: form):
    """-> (client, the answer of the app, the form Keycloak made the browser post)."""
    c = httpx.Client(timeout=30, follow_redirects=True)
    page = keycloak_login(c, SSO + "/login?provider=1", username, password)  # Keycloak answers with a page that posts itself to the app
    target = html.unescape(re.search(r'<form[^>]+action="([^"]+)"', page.text, re.I).group(1))
    assert target == ACS, f"Keycloak posts the answer to {target}"
    form = {k: html.unescape(v) for k, v in re.findall(r'<input[^>]+name="(SAMLResponse|RelayState)"[^>]+value="([^"]*)"', page.text, re.I)}
    for cookie in c.cookies.jar:
        cookie.secure = False
    return c, c.post(target, data=change(dict(form))), form


def main():
    password, secret, admin_pw = secrets.token_urlsafe(12), secrets.token_urlsafe(24), secrets.token_urlsafe(12)
    user = lambda name, groups: {"username": name, "email": f"{name}@example.test", "emailVerified": True, "enabled": True, "firstName": "Id", "lastName": name.title(),  # noqa: E731
                                 "groups": groups, "credentials": [{"type": "password", "value": password, "temporary": False}]}
    realm = {"realm": "rag", "enabled": True, "groups": [{"name": "Knowledge Editors"}],
             "users": [user("editor", ["/Knowledge Editors"]), user("plain", []), user("other", ["/Knowledge Editors"])],
             "clients": [
                 {"clientId": ENTITY, "protocol": "saml", "enabled": True, "redirectUris": [ACS], "frontchannelLogout": False,
                  "attributes": {"saml.assertion.signature": "true", "saml.server.signature": "false", "saml.client.signature": "false", "saml.force.post.binding": "true",
                                 "saml_name_id_format": "email", "saml_force_name_id_format": "true", "saml_assertion_consumer_url_post": ACS, "saml.signature.algorithm": "RSA_SHA256"},
                  "protocolMappers": [{"name": "groups", "protocol": "saml", "protocolMapper": "saml-group-membership-mapper",
                                       "config": {"attribute.name": "memberOf", "attribute.nameformat": "Basic", "single": "true", "full.path": "false"}}]},
                 {"clientId": "rag-org", "secret": secret, "publicClient": False, "standardFlowEnabled": True, "redirectUris": [SSO + "/callback"],
                  "attributes": {"pkce.code.challenge.method": "S256"},
                  "protocolMappers": [{"name": "groups", "protocol": "openid-connect", "protocolMapper": "oidc-group-membership-mapper",
                                       "config": {"claim.name": "groups", "full.path": "false", "id.token.claim": "true", "access.token.claim": "true"}}]}]}
    tmp = Path(tempfile.mkdtemp(prefix="ragidentity-", dir=ROOT / "deploy" / "test"))  # inside the project: Docker Desktop can mount it
    (tmp / "realm.json").write_text(json.dumps(realm), encoding="utf-8")
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    api = None
    try:
        subprocess.run(["docker", "run", "-d", "--name", NAME, "-p", "127.0.0.1:8085:8080", "-v", f"{tmp / 'realm.json'}:/opt/keycloak/data/import/realm.json:ro",
                        "quay.io/keycloak/keycloak:26.0", "start-dev", "--import-realm"], check=True, capture_output=True)
        wait(ISSUER + "/.well-known/openid-configuration", 240, "Keycloak")
        descriptor = httpx.get(ISSUER + "/protocol/saml/descriptor").text
        cert = re.search(r"<(?:\w+:)?X509Certificate>([^<]+)<", descriptor).group(1).strip()
        pem = "-----BEGIN CERTIFICATE-----\n" + "\n".join(cert[i:i + 64] for i in range(0, len(cert), 64)) + "\n-----END CERTIFICATE-----\n"
        env = {**os.environ, "DATA_DIR": str(tmp / "data"), "PUBLIC_URL": API, "SSO_LOCAL_PROVIDERS": "1", "OIDC_ISSUER": "", "OIDC_CLIENT_ID": "", "BOOTSTRAP_ADMIN_EMAIL": "admin@example.test",
               "BOOTSTRAP_ADMIN_PASSWORD": admin_pw, "DATABASE_URL": "", "QDRANT_URL": "", "REDIS_URL": ""}
        api = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8012", "--log-level", "warning"], cwd=ROOT / "backend", env=env)
        wait(API + "/health", 120, "the API")

        admin = httpx.Client(timeout=30, base_url=API + "/api/v1")
        assert admin.post("/auth/login", data={"username": "admin@example.test", "password": admin_pw}).status_code == 200
        common = {"allowed_domains": ["example.test"], "group_claim": "memberOf"}
        made = admin.post("/admin/identity/providers", json={"kind": "saml", "label": "Keycloak SAML", "issuer": ISSUER, "sso_url": ISSUER + "/protocol/saml", "certificate": pem, **common})
        assert made.status_code == 200 and made.json()["entity_id"] == ENTITY and made.json()["acs"] == ACS, made.text
        oidc = admin.post("/admin/identity/providers", json={"kind": "oidc", "label": "Keycloak OIDC", "issuer": ISSUER, "client_id": "rag-org", "client_secret": secret, **common, "group_claim": "groups"})
        assert oidc.status_code == 200, oidc.text
        assert admin.put("/admin/identity/groups", json={"group_roles": {"Knowledge Editors": "editor"}}).status_code == 200
        meta = httpx.get(ENTITY)
        assert meta.status_code == 200 and ACS in meta.text
        print("ok: an admin registered Keycloak as a SAML and as an OpenID Connect provider; the app publishes its SAML metadata")

        c, back, form = saml_sign_in("editor", password)
        assert str(back.url).rstrip("/") == API, f"expected to land on the app, got {back.url.copy_with(query=None)}"
        me = c.get(API + "/api/v1/auth/me").json()
        assert me["email"] == "editor@example.test" and me["role"] == "editor", me
        print(f"ok: SAML sign-in through Keycloak as {me['email']}; the group Keycloak states gives the role {me['role']}")

        c, back, _ = saml_sign_in("plain", password)
        me = c.get(API + "/api/v1/auth/me").json()
        assert me["email"] == "plain@example.test" and me["role"] == "viewer", me
        print("ok: a person in no mapped group is a viewer")

        replay = httpx.Client(timeout=30, follow_redirects=True)
        again = replay.post(ACS, data=form)  # the editor's answer once more, as someone who copied the form would send it
        assert "sso_error=" in str(again.url) and replay.get(API + "/api/v1/auth/me").status_code == 401, again.url
        print("ok: a copied SAML answer opens nothing")

        def altered(form):
            xml = base64.b64decode(form["SAMLResponse"]).decode()
            assert "other@example.test" in xml
            return {**form, "SAMLResponse": base64.b64encode(xml.replace("other@example.test", "admin@example.test").encode()).decode()}
        c, back, _ = saml_sign_in("other", password, altered)
        assert str(back.url) == API + "/login?sso_error=unverified" and c.get(API + "/api/v1/auth/me").status_code == 401, back.url
        print("ok: an answer changed after Keycloak signed it (another person's address written in) is refused")

        c = httpx.Client(timeout=30, follow_redirects=True)
        back = keycloak_login(c, f"{SSO}/login?provider={oidc.json()['id']}", "other", password)
        assert str(back.url).rstrip("/") == API, back.url.copy_with(query=None)
        me = c.get(API + "/api/v1/auth/me").json()
        assert me["email"] == "other@example.test" and me["role"] == "editor", me
        print(f"ok: OpenID Connect through the organization's own provider as {me['email']}; the groups claim gives the role {me['role']}")

        c = httpx.Client(timeout=30, follow_redirects=True)
        back = keycloak_login(c, f"{SSO}/login?provider={oidc.json()['id']}", "editor", password)  # this account is tied to the SAML identity
        assert str(back.url) == API + "/login?sso_error=identity", back.url
        print("ok: an account stays with the provider it first signed in through")

        found = httpx.get(SSO + "/discover", params={"email": "editor@example.test"}).json()
        assert [p["label"] for p in found] == ["Keycloak SAML", "Keycloak OIDC"], found
        print("ok: the sign-in page finds both providers for an existing account")
        print("IDENTITY CHECK PASSED")
    finally:
        if api:
            api.terminate()
            api.wait(timeout=20)
        subprocess.run(["docker", "rm", "-fv", NAME], capture_output=True)
        subprocess.run([sys.executable, "-c", "import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)", str(tmp)])


if __name__ == "__main__":
    main()
