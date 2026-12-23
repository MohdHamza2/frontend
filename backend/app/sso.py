"""Single sign-on: OpenID Connect (authorization code with PKCE) and SAML 2.0 (redirect out, POST back).

Providers come from two places. The environment (OIDC_ISSUER, OIDC_CLIENT_ID, PUBLIC_URL) configures one for the first
organization, as before. Each organization's admins can add their own (app/identity.py); those are addressed by id.

The browser is sent to the identity provider with a state (and, for OpenID Connect, a nonce and a PKCE challenge).
Their secrets travel in a signed cookie that lives ten minutes, so the server keeps no state and any API replica can
finish the sign-in. On the way back the answer is verified: an ID token against the provider's published keys, issuer,
audience, expiry and nonce; a SAML assertion against the certificate the admin stored, its issuer, audience,
recipient, validity and the request it answers, and each assertion is accepted once. Then the app's own session is
issued exactly as after a password login.

Whoever runs an identity provider can sign in as any user of its organization whose email it asserts, and with a
group mapping can make them an admin: only configure one you trust. A provider only ever opens accounts of its own
organization. An account is tied to the provider's subject id at its first sign-in, so an address that later passes to
someone else does not carry the account with it.

A refusal sends the browser back to the sign-in page with a code from REASONS, never with free text: the page shows
its own wording for each code, so nobody can put a message of their choosing on it with a crafted link.
"""
import base64
import hashlib
import json
import secrets
import time
import zlib
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit
from xml.sax.saxutils import escape, quoteattr

import httpx
import jwt
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import identity
from .config import settings
from .db import IdentityProvider, Org, RevokedToken, User, get_db
from .security import audit, client_ip, hash_pw, rate_limit

router = APIRouter(prefix="/auth/sso")
TX, TX_PATH = "sso_tx", "/api/v1/auth/sso"
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384"]  # the provider's public keys only: never a shared secret, never "none"
REASONS = {"expired", "incomplete", "provider", "unverified", "no_email", "email_unverified", "domain", "deactivated", "no_account", "other_org", "identity", "busy", "session"}
_provider: dict = {}


class Refused(Exception):
    def __init__(self, reason: str):
        assert reason in REASONS
        super().__init__(reason)
        self.reason = reason


@dataclass
class P:
    """One provider, wherever it was configured."""
    id: str  # "env", or the row's id
    org_id: int | None  # None = the first organization (the environment's provider)
    kind: str = "oidc"
    label: str = ""
    issuer: str = ""  # OIDC issuer; SAML: the identity provider's entity id
    client_id: str = ""
    client_secret: str = ""
    scopes: str = "openid email profile"
    domains: list = field(default_factory=list)
    default_role: str = "viewer"
    auto_provision: bool = True
    require_verified: bool = True
    email_claim: str = "email"
    group_claim: str = ""
    sso_url: str = ""
    certificate: str = ""


def enabled() -> bool:
    return bool(settings.oidc_issuer and settings.oidc_client_id and settings.public_url)


def env_provider() -> P:
    return P("env", None, "oidc", settings.oidc_label, settings.oidc_issuer, settings.oidc_client_id, settings.oidc_client_secret, settings.oidc_scopes,
             [d.strip().lower() for d in settings.oidc_allowed_domains.split(",") if d.strip()], settings.oidc_default_role, settings.oidc_auto_provision,
             settings.oidc_require_verified_email)


def find(db: Session, pid: str) -> P | None:
    """The provider a sign-in names, if it exists and is switched on."""
    if pid == "env":
        return env_provider() if enabled() else None
    pid = str(pid)
    row = db.get(IdentityProvider, int(pid)) if pid.isascii() and pid.isdigit() and len(pid) <= 9 and settings.public_url else None
    if not row or not row.enabled:
        return None
    c = row.config
    secret = ""
    if row.secret:
        from .connectors import unseal
        try:
            secret = unseal(row.secret).get("client_secret", "")
        except RuntimeError:  # the encryption key changed: the provider answers "refused" until the secret is entered again
            secret = ""
    return P(str(row.id), row.org_id, row.kind, row.label, c.get("issuer", ""), c.get("client_id", ""), secret, c.get("scopes") or "openid email profile",
             list(c.get("allowed_domains") or []), c.get("default_role") or "viewer", bool(c.get("auto_provision", True)), bool(c.get("require_verified_email", True)),
             c.get("email_claim") or "email", c.get("group_claim") or "", c.get("sso_url", ""), c.get("certificate", ""))


def _guarded(p: "P | None") -> bool:
    """A provider an organization's admin typed in is somebody else's address: it is fetched like an imported URL (public
    address only, pinned, 1 MB, 30 seconds in all). The operator's own provider (environment) may sit on the private network."""
    return p is not None and p.id != "env" and not settings.sso_local_providers


def _public(url: str, form: dict | None = None) -> dict:
    from .api import fetch_public
    try:
        return json.loads(fetch_public(url, 1_000_000, form)[0])
    except HTTPException as e:
        if form is not None and "returned HTTP" in str(e.detail):
            raise Refused("incomplete") from e
        raise httpx.HTTPError(str(e.detail)) from e  # read like any other way of not reaching the provider


def _get(url: str, guard: bool = False) -> dict:
    return _public(url) if guard else httpx.get(url, timeout=10).raise_for_status().json()


def _post(url: str, data: dict, guard: bool = False) -> dict:
    if guard:
        return _public(url, data)
    r = httpx.post(url, data=data, timeout=15, headers={"Accept": "application/json"})
    if r.status_code >= 400:
        raise Refused("incomplete")  # the provider refused the code: used twice, expired, or not issued to this client
    return r.json()


def _encrypted(url: str, local: bool = True) -> str:
    """The client secret, the code and the signing keys travel to these addresses: over plain HTTP whoever sits on the
    network could read the first two and replace the third. Only a provider on this machine may do without TLS, and
    only when the operator named it."""
    u = urlsplit(str(url))
    if u.scheme != "https" and not (local and u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("the identity provider must be reached over https")
    return str(url)


def provider(p: P | None = None, refresh: bool = False) -> dict:
    """An OpenID Connect provider's endpoints and signing keys, from its discovery document; kept for an hour per issuer.
    Raises Refused("provider") when it cannot be read; that is remembered for 15 seconds so a provider that hangs does not tie up every request."""
    now, configured, guard = time.time(), (p or env_provider()).issuer, {"guard": True} if _guarded(p) else {}
    if len(_provider) > 200:  # issuers come and go with configuration; the cache does not grow with them
        _provider.clear()
    c = _provider.setdefault(configured, {})
    if refresh or c.get("until", 0) < now:
        if c.get("down_until", 0) > now or c.get("fetching", 0) > now:  # down, or another request is asking right now: one slow provider holds one worker
            if c.get("doc") and c.get("fetching", 0) > now:
                return c  # the keys we have, while the newer ones are on their way
            raise Refused("provider")
        c["fetching"] = now + 45
        try:
            issuer = _encrypted(configured.rstrip("/"), not guard)
            doc = _get(issuer + "/.well-known/openid-configuration", **guard)
            if str(doc.get("issuer", "")).rstrip("/") != issuer:  # a document served for another issuer would put its keys in charge
                raise ValueError("the identity provider's configuration names a different issuer")
            for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                _encrypted(doc[k], not guard)
            keys = jwt.PyJWKSet.from_dict(_get(doc["jwks_uri"], **guard)).keys
        except (httpx.HTTPError, jwt.PyJWTError, KeyError, ValueError, TypeError, AttributeError) as e:
            c.update(down_until=now + 15)
            raise Refused("provider") from e
        finally:
            c["fetching"] = 0
        c.update(doc=doc, keys=keys, until=now + 3600, down_until=0)
    return c


def _back(reason: str, status: int = 302) -> RedirectResponse:
    return RedirectResponse(f"{settings.public_url.rstrip('/')}/login?sso_error={reason}", status)


def _limit(request: Request):
    try:
        rate_limit(f"sso:{client_ip(request)}", 30)
    except HTTPException as e:
        raise Refused("busy") from e


def _redirect_uri() -> str:
    return settings.public_url.rstrip("/") + "/api/v1/auth/sso/callback"


def _tx_key() -> str:
    return hashlib.sha256(b"sso-tx:" + settings.secret.encode()).hexdigest()  # its own key: this cookie can never pass for a session


@router.get("/config")
def config(db: Session = Depends(get_db)):
    """What the sign-in page needs: whether to show the environment's provider, and whether asking for an address can find others."""
    return {"enabled": enabled(), "label": settings.oidc_label,
            "discover": bool(settings.public_url) and db.query(IdentityProvider.id).filter_by(enabled=True).first() is not None}


@router.get("/discover")
def discover(email: str, request: Request, db: Session = Depends(get_db)):
    """The providers a person can sign in with: those of the organization their account is in. Only an existing account
    is looked up, never an email domain: any organization can claim to serve a domain, and its button on someone else's
    sign-in page would be an invitation to type a password into the wrong provider. New people start from the address
    their admin gives them (the provider's start link)."""
    rate_limit(f"sso-discover:{client_ip(request)}", 30)  # its own allowance: looking up must not use up the sign-ins of everyone behind the same address
    user = db.query(User).filter_by(email=email.strip().lower(), active=True).first() if email.isascii() and len(email) <= 320 else None
    rows = db.query(IdentityProvider).filter_by(org_id=user.org_id, enabled=True).order_by(IdentityProvider.id).all() if user and settings.public_url else []
    return [{"id": str(r.id), "label": r.label} for r in rows]


@router.get("/login")
def login(request: Request, provider_id: str = Query("env", alias="provider", max_length=20), db: Session = Depends(get_db)):
    p = find(db, provider_id)
    if not p:
        raise HTTPException(404, "Single sign-on is not configured")
    state = secrets.token_urlsafe(24)
    secure = settings.cookie_secure or settings.public_url.startswith("https://")
    try:
        _limit(request)
        if p.kind == "saml":
            return _saml_start(p, state)
        nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        endpoint = provider(p)["doc"]["authorization_endpoint"]
    except Refused as e:
        return _back(e.reason)
    url = endpoint + ("&" if "?" in endpoint else "?") + urlencode({
        "response_type": "code", "client_id": p.client_id, "redirect_uri": _redirect_uri(), "scope": p.scopes,
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
    resp = RedirectResponse(url, 302)
    tx = jwt.encode({"s": state, "n": nonce, "v": verifier, "p": p.id, "exp": int(time.time()) + 600}, _tx_key(), "HS256")
    resp.set_cookie(TX, tx, httponly=True, samesite="lax", secure=secure, max_age=600, path=TX_PATH)
    return resp


def verify_id_token(token: str, nonce: str, p: P | None = None) -> dict:
    p, refused = p or env_provider(), Refused("unverified")
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        pick = lambda keys: next((k for k in keys if k.key_id == kid), None) if kid else (keys[0] if len(keys) == 1 else None)  # noqa: E731
        key = pick(provider(p)["keys"]) or pick(provider(p, refresh=True)["keys"])  # an unknown key id: the provider may have rotated its keys
        if key is None:
            raise refused
        claims = jwt.decode(token, key.key, algorithms=ALGORITHMS, audience=p.client_id, issuer=provider(p)["doc"]["issuer"],
                            options={"require": ["exp", "iat", "sub"]}, leeway=60)
    except (jwt.PyJWTError, KeyError, ValueError, TypeError) as e:
        raise refused from e
    if not secrets.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):  # the token was issued for another sign-in attempt
        raise refused
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != p.client_id:  # issued to several applications: it must name this one as the party it was issued to
        raise refused
    return claims


def _user(db: Session, claims: dict, request: Request, p: P | None = None) -> User:
    """The account a verified identity opens. claims: email (or the provider's email claim), email_verified, iss, sub, name, and the group claim."""
    p = p or env_provider()
    given = str(claims.get(p.email_claim) or "").strip()
    # ASCII only, checked before lower(): that maps some other characters onto ASCII letters (the Kelvin sign onto k), which would let one address pass for another
    if not given or len(given) > 320 or "@" not in given or not given.isascii():
        raise Refused("no_email")
    email = given.lower()
    if p.require_verified and claims.get("email_verified") is not True:  # a missing claim is not a verified address
        raise Refused("email_unverified")
    domains = p.domains
    if domains and "*" not in domains and email.rsplit("@", 1)[1] not in domains:
        raise Refused("domain")
    org = db.get(Org, p.org_id) if p.org_id else db.query(Org).order_by(Org.id).first()  # a provider belongs to one organization; the environment's to the first
    subject = f'{claims["iss"]} {claims["sub"]}'
    if len(subject) > 400:  # cut short, a long issuer would leave no room for the person and every identity of the provider would match
        subject = "sha256:" + hashlib.sha256(subject.encode()).hexdigest()
    user = db.query(User).filter_by(email=email).first()
    if not user:
        # Creating accounts is on only when the operator has said whose: a public provider vouches for anybody's address.
        if not p.auto_provision or not domains or not org:
            raise Refused("no_account")
        role = p.default_role if p.default_role in ("viewer", "editor") else "viewer"  # never an admin by default; a group mapping is the explicit way
        user = User(org_id=org.id, email=email, name=str(claims.get("name") or email.split("@")[0])[:200], role=role, department="", sso_subject=subject,
                    pw_hash=hash_pw(secrets.token_urlsafe(32)))  # no usable password; no department: only what the whole organization may read, until an admin says more
        db.add(user)
        try:
            db.commit()
        except IntegrityError:  # the same person finishing two sign-ins at once: the other one created the account
            db.rollback()
            user = db.query(User).filter_by(email=email).first()
            if not user:
                raise Refused("provider")
        else:
            audit(db, None, "auth.sso_provision", email, request, org_id=org.id, role=role)
    if not org or user.org_id != org.id:  # an account of that name in another organization (anyone may have created it there) is not this person's
        raise Refused("other_org")
    if not user.active:
        raise Refused("deactivated")
    try:  # a start link needs no click: without this, a link to another organization's provider would swap the session of a person signed in here
        from .security import current
        if current(request, db).user.org_id != user.org_id:
            raise Refused("session")
    except HTTPException:
        pass  # not signed in
    if not user.sso_subject:  # first sign-in of an account an admin created, or that had a password: tie it to this identity
        user.sso_subject = subject
        db.commit()
    elif user.sso_subject != subject:  # the address now belongs to a different identity at the provider
        raise Refused("identity")
    if p.group_claim:
        groups = claims.get(p.group_claim)
        if isinstance(groups, str):
            groups = [groups]
        # No claim means no groups (Entra ID leaves it out for a person in none), so leaving the last group takes away what it gave.
        # Only when the provider says there were too many to list is nothing known, and nothing changes.
        if groups is None and not (claims.get("_claim_names") or claims.get("hasgroups")):
            groups = []
        if isinstance(groups, list):
            identity.apply_groups(db, user, groups, request, source=f"provider {p.id}")
    audit(db, None, "auth.sso_login", email, request, org_id=user.org_id, provider=p.id)
    return user


@router.get("/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    if not settings.public_url:
        raise HTTPException(404, "Single sign-on is not configured")
    try:
        _limit(request)
        try:
            tx = jwt.decode(request.cookies.get(TX, ""), _tx_key(), algorithms=["HS256"], options={"require": ["exp"]})
        except jwt.PyJWTError:
            raise Refused("expired")  # not started in this browser, or more than ten minutes ago
        p = find(db, str(tx.get("p", "env")))  # the provider this browser was sent to, not one named in the address
        if not p or p.kind != "oidc":
            raise Refused("expired")
        if error or not code or not secrets.compare_digest(state.encode(), str(tx["s"]).encode()):
            raise Refused("incomplete")
        try:
            tokens = _post(provider(p)["doc"]["token_endpoint"], {
                "grant_type": "authorization_code", "code": code, "redirect_uri": _redirect_uri(), "client_id": p.client_id,
                "code_verifier": tx["v"], **({"client_secret": p.client_secret} if p.client_secret else {})}, **({"guard": True} if _guarded(p) else {}))
            token = str(tokens.get("id_token", ""))
        except (httpx.HTTPError, ValueError, AttributeError) as e:  # unreachable, or an answer that is not the JSON object the protocol requires
            raise Refused("provider") from e
        user = _user(db, verify_id_token(token, tx["n"], p), request, p)
    except Refused as e:  # a person is looking at this in a browser: send them back to the sign-in page with the reason
        resp = _back(e.reason)
    else:
        resp = _signed_in(user)
    resp.delete_cookie(TX, path=TX_PATH)
    return resp


def _signed_in(user: User, status: int = 302) -> RedirectResponse:
    from .api import _session_cookie
    resp = RedirectResponse(settings.public_url.rstrip("/") + "/", status)
    _session_cookie(resp, user)
    return resp


# ------------------------------------------------------------------ SAML 2.0
NS = {"p": "urn:oasis:names:tc:SAML:2.0:protocol", "a": "urn:oasis:names:tc:SAML:2.0:assertion"}
EMAIL_ATTRIBUTES = ("email", "mail", "emailaddress", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress", "urn:oid:0.9.2342.19200300.100.1.3")
NAME_ATTRIBUTES = ("displayname", "name", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name", "urn:oid:2.16.840.1.113730.3.1.241")
SKEW = timedelta(seconds=60)


def _sp(p: P) -> tuple[str, str]:
    """This application as the provider knows it: (entity id, where answers are posted)."""
    base = f"{settings.public_url.rstrip('/')}/api/v1/auth/sso/saml/{p.id}"
    return base + "/metadata", base + "/acs"


def _saml_start(p: P, state: str) -> RedirectResponse:
    entity, acs = _sp(p)
    rid = "_" + secrets.token_hex(16)
    xml = (f'<samlp:AuthnRequest xmlns:samlp="{NS["p"]}" xmlns:saml="{NS["a"]}" ID="{rid}" Version="2.0" IssueInstant="{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}" '
           f'Destination={quoteattr(p.sso_url)} ProtocolBinding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST" AssertionConsumerServiceURL={quoteattr(acs)}>'
           f'<saml:Issuer>{escape(entity)}</saml:Issuer></samlp:AuthnRequest>')
    deflate = zlib.compressobj(wbits=-15)
    request = base64.b64encode(deflate.compress(xml.encode()) + deflate.flush()).decode()
    resp = RedirectResponse(p.sso_url + ("&" if "?" in p.sso_url else "?") + urlencode({"SAMLRequest": request, "RelayState": state}), 302)
    tx = jwt.encode({"s": state, "r": rid, "p": p.id, "exp": int(time.time()) + 600}, _tx_key(), "HS256")
    # the answer is a POST from the provider's site: only a SameSite=None cookie comes back with it, and those must be Secure
    resp.set_cookie(TX, tx, httponly=True, samesite="none", secure=True, max_age=600, path=TX_PATH)
    return resp


def _when(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def verify_saml(p: P, raw: bytes, request_id: str) -> dict:
    """-> the identity a signed assertion states. Everything is read from the element the signature covers, never
    from the rest of the document: an attacker can add unsigned elements around a signed one, not change what was signed."""
    from lxml import etree
    from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier
    from signxml.exceptions import InvalidInput, InvalidSignature
    refused = Refused("unverified")
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw or len(raw) > 1_000_000:
        raise refused
    methods = frozenset({SignatureMethod.RSA_SHA256, SignatureMethod.RSA_SHA384, SignatureMethod.RSA_SHA512, SignatureMethod.ECDSA_SHA256, SignatureMethod.ECDSA_SHA384,
                         SignatureMethod.ECDSA_SHA512})
    digests = frozenset({DigestAlgorithm.SHA256, DigestAlgorithm.SHA384, DigestAlgorithm.SHA512})
    try:
        # comments are dropped while reading: one inside a value would otherwise split it, and only the first part would be read
        root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, remove_comments=True, remove_pis=True, huge_tree=False))
        signed = XMLVerifier().verify(root, x509_cert=p.certificate, expect_config=SignatureConfiguration(signature_methods=methods, digest_algorithms=digests)).signed_xml
    except Exception as e:  # whatever the parser or the verifier objects to: not signed in
        raise refused from e
    text = lambda el: "".join(el.itertext()).strip() if el is not None else ""  # noqa: E731
    entity, acs = _sp(p)
    if signed.tag == f'{{{NS["p"]}}}Response':
        status = signed.find("p:Status/p:StatusCode", NS)
        found = signed.findall("a:Assertion", NS)
        if status is None or not status.get("Value", "").endswith(":Success") or len(found) != 1:  # an encrypted assertion is not supported and ends here
            raise refused
        a = found[0]
    elif signed.tag == f'{{{NS["a"]}}}Assertion':
        a = signed
    else:
        raise refused
    now = datetime.now(timezone.utc)
    try:
        cond, conf = a.find("a:Conditions", NS), a.find("a:Subject/a:SubjectConfirmation/a:SubjectConfirmationData", NS)
        ok = (text(a.find("a:Issuer", NS)) == p.issuer and cond is not None and conf is not None
              and entity in [text(x) for x in cond.findall("a:AudienceRestriction/a:Audience", NS)]  # issued for this application, not another one of the same provider
              and (_when(cond.get("NotBefore")) or now) <= now + SKEW and now - SKEW < (_when(cond.get("NotOnOrAfter")) or now + SKEW)
              and conf.get("Recipient") == acs and conf.get("InResponseTo") == request_id and now - SKEW < _when(conf.get("NotOnOrAfter")))
    except (ValueError, TypeError) as e:
        raise refused from e
    name_id, attrs = text(a.find("a:Subject/a:NameID", NS)), {}
    for at in a.findall("a:AttributeStatement/a:Attribute", NS):
        attrs.setdefault((at.get("Name") or "").lower(), []).extend(text(v) for v in at.findall("a:AttributeValue", NS))
    if not ok or not name_id or not a.get("ID"):
        raise refused
    first = lambda names: next((attrs[n][0] for n in names if attrs.get(n)), "")  # noqa: E731
    email = (attrs.get(p.email_claim.lower()) or [""])[0] if p.email_claim != "email" else (name_id if "@" in name_id else first(EMAIL_ATTRIBUTES))
    return {"email": email, "email_verified": True, "iss": p.issuer, "sub": name_id, "name": first(NAME_ATTRIBUTES),  # a SAML provider states its own directory's addresses
            "groups": attrs.get(p.group_claim.lower()) if p.group_claim else None, "hasgroups": "http://schemas.microsoft.com/claims/groups.link" in attrs, "id": a.get("ID"), "until": _when(cond.get("NotOnOrAfter")) or now + timedelta(minutes=10)}


@router.get("/saml/{pid}/metadata")
def saml_metadata(pid: int, db: Session = Depends(get_db)):
    """What the identity provider's admin imports to register this application."""
    p = find(db, str(pid))
    if not p or p.kind != "saml":
        raise HTTPException(404, "No such SAML provider")
    entity, acs = _sp(p)
    xml = (f'<?xml version="1.0"?><md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID={quoteattr(entity)}>'
           '<md:SPSSODescriptor AuthnRequestsSigned="false" WantAssertionsSigned="true" protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
           '<md:NameIDFormat>urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress</md:NameIDFormat>'
           f'<md:AssertionConsumerService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST" Location={quoteattr(acs)} index="0" isDefault="true"/>'
           '</md:SPSSODescriptor></md:EntityDescriptor>')
    return Response(xml, media_type="application/samlmetadata+xml")


@router.post("/saml/{pid}/acs")
def saml_acs(pid: int, request: Request, SAMLResponse: str = Form(""), RelayState: str = Form(""), db: Session = Depends(get_db)):  # noqa: N803 (the protocol's field names)
    """Where the identity provider posts the browser back with its signed answer. Answers with 303: the browser arrived by POST and must fetch the next page with GET."""
    p = find(db, str(pid))
    if not p or p.kind != "saml":
        raise HTTPException(404, "No such SAML provider")
    try:
        _limit(request)
        try:
            tx = jwt.decode(request.cookies.get(TX, ""), _tx_key(), algorithms=["HS256"], options={"require": ["exp"]})
        except jwt.PyJWTError:
            raise Refused("expired")  # not started in this browser (also every answer the provider sends unasked), or more than ten minutes ago
        if str(tx.get("p")) != p.id or not secrets.compare_digest(RelayState.encode(), str(tx["s"]).encode()):
            raise Refused("incomplete")
        try:
            raw = base64.b64decode(SAMLResponse, validate=False)
        except ValueError:
            raise Refused("incomplete")
        claims = verify_saml(p, raw, str(tx.get("r", "")))
        # each assertion opens one session: a copy of the posted form is worth nothing afterwards
        db.add(RevokedToken(jti="s" + hashlib.sha256(f"{p.id} {claims['id']}".encode()).hexdigest()[:31], expires=claims["until"] + SKEW))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise Refused("incomplete")
        user = _user(db, claims, request, replace(p, email_claim="email", group_claim="groups" if p.group_claim else ""))  # verify_saml already resolved both
    except Refused as e:
        resp = _back(e.reason, 303)
    else:
        resp = _signed_in(user, 303)
    resp.delete_cookie(TX, path=TX_PATH, secure=True, samesite="none")
    return resp
