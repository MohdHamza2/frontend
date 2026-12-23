"""Who signs in and what they get: the sign-on providers of an organization, groups and what they grant, the SCIM token.

A provider (OpenID Connect or SAML) belongs to one organization and is configured by its admins; the sign-in itself is
in sso.py. Groups arrive from a provider's claim or from SCIM (scim.py) and are kept on the account. When the
organization maps groups to roles, the directory decides the role at every sign-in and every SCIM change: the highest
role of the person's groups, or the default when none of them is mapped. Without a mapping, roles stay as admins set them.
"""
import hashlib
import re
import secrets
from typing import Literal

from cryptography import x509
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .config import settings
from .db import ApiKey, IdentityProvider, Org, User, get_db
from .security import Ctx, audit, require

router = APIRouter(prefix="/admin/identity", tags=["identity"])
RANK = {"viewer": 0, "editor": 1, "admin": 2}
DOMAIN = re.compile(r"^(\*|[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+)$")
SCIM_TOKEN = re.compile(r"^scim_([0-9]{1,9})_[A-Za-z0-9_-]{30,}$")


def last_admin(db: Session, user: User) -> bool:
    return user.role == "admin" and user.active and db.query(User).filter_by(org_id=user.org_id, role="admin", active=True).count() <= 1


def apply_groups(db: Session, user: User, groups, request: Request | None = None, source: str = "") -> None:
    """Record the person's groups and, where the organization maps groups, set role and department from them."""
    names = sorted({str(g).strip()[:200] for g in groups if isinstance(g, (str, int)) and str(g).strip()})[:200]
    cfg = (db.get(Org, user.org_id).identity or {})
    roles = {k.lower(): v for k, v in (cfg.get("group_roles") or {}).items()}
    depts = {k.lower(): v for k, v in (cfg.get("group_departments") or {}).items()}
    user.groups = names
    if roles:
        mapped = [roles[g.lower()] for g in names if g.lower() in roles]
        role = max(mapped, key=RANK.get) if mapped else "viewer"
        # the last admin keeps the role whatever the directory says: an organization nobody can administer helps no one
        if role != user.role and not (RANK[role] < RANK[user.role] and last_admin(db, user)):
            audit(db, None, "identity.role_from_groups", user.email, request, org_id=user.org_id, role=role, was=user.role, source=source)
            user.role = role
    if depts:  # like the role: once groups are mapped to departments, leaving the group ends the department's access
        user.department = next((depts[g.lower()] for g in names if g.lower() in depts), "")
    db.commit()


def deprovision(db: Session, user: User, request: Request | None = None, source: str = "") -> None:
    """The person has left: no sign-in, and nothing issued to them keeps working, also not after a later reactivation."""
    user.active, user.token_version = False, (user.token_version or 0) + 1
    db.query(ApiKey).filter_by(user_id=user.id, revoked=False).update({"revoked": True})
    db.commit()
    audit(db, None, "identity.deprovision", user.email, request, org_id=user.org_id, source=source)


# ------------------------------------------------------------------ admin API
class ProviderIn(BaseModel):
    kind: Literal["oidc", "saml"]
    label: str = Field(min_length=1, max_length=100)
    issuer: str = Field("", max_length=500)  # OIDC issuer, or the SAML identity provider's entity id
    client_id: str = Field("", max_length=300)
    client_secret: str = Field("", max_length=1000)
    scopes: str = Field("openid email profile", max_length=300)
    sso_url: str = Field("", max_length=1000)  # SAML: where the browser is sent
    certificate: str = Field("", max_length=20000)  # SAML: the provider's signing certificate (PEM)
    allowed_domains: list[str] = Field(default_factory=list, max_length=50)
    default_role: Literal["viewer", "editor"] = "viewer"
    auto_provision: bool = True
    require_verified_email: bool = True
    email_claim: str = Field("email", max_length=200)
    group_claim: str = Field("", max_length=200)
    enabled: bool = True


class GroupsIn(BaseModel):
    group_roles: dict[str, Literal["viewer", "editor", "admin"]] = Field(default_factory=dict, max_length=200)
    group_departments: dict[str, str] = Field(default_factory=dict, max_length=200)


def _addresses(p: IdentityProvider) -> dict:
    base = settings.public_url.rstrip("/") + "/api/v1/auth/sso"
    if p.kind == "saml":
        return {"start": f"{base}/login?provider={p.id}", "acs": f"{base}/saml/{p.id}/acs", "entity_id": f"{base}/saml/{p.id}/metadata", "metadata": f"{base}/saml/{p.id}/metadata"}
    return {"start": f"{base}/login?provider={p.id}", "redirect_uri": f"{base}/callback"}


def _out(p: IdentityProvider) -> dict:
    return {"id": p.id, "kind": p.kind, "label": p.label, "enabled": p.enabled, **p.config, "client_secret_set": bool(p.secret), **_addresses(p)}


def _validated(body: ProviderIn) -> dict:
    from . import sso
    cfg = body.model_dump(exclude={"kind", "label", "client_secret", "enabled"})
    cfg["allowed_domains"] = sorted({d.strip().lower() for d in body.allowed_domains if d.strip()})
    if any(not DOMAIN.match(d) for d in cfg["allowed_domains"]):
        raise HTTPException(422, "Allowed domains are names like example.com, or * for anyone the provider vouches for")
    try:
        if body.kind == "oidc":
            if not body.issuer or not body.client_id:
                raise ValueError("An OpenID Connect provider needs its issuer and a client ID")
            sso._encrypted(body.issuer, settings.sso_local_providers)
        else:
            if not body.issuer or not body.sso_url:
                raise ValueError("A SAML provider needs its entity ID and its sign-in address")
            sso._encrypted(body.sso_url, settings.sso_local_providers)
            x509.load_pem_x509_certificate(body.certificate.strip().encode())  # raises when it is not a certificate
            cfg["certificate"] = body.certificate.strip()
    except ValueError as e:
        raise HTTPException(422, str(e) if "provider" in str(e) else "The certificate is not a PEM certificate (-----BEGIN CERTIFICATE-----)")
    return cfg


def _provider(db: Session, ctx: Ctx, pid: int) -> IdentityProvider:
    p = db.query(IdentityProvider).filter_by(id=pid, org_id=ctx.user.org_id).first()
    if not p:
        raise HTTPException(404, "Provider not found")
    return p


@router.get("")
def overview(ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    org = db.get(Org, ctx.user.org_id)
    cfg = org.identity or {}
    return {"public_url": settings.public_url, "providers": [_out(p) for p in db.query(IdentityProvider).filter_by(org_id=org.id).order_by(IdentityProvider.id)],
            "group_roles": cfg.get("group_roles") or {}, "group_departments": cfg.get("group_departments") or {},
            "scim": {"enabled": bool(cfg.get("scim_token")), "base_url": settings.public_url.rstrip("/") + "/api/v1/scim/v2"}}


@router.post("/providers")
def add_provider(body: ProviderIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    from .connectors import seal
    if not settings.public_url:
        raise HTTPException(409, "Set PUBLIC_URL (the address people open) before adding a sign-on provider")
    if db.query(IdentityProvider).filter_by(org_id=ctx.user.org_id).count() >= 10:
        raise HTTPException(409, "An organization can have 10 sign-on providers")
    p = IdentityProvider(org_id=ctx.user.org_id, kind=body.kind, label=body.label, config=_validated(body), enabled=body.enabled,
                         secret=seal({"client_secret": body.client_secret}) if body.client_secret else "")
    db.add(p)
    db.commit()
    audit(db, ctx, "identity.provider_add", body.label, request, provider_id=p.id, kind=body.kind, issuer=body.issuer)
    return _out(p)


@router.put("/providers/{pid}")
def change_provider(pid: int, body: ProviderIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    from .connectors import seal
    p = _provider(db, ctx, pid)
    if body.kind != p.kind:
        raise HTTPException(422, "The kind of a provider cannot change; add a new one")
    cfg = _validated(body)
    if body.client_secret:
        p.secret = seal({"client_secret": body.client_secret})
    elif cfg["issuer"] != p.config.get("issuer"):  # the stored secret belongs to the old provider and is not sent to a new one
        p.secret = ""
    p.label, p.config, p.enabled = body.label, cfg, body.enabled
    db.commit()
    audit(db, ctx, "identity.provider_change", p.label, request, provider_id=p.id, enabled=p.enabled, issuer=body.issuer)
    return _out(p)


@router.delete("/providers/{pid}")
def remove_provider(pid: int, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    p = _provider(db, ctx, pid)
    label = p.label
    db.delete(p)
    db.commit()
    audit(db, ctx, "identity.provider_remove", label, request, provider_id=pid)
    return {"status": "deleted"}


@router.put("/groups")
def map_groups(body: GroupsIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """Which groups give which role and department. Applied at once to everyone who has groups: taking a row away takes
    away what it gave, also from people who never sign in again and only use an API key."""
    org = db.get(Org, ctx.user.org_id)
    old = {k.lower(): v for k, v in ((org.identity or {}).get("group_roles") or {}).items()}
    old_depts = {k.lower(): v for k, v in ((org.identity or {}).get("group_departments") or {}).items()}
    depts = {k.strip(): v.strip().lower()[:100] for k, v in body.group_departments.items() if k.strip() and v.strip()}
    org.identity = {**(org.identity or {}), "group_roles": {k.strip(): v for k, v in body.group_roles.items() if k.strip()}, "group_departments": depts}
    db.commit()
    audit(db, ctx, "identity.groups_mapped", "", request, roles=org.identity["group_roles"], departments=depts)
    # shortcut: one pass and one commit per account with groups; a background job is the step up past a few thousand people
    for u in db.query(User).filter(User.org_id == org.id, User.groups.isnot(None)).order_by(User.id).all():
        if not u.groups:
            continue
        if old and not org.identity["group_roles"]:  # the last role row is gone: apply_groups then leaves roles alone, so what the rows gave is taken back here
            had = max((old[g.lower()] for g in u.groups if g.lower() in old), key=RANK.get, default="viewer")
            if had != "viewer" and had == u.role and not last_admin(db, u):
                audit(db, None, "identity.role_from_groups", u.email, request, org_id=org.id, role="viewer", was=u.role, source="mapping")
                u.role = "viewer"
        if old_depts and not depts and u.department in {old_depts[g.lower()] for g in u.groups if g.lower() in old_depts}:
            u.department = ""  # likewise for the department the rows gave
        apply_groups(db, u, u.groups, request, "mapping")
    return {"group_roles": org.identity["group_roles"], "group_departments": depts}


@router.post("/scim-token")
def new_scim_token(request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """A new provisioning token; the previous one stops working. Shown once: only its hash is stored."""
    org = db.get(Org, ctx.user.org_id)
    token = f"scim_{org.id}_{secrets.token_urlsafe(32)}"
    org.identity = {**(org.identity or {}), "scim_token": hashlib.sha256(token.encode()).hexdigest()}
    db.commit()
    audit(db, ctx, "identity.scim_token_new", "", request)
    return {"token": token, "base_url": settings.public_url.rstrip("/") + "/api/v1/scim/v2"}


@router.delete("/scim-token")
def drop_scim_token(request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    org = db.get(Org, ctx.user.org_id)
    org.identity = {k: v for k, v in (org.identity or {}).items() if k != "scim_token"}
    db.commit()
    audit(db, ctx, "identity.scim_token_removed", "", request)
    return {"status": "disabled"}
