"""Identity: sign-on providers per organization, groups and what they grant, SAML 2.0, SCIM 2.0.

The identity providers are stand-ins with real keys: real ID tokens and really signed SAML answers, their HTTP faked.
"""
import base64
import json
import secrets
import time
import zlib
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from lxml import etree
from signxml import XMLSigner

from app import sso
from app.config import settings
from app.db import IdentityProvider, SessionLocal, User

HOME = "https://rag.example.test"
SSO = "/api/v1/auth/sso"
USER, GROUP = "urn:ietf:params:scim:schemas:core:2.0:User", "urn:ietf:params:scim:schemas:core:2.0:Group"
ENTERPRISE = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


class Oidc:
    def __init__(self, issuer: str, client_id: str):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.issuer, self.client_id, self.claims = issuer, client_id, {}
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        self.docs = {issuer + "/.well-known/openid-configuration": {"issuer": issuer, "authorization_endpoint": issuer + "/auth", "token_endpoint": issuer + "/token",
                                                                    "jwks_uri": issuer + "/keys"},
                     issuer + "/keys": {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}}

    def token(self, data):
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": self.client_id, "sub": "sub-" + self.claims.get("email", ""), "iat": now, "exp": now + 300, "email_verified": True, **self.claims}
        return {"id_token": jwt.encode(claims, self.key, "RS256", headers={"kid": "k1"})}


@pytest.fixture
def idps(monkeypatch):
    """-> make(issuer, client_id): a stand-in OpenID Connect provider the app can reach."""
    made: dict[str, Oidc] = {}

    def get(url, guard=False):
        for i in made.values():
            if url in i.docs:
                return i.docs[url]
        raise httpx.ConnectError(url)

    monkeypatch.setattr(sso, "_get", get)
    monkeypatch.setattr(sso, "_post", lambda url, data, guard=False: made[url.removesuffix("/token")].token(data))
    monkeypatch.setattr(sso, "rate_limit", lambda *a, **k: None)
    monkeypatch.setattr(settings, "public_url", HOME)
    sso._provider.clear()
    return lambda issuer, client_id="rag": made.setdefault(issuer, Oidc(issuer, client_id))


def oidc_provider(api, idp, **more):
    r = api.post("/admin/identity/providers", json={"kind": "oidc", "label": "Company login", "issuer": idp.issuer, "client_id": idp.client_id, **more})
    assert r.status_code == 200, r.text
    return r.json()


def start(client, pid):
    client.cookies.clear()
    r = client.get(SSO + "/login", params={"provider": pid}, follow_redirects=False)
    assert r.status_code == 302, r.text
    for cookie in client.cookies.jar:  # the cookie is Secure; the test client speaks http and would not send it back
        cookie.secure = False
    return {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}, r


def oidc_sign_in(client, idp, pid, email, **claims):
    q, _ = start(client, pid)
    idp.claims = {"email": email, "nonce": q["nonce"], **claims}
    return client.get(SSO + "/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False)


def reason(resp) -> str:
    where = resp.headers["location"]
    assert where == HOME + "/" or where.startswith(HOME + "/login?sso_error="), where
    return where.split("sso_error=")[1] if "sso_error=" in where else ""


def account(email) -> User:
    with SessionLocal() as db:
        return db.query(User).filter_by(email=email).one()


def session(admin, client):
    """The signed-in browser as an API identity."""
    return type(admin)(client, client.cookies.get("access_token"))


@pytest.fixture
def cleanup(admin, outsider):
    yield
    for api in (admin, outsider):
        for p in api.get("/admin/identity").json()["providers"]:
            api.delete(f"/admin/identity/providers/{p['id']}")
        api.put("/admin/identity/groups", json={})
        api.delete("/admin/identity/scim-token")


# ------------------------------------------------------------------ providers
def test_providers_belong_to_one_organization_and_keep_their_secret(client, admin, people, outsider, idps, cleanup):
    idp = idps("https://login.aldermoor.test/realms/staff")
    assert people[1].get("/admin/identity").status_code == 403
    base = {"kind": "oidc", "label": "Staff", "issuer": idp.issuer, "client_id": "rag"}
    for bad in ({"issuer": "http://login.aldermoor.test"}, {"client_id": ""}, {"allowed_domains": ["not a domain"]}, {"default_role": "admin"}):
        assert admin.post("/admin/identity/providers", json={**base, **bad}).status_code == 422, bad
    made = admin.post("/admin/identity/providers", json={**base, "client_secret": "s3cret-value-of-the-client", "allowed_domains": ["Aldermoor.example"]})
    assert made.status_code == 200 and "s3cret-value-of-the-client" not in made.text
    p = made.json()
    assert p["client_secret_set"] is True and p["allowed_domains"] == ["aldermoor.example"]
    assert p["start"] == f"{HOME}{SSO}/login?provider={p['id']}" and p["redirect_uri"] == f"{HOME}{SSO}/callback"
    assert "s3cret-value-of-the-client" not in admin.get("/admin/identity").text
    with SessionLocal() as db:  # stored encrypted
        assert "s3cret-value-of-the-client" not in db.get(IdentityProvider, p["id"]).secret
        assert sso.find(db, str(p["id"])).client_secret == "s3cret-value-of-the-client"
    # another organization neither sees nor touches it
    assert outsider.get("/admin/identity").json()["providers"] == []
    assert outsider.put(f"/admin/identity/providers/{p['id']}", json=base).status_code == 404
    assert outsider.delete(f"/admin/identity/providers/{p['id']}").status_code == 404
    # the sign-in page finds a person's providers by their existing account, never by a domain an organization claims
    found = lambda email: client.get(SSO + "/discover", params={"email": email}).json()  # noqa: E731
    assert found("ADMIN@aldermoor.example") == [{"id": str(p["id"]), "label": "Staff"}]
    assert found("eve@rival.example") == [] and found("nobody@aldermoor.example") == []
    assert client.get(SSO + "/config").json()["discover"] is True
    # a stored secret is not sent to a provider at a new address
    moved = admin.put(f"/admin/identity/providers/{p['id']}", json={**base, "issuer": "https://elsewhere.test"}).json()
    assert moved["client_secret_set"] is False and admin.put(f"/admin/identity/providers/{p['id']}", json={**base, "kind": "saml"}).status_code == 422
    assert admin.put(f"/admin/identity/providers/{p['id']}", json={**base, "enabled": False}).status_code == 200
    assert client.get(SSO + "/login", params={"provider": p["id"]}, follow_redirects=False).status_code == 404 and found("admin@aldermoor.example") == []
    assert admin.delete(f"/admin/identity/providers/{p['id']}").status_code == 200
    assert client.get(SSO + "/login", params={"provider": "999999"}, follow_redirects=False).status_code == 404


def test_each_organization_signs_in_through_its_own_provider(client, admin, outsider, idps, cleanup):
    ours, theirs, second = idps("https://login.aldermoor.test"), idps("https://login.rival.test"), idps("https://second.aldermoor.test")
    a = oidc_provider(admin, ours, allowed_domains=["aldermoor.example"])["id"]
    b = oidc_provider(outsider, theirs, allowed_domains=["*"])["id"]
    a2 = oidc_provider(admin, second, allowed_domains=["aldermoor.example"])["id"]
    assert reason(oidc_sign_in(client, ours, a, "sam@aldermoor.example")) == ""
    me = client.get("/api/v1/auth/me").json()
    sam = account("sam@aldermoor.example")
    assert me["email"] == "sam@aldermoor.example" and me["role"] == "viewer" and sam.org_id == account("admin@aldermoor.example").org_id
    assert sam.sso_subject == "https://login.aldermoor.test sub-sam@aldermoor.example"
    # the other organization's provider can vouch for any address, and still opens no account of this one
    for email in ("sam@aldermoor.example", "admin@aldermoor.example"):
        assert reason(oidc_sign_in(client, theirs, b, email)) == "other_org"
        assert client.get("/api/v1/auth/me").status_code == 401
    assert reason(oidc_sign_in(client, theirs, b, "pat@rival.example")) == ""
    assert account("pat@rival.example").org_id == account("eve@rival.example").org_id != sam.org_id
    assert reason(oidc_sign_in(client, ours, a, "pat@rival.example")) == "domain"
    # a token of one provider is worth nothing at another: neither its issuer nor its key is accepted
    assert reason(oidc_sign_in(client, ours, a, "sam@aldermoor.example", iss=theirs.issuer)) == "unverified"
    ours.key, kept = theirs.key, ours.key
    assert reason(oidc_sign_in(client, ours, a, "sam@aldermoor.example")) == "unverified"
    ours.key = kept
    # an account stays with the identity it first signed in as, also against a second provider of its own organization
    assert reason(oidc_sign_in(client, second, a2, "sam@aldermoor.example")) == "identity"
    # the answer goes to the provider the browser was sent to: starting at one and finishing with another's token fails
    q, _ = start(client, a)
    theirs.claims = {"email": "sam@aldermoor.example", "nonce": q["nonce"]}
    ours.token, kept = theirs.token, ours.token
    assert reason(client.get(SSO + "/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False)) == "unverified"
    ours.token = kept
    client.cookies.clear()


def test_groups_from_the_provider_set_role_department_and_document_access(client, admin, people, outsider, idps, cleanup):
    idp = idps("https://login.aldermoor.test")
    pid = oidc_provider(admin, idp, allowed_domains=["aldermoor.example"], group_claim="groups")["id"]
    assert people[0].put("/admin/identity/groups", json={"group_roles": {"x": "admin"}}).status_code == 403
    assert admin.put("/admin/identity/groups", json={"group_roles": {"x": "owner"}}).status_code == 422
    mapping = {"group_roles": {"Knowledge Editors": "editor", "Platform Admins": "admin"}, "group_departments": {"Finance Team": "Finance"}}
    assert admin.put("/admin/identity/groups", json=mapping).json()["group_departments"] == {"Finance Team": "finance"}
    doc = admin.upload("finance_forecast.txt", b"The Zephyrine budget reserve for 2027 is 4.2 million.", visibility="group", group="Finance Team").json()["document_id"]
    assert admin.get(f"/documents/{doc}").json()["acl"][0] == "group:finance team"
    sees = lambda api: doc in [s["doc_id"] for s in api.post("/search/explore", json={"query": "Zephyrine budget reserve"}).json()["final"]]  # noqa: E731

    assert reason(oidc_sign_in(client, idp, pid, "gina@aldermoor.example", groups=["knowledge editors", "Finance Team", "Unmapped"])) == ""
    gina = session(admin, client)
    me = gina.get("/auth/me").json()
    assert me["role"] == "editor" and me["department"] == "finance" and account("gina@aldermoor.example").groups == ["Finance Team", "Unmapped", "knowledge editors"]
    assert sees(gina) and gina.get(f"/documents/{doc}").status_code == 200
    assert not sees(people[0]) and not sees(people[1]) and people[1].get(f"/documents/{doc}").status_code == 404 and not sees(outsider)
    # the provider says there are too many groups to list: nothing is known, so nothing changes
    assert reason(oidc_sign_in(client, idp, pid, "gina@aldermoor.example", hasgroups=True)) == ""
    assert session(admin, client).get("/auth/me").json()["role"] == "editor"
    # no claim at all is a person in no group (Entra ID leaves it out then): everything the groups gave goes
    assert reason(oidc_sign_in(client, idp, pid, "gina@aldermoor.example")) == ""
    gina = session(admin, client)
    me = gina.get("/auth/me").json()
    assert me["role"] == "viewer" and me["department"] == "" and not sees(gina) and gina.get(f"/documents/{doc}").status_code == 404
    # the mapping is the one way a provider makes an admin
    assert reason(oidc_sign_in(client, idp, pid, "gina@aldermoor.example", groups="Platform Admins")) == ""
    assert session(admin, client).get("/admin/identity").status_code == 200
    assert reason(oidc_sign_in(client, idp, pid, "gina@aldermoor.example", groups=[])) == ""
    assert session(admin, client).get("/admin/identity").status_code == 403
    # an organization's last admin keeps the role whatever the directory says
    theirs = idps("https://login.rival.test")
    rival = oidc_provider(outsider, theirs, allowed_domains=["rival.example"], group_claim="groups")["id"]
    outsider.put("/admin/identity/groups", json={"group_roles": {"Admins": "admin"}})
    with SessionLocal() as db:
        admins = db.query(User).filter_by(org_id=account("eve@rival.example").org_id, role="admin", active=True).count()
    if admins == 1:
        assert reason(oidc_sign_in(client, theirs, rival, "eve@rival.example", groups=[])) == ""
        assert account("eve@rival.example").role == "admin"
        with SessionLocal() as db:  # untie the account again: later tests sign in with its password only
            db.query(User).filter_by(email="eve@rival.example").update({"sso_subject": "", "groups": None})
            db.commit()
    admin.delete(f"/documents/{doc}")
    client.cookies.clear()


# ------------------------------------------------------------------ SAML 2.0
def certificate():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "stand-in idp")]), datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30)).sign(key, hashes.SHA256()))
    return key, cert.public_bytes(serialization.Encoding.PEM).decode()


class Saml:
    """A stand-in SAML identity provider for one registered application."""
    ENTITY = "https://saml.aldermoor.test/idp"

    def __init__(self, api, **more):
        self.key, self.cert = certificate()
        r = api.post("/admin/identity/providers", json={"kind": "saml", "label": "Staff SAML", "issuer": self.ENTITY, "sso_url": self.ENTITY + "/sso", "certificate": self.cert,
                                                         "allowed_domains": ["aldermoor.example"], **more})
        assert r.status_code == 200, r.text
        self.p = r.json()
        self.id = self.p["id"]

    def assertion(self, request_id, email, groups=(), issuer=None, audience=None, recipient=None, minutes=5, in_response_to=None, name_id=None):
        t = lambda m: (datetime.now(timezone.utc) + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        attrs = ('<saml:AttributeStatement><saml:Attribute Name="memberOf">' + "".join(f"<saml:AttributeValue>{g}</saml:AttributeValue>" for g in groups)
                 + "</saml:Attribute></saml:AttributeStatement>") if groups else ""
        return (f'<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="_a{secrets.token_hex(8)}" Version="2.0" IssueInstant="{t(0)}">'
                f'<saml:Issuer>{issuer or self.ENTITY}</saml:Issuer><saml:Subject><saml:NameID>{name_id or email}</saml:NameID>'
                f'<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer"><saml:SubjectConfirmationData InResponseTo="{in_response_to or request_id}" '
                f'NotOnOrAfter="{t(minutes)}" Recipient="{recipient or self.p["acs"]}"/></saml:SubjectConfirmation></saml:Subject>'
                f'<saml:Conditions NotBefore="{t(minutes - 6)}" NotOnOrAfter="{t(minutes)}"><saml:AudienceRestriction><saml:Audience>{audience or self.p["entity_id"]}</saml:Audience>'
                f'</saml:AudienceRestriction></saml:Conditions>{attrs}</saml:Assertion>')

    def response(self, request_id, assertions: str, status="Success"):
        return (f'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" ID="_r{secrets.token_hex(8)}" Version="2.0" Destination="{self.p["acs"]}" '
                f'InResponseTo="{request_id}"><samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:{status}"/></samlp:Status>{assertions}</samlp:Response>')

    def signed(self, xml: str, key=None, cert=None) -> str:
        root = etree.fromstring(xml)
        out = XMLSigner(c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#").sign(root, key=key or self.key, cert=cert or self.cert, reference_uri="#" + root.get("ID"))
        return etree.tostring(out).decode()

    def answer(self, client, xml_for, relay=None, cookie=True):
        """Start a sign-in, let xml_for(request id) write the provider's answer, post it back as the browser would."""
        q, _ = start(client, self.id)
        request = etree.fromstring(zlib.decompress(base64.b64decode(q["SAMLRequest"]), -15))
        assert request.get("AssertionConsumerServiceURL") == self.p["acs"] and request.get("Destination") == self.ENTITY + "/sso"
        if not cookie:
            client.cookies.clear()
        self.last = {"SAMLResponse": base64.b64encode(xml_for(request.get("ID")).encode()).decode(), "RelayState": relay or q["RelayState"]}
        self.tx = client.cookies.get("sso_tx")
        return client.post(f"{SSO}/saml/{self.id}/acs", data=self.last, follow_redirects=False)


def test_saml_sign_in_accepts_only_what_the_provider_signed_for_this_application(client, admin, idps, cleanup):
    assert admin.post("/admin/identity/providers", json={"kind": "saml", "label": "x", "issuer": Saml.ENTITY, "sso_url": Saml.ENTITY, "certificate": "not one"}).status_code == 422
    idp = Saml(admin, group_claim="memberOf")
    admin.put("/admin/identity/groups", json={"group_roles": {"Knowledge Editors": "editor"}})
    meta = client.get(f"{SSO}/saml/{idp.id}/metadata")
    assert meta.status_code == 200 and idp.p["acs"] in meta.text and "s3cret" not in meta.text
    _, first = start(client, idp.id)
    flags = first.headers["set-cookie"].lower()  # the answer is a cross-site POST: the one-time cookie must be SameSite=None and Secure to come back
    assert "samesite=none" in flags and "secure" in flags and "httponly" in flags

    # signed assertion inside an unsigned response
    ok = idp.answer(client, lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example", groups=["Knowledge Editors"]))))
    assert ok.status_code == 303 and reason(ok) == ""
    me = client.get("/api/v1/auth/me").json()
    assert me["email"] == "sara@aldermoor.example" and me["role"] == "editor" and account("sara@aldermoor.example").sso_subject == f"{Saml.ENTITY} sara@aldermoor.example"
    # the same answer a second time opens nothing, also with the one-time cookie put back
    client.cookies.clear()
    client.cookies.set("sso_tx", idp.tx)
    assert reason(client.post(f"{SSO}/saml/{idp.id}/acs", data=idp.last, follow_redirects=False)) == "incomplete"
    assert client.get("/api/v1/auth/me").status_code == 401
    # signed response around the assertion
    assert reason(idp.answer(client, lambda rid: idp.signed(idp.response(rid, idp.assertion(rid, "sara@aldermoor.example"))))) == ""
    assert client.get("/api/v1/auth/me").json()["role"] == "viewer"  # no group attribute in this answer: in no group, so what the group gave is gone

    other_key, other_cert = certificate()
    forged = lambda rid, email="admin@aldermoor.example": idp.assertion(rid, email)  # noqa: E731
    refused = {
        "not signed": lambda rid: idp.response(rid, forged(rid)),
        "signed with someone else's key, their certificate enclosed": lambda rid: idp.response(rid, idp.signed(forged(rid), other_key, other_cert)),
        "changed after signing": lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example")).replace("sara@", "admin@")),
        "issued for another application": lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example", audience="https://other.app.test"))),
        "addressed elsewhere": lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example", recipient="https://other.app.test/acs"))),
        "from another issuer": lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example", issuer="https://evil.test"))),
        "expired": lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example", minutes=-3))),
        "answers another request": lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example", in_response_to="_someone-elses"))),
        "a failure status": lambda rid: idp.signed(idp.response(rid, idp.assertion(rid, "sara@aldermoor.example"), status="Responder")),
        "a document type": lambda rid: '<!DOCTYPE r [<!ENTITY x "y">]>' + idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example"))),
        "not XML": lambda rid: "<<<",
    }
    for what, xml in refused.items():
        assert reason(idp.answer(client, xml)) == "unverified", what
        assert client.get("/api/v1/auth/me").status_code == 401, what
    # a forged assertion beside a genuinely signed one: only the signed one is read
    wrapped = idp.answer(client, lambda rid: idp.response(rid, forged(rid) + idp.signed(idp.assertion(rid, "sara@aldermoor.example"))))
    assert reason(wrapped) != "" or client.get("/api/v1/auth/me").json()["email"] == "sara@aldermoor.example"
    # a comment inside the name does not cut it short: the whole signed text is the address, and that address is not allowed here
    cut = idp.answer(client, lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "x", name_id="admin@aldermoor.example<!-- -->.evil.test"))))
    assert reason(cut) == "domain" and client.get("/api/v1/auth/me").status_code == 401
    # the browser must be the one that started, and the answer must reach the provider it was started with
    assert reason(idp.answer(client, lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example"))), cookie=False)) == "expired"
    assert reason(idp.answer(client, lambda rid: idp.response(rid, idp.signed(idp.assertion(rid, "sara@aldermoor.example"))), relay="other")) == "incomplete"
    twin = Saml(admin)
    start(client, twin.id)
    assert reason(client.post(f"{SSO}/saml/{idp.id}/acs", data=idp.last, follow_redirects=False)) == "incomplete"
    assert account("admin@aldermoor.example").sso_subject == ""
    client.cookies.clear()


# ------------------------------------------------------------------ SCIM 2.0
class Scim:
    def __init__(self, client, token):
        self.c, self.h = client, {"Authorization": f"Bearer {token}"}

    def __call__(self, method, path, **kw):
        return self.c.request(method, "/api/v1/scim/v2" + path, headers=self.h, **kw)

    def find(self, email):
        return self("GET", "/Users", params={"filter": f'userName eq "{email}"'}).json()


def patch(*ops):
    return {"schemas": [PATCH], "Operations": list(ops)}


@pytest.fixture
def scim(client, admin, outsider, monkeypatch, cleanup):
    monkeypatch.setattr(settings, "public_url", HOME)
    new = lambda api: api.post("/admin/identity/scim-token").json()["token"]  # noqa: E731
    return Scim(client, new(admin)), Scim(client, new(outsider))


def test_scim_needs_the_organizations_own_token(client, admin, people, outsider, scim):
    ours, theirs = scim
    assert people[0].post("/admin/identity/scim-token").status_code == 403
    token = ours.h["Authorization"][7:]
    other_org = account("eve@rival.example").org_id
    for bad in ("", "Bearer nope", "Bearer scim_1_" + "x" * 43, f"Bearer scim_{other_org}_{token.split('_', 2)[2]}", "Basic " + token):
        r = client.get("/api/v1/scim/v2/Users", headers={"Authorization": bad} if bad else {})
        assert r.status_code == 401 and r.headers["content-type"].startswith("application/scim+json") and r.json()["status"] == "401", bad
    assert ours("GET", "/Users").status_code == 200
    # a new token replaces the old one; removing it switches provisioning off
    fresh = admin.post("/admin/identity/scim-token").json()["token"]
    assert ours("GET", "/Users").status_code == 401 and Scim(client, fresh)("GET", "/Users").status_code == 200
    assert admin.get("/admin/identity").json()["scim"]["enabled"] is True and fresh not in admin.get("/admin/identity").text
    admin.delete("/admin/identity/scim-token")
    assert Scim(client, fresh)("GET", "/Users").status_code == 401
    # one organization's directory reaches nobody else's people
    boss = account("admin@aldermoor.example")
    listed = theirs("GET", "/Users", params={"count": 200}).json()
    assert listed["totalResults"] >= 1 and all(u["userName"].endswith("@rival.example") for u in listed["Resources"])
    assert theirs.find("admin@aldermoor.example")["totalResults"] == 0
    for method, body in (("GET", None), ("PUT", {"userName": "admin@aldermoor.example", "active": False}), ("PATCH", patch({"op": "replace", "path": "active", "value": False})), ("DELETE", None)):
        assert theirs(method, f"/Users/{boss.id}", json=body).status_code == 404, method
    assert theirs("POST", "/Users", json={"userName": "admin@aldermoor.example", "active": True}).status_code == 409
    assert theirs("POST", "/Groups", json={"displayName": "Raiders", "members": [{"value": str(boss.id)}]}).status_code == 400
    assert theirs("GET", "/Groups", params={"filter": 'displayName eq "Raiders"'}).json()["totalResults"] == 0
    assert account("admin@aldermoor.example").active and account("admin@aldermoor.example").groups in (None, [])


def test_scim_creates_changes_and_removes_people(client, admin, outsider, scim):
    ours, theirs = scim
    made = ours("POST", "/Users", json={"schemas": [USER, ENTERPRISE], "userName": "Nina@Aldermoor.example", "externalId": "dir-17", "active": True,
                                        "name": {"givenName": "Nina", "familyName": "Okafor"}, ENTERPRISE: {"department": "Legal"}})
    assert made.status_code == 201 and made.headers["content-type"].startswith("application/scim+json")
    nina = made.json()
    assert made.headers["location"] == nina["meta"]["location"] == f"{HOME}/api/v1/scim/v2/Users/{nina['id']}"
    assert nina["userName"] == "nina@aldermoor.example" and nina["displayName"] == "Nina Okafor" and nina["active"] is True and nina[ENTERPRISE]["department"] == "legal"
    row = account("nina@aldermoor.example")
    assert row.role == "viewer" and row.external_id == "dir-17" and row.org_id == account("admin@aldermoor.example").org_id
    assert client.post("/api/v1/auth/login", data={"username": "nina@aldermoor.example", "password": ""}).status_code in (401, 422)  # no password to guess
    assert ours("POST", "/Users", json={"userName": "nina@aldermoor.example", "active": True}).json()["scimType"] == "uniqueness"
    assert ours("POST", "/Users", json={"userName": "not an address", "active": True}).status_code == 400
    assert ours("POST", "/Users", json={"userName": "quiet@aldermoor.example"}).status_code == 400  # nobody is switched on by omission
    # what a directory asks before it creates: is this person there already?
    assert ours.find("NINA@aldermoor.example")["Resources"][0]["id"] == nina["id"] and ours.find("nobody@aldermoor.example") == {**ours.find("nobody@aldermoor.example"), "totalResults": 0, "Resources": []}
    assert ours("GET", "/Users", params={"filter": 'externalId eq "dir-17"'}).json()["totalResults"] == 1
    assert ours("GET", "/Users", params={"filter": 'userName co "nina"'}).json()["scimType"] == "invalidFilter"  # refused, not ignored: ignoring it would list everybody
    page = ours("GET", "/Users", params={"startIndex": 2, "count": 1}).json()
    assert page["itemsPerPage"] == 1 and page["startIndex"] == 2 and page["totalResults"] > 2
    # attribute changes, the way Entra ID and the way Okta send them
    r = ours("PATCH", f"/Users/{nina['id']}", json=patch({"op": "Replace", "path": "displayName", "value": "Nina O."}, {"op": "Add", "path": f"{ENTERPRISE}:department", "value": "Compliance"},
                                                             {"op": "Replace", "path": 'emails[type eq "work"].value', "value": "nina.okafor@aldermoor.example"}))
    assert r.status_code == 200 and r.json()["displayName"] == "Nina O." and r.json()[ENTERPRISE]["department"] == "compliance" and r.json()["userName"] == "nina.okafor@aldermoor.example"
    r = ours("PATCH", f"/Users/{nina['id']}", json=patch({"op": "replace", "value": {"userName": "nina@aldermoor.example", "name.givenName": "Nina", "name.familyName": "Okafor", "displayName": ""}}))
    assert r.json()["userName"] == "nina@aldermoor.example" and r.json()["displayName"] == "Nina Okafor"
    assert ours("PATCH", f"/Users/{nina['id']}", json=patch({"op": "remove", "path": "userName"})).status_code == 400
    assert ours("PATCH", f"/Users/{nina['id']}", json=patch({"op": "move", "path": "active", "value": True})).status_code == 400
    r = ours("PUT", f"/Users/{nina['id']}", json={"schemas": [USER], "userName": "nina@aldermoor.example", "displayName": "N. Okafor", "active": True})
    assert r.json()["displayName"] == "N. Okafor" and "externalId" not in r.json() and ENTERPRISE not in r.json()  # a replacement drops what it leaves out
    assert ours("PUT", f"/Users/{nina['id']}", json={"userName": "nina@aldermoor.example"}).status_code == 400  # and must say whether the person is active
    # removal hides the person from the directory and keeps the record; sending them again brings the same account back
    assert ours("DELETE", f"/Users/{nina['id']}").status_code == 204
    assert ours("GET", f"/Users/{nina['id']}").status_code == 404 and ours.find("nina@aldermoor.example")["totalResults"] == 0
    row = account("nina@aldermoor.example")
    assert row.active is False and row.deprovisioned is not None
    back = ours("POST", "/Users", json={"userName": "nina@aldermoor.example", "active": True})
    assert back.status_code == 201 and back.json()["id"] == nina["id"] and back.json()["active"] is True
    # an organization's last admin cannot be switched off or removed by its directory
    with SessionLocal() as db:
        eve = account("eve@rival.example")
        alone = db.query(User).filter_by(org_id=eve.org_id, role="admin", active=True).count() == 1
    if alone:
        assert theirs("PATCH", f"/Users/{eve.id}", json=patch({"op": "replace", "path": "active", "value": "False"})).status_code == 409
        assert theirs("DELETE", f"/Users/{eve.id}").status_code == 409 and account("eve@rival.example").active
    ours("DELETE", f"/Users/{nina['id']}")


def test_scim_deactivation_ends_sessions_and_api_keys_for_good(client, admin, scim):
    ours, _ = scim
    from conftest import login
    assert admin.post("/admin/users", json={"email": "leaver@aldermoor.example", "password": "pass-word-123", "role": "editor", "department": "ops"}).status_code == 200
    leaver = login(client, "leaver@aldermoor.example", "pass-word-123")
    key = leaver.post("/apikeys", json={"name": "script", "scopes": ["read"]}).json()["key"]
    by_key = lambda: client.get("/api/v1/documents", headers={"X-API-Key": key}).status_code  # noqa: E731
    assert leaver.get("/auth/me").status_code == 200 and by_key() == 200
    uid = ours.find("leaver@aldermoor.example")["Resources"][0]["id"]
    off = ours("PATCH", f"/Users/{uid}", json=patch({"op": "Replace", "path": "active", "value": "False"}))  # Entra ID sends the text "False"
    assert off.status_code == 200 and off.json()["active"] is False
    assert leaver.get("/auth/me").status_code == 401 and by_key() == 401
    assert client.post("/api/v1/auth/login", data={"username": "leaver@aldermoor.example", "password": "pass-word-123"}).status_code in (401, 403)
    # switched on again (Okta's form): they can sign in anew, and nothing issued before the switch-off works again
    assert ours("PATCH", f"/Users/{uid}", json=patch({"op": "replace", "value": {"active": True}})).json()["active"] is True
    assert leaver.get("/auth/me").status_code == 401 and by_key() == 401
    assert login(client, "leaver@aldermoor.example", "pass-word-123").get("/auth/me").status_code == 200
    with SessionLocal() as db:
        from app.db import AuditLog
        assert {a.action for a in db.query(AuditLog).filter_by(target="leaver@aldermoor.example")} >= {"identity.deprovision", "scim.user_patch"}
    ours("DELETE", f"/Users/{uid}")


def test_scim_groups_grant_what_the_organization_mapped(client, admin, outsider, scim):
    ours, theirs = scim
    admin.put("/admin/identity/groups", json={"group_roles": {"Knowledge Editors": "editor"}, "group_departments": {"Knowledge Editors": "library"}})
    ids = [ours("POST", "/Users", json={"userName": f"{n}@aldermoor.example", "active": True}).json()["id"] for n in ("omar", "priya")]
    role = lambda n: (account(f"{n}@aldermoor.example").role, account(f"{n}@aldermoor.example").department)  # noqa: E731
    made = ours("POST", "/Groups", json={"schemas": [GROUP], "displayName": "Knowledge Editors", "externalId": "g-1", "members": [{"value": ids[0]}]})
    assert made.status_code == 201 and [m["value"] for m in made.json()["members"]] == [ids[0]]
    gid = made.json()["id"]
    assert role("omar") == ("editor", "library") and role("priya") == ("viewer", "")
    assert ours("GET", f"/Users/{ids[0]}").json()["groups"] == [{"value": gid, "display": "Knowledge Editors", "$ref": f"{HOME}/api/v1/scim/v2/Groups/{gid}"}]
    assert ours("POST", "/Groups", json={"displayName": "Knowledge Editors"}).status_code == 409
    assert ours("GET", "/Groups", params={"filter": 'displayName eq "Knowledge Editors"', "excludedAttributes": "members"}).json()["Resources"][0].get("members") is None
    # Okta adds with a list, Entra ID removes with a filter path
    assert ours("PATCH", f"/Groups/{gid}", json=patch({"op": "add", "path": "members", "value": [{"value": ids[1]}]})).status_code == 200
    assert role("priya") == ("editor", "library")
    assert ours("PATCH", f"/Groups/{gid}", json=patch({"op": "Remove", "path": f'members[value eq "{ids[0]}"]'})).status_code == 200
    assert role("omar") == ("viewer", "") and [m["value"] for m in ours("GET", f"/Groups/{gid}").json()["members"]] == [ids[1]]
    assert ours("PATCH", f"/Groups/{gid}", json=patch({"op": "replace", "path": "members", "value": [{"value": ids[0]}]})).status_code == 200
    assert role("omar")[0] == "editor" and role("priya")[0] == "viewer"
    assert ours("PATCH", f"/Groups/{gid}", json=patch({"op": "add", "path": "members", "value": [{"value": "999999"}]})).status_code == 400
    # another organization's directory cannot touch the group, and cannot join it
    assert theirs("GET", f"/Groups/{gid}").status_code == 404 and theirs("DELETE", f"/Groups/{gid}").status_code == 404
    # a document whose readers are the group follows the group's name, and loses the name when the group is removed
    from app.db import Document, SessionLocal
    doc = admin.upload("editors_only.txt", data=b"The reading room key is kept at the front desk.", visibility="group", group="Knowledge Editors").json()["document_id"]

    def readers():
        with SessionLocal() as db:
            return {p for p in db.get(Document, doc).acl if p.startswith("group:")}
    assert readers() == {"group:knowledge editors"}
    # under a new name the group grants what that name is mapped to: here nothing
    renamed = ours("PUT", f"/Groups/{gid}", json={"displayName": "Librarians", "members": [{"value": ids[0]}, {"value": ids[1]}]})
    assert renamed.status_code == 200 and len(renamed.json()["members"]) == 2
    assert role("omar") == ("viewer", "") and account("omar@aldermoor.example").groups == ["Librarians"]
    assert readers() == {"group:librarians"}
    assert ours("PATCH", f"/Groups/{gid}", json=patch({"op": "replace", "value": {"displayName": "Knowledge Editors"}})).status_code == 200
    assert role("priya") == ("editor", "library")
    assert ours("DELETE", f"/Groups/{gid}").status_code == 204
    assert role("omar") == ("viewer", "") and account("priya@aldermoor.example").groups == [] and ours("GET", f"/Groups/{gid}").status_code == 404
    assert readers() == set()  # a group made later under the old name does not inherit the document
    admin.delete(f"/documents/{doc}")
    for uid in ids:
        ours("DELETE", f"/Users/{uid}")


def test_scim_passes_the_protocol_compliance_checks(admin, scim, monkeypatch):
    tester = pytest.importorskip("scim2_tester")
    from fastapi.testclient import TestClient
    from scim2_client.engines.httpx2 import SyncSCIMClient
    from scim2_tester import filling
    from scim2_tester.checkers import patch_add, patch_replace

    from app.main import app
    ours, _ = scim
    invent = filling.generate_random_value

    def value(context, path, *a, **kw):
        """The tester invents a random userName; here a userName is the person's email address, as Entra ID and Okta send it."""
        made = invent(context, path, *a, **kw)
        return f"{context.random_uuid()}@aldermoor.example" if made is not None and str(path).split(":")[-1].lower() == "username" else made

    for module in (filling, patch_add, patch_replace):
        monkeypatch.setattr(module, "generate_random_value", value)
    before = ours("GET", "/Users", params={"count": 0}).json()["totalResults"]
    http = TestClient(app, base_url=HOME + "/api/v1/scim/v2", headers=ours.h)
    scim_client = SyncSCIMClient(http)
    scim_client.discover()
    results = tester.check_server(scim_client)
    bad = [f"{r.status.name}: {r.title} [{r.resource_type or ''} {r.attribute or ''}] {str(r.reason)[:300]}" for r in results if r.status.name in ("ERROR", "CRITICAL")]
    assert not bad, "\n".join(bad)
    assert not [r.title for r in results if r.status.name == "DEVIATION"]
    assert sum(r.status.name in ("SUCCESS", "COMPLIANT") for r in results) >= 100
    assert ours("GET", "/Users", params={"count": 0}).json()["totalResults"] == before, "the checks left people behind"
    assert ours("GET", "/Groups").json()["totalResults"] == 0


# ------------------------------------------------------------------ findings of the independent review of this code
def user_id(email) -> int:
    return account(email).id


def test_crafted_filters_addresses_and_ids_cost_nothing(client, admin, scim):
    ours, _ = scim
    began = time.monotonic()
    # a run of spaces could be split three ways by the old filter pattern: 480 of them took seconds, 50,000 would have taken days
    for spaces in (480, 50_000):
        assert ours("POST", "/Users/.search", json={"filter": " " * spaces + "!"}).json()["scimType"] == "invalidFilter"
    long_address = "a@" + "." * 500_000 + "@"
    assert ours("POST", "/Users", json={"userName": long_address, "active": True}).status_code == 400
    assert admin.post("/admin/users", json={"email": long_address, "password": "pass-word-123", "role": "viewer"}).status_code == 422
    assert time.monotonic() - began < 5
    # the filters directories send still work
    for f in ('userName eq "nobody@aldermoor.example"', 'emails[type eq "work"].value eq "nobody@aldermoor.example"', 'emails.value eq "x"', 'externalId eq "e-1"', 'id eq "1"', 'id eq "x"'):
        assert ours("GET", "/Users", params={"filter": f}).status_code == 200, f
    # digits int() or the database cannot take are an unknown id, not a crash
    assert ours("GET", "/Users/\u00b2").status_code == 404 and ours("GET", "/Groups/" + "9" * 30).status_code == 404
    assert ours("PUT", "/Groups/1", json={"displayName": "x", "members": [{"value": "\u00b2"}]}).status_code in (400, 404)
    assert client.get("/api/v1/scim/v2/Users", headers={"Authorization": "Bearer scim_" + "9" * 30 + "_" + "a" * 40}).status_code == 401
    for pid in ("\u00b2", "9" * 20):
        assert client.get(SSO + "/login", params={"provider": pid}, follow_redirects=False).status_code == 404


def test_a_provider_an_organization_adds_is_fetched_like_any_foreign_address(client, admin, idps, cleanup, monkeypatch):
    assert admin.post("/admin/identity/providers", json={"kind": "oidc", "label": "x", "issuer": "http://localhost:8080/realms/x", "client_id": "rag"}).status_code == 422
    idp = idps("https://login.aldermoor.test")
    pid = oidc_provider(admin, idp)["id"]
    asked, inner = [], []

    def get(url, guard=False):
        asked.append(guard)
        inner.append(client.get(SSO + "/login", params={"provider": pid}, follow_redirects=False).headers["location"])  # a second person, while the provider is answering
        return idp.docs[url]
    monkeypatch.setattr(sso, "_get", get)
    sso._provider.clear()
    assert client.get(SSO + "/login", params={"provider": pid}, follow_redirects=False).headers["location"].startswith(idp.issuer + "/auth")
    assert asked == [True, True]  # through the guarded fetch, and the second person did not start a fetch of their own
    assert all(x.endswith("sso_error=provider") for x in inner)
    # the guarded fetch connects to public addresses only, whatever the name says
    for url in ("https://127.0.0.1/keys", "https://10.0.0.5:6333/collections", "https://localhost/x"):
        with pytest.raises(httpx.HTTPError):
            sso._public(url)
    # a discovery document cannot send the key or token request to an internal service
    sso._provider.clear()
    idp.docs[idp.issuer + "/.well-known/openid-configuration"]["jwks_uri"] = "http://127.0.0.1:6333/collections"
    monkeypatch.setattr(sso, "_get", lambda url, guard=False: idp.docs[url])
    assert client.get(SSO + "/login", params={"provider": pid}, follow_redirects=False).headers["location"].endswith("sso_error=provider")


def test_a_start_link_does_not_move_a_signed_in_person_into_another_organization(client, admin, outsider, idps, cleanup):
    theirs = idps("https://login.rival.test")
    pid = oidc_provider(outsider, theirs, allowed_domains=["*"])["id"]
    q, _ = start(client, pid)
    here = admin.h["Authorization"][7:]
    client.cookies.set("access_token", here)  # signed in at Aldermoor in this browser, then sent to the other organization's start link
    theirs.claims = {"email": "eve@rival.example", "nonce": q["nonce"]}
    r = client.get(SSO + "/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False)
    assert reason(r) == "session" and client.cookies.get("access_token") == here
    client.cookies.clear()


def test_the_directory_cannot_move_a_password_account_to_another_address(admin, scim):
    ours, _ = scim
    assert admin.post("/admin/users", json={"email": "boss@aldermoor.example", "password": "pass-word-123", "role": "admin", "department": ""}).status_code == 200
    uid = user_id("boss@aldermoor.example")
    try:
        # found by its address at its first sign-in through the provider: renamed, it would open for whoever holds the new address there
        r = ours("PATCH", f"/Users/{uid}", json=patch({"op": "replace", "path": "userName", "value": "mallory@aldermoor.example"}))
        assert r.status_code == 400 and r.json()["scimType"] == "mutability" and account("boss@aldermoor.example").role == "admin"
        r = ours("PUT", f"/Users/{uid}", json={"userName": "mallory@aldermoor.example", "active": True})
        assert r.status_code == 400 and r.json()["scimType"] == "mutability"
    finally:
        assert admin.patch(f"/admin/users/{uid}", json={"role": "viewer", "active": False}).status_code == 200
    # an account the directory made itself can be renamed
    made = ours("POST", "/Users", json={"userName": "typo@aldermoor.example", "active": True}).json()
    assert account("typo@aldermoor.example").pw_hash == "!"  # and has no password at all
    assert ours("PATCH", f"/Users/{made['id']}", json=patch({"op": "replace", "path": "userName", "value": "fixed@aldermoor.example"})).json()["userName"] == "fixed@aldermoor.example"
    assert ours("DELETE", f"/Users/{made['id']}").status_code == 204


def test_switched_off_and_removed_accounts_do_not_come_back_with_what_they_had(client, admin, scim):
    ours, _ = scim
    from conftest import login
    assert admin.post("/admin/users", json={"email": "gone@aldermoor.example", "password": "pass-word-123", "role": "editor", "department": "hr"}).status_code == 200
    gone, uid = login(client, "gone@aldermoor.example", "pass-word-123"), user_id("gone@aldermoor.example")
    key = gone.post("/apikeys", json={"name": "script", "scopes": ["read"]}).json()["key"]
    by_key = lambda: client.get("/api/v1/documents", headers={"X-API-Key": key}).status_code  # noqa: E731
    assert by_key() == 200
    # an admin switches the account off and on again: what was issued to it stays dead
    assert admin.patch(f"/admin/users/{uid}", json={"active": False}).status_code == 200 and by_key() == 401
    assert admin.patch(f"/admin/users/{uid}", json={"active": True}).status_code == 200
    assert by_key() == 401 and gone.get("/auth/me").status_code == 401
    # the directory removes the person and later sends the address again: the same account, with nothing of what it could do
    assert ours("DELETE", f"/Users/{uid}").status_code == 204
    again = ours("POST", "/Users", json={"userName": "gone@aldermoor.example", "active": True})
    assert again.status_code == 201 and again.json()["id"] == str(uid)
    a = account("gone@aldermoor.example")
    assert (a.role, a.department, a.active) == ("viewer", "", True)
    assert client.post("/api/v1/auth/login", data={"username": "gone@aldermoor.example", "password": "pass-word-123"}).status_code in (401, 403) and by_key() == 401
    assert ours("DELETE", f"/Users/{uid}").status_code == 204


def test_scim_lists_are_cut_in_the_database_and_a_request_is_bounded(scim, monkeypatch):
    ours, _ = scim
    ids = [ours("POST", "/Users", json={"userName": f"page{i}@aldermoor.example", "active": True}).json()["id"] for i in range(3)]
    g = ours("POST", "/Groups", json={"displayName": "Pagers", "members": [{"value": i} for i in ids]}).json()
    other = ours("POST", "/Groups", json={"displayName": "Other"}).json()
    try:
        page = ours("GET", "/Users", params={"startIndex": 2, "count": 1}).json()
        assert page["totalResults"] >= 3 and page["itemsPerPage"] == 1 and len(page["Resources"]) == 1 and page["startIndex"] == 2
        assert ours("GET", "/Users", params={"count": 0}).json()["Resources"] == []
        one = ours("GET", "/Users", params={"filter": 'userName eq "page1@aldermoor.example"'}).json()
        assert one["totalResults"] == 1 and one["Resources"][0]["groups"][0]["display"] == "Pagers"
        found = ours("GET", "/Groups", params={"filter": 'displayName eq "Pagers"'}).json()
        assert found["totalResults"] == 1 and {m["value"] for m in found["Resources"][0]["members"]} == set(ids)
        many = patch(*[{"op": "replace", "path": "displayName", "value": "x"}] * 101)
        assert ours("PATCH", f"/Users/{ids[0]}", json=many).status_code == 400 and ours("PATCH", f"/Groups/{g['id']}", json=many).status_code == 400
        assert ours("PUT", f"/Groups/{g['id']}", json={"displayName": "Pagers", "members": [{"value": ids[0]}] * 1001}).status_code == 400
        # "Pagers" and "pagers" would give the same things, so they are one group
        assert ours("POST", "/Groups", json={"displayName": "pagers"}).json()["scimType"] == "uniqueness"
        assert ours("PATCH", f"/Groups/{other['id']}", json=patch({"op": "replace", "path": "displayName", "value": "PAGERS"})).status_code == 409
        monkeypatch.setattr("app.scim.MAX_USERS", 1)
        assert ours("POST", "/Users", json={"userName": "full@aldermoor.example", "active": True}).status_code == 409
    finally:
        for gid in (g["id"], other["id"]):
            ours("DELETE", f"/Groups/{gid}")
        for i in ids:
            ours("DELETE", f"/Users/{i}")


def test_changing_the_group_mapping_takes_effect_at_once(admin, scim):
    ours, _ = scim
    mapping = lambda roles, depts: admin.put("/admin/identity/groups", json={"group_roles": roles, "group_departments": depts}).status_code  # noqa: E731
    assert mapping({"Contractors": "admin"}, {"Contractors": "ops"}) == 200
    u = ours("POST", "/Users", json={"userName": "contractor@aldermoor.example", "active": True}).json()
    g = ours("POST", "/Groups", json={"displayName": "Contractors", "members": [{"value": u["id"]}]}).json()
    who = lambda: (account("contractor@aldermoor.example").role, account("contractor@aldermoor.example").department)  # noqa: E731
    try:
        assert who() == ("admin", "ops")
        # the person never signs in again and the directory sends nothing: the change still reaches them
        assert mapping({"Contractors": "editor"}, {"Contractors": "field"}) == 200 and who() == ("editor", "field")
        # the last rows are taken away: what they gave goes with them
        assert mapping({}, {}) == 200 and who() == ("viewer", "")
        assert account("admin@aldermoor.example").role == "admin"  # people without groups are not touched
    finally:
        ours("DELETE", f"/Groups/{g['id']}")
        ours("DELETE", f"/Users/{u['id']}")
