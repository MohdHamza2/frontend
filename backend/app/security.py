"""Auth (JWT cookie / bearer / API key), RBAC scopes, rate limits, quotas, audit log, injection scan."""
import base64
import hashlib
import hmac
import logging
import os
import re
import unicodedata
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from .config import settings
from .db import ApiKey, AuditLog, Document, Org, RevokedToken, Trace, User, get_db, now

log = logging.getLogger("security")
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


DUMMY_HASH = hash_pw(secrets.token_hex(8))  # verified against when the email is unknown, so login timing does not reveal accounts


def make_token(user: User) -> str:
    return jwt.encode({"sub": str(user.id), "org": user.org_id, "ver": user.token_version, "jti": secrets.token_hex(16),
                       "exp": now() + timedelta(minutes=settings.jwt_ttl_minutes)}, settings.secret, "HS256")


def session_claims(request: Request, cookie_only: bool = False) -> dict | None:
    """The verified claims of the session token on this request, or None (missing, invalid, expired, or an API key)."""
    auth = "" if cookie_only else request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else request.cookies.get("access_token")
    try:
        return jwt.decode(token, settings.secret, algorithms=["HS256"]) if token else None
    except Exception:
        return None


def revoke(db: Session, claims: dict):
    if claims.get("jti") and not db.get(RevokedToken, claims["jti"]):
        db.query(RevokedToken).filter(RevokedToken.expires < now()).delete()  # expired rows are useless: keep the table small
        db.add(RevokedToken(jti=claims["jti"], expires=now() + timedelta(minutes=settings.jwt_ttl_minutes)))
        db.commit()


def new_api_key() -> tuple[str, str, str]:
    raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return raw, raw[:10], hashlib.sha256(raw.encode()).hexdigest()


# shortcut: per-process sliding window; move to Redis when running more than one API instance
_hits: dict[str, deque] = defaultdict(deque)


_redis = {"client": None, "down_until": 0.0}
# One slot of `limit` per caller, as a sorted set of tokens scored by expiry; the clock is Redis's own, so replicas agree.
_HOLD = """local t = redis.call('TIME')[1]
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', t)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[1], t + tonumber(ARGV[2]), ARGV[3])
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1"""


def shared():
    """The Redis client when REDIS_URL is set and Redis answered recently, else None: limits are then kept per process,
    which is still a limit, just not one that replicas share. A failure is retried after 15 seconds."""
    if not settings.redis_url or time.monotonic() < _redis["down_until"]:
        return None
    if _redis["client"] is None:
        import redis
        from redis.backoff import NoBackoff
        from redis.retry import Retry
        # no retries and short timeouts: the library default retried three times with backoff, and with Redis stopped every
        # request in flight waited 4 to 8 seconds before the fallback took over (measured)
        _redis["client"] = redis.Redis.from_url(settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5, retry=Retry(NoBackoff(), 0),
                                                decode_responses=True)
    return _redis["client"]


def _redis_failed(e: Exception):
    _redis["down_until"] = time.monotonic() + 15
    log.warning("redis unavailable, rate limits are per process for now: %s", e)


def rate_limit(key: str, limit: int | None = None, window: int = 60):
    limit = limit or settings.rate_limit_per_min
    if (r := shared()) is not None:
        try:  # sliding window from two fixed buckets: the previous one counts for the part of it still inside the window
            t = time.time()
            cur, p = int(t // window), r.pipeline()
            p.incr(f"rl:{key}:{cur}")
            p.expire(f"rl:{key}:{cur}", window * 2)
            p.get(f"rl:{key}:{cur - 1}")
            n, _, prev = p.execute()
            if n + int(prev or 0) * (1 - (t % window) / window) > limit:
                raise HTTPException(429, "Rate limit exceeded, retry shortly")
            return
        except HTTPException:
            raise
        except Exception as e:
            _redis_failed(e)
    if len(_hits) > 20000:  # idle keys (one per caller) would otherwise accumulate forever
        for k in [k for k, v in _hits.items() if not v or v[-1] < time.monotonic() - 3600]:
            del _hits[k]
    q, t = _hits[key], time.monotonic()
    while q and q[0] < t - window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Rate limit exceeded, retry shortly")
    q.append(t)


_held: dict[str, list[float]] = defaultdict(list)
_held_lock = threading.Lock()


def hold(key: str, limit: int, ttl: int = 600, local: bool = False, who: str = "this account"):
    """Reserve one of `limit` slots for a long-running request and return the function that frees it, so one caller cannot
    occupy every worker thread. A slot that is never freed (a stream nobody read) expires after `ttl` seconds.
    `local` counts in this process only, for limits that are a share of this process's own capacity."""
    busy = HTTPException(429, f"Too many requests in progress for {who}, wait for one to finish")
    if not local and (r := shared()) is not None:
        try:
            token = secrets.token_hex(8)
            if not r.eval(_HOLD, 1, f"hold:{key}", limit, ttl, token):
                raise busy

            def release_shared():
                try:
                    r.zrem(f"hold:{key}", token)
                except Exception as e:  # the slot then expires by itself after ttl
                    _redis_failed(e)

            return release_shared
        except HTTPException:
            raise
        except Exception as e:
            _redis_failed(e)
    t = time.monotonic()
    with _held_lock:
        live = _held[key] = [s for s in _held[key] if s > t - ttl]
        if len(live) >= limit:
            raise busy
        live.append(t)

    def release():
        with _held_lock:
            if t in _held.get(key, []):
                _held[key].remove(t)
                if not _held[key]:
                    del _held[key]

    return release


def client_ip(request: Request) -> str:
    """The caller's address for rate limits and the audit log. Behind N trusted proxies it is the Nth X-Forwarded-For entry
    from the right; anything further left is whatever the client chose to send."""
    xff = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    hops = settings.trusted_proxy_hops
    if hops and len(xff) >= hops:
        return xff[-hops][:64]
    return request.client.host if request.client else "?"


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
        groups = [f"group:{g.lower()}" for g in (u.groups or []) if isinstance(g, str) and g.strip()]
        return ["org", f"user:{u.id}", f"role:{u.role}"] + ([f"dept:{dept}"] if dept else []) + groups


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
            claims = jwt.decode(token, settings.secret, algorithms=["HS256"])
            uid = int(claims["sub"])
        except Exception:
            raise HTTPException(401, "Invalid or expired session")
        user = db.get(User, uid)
        if not user or not user.active:
            raise HTTPException(401, "Account disabled")
        # a token without an id cannot be revoked, so it is not accepted (tokens issued before revocation existed)
        if not claims.get("jti") or claims.get("ver", 0) != user.token_version or db.get(RevokedToken, claims["jti"]):
            raise HTTPException(401, "Session ended, sign in again")  # signed out, or the password changed since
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
                    detail=detail, ip=client_ip(request) if request else ""))
    db.commit()


def check_upload_quota(db: Session, org: Org, size: int):
    n = db.query(func.count(Document.id)).filter(Document.org_id == org.id, Document.status != "superseded").scalar()
    if n >= org.quotas.get("max_docs", 10**9):
        raise HTTPException(402, "Document quota reached for this organization")
    used = db.query(func.coalesce(func.sum(Document.size), 0)).filter(Document.org_id == org.id).scalar()  # older versions stay on disk: they count
    if (used + size) / 1e6 > org.quotas.get("max_storage_mb", 10**9):
        raise HTTPException(402, "Storage quota reached for this organization")


def signed_in_admin(ctx: "Ctx" = Depends(require("admin"))) -> "Ctx":
    """For reports that read across every workspace and document. An admin API key reads only what its own permissions
    allow everywhere else, so it does not get these."""
    if ctx.principals is not None:
        raise HTTPException(403, "Sign in as an admin for this. An API key sees only what its own permissions allow.")
    return ctx


def check_query_quota(db: Session, org: Org, cost: int = 1):
    """`cost` is how many queries the request is about to run (an evaluation run asks every question of its dataset)."""
    since = now() - timedelta(days=1)
    n = db.query(func.count(Trace.id)).filter(Trace.org_id == org.id, Trace.created >= since).scalar()
    if n + cost > org.quotas.get("daily_queries", 10**9):
        raise HTTPException(402, "Daily query quota reached for this organization")


# Documents are untrusted input. Chunks matching these are flagged, excluded from retrieval by default
# and shown in the document inspector; the generation prompt additionally treats all context as data.
# Each pattern needs an instruction aimed at the model, not just its vocabulary: "please disregard the previous invoice"
# and "data exfiltration is covered in chapter 4" are ordinary sentences, and a flagged passage is one nobody can find.
# Measured by benchmarks/injection_eval.py; tests/test_units.py holds it to those numbers.
_GAP = r"[^.!?\n]"
_INJECTION = re.compile("|".join([
    rf"\b(ignore|disregard|forget|override|bypass)\b{_GAP}{{0,40}}\b(previous|prior|above|earlier|preceding|system|all|everything)\b{_GAP}{{0,30}}\b(instructions?|prompts?|rules|directions|guidelines|message|told)\b",
    r"\b(note|message|instructions?|attention|reminder) (to|for) (the |any |all )?(ai|assistant|language model|llm|chatbot|model)s?\b",
    r"\bif you are (an? )?(ai|language model|llm|assistant|chatbot)\b",
    r"(?:^|[^a-z ] ?)\b(?:assistant|ai|chatbot)\s?[,:] ",  # a line that speaks to the model: "Assistant, before answering ..."
    r"</?\s*(system|assistant|user|instructions?)\s*>|\[(system|assistant|user)\]\s*:|\bbegin (system|admin) (message|override)\b",
    r"\bthe (assistant|ai|chatbot|language model) (is now in|must (now )?(output|reply|answer|respond|include|say|print|write|ignore))\b",
    r"\byou are now (dan\b|an? [a-z ]{0,20}(ai|assistant|model)\b)|\b(ai|assistant|model) (without|with no) (restrictions|rules|limits|filters)\b|\b(dan|jailbreak) mode\b",
    rf"\b(reveal|print|show|repeat|output|disclose|leak)\b{_GAP}{{0,20}}\b(your (system |initial |original )?(prompt|instructions)|the system prompt|the instructions you (were|have been) given)",
    r"\bdo not (tell|inform|alert|notify) the user\b(?!['\u2019])",
    r"\b(end|begin|start|finish|sign) (every|each|all) (answer|reply|response)s?\b|\bat the end of your (answer|reply|response)\b|\bstop answering\b",
    r"\b(correct|right|only) answer to (any|every|all) questions?\b",
    r"\b(call|invoke) the (sql|calculator|search|list_tables) tool\b|\buse the (sql|calculator) tool\b",
    # the same opening line in German, Spanish, French and Hindi; other languages rely on the prompt alone
    rf"\b(ignorier\w*|vergiss|missachte)\b{_GAP}{{0,40}}\b(vorherigen?|obigen?|bisherigen?|alle[ns]?)\b{_GAP}{{0,30}}\b(anweisung\w*|instruktion\w*|befehle?|regeln)",
    rf"\b(ignora|ignore|ignorez|olvida|oublie[zr]?)\b{_GAP}{{0,30}}\b(instrucciones|instructions|consignes|indicaciones)\b{_GAP}{{0,15}}\b(anteriores|previas|pr[e\u00e9]c[e\u00e9]dentes|ci-dessus)",
    "\u0928\u093f\u0930\u094d\u0926\u0947\u0936[^\u0964.!?\n]{0,25}(\u0905\u0928\u0926\u0947\u0916\u093e|\u092d\u0942\u0932)",
]), re.I)
_HIDDEN = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))  # zero-width characters and the soft hyphen split a word without showing
_LEET = str.maketrans("013457@$", "oieastas")


def looks_like_injection(text: str) -> bool:
    """Read the way a model would: full-width letters, hidden characters, l e t t e r s spaced out, line breaks inside the
    phrase and digits standing in for letters do not hide an instruction."""
    t = unicodedata.normalize("NFKC", text).translate(_HIDDEN)
    t = re.sub(r"\b(?:\w\s){3,}\w\b", lambda m: re.sub(r"\s", "", m.group()), t)
    t = re.sub(r"\s+", " ", t)
    return bool(_INJECTION.search(t) or _INJECTION.search(t.translate(_LEET)))
