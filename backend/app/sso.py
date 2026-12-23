"""Single sign-on with OpenID Connect: authorization code flow with PKCE. Off unless OIDC_ISSUER, OIDC_CLIENT_ID and
PUBLIC_URL are set.

The browser is sent to the identity provider with a state, a nonce and a PKCE challenge. Their secrets travel in a
signed cookie that lives ten minutes, so the server keeps no state and any API replica can finish the sign-in. On the
way back the code is exchanged, the ID token is verified (signature against the provider's published keys, issuer,
audience, expiry, nonce), and the app's own session is issued exactly as after a password login.

Whoever runs the identity provider can sign in as any user of the organization whose verified email it asserts: only
configure one you trust. Single sign-on belongs to one organization, the first one; an account is tied to the provider's
subject id at its first sign-in, so an address that later passes to someone else does not carry the account with it.

A refusal sends the browser back to the sign-in page with a code from REASONS, never with free text: the page shows
its own wording for each code, so nobody can put a message of their choosing on it with a crafted link.
"""
import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .db import Org, User, get_db
from .security import audit, client_ip, hash_pw, rate_limit

router = APIRouter(prefix="/auth/sso")
TX, TX_PATH = "sso_tx", "/api/v1/auth/sso"
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384"]  # the provider's public keys only: never a shared secret, never "none"
REASONS = {"expired", "incomplete", "provider", "unverified", "no_email", "email_unverified", "domain", "deactivated", "no_account", "other_org", "identity", "busy"}
_provider: dict = {}


class Refused(Exception):
    def __init__(self, reason: str):
        assert reason in REASONS
        super().__init__(reason)
        self.reason = reason


def enabled() -> bool:
    return bool(settings.oidc_issuer and settings.oidc_client_id and settings.public_url)


def _get(url: str) -> dict:
    return httpx.get(url, timeout=10).raise_for_status().json()


def _post(url: str, data: dict) -> dict:
    r = httpx.post(url, data=data, timeout=15, headers={"Accept": "application/json"})
    if r.status_code >= 400:
        raise Refused("incomplete")  # the provider refused the code: used twice, expired, or not issued to this client
    return r.json()


def _encrypted(url: str) -> str:
    """The client secret, the code and the signing keys travel to these addresses: over plain HTTP whoever sits on the
    network could read the first two and replace the third. Only a provider on this machine may do without TLS."""
    u = urlsplit(str(url))
    if u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("the identity provider must be reached over https")
    return str(url)


def provider(refresh: bool = False) -> dict:
    """The provider's endpoints and signing keys, from its discovery document; kept for an hour.
    Raises Refused("provider") when it cannot be read; that is remembered for 15 seconds so a provider that hangs does not tie up every request."""
    now = time.time()
    if _provider.get("issuer") != settings.oidc_issuer:
        _provider.clear()
    if refresh or _provider.get("until", 0) < now:
        if _provider.get("down_until", 0) > now:
            raise Refused("provider")
        try:
            issuer = _encrypted(settings.oidc_issuer.rstrip("/"))
            doc = _get(issuer + "/.well-known/openid-configuration")
            if str(doc.get("issuer", "")).rstrip("/") != issuer:  # a document served for another issuer would put its keys in charge
                raise ValueError("the identity provider's configuration names a different issuer")
            for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                _encrypted(doc[k])
            keys = jwt.PyJWKSet.from_dict(_get(doc["jwks_uri"])).keys
        except (httpx.HTTPError, jwt.PyJWTError, KeyError, ValueError, TypeError, AttributeError) as e:
            _provider.update(issuer=settings.oidc_issuer, down_until=now + 15)
            raise Refused("provider") from e
        _provider.update(issuer=settings.oidc_issuer, doc=doc, keys=keys, until=now + 3600, down_until=0)
    return _provider


def _back(reason: str) -> RedirectResponse:
    return RedirectResponse(f"{settings.public_url.rstrip('/')}/login?sso_error={reason}", 302)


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
def config():
    return {"enabled": enabled(), "label": settings.oidc_label}


@router.get("/login")
def login(request: Request):
    if not enabled():
        raise HTTPException(404, "Single sign-on is not configured")
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    try:
        _limit(request)
        endpoint = provider()["doc"]["authorization_endpoint"]
    except Refused as e:
        return _back(e.reason)
    url = endpoint + ("&" if "?" in endpoint else "?") + urlencode({
        "response_type": "code", "client_id": settings.oidc_client_id, "redirect_uri": _redirect_uri(), "scope": settings.oidc_scopes,
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
    resp = RedirectResponse(url, 302)
    tx = jwt.encode({"s": state, "n": nonce, "v": verifier, "exp": int(time.time()) + 600}, _tx_key(), "HS256")
    resp.set_cookie(TX, tx, httponly=True, samesite="lax", secure=settings.cookie_secure or settings.public_url.startswith("https://"), max_age=600, path=TX_PATH)
    return resp


def verify_id_token(token: str, nonce: str) -> dict:
    refused = Refused("unverified")
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        find = lambda keys: next((k for k in keys if k.key_id == kid), None) if kid else (keys[0] if len(keys) == 1 else None)  # noqa: E731
        key = find(provider()["keys"]) or find(provider(refresh=True)["keys"])  # an unknown key id: the provider may have rotated its keys
        if key is None:
            raise refused
        claims = jwt.decode(token, key.key, algorithms=ALGORITHMS, audience=settings.oidc_client_id, issuer=provider()["doc"]["issuer"],
                            options={"require": ["exp", "iat", "sub"]}, leeway=60)
    except (jwt.PyJWTError, KeyError, ValueError, TypeError) as e:
        raise refused from e
    if not secrets.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):  # the token was issued for another sign-in attempt
        raise refused
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != settings.oidc_client_id:  # issued to several applications: it must name this one as the party it was issued to
        raise refused
    return claims


def _user(db: Session, claims: dict, request: Request) -> User:
    given = str(claims.get("email", "")).strip()
    # ASCII only, checked before lower(): that maps some other characters onto ASCII letters (the Kelvin sign onto k), which would let one address pass for another
    if not given or len(given) > 320 or "@" not in given or not given.isascii():
        raise Refused("no_email")
    email = given.lower()
    if settings.oidc_require_verified_email and claims.get("email_verified") is not True:  # a missing claim is not a verified address
        raise Refused("email_unverified")
    domains = [d.strip().lower() for d in settings.oidc_allowed_domains.split(",") if d.strip()]
    if domains and "*" not in domains and email.rsplit("@", 1)[1] not in domains:
        raise Refused("domain")
    org = db.query(Org).order_by(Org.id).first()  # single sign-on belongs to one organization
    subject = f'{claims["iss"]} {claims["sub"]}'[:400]
    user = db.query(User).filter_by(email=email).first()
    if not user:
        # Creating accounts is on only when the operator has said whose: a public provider vouches for anybody's address.
        if not settings.oidc_auto_provision or not domains or not org:
            raise Refused("no_account")
        role = settings.oidc_default_role if settings.oidc_default_role in ("viewer", "editor") else "viewer"  # never an admin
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
    if not user.sso_subject:  # first sign-in of an account an admin created, or that had a password: tie it to this identity
        user.sso_subject = subject
        db.commit()
    elif user.sso_subject != subject:  # the address now belongs to a different identity at the provider
        raise Refused("identity")
    audit(db, None, "auth.sso_login", email, request, org_id=user.org_id)
    return user


@router.get("/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    if not enabled():
        raise HTTPException(404, "Single sign-on is not configured")
    try:
        _limit(request)
        try:
            tx = jwt.decode(request.cookies.get(TX, ""), _tx_key(), algorithms=["HS256"], options={"require": ["exp"]})
        except jwt.PyJWTError:
            raise Refused("expired")  # not started in this browser, or more than ten minutes ago
        if error or not code or not secrets.compare_digest(state.encode(), str(tx["s"]).encode()):
            raise Refused("incomplete")
        try:
            tokens = _post(provider()["doc"]["token_endpoint"], {
                "grant_type": "authorization_code", "code": code, "redirect_uri": _redirect_uri(), "client_id": settings.oidc_client_id,
                "code_verifier": tx["v"], **({"client_secret": settings.oidc_client_secret} if settings.oidc_client_secret else {})})
            token = str(tokens.get("id_token", ""))
        except (httpx.HTTPError, ValueError, AttributeError) as e:  # unreachable, or an answer that is not the JSON object the protocol requires
            raise Refused("provider") from e
        user = _user(db, verify_id_token(token, tx["n"]), request)
    except Refused as e:  # a person is looking at this in a browser: send them back to the sign-in page with the reason
        resp = _back(e.reason)
    else:
        from .api import _session_cookie
        resp = RedirectResponse(settings.public_url.rstrip("/") + "/", 302)
        _session_cookie(resp, user)
    resp.delete_cookie(TX, path=TX_PATH)
    return resp
