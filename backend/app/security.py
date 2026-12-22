"""Auth (JWT cookie / bearer / API key), RBAC scopes, rate limits, quotas, audit log, injection scan."""
import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from .config import settings
from .db import ApiKey, AuditLog, Document, Org, Trace, User, get_db, now

ROLE_SCOPES = {"viewer": {"read", "query"}, "editor": {"read", "query", "write"}, "admin": {"read", "query", "write", "admin"}}
API_KEY_PREFIX = "rk_"


def hash_pw(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_pw(pw: str, stored: str) -> bool:
    try:
        salt, dk = (base64.b64decode(x) for x in stored.split("$"))
    except ValueError:
        return False
    return hmac.compare_digest(dk, hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1))


def make_token(user: User) -> str:
    return jwt.encode({"sub": str(user.id), "org": user.org_id, "exp": now() + timedelta(minutes=settings.jwt_ttl_minutes)}, settings.secret, "HS256")


def new_api_key() -> tuple[str, str, str]:
    raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return raw, raw[:10], hashlib.sha256(raw.encode()).hexdigest()


# shortcut: per-process sliding window; move to Redis when running more than one API instance
_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(key: str, limit: int | None = None, window: int = 60):
    limit = limit or settings.rate_limit_per_min
    q, t = _hits[key], time.monotonic()
    while q and q[0] < t - window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Rate limit exceeded, retry shortly")
    q.append(t)


class Ctx:
    """Authenticated caller: the user plus the scopes this credential grants."""

    def __init__(self, user: User, scopes: set[str], via: str):
        self.user, self.scopes, self.via = user, scopes, via

    @property
    def principals(self) -> list[str] | None:
        """ACL principals for permission-aware retrieval. None = org admin (sees every doc in the org)."""
        u = self.user
        if u.role == "admin" and self.via != "api_key":
            return None
        dept = (u.department or "").strip().lower()  # a blank department is no principal at all, not a shared "dept:"
        return ["org", f"user:{u.id}", f"role:{u.role}"] + ([f"dept:{dept}"] if dept else [])


def current(request: Request, db: Session = Depends(get_db)) -> Ctx:
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else request.headers.get("x-api-key") or request.cookies.get("access_token")
    if not token:
        raise HTTPException(401, "Not authenticated")
    if token.startswith(API_KEY_PREFIX):
        key = db.query(ApiKey).filter_by(key_hash=hashlib.sha256(token.encode()).hexdigest(), revoked=False).first()
        user = db.get(User, key.user_id) if key else None
        if not key or not user or not user.active:
            raise HTTPException(401, "Invalid API key")
        key.last_used = now()
        db.commit()
        # a key can never exceed what its owner may do today
        ctx = Ctx(user, set(key.scopes) & ROLE_SCOPES[user.role], "api_key")
    else:
        try:
            uid = int(jwt.decode(token, settings.secret, algorithms=["HS256"])["sub"])
        except Exception:
            raise HTTPException(401, "Invalid or expired session")
        user = db.get(User, uid)
        if not user or not user.active:
            raise HTTPException(401, "Account disabled")
        ctx = Ctx(user, ROLE_SCOPES[user.role], "session")
    rate_limit(f"u{ctx.user.id}")
    return ctx


def require(scope: str):
    def dep(ctx: Ctx = Depends(current)) -> Ctx:
        if scope not in ctx.scopes:
            raise HTTPException(403, f"Missing permission: {scope}")
        return ctx

    return dep


def audit(db: Session, ctx: Ctx | None, action: str, target: str = "", request: Request | None = None, org_id: int = 0, **detail):
    db.add(AuditLog(org_id=ctx.user.org_id if ctx else org_id, user_id=ctx.user.id if ctx else 0, action=action, target=str(target),
                    detail=detail, ip=request.client.host if request and request.client else ""))
    db.commit()


def check_upload_quota(db: Session, org: Org, size: int):
    q = db.query(func.count(Document.id), func.coalesce(func.sum(Document.size), 0)).filter(Document.org_id == org.id, Document.status != "superseded").one()
    if q[0] >= org.quotas.get("max_docs", 10**9):
        raise HTTPException(402, "Document quota reached for this organization")
    if (q[1] + size) / 1e6 > org.quotas.get("max_storage_mb", 10**9):
        raise HTTPException(402, "Storage quota reached for this organization")


def check_query_quota(db: Session, org: Org):
    since = now() - timedelta(days=1)
    n = db.query(func.count(Trace.id)).filter(Trace.org_id == org.id, Trace.created >= since, Trace.kind != "eval").scalar()
    if n >= org.quotas.get("daily_queries", 10**9):
        raise HTTPException(402, "Daily query quota reached for this organization")


# Documents are untrusted input. Chunks matching these are flagged, excluded from retrieval by default
# and shown in the document inspector; the generation prompt additionally treats all context as data.
_INJECTION = re.compile(
    r"ignore (all |any |the )?(previous|prior|above) (instructions|prompts?)|disregard (all |the )?(previous|above|system)|"
    r"you are now (in )?(dan|developer mode)|system prompt|reveal (your|the) (instructions|prompt)|"
    r"do not (tell|inform) the user|exfiltrat|</?(system|assistant)>|\bBEGIN (SYSTEM|ADMIN) (MESSAGE|OVERRIDE)\b",
    re.I,
)


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text))
