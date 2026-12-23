"""Single sign-on against a stand-in identity provider: a real RSA key, real ID tokens, the provider's HTTP answers faked."""
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import sso
from app.config import settings
from app.db import AuditLog, SessionLocal, User

ISSUER, CLIENT, HOME = "https://idp.example.test/realms/rag", "rag-app", "https://rag.example.test"


class Idp:
    def __init__(self, monkeypatch):
        self.key, self.other = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
        self.claims, self.sent, self.sign_with, self.kid = {}, {}, self.key, "k1"
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        docs = {ISSUER + "/.well-known/openid-configuration": {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/auth", "token_endpoint": ISSUER + "/token",
                                                              "jwks_uri": ISSUER + "/keys"},
                ISSUER + "/keys": {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}}
        monkeypatch.setattr(sso, "_get", lambda url: docs[url])
        monkeypatch.setattr(sso, "_post", self.token)
        monkeypatch.setattr(sso, "rate_limit", lambda *a, **k: None)  # these tests start dozens of sign-ins from one address
        for k, v in dict(oidc_issuer=ISSUER, oidc_client_id=CLIENT, public_url=HOME, oidc_allowed_domains="example.test").items():
            monkeypatch.setattr(settings, k, v)
        sso._provider.clear()

    def token(self, url, data):
        self.sent = data
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT, "sub": "u-1", "iat": now, "exp": now + 300, "email_verified": True, **self.claims}
        return {"id_token": jwt.encode(claims, self.sign_with, "RS256", headers={"kid": self.kid}), "access_token": "x"}


@pytest.fixture
def idp(monkeypatch):
    return Idp(monkeypatch)


def sign_in(client, idp, email="new.person@example.test", tamper_state=False, **claims):
    """Drives the browser's part: start, come back from the provider with a code. -> the final redirect."""
    client.cookies.clear()
    start = client.get("/api/v1/auth/sso/login", follow_redirects=False)
    q = parse_qs(urlparse(start.headers["location"]).query)
    for cookie in client.cookies.jar:  # the cookie is Secure (the site is https); the test client speaks http and would not send it back
        cookie.secure = False
    idp.claims = {"email": email, "nonce": q["nonce"][0], **claims}
    back = client.get("/api/v1/auth/sso/callback", params={"code": "c1", "state": "x" if tamper_state else q["state"][0]}, follow_redirects=False)
    return start, q, back


def reason(resp) -> str:
    """The code the sign-in page is given; it shows its own wording for it."""
    where = resp.headers["location"]
    assert where == HOME + "/" or where.startswith(HOME + "/login?sso_error=")  # never anywhere else
    return where.split("sso_error=")[1] if "sso_error=" in where else ""


def test_sso_is_off_until_configured(client):
    assert client.get("/api/v1/auth/sso/config").json()["enabled"] is False
    assert client.get("/api/v1/auth/sso/login", follow_redirects=False).status_code == 404
    assert client.get("/api/v1/auth/sso/callback?code=x&state=y", follow_redirects=False).status_code == 404


def test_first_sign_in_creates_a_viewer_and_a_normal_session(client, admin, idp):
    start, q, back = sign_in(client, idp, name="New Person")
    assert start.status_code == 302 and start.headers["location"].startswith(ISSUER + "/auth?")
    assert q["client_id"] == [CLIENT] and q["redirect_uri"] == [HOME + "/api/v1/auth/sso/callback"] and q["code_challenge_method"] == ["S256"]
    # the code is redeemed with the verifier whose hash the provider was shown: an intercepted code alone is useless
    assert base64.urlsafe_b64encode(hashlib.sha256(idp.sent["code_verifier"].encode()).digest()).rstrip(b"=").decode() == q["code_challenge"][0]
    assert back.status_code == 302 and back.headers["location"] == HOME + "/"
    me = client.get("/api/v1/auth/me").json()
    assert me["email"] == "new.person@example.test" and me["role"] == "viewer"
    assert client.cookies.get("sso_tx") is None  # the one-time cookie is gone
    flags = start.headers["set-cookie"].lower()  # it was HttpOnly, limited to these routes, and Secure because the site is https
    assert "httponly" in flags and "samesite=lax" in flags and "path=/api/v1/auth/sso" in flags and "secure" in flags and "max-age=600" in flags
    assert client.post("/api/v1/auth/login", data={"username": "new.person@example.test", "password": ""}).status_code in (401, 422)  # no password to guess
    with SessionLocal() as db:
        made = db.query(User).filter_by(email="new.person@example.test").one()
        assert made.name == "New Person" and made.sso_subject == f"{ISSUER} u-1"
        assert made.department == ""  # no department: only what the whole organization may read
        assert {a.action for a in db.query(AuditLog).filter_by(target="new.person@example.test")} >= {"auth.sso_provision", "auth.sso_login"}
    client.cookies.clear()


def test_an_existing_account_keeps_its_role_and_a_deactivated_one_stays_out(client, admin, idp, monkeypatch):
    me = admin.get("/auth/me").json()
    assert reason(sign_in(client, idp, email=me["email"])[2]) == "domain"  # the named domains bound who may sign in, existing accounts included
    monkeypatch.setattr(settings, "oidc_allowed_domains", "*")
    _, _, back = sign_in(client, idp, email=me["email"].upper())
    assert back.headers["location"] == HOME + "/" and client.get("/api/v1/auth/me").json()["role"] == "admin"
    with SessionLocal() as db:
        db.query(User).filter_by(email="new.person@example.test").update({"active": False})
        db.commit()
    _, _, back = sign_in(client, idp)
    assert reason(back) == "deactivated" and client.get("/api/v1/auth/me").status_code == 401
    client.cookies.clear()


@pytest.mark.parametrize("claims, why", [
    ({"aud": "another-app"}, "unverified"),  # a token the provider issued for a different application
    ({"aud": [CLIENT, "another-app"]}, "unverified"),  # for several applications, without naming this one as the party it was issued to
    ({"iss": "https://evil.example.test"}, "unverified"),
    ({"exp": int(time.time()) - 600}, "unverified"),
    ({"nonce": "from-another-sign-in"}, "unverified"),  # a token replayed from another attempt
    ({"nonce": "n\u00f6nce"}, "unverified"),
    ({"email_verified": False}, "email_unverified"),
    ({"email_verified": None}, "email_unverified"),  # the provider says nothing about verification: not verified
    ({"email_verified": "true"}, "email_unverified"),
    ({"email": ""}, "no_email"),
    ({"email": "intruder@example.test\u212a"}, "no_email"),  # lower() would turn the Kelvin sign into k
])
def test_tokens_that_do_not_belong_to_this_sign_in_are_refused(client, idp, claims, why):
    _, _, back = sign_in(client, idp, email=claims.get("email", "intruder@example.test"), **{k: v for k, v in claims.items() if k != "email"})
    assert reason(back) == why and client.get("/api/v1/auth/me").status_code == 401
    with SessionLocal() as db:
        assert not db.query(User).filter_by(email="intruder@example.test").first()


def test_forged_signatures_wrong_state_and_missing_cookie_are_refused(client, idp):
    idp.sign_with = idp.other  # signed by a key the provider does not publish
    assert reason(sign_in(client, idp, email="intruder@example.test")[2]) == "unverified"
    idp.sign_with, idp.kid = idp.key, "unknown"
    assert reason(sign_in(client, idp, email="intruder@example.test")[2]) == "unverified"
    idp.kid = "k1"
    hs = jwt.encode({"iss": ISSUER, "aud": CLIENT, "sub": "u", "iat": int(time.time()), "exp": int(time.time()) + 300, "email": "intruder@example.test",
                     "email_verified": True}, "guessable", "HS256", headers={"kid": "k1"})
    with pytest.raises(sso.Refused):  # a token signed with a shared secret: the algorithm is not accepted at all
        sso.verify_id_token(hs, "n")
    assert reason(sign_in(client, idp, email="intruder@example.test", tamper_state=True)[2]) == "incomplete"  # a callback forged by another site
    client.cookies.clear()
    back = client.get("/api/v1/auth/sso/callback", params={"code": "c1", "state": "s"}, follow_redirects=False)
    assert reason(back) == "expired"
    back = client.get("/api/v1/auth/sso/callback", params={"code": "c1", "state": "st\u00e4te"}, follow_redirects=False)
    assert reason(back) == "expired"
    with SessionLocal() as db:
        assert not db.query(User).filter_by(email="intruder@example.test").first()


def test_domains_and_provisioning_can_be_restricted(client, idp, monkeypatch):
    monkeypatch.setattr(settings, "oidc_allowed_domains", "corp.example.test")
    assert reason(sign_in(client, idp, email="someone@elsewhere.example.test")[2]) == "domain"
    monkeypatch.setattr(settings, "oidc_auto_provision", False)
    assert reason(sign_in(client, idp, email="stranger@corp.example.test")[2]) == "no_account"
    monkeypatch.setattr(settings, "oidc_auto_provision", True)
    monkeypatch.setattr(settings, "oidc_default_role", "admin")  # a misconfiguration must not hand out admin rights
    assert sign_in(client, idp, email="colleague@corp.example.test")[2].headers["location"] == HOME + "/"
    assert client.get("/api/v1/auth/me").json()["role"] == "viewer"
    client.cookies.clear()


def test_without_named_domains_nobody_new_is_let_in(client, admin, idp, monkeypatch):
    """A public provider vouches for anybody's address: accounts are created only for domains the operator named."""
    monkeypatch.setattr(settings, "oidc_allowed_domains", "")
    assert reason(sign_in(client, idp, email="anybody@gmail.example.test")[2]) == "no_account"
    me = admin.get("/auth/me").json()
    assert sign_in(client, idp, email=me["email"])[2].headers["location"] == HOME + "/"  # an account that exists still signs in
    monkeypatch.setattr(settings, "oidc_allowed_domains", "*")  # the operator's explicit choice for a provider that only holds their own people
    assert sign_in(client, idp, email="anybody@gmail.example.test", sub="u-any")[2].headers["location"] == HOME + "/"
    client.cookies.clear()


def test_an_account_stays_with_the_identity_it_first_signed_in_with(client, admin, idp):
    """The address passes to someone else at the provider: a different subject id must not open the account."""
    assert sign_in(client, idp, email="mover@example.test", sub="first-owner")[2].headers["location"] == HOME + "/"
    assert reason(sign_in(client, idp, email="mover@example.test", sub="second-owner")[2]) == "identity"
    assert client.get("/api/v1/auth/me").status_code == 401
    assert sign_in(client, idp, email="mover@example.test", sub="first-owner")[2].headers["location"] == HOME + "/"
    client.cookies.clear()


def test_an_account_in_another_organization_is_not_opened(client, admin, outsider, idp, monkeypatch):
    """Anyone may have created an account under the victim's address in an organization of their own."""
    monkeypatch.setattr(settings, "oidc_allowed_domains", "*")
    theirs = outsider.get("/auth/me").json()
    with SessionLocal() as db:
        assert db.query(User).filter_by(email=theirs["email"]).one().org_id != db.query(User).filter_by(email=admin.get("/auth/me").json()["email"]).one().org_id
    assert reason(sign_in(client, idp, email=theirs["email"], sub="u-out")[2]) == "other_org"
    assert client.get("/api/v1/auth/me").status_code == 401
    with SessionLocal() as db:
        assert db.query(User).filter_by(email=theirs["email"]).one().sso_subject == ""  # and it was not tied to this identity either


def test_a_provider_that_is_down_or_talks_nonsense_sends_people_back(client, idp, monkeypatch):
    start = client.get("/api/v1/auth/sso/login", follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    back = lambda: client.get("/api/v1/auth/sso/callback", params={"code": "c1", "state": state}, follow_redirects=False)  # noqa: E731
    for answer in (lambda url, data: ["not", "an", "object"], lambda url, data: {"error": "x"}, lambda url, data: {"id_token": "not.a.token"}):
        monkeypatch.setattr(sso, "_post", answer)
        client.cookies.set("sso_tx", start.cookies["sso_tx"])
        r = back()
        assert reason(r) in ("provider", "unverified") and "sso_tx=" in r.headers["set-cookie"]  # sent back, and the one-time cookie cleared

    def unreachable(*a, **k):
        raise sso.httpx.ConnectError("no route")
    monkeypatch.setattr(sso, "_post", unreachable)
    client.cookies.set("sso_tx", start.cookies["sso_tx"])
    assert reason(back()) == "provider"
    calls = []
    monkeypatch.setattr(sso, "_get", lambda url: calls.append(url) or unreachable())
    sso._provider.clear()
    assert reason(client.get("/api/v1/auth/sso/login", follow_redirects=False)) == "provider"
    assert reason(client.get("/api/v1/auth/sso/login", follow_redirects=False)) == "provider"
    assert len(calls) == 1  # the failure is remembered for a moment: a provider that hangs is not asked again by every request
    sso._provider.clear()
    client.cookies.clear()


@pytest.mark.parametrize("doc", [
    {"issuer": "https://evil.example.test", "authorization_endpoint": "https://evil.example.test/auth", "token_endpoint": "https://evil.example.test/t", "jwks_uri": "https://evil.example.test/k"},
    {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/auth", "token_endpoint": "http://idp.example.test/token", "jwks_uri": ISSUER + "/keys"},  # the secret would travel in the clear
    {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/auth"},
])
def test_a_discovery_document_that_cannot_be_trusted_is_refused(client, idp, monkeypatch, doc):
    monkeypatch.setattr(sso, "_get", lambda url: doc)
    sso._provider.clear()
    assert reason(client.get("/api/v1/auth/sso/login", follow_redirects=False)) == "provider"
    sso._provider.clear()


def test_the_provider_must_be_reached_over_https_unless_it_is_on_this_machine(monkeypatch):
    for ok in ("https://idp.example.test/realms/x", "http://localhost:8085/realms/x", "http://127.0.0.1:8085"):
        assert sso._encrypted(ok) == ok
    for bad in ("http://idp.example.test/realms/x", "http://localhost.evil.example.test/", "ftp://idp.example.test", ""):
        with pytest.raises(ValueError):
            sso._encrypted(bad)


def test_sign_in_attempts_from_one_address_are_limited(client, idp, monkeypatch):
    from app import security
    monkeypatch.setattr(sso, "rate_limit", security.rate_limit)
    went = [client.get("/api/v1/auth/sso/login", follow_redirects=False).headers["location"] for _ in range(32)]
    assert went[0].startswith(ISSUER + "/auth?") and went[-1] == HOME + "/login?sso_error=busy"
