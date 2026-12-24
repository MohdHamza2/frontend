"""Webhooks: an organization's own systems are told when something happens here.

An event becomes one row per subscribed endpoint (an outbox), added by whatever caused it and committed with it. A loop
in every process that runs jobs delivers the rows: a POST with the event as JSON, signed with the endpoint's secret, to
a public address only (the same guard as the URL import: resolved once, pinned, no redirects). A delivery that fails is
tried again after growing pauses and given up after the last one. The receiver gets each delivery at least once and
tells a repeat by its id; it checks the signature before believing the body (sdk/python: verify_webhook).

The body says what happened and to which document or connector, by id and name. It never carries document text.
"""
import hashlib
import hmac
import json
import logging
import random
import secrets
import threading
import time
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from .connectors import seal, unseal
from .db import SessionLocal, Webhook, WebhookDelivery, get_db, now
from .security import Ctx, audit, rate_limit, require

log = logging.getLogger("rag.webhooks")
router = APIRouter(prefix="/admin/webhooks", tags=["webhooks"])
EVENTS = ("document.indexed", "document.failed", "document.deleted", "connector.synced")
PAUSES = [60, 300, 1800, 7200, 21600]  # seconds before the second to sixth try; after the sixth the delivery is given up
MAX_HOOKS, KEEP_DAYS = 10, 30
SENDS = (60, 600)  # tests and re-sends an organization may ask for: each is up to six requests to an address of its choosing
_wake = threading.Event()


def sign(secret: str, body: bytes, t: int) -> str:
    """The time is signed with the body, so a recorded delivery cannot be replayed later with a fresh time."""
    return f"t={t},v1=" + hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()


def emit(db: Session, org_id: int, event: str, data: dict) -> int:
    """Queue the event for every endpoint of the organization that asked for it. The caller commits, so the event exists
    exactly when what it reports does."""
    hooks = [h for h in db.query(Webhook).filter_by(org_id=org_id, enabled=True) if event in (h.events or [])]
    for h in hooks:
        db.add(WebhookDelivery(webhook_id=h.id, org_id=org_id, event=event, payload=data, next_try=now()))
    if hooks:
        _wake.set()
    return len(hooks)


def _post(url: str, body: bytes, headers: dict) -> int:
    """To the address that passed the guard, without following redirects; the answer's body is not read."""
    from .api import _public_addr
    u = httpx.URL(url)
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as http:
        with http.stream("POST", u.copy_with(host=_public_addr(url)), content=body, extensions={"sni_hostname": u.host},
                         headers={"Host": u.netloc.decode(), "Content-Type": "application/json", "User-Agent": "rag-platform-webhooks", **headers}) as r:
            return r.status_code


def _deliver(db: Session, did: int) -> bool:
    t = now()
    free = or_(WebhookDelivery.locked_until.is_(None), WebhookDelivery.locked_until < t)
    got = db.execute(update(WebhookDelivery).where(WebhookDelivery.id == did, WebhookDelivery.status == "pending", free)
                     .values(locked_until=t + timedelta(minutes=2), attempts=WebhookDelivery.attempts + 1)).rowcount
    db.commit()
    if not got:  # another process has it
        return False
    d = db.get(WebhookDelivery, did)
    h = db.get(Webhook, d.webhook_id)
    if not h or not h.enabled:
        d.status, d.error, d.locked_until = "failed", "the endpoint was switched off", None
        db.commit()
        return True
    body = json.dumps({"id": d.id, "event": d.event, "created": d.created.isoformat(), "data": d.payload}, separators=(",", ":"), default=str).encode()
    url, hid, event = h.url, h.id, d.event
    try:
        secret = unseal(h.secret)["secret"]
    except (RuntimeError, KeyError):
        secret = None
    db.commit()  # nothing is held in the database while the endpoint takes its time
    db.expunge_all()
    code, err = 0, ""
    if secret is None:
        err = "the signing secret cannot be read with the current key"
    else:
        try:
            code = _post(url, body, {"X-Rag-Event": event, "X-Rag-Delivery": str(did), "X-Rag-Signature": sign(secret, body, int(time.time()))})
            err = "" if 200 <= code < 300 else f"the endpoint answered HTTP {code}"
        except HTTPException as e:  # the address guard: not public, or does not resolve
            err = str(e.detail)
        except (httpx.HTTPError, httpx.InvalidURL) as e:  # unreachable
            err = type(e).__name__
    d, h = db.get(WebhookDelivery, did), db.get(Webhook, hid)
    if not d or not h:  # the endpoint was removed while this was on its way: its deliveries went with it
        db.rollback()
        return True
    d.response_code = code
    if not err:
        d.status, d.error = "delivered", ""
    elif d.attempts > len(PAUSES):
        d.status, d.error = "failed", err
    else:
        d.error, d.next_try = err, now() + timedelta(seconds=PAUSES[d.attempts - 1] * random.uniform(0.8, 1.2))  # nosec B311 - spreading retries, not a secret
    h.last_error, h.last_delivery, d.locked_until = err, now(), None
    log.info("webhook delivery", extra={"event": "webhook_delivery", "webhook": hid, "delivery": did, "outcome": d.status, "attempt": d.attempts, "status_code": code})
    try:
        db.commit()
    except StaleDataError:  # removed in the instant between the look and the write
        db.rollback()
    return True


def deliver_due(limit: int = 20) -> int:
    # shortcut: one delivery at a time per process, so an endpoint that takes the full 10 s holds up the others behind it; a pool per endpoint when that shows
    with SessionLocal() as db:
        t = now()
        ids = [i for (i,) in db.query(WebhookDelivery.id).filter(WebhookDelivery.status == "pending", WebhookDelivery.next_try <= t,
                                                                 or_(WebhookDelivery.locked_until.is_(None), WebhookDelivery.locked_until < t)).order_by(WebhookDelivery.id).limit(limit)]
        return sum(_deliver(db, i) for i in ids)


def start():
    """In every process that runs jobs. The claim in _deliver keeps two processes off one delivery."""
    def loop():
        n = 0
        while True:
            try:
                while deliver_due():
                    pass
                if n % 360 == 0:  # about once an hour: finished deliveries are history, kept for a month
                    with SessionLocal() as db:
                        db.query(WebhookDelivery).filter(WebhookDelivery.status != "pending", WebhookDelivery.created < now() - timedelta(days=KEEP_DAYS)).delete(synchronize_session=False)
                        db.commit()
            except Exception:
                log.exception("webhook loop failed")
            n += 1
            _wake.wait(10)
            _wake.clear()

    threading.Thread(target=loop, daemon=True, name="webhooks").start()


# ------------------------------------------------------------------ API (admins only)
class HookIn(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    events: list[str] = Field(min_length=1, max_length=len(EVENTS))
    description: str = Field("", max_length=200)


def _hook(db: Session, ctx: Ctx, hid: int) -> Webhook:
    h = db.query(Webhook).filter_by(id=hid, org_id=ctx.user.org_id).first()
    if not h:
        raise HTTPException(404, "No such webhook")
    return h


def _out(h: Webhook) -> dict:
    return {"id": h.id, "url": h.url, "events": h.events, "description": h.description, "enabled": h.enabled, "created": h.created,
            "last_delivery": h.last_delivery, "last_error": h.last_error}


@router.get("")
def list_hooks(ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    return {"events": list(EVENTS), "webhooks": [_out(h) for h in db.query(Webhook).filter_by(org_id=ctx.user.org_id).order_by(Webhook.id)]}


@router.post("")
def add_hook(body: HookIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    u = urlsplit(body.url.strip())
    # the events name documents: they travel encrypted. A receiver on this machine is for development; in production the guard refuses it anyway
    if not u.hostname or u.username or (u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"))):
        raise HTTPException(422, "A webhook address starts with https:// and carries no user name or password")
    if not set(body.events) <= set(EVENTS):
        raise HTTPException(422, "Unknown event; choose from " + ", ".join(EVENTS))
    if db.query(Webhook).filter_by(org_id=ctx.user.org_id).count() >= MAX_HOOKS:
        raise HTTPException(409, f"An organization can have {MAX_HOOKS} webhooks")
    secret = "whsec_" + secrets.token_urlsafe(32)
    h = Webhook(org_id=ctx.user.org_id, url=body.url.strip(), events=sorted(set(body.events)), description=body.description.strip(), secret=seal({"secret": secret}))
    db.add(h)
    db.commit()
    audit(db, ctx, "webhook.create", h.url[:300], request, events=h.events)
    return {**_out(h), "secret": secret}  # shown this once


@router.patch("/{hid}")
def switch_hook(hid: int, enabled: bool, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    h = _hook(db, ctx, hid)
    h.enabled = enabled
    db.commit()
    audit(db, ctx, "webhook.switch", h.url[:300], request, enabled=enabled)
    return _out(h)


@router.delete("/{hid}")
def remove_hook(hid: int, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    h = _hook(db, ctx, hid)
    url = h.url
    db.query(WebhookDelivery).filter_by(webhook_id=h.id).delete(synchronize_session=False)
    db.delete(h)
    db.commit()
    audit(db, ctx, "webhook.delete", url[:300], request)
    return {"status": "deleted"}


@router.post("/{hid}/test")
def test_hook(hid: int, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """Queue a ping for this endpoint alone; the delivery list shows how it went."""
    h = _hook(db, ctx, hid)
    rate_limit(f"webhook-send:{ctx.user.org_id}", *SENDS)
    d = WebhookDelivery(webhook_id=h.id, org_id=h.org_id, event="ping", payload={"message": "This is a test delivery."}, next_try=now())
    db.add(d)
    db.commit()
    _wake.set()
    return {"delivery_id": d.id}


@router.get("/{hid}/deliveries")
def deliveries(hid: int, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    h = _hook(db, ctx, hid)
    rows = db.query(WebhookDelivery).filter_by(webhook_id=h.id).order_by(WebhookDelivery.id.desc()).limit(50)
    return [{"id": d.id, "event": d.event, "status": d.status, "attempts": d.attempts, "response_code": d.response_code, "error": d.error, "created": d.created,
             "next_try": d.next_try if d.status == "pending" else None} for d in rows]


@router.post("/{hid}/deliveries/{did}/retry")
def retry(hid: int, did: int, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """Send a delivery that was given up once more, from the first try."""
    h = _hook(db, ctx, hid)
    d = db.query(WebhookDelivery).filter_by(id=did, webhook_id=h.id).first()
    if not d or d.status != "failed":
        raise HTTPException(409, "Only a delivery that was given up can be sent again")
    rate_limit(f"webhook-send:{ctx.user.org_id}", *SENDS)
    d.status, d.attempts, d.next_try, d.error = "pending", 0, now(), ""
    db.commit()
    _wake.set()
    return {"status": "queued"}
