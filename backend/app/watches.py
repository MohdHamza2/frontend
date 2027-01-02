"""Standing questions: a question its owner wants kept current. It is asked again on a schedule, as its owner and under
the permissions they have that day, and a change is recorded when the passages the answer rests on, or the figures in
it, are no longer the same.

A check is cheap while nothing moved: it searches, compares the passages found with those found last time, and stops.
Only when they differ is the language model asked, and only a different cited passage, a different figure or an answer
appearing or disappearing counts as a change. New documents that do not touch the answer are not reported.
"""
import hashlib
import logging
import re
import threading
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from . import agent, health, providers, rag, temporal
from .db import Document, Org, SessionLocal, User, Watch, Workspace, get_db, now, serialized
from .security import ROLE_SCOPES, Ctx, audit, check_query_quota, require

log = logging.getLogger("watches")
router = APIRouter(prefix="/watches", tags=["watches"])

EVENT = "watch.changed"
MAX_PER_USER = 20
KEEP_CHANGES = 20
_checking = threading.Lock()  # one check at a time in a process: each may end in a model call


def fingerprint(results: list[dict]) -> str:
    """Of a set of passages, whatever their order: the document each is from and its words."""
    lines = sorted(f'{r["doc_id"]}:{hashlib.sha256(r["text"].encode()).hexdigest()}' for r in results)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest() if lines else ""


def _figures(answer: str) -> list[str]:
    return sorted(set(health._NUM.findall(re.sub(r"\[\d+\]", "", answer))))


def _where(sources: list[dict]) -> list[dict]:
    return [{k: s[k] for k in ("doc_id", "filename", "page")} for s in sources]


def check(db: Session, wid: int, force: bool = False) -> bool | None:
    """Ask once more. True when a change was recorded, False when there was none, None when it could not be asked."""
    w = db.get(Watch, wid)
    if not w:
        return None
    user, ws = db.get(User, w.user_id), db.get(Workspace, w.workspace_id)
    ctx = user and Ctx(user, set(ROLE_SCOPES.get(user.role, ())) - {"admin", "write"}, w.via)
    if not user or not user.active or user.deprovisioned or not rag.ws_open(ctx, ws):
        w.active, w.error = False, "Paused: its owner can no longer open this workspace."
        db.commit()
        return None
    # the graph is off: its facts come from documents that are not among the passages, and every document read is recorded below
    cfg = {**rag.ws_config(ws), "rewrite": False, "expand": False, "decompose": False, "hyde": False, "graph": False}
    found = fingerprint(rag.retrieve(db, ctx, ws, w.question, cfg, rag.Tracer())["results"])
    same = found == w.fingerprint and bool(w.data) and not force
    w.last_run = now()
    if same:
        w.error = ""
    db.commit()  # before the model is asked: nothing of the database is held while it answers
    if same:
        return False
    try:
        check_query_quota(db, db.get(Org, w.org_id))
        out = agent.answer_once(db, ctx, ws, w.question, cfg, kind="watch")
    except (HTTPException, providers.LLMDown) as e:  # asked again at the next turn: the stored fingerprint still differs
        w.error = agent.NO_MODEL if isinstance(e, providers.LLMDown) else str(e.detail)
        db.commit()
        return None
    # The answer took seconds. Take the row and look again: the question may have been deleted meanwhile, its history
    # rewritten by a deletion, or a document this answer was read from deleted. Such an answer is not kept.
    if not db.execute(update(Watch).where(Watch.id == wid).values(error="")).rowcount:
        db.rollback()
        return None
    db.refresh(w)
    read = sorted({r["doc_id"] for r in out["results"]})
    if db.query(Document.id).filter(Document.id.in_(read or [0])).count() != len(read):
        db.commit()
        return None
    old, none = w.data or {}, out["abstained"]
    cited = [] if none else [out["results"][n - 1] for n in (out.get("verification") or {}).get("sources_used", [])]
    new = {"sources": [{"doc_id": r["doc_id"], "filename": r["filename"], "page": r["page"], "text": r["text"][:300]} for r in cited], "read": read,
           "cited": fingerprint(cited), "figures": [] if none else _figures(out["answer"]), "abstained": none, "confidence": out["confidence"], "trace_id": out["trace_id"]}
    figures = new["figures"] != (old.get("figures") or [])
    # no stored answer yet (a first check, or first checks that failed) is a beginning, not a change
    changed = bool(old) and (new["cited"] != old.get("cited", "") or figures or none != bool(old.get("abstained")))
    changes = old.get("changes") or []
    if changed:
        before, after = _where(old.get("sources") or []), _where(new["sources"])
        changes = [{"at": now().isoformat(), "before": w.answer, "after": out["answer"], "figures_changed": figures,
                    "added": [s for s in after if s not in before], "removed": [s for s in before if s not in after],
                    "docs": sorted(set(old.get("read") or []) | set(read))}] + changes  # every document either answer was read from
        from . import webhooks  # imports the API module, which imports ingest, which calls this module
        # that it changed, never what was asked or answered: a standing question is its owner's, and the endpoint is the organization's
        webhooks.emit(db, w.org_id, EVENT, {"watch_id": w.id, "workspace_id": w.workspace_id, "user_id": w.user_id, "figures_changed": figures,
                                            "abstained": none, "sources_added": len(changes[0]["added"]), "sources_removed": len(changes[0]["removed"])})
    w.fingerprint, w.answer, w.error, w.data = fingerprint(out["results"]), out["answer"], "", {**new, "changes": changes[:KEEP_CHANGES]}
    db.commit()
    return changed


def run_due(limit: int = 5) -> int:
    """From housekeeping, in every process. The conditional UPDATE is the claim: of several processes one moves next_run on,
    and that one asks."""
    if not _checking.acquire(blocking=False):
        return 0
    try:
        with SessionLocal() as db:
            t, n = now(), 0
            for wid, was, every in db.query(Watch.id, Watch.next_run, Watch.every_hours).filter(Watch.active, Watch.next_run <= t).order_by(Watch.next_run).limit(limit).all():
                won = db.execute(update(Watch).where(Watch.id == wid, Watch.next_run == was).values(next_run=t + timedelta(hours=every)).execution_options(synchronize_session=False)).rowcount
                db.commit()
                if won:
                    try:
                        check(db, wid)
                        n += 1
                    except Exception:
                        db.rollback()
                        log.exception("standing question %s: check failed", wid)
            return n
    finally:
        _checking.release()


def _first(wid: int):
    with _checking, SessionLocal() as db:
        try:
            check(db, wid)
        except Exception:
            log.exception("standing question %s: first check failed", wid)


class WatchIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    workspace_id: int | None = None
    every_hours: int = Field(24, ge=1, le=24 * 30)


class WatchEdit(BaseModel):
    active: bool | None = None
    every_hours: int | None = Field(None, ge=1, le=24 * 30)


def _mine(db: Session, ctx: Ctx, wid: int) -> Watch:
    w = db.get(Watch, wid)
    if not w or w.user_id != ctx.user.id or w.org_id != ctx.user.org_id or not rag.ws_open(ctx, db.get(Workspace, w.workspace_id)):
        raise HTTPException(404, "Standing question not found")  # the same for missing and for someone else's
    return w


WITHHELD = "Withheld: this rests on a document you can no longer read. The question is asked again at its next check."


def _out(db: Session, ctx: Ctx, w: Watch) -> dict:
    """What its owner may see today. A stored answer was read under the permissions of the day it was asked: if one of the
    documents it was read from is closed to the caller now (a permission taken away, or an API key that sees less than
    the session that made the question), the answer, its sources and the changes that quote it are withheld."""
    d, seen = w.data or {}, w.seen and temporal.utc(w.seen).isoformat()
    changes = d.get("changes") or []
    ids = set(d.get("read") or []) | {i for c in changes for i in c.get("docs") or []}
    ok = {x.id for x in db.query(Document).filter(Document.id.in_(ids or [0])) if rag.can_read(ctx, x)}
    hidden = not set(d.get("read") or []) <= ok
    shown = [c if set(c.get("docs") or []) <= ok else {**c, "before": WITHHELD, "after": WITHHELD, "added": [], "removed": []} for c in changes]
    return {"id": w.id, "question": w.question, "every_hours": w.every_hours, "active": w.active, "last_run": w.last_run, "next_run": w.next_run,
            "answer": WITHHELD if hidden else w.answer, "abstained": bool(d.get("abstained")), "confidence": None if hidden else d.get("confidence"),
            "sources": [] if hidden else d.get("sources") or [], "error": w.error,
            "pending": w.active and not d and not w.error,  # no answer stored yet and nothing gone wrong: the first one is on its way
            "changes": shown, "unseen": sum(1 for c in changes if not seen or c["at"] > seen), "created": w.created}


@router.get("")
def list_watches(workspace_id: int | None = None, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    from .api import get_ws
    ws = get_ws(db, ctx, workspace_id)
    return [_out(db, ctx, w) for w in db.query(Watch).filter_by(org_id=ctx.user.org_id, workspace_id=ws.id, user_id=ctx.user.id).order_by(Watch.id.desc())]


@router.post("")
def create(body: WatchIn, request: Request, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    """Keep a question current. It is answered once now, in the background, and again every `every_hours`."""
    from .api import get_ws
    ws = get_ws(db, ctx, body.workspace_id)
    with serialized(db, 741300 + ctx.user.id % 1000):  # the count and the insert as one step: two requests at once cannot both be the twentieth
        if db.query(Watch).filter_by(user_id=ctx.user.id).count() >= MAX_PER_USER:
            raise HTTPException(409, f"You can keep {MAX_PER_USER} standing questions. Delete one first")
        w = Watch(org_id=ctx.user.org_id, workspace_id=ws.id, user_id=ctx.user.id, via=ctx.via, question=body.question.strip(), every_hours=body.every_hours,
                  next_run=now() + timedelta(hours=body.every_hours))
        db.add(w)
        db.commit()
    audit(db, ctx, "watch.create", f"watch {w.id}", request, every_hours=w.every_hours)  # not the question: it is its owner's
    threading.Thread(target=_first, args=(w.id,), daemon=True, name=f"watch-{w.id}").start()
    return _out(db, ctx, w)


@router.patch("/{wid}")
def edit(wid: int, body: WatchEdit, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    w = _mine(db, ctx, wid)
    if body.every_hours:
        w.every_hours, w.next_run = body.every_hours, now() + timedelta(hours=body.every_hours)
    if body.active is not None:
        w.active, w.error = body.active, ""
    db.commit()
    return _out(db, ctx, w)


@router.post("/{wid}/check")
def check_now(wid: int, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    """Ask again now, whatever the search finds. At most once a minute per question."""
    w = _mine(db, ctx, wid)
    # the limit and the claim in one statement: of several requests, or processes, one passes
    t = now()
    won = db.execute(update(Watch).where(Watch.id == wid, or_(Watch.last_run.is_(None), Watch.last_run < t - timedelta(seconds=60))).values(last_run=t)
                     .execution_options(synchronize_session=False)).rowcount  # decided by the database, not by comparing with the copy in memory
    db.commit()
    if not won:
        raise HTTPException(429, "This question was checked less than a minute ago")
    if not _checking.acquire(blocking=False):  # never queue behind a model call: a waiting request holds a thread and a connection
        raise HTTPException(429, "Another standing question is being checked. Try again in a minute")
    try:
        db.refresh(w)
        changed = check(db, wid, force=True)
    finally:
        _checking.release()
    db.refresh(w)
    return {**_out(db, ctx, w), "changed": changed}


@router.post("/{wid}/seen")
def seen(wid: int, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    w = _mine(db, ctx, wid)
    w.seen = now()
    db.commit()
    return _out(db, ctx, w)


@router.delete("/{wid}")
def delete(wid: int, request: Request, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    w = _mine(db, ctx, wid)
    db.delete(w)
    db.commit()
    audit(db, ctx, "watch.delete", f"watch {wid}", request)
    return {"deleted": wid}
