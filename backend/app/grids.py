"""Document grid: the same questions asked of each of a set of documents. A row is a document, a column is a question,
and every cell is an answer drawn from that document alone, with the passage it rests on and the claim check's verdict.

A grid belongs to the person who made it and is worked out as that person, so it never holds more than they could read
when it ran; what is shown later is narrowed again to the documents they can still read.
"""
import csv
import io
import logging
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from . import agent, health, providers, rag
from .db import Document, Grid, Org, SessionLocal, User, Workspace, get_db, now, serialized
from .security import Ctx, audit, check_query_quota, hold, require

log = logging.getLogger("grids")
router = APIRouter(prefix="/grids", tags=["grids"])

MAX_DOCS, MAX_COLUMNS = 25, 8  # 200 cells: each is one answer from the language model
KEEP = 30  # grids kept per person; the oldest go
SYSTEM = rag.SYSTEM + "\n- You are filling one cell of a table about a single document: give the value first, in at most two sentences."


def _cell(out: dict) -> dict:
    ver, none = out.get("verification") or {}, out["abstained"]
    cited = [s for s in ver.get("sentences", []) if s.get("cites")]
    verdict = None if none else "contradicted" if ver.get("contradicted") else "supported" if cited and all(s.get("supported") for s in cited) else "unverified"
    used = [] if none else ver.get("sources_used") or []
    src = out["results"][used[0] - 1] if used else None
    return {"answer": "" if none else out["answer"], "abstained": none, "confidence": out["confidence"], "verdict": verdict, "trace_id": out["trace_id"],
            **({"page": src["page"], "section": src["section"], "quote": src["text"][:400]} if src else {})}


def run(grid_id: int, user_id: int, scopes: set[str], via: str, release=lambda: None):
    """In a background thread. The cells are kept here and written whole, by the loop after each document and by the
    beat in between, so a slow answer does not look like a dead process."""
    cells: dict[str, list] = {}
    lock, done, t0 = threading.Lock(), threading.Event(), time.monotonic()

    def save(status: str = "running", error: str = "") -> bool:
        with lock, SessionLocal() as db:
            # a write first: it waits for a deletion in progress to commit, so the rows read next are the ones that are left
            if not db.execute(update(Grid).where(Grid.id == grid_id, Grid.status == "running").values(error="")).rowcount:
                db.rollback()
                return False
            left = {str(i) for (i,) in db.query(Document.id).filter(Document.id.in_([int(k) for k in cells] or [0]))}
            db.execute(update(Grid).where(Grid.id == grid_id).values(status=status, error=error, data={"cells": {k: v for k, v in cells.items() if k in left}, "beat": now().isoformat()}))
            db.commit()
            return True

    def beat():
        while not done.wait(health.BEAT_S):
            try:
                if not save():
                    return
            except Exception as e:  # a missed beat is not worth losing the grid for
                log.warning("grid %s: beat not written: %s", grid_id, e)

    threading.Thread(target=beat, daemon=True, name=f"grid-beat-{grid_id}").start()
    status, error = "done", ""
    try:
        with SessionLocal() as db:
            grid = db.get(Grid, grid_id)
            ws, user = db.get(Workspace, grid.workspace_id), db.get(User, user_id)
            ctx = Ctx(user, scopes, via)  # the grid sees exactly what the credential that started it may read
            cfg = {**rag.ws_config(ws), "rewrite": False, "expand": False, "decompose": False, "hyde": False, "graph": False}
            for did in grid.doc_ids:
                db.refresh(user)
                db.refresh(ws)
                if not user.active or not rag.ws_open(ctx, ws):
                    raise PermissionError("its owner can no longer open this workspace")
                row = []
                for q in grid.columns:
                    if time.monotonic() - t0 > health.MAX_RUN_S:
                        raise TimeoutError
                    row.append(_cell(agent.answer_once(db, ctx, ws, q, cfg, [did], "grid", SYSTEM)))
                    with lock:
                        cells[str(did)] = list(row)
                if not save():  # deleted, or reaped after a stall: nobody is waiting for the rest
                    return
    except providers.LLMDown:
        status, error = "failed", agent.NO_MODEL
    except TimeoutError:
        status, error = "failed", "Stopped after an hour. The cells filled so far are kept."
    except PermissionError as e:
        status, error = "failed", f"Stopped: {e}."
    except Exception:
        log.exception("grid %s failed", grid_id)
        status, error = "failed", "The grid could not be finished. The cells filled so far are kept."
    finally:
        done.set()
        release()  # after the last answer: a grid that was deleted half-way keeps its maker's place until its thread has stopped asking
    try:
        save(status, error)
    except Exception:
        log.exception("grid %s: result not written", grid_id)  # it is reaped as interrupted after health.STALE_S


class GridIn(BaseModel):
    name: str = Field("", max_length=200)
    workspace_id: int | None = None
    doc_ids: list[int] = Field(min_length=1, max_length=MAX_DOCS)
    columns: list[str] = Field(min_length=1, max_length=MAX_COLUMNS)


def _mine(db: Session, ctx: Ctx, gid: int) -> Grid:
    g = db.get(Grid, gid)
    # the same answer for "missing", "someone else's" and "in a workspace closed to you": no existence oracle
    if not g or g.user_id != ctx.user.id or g.org_id != ctx.user.org_id or not rag.ws_open(ctx, db.get(Workspace, g.workspace_id)):
        raise HTTPException(404, "Grid not found")
    if g.status == "running" and not health._alive(g):
        health._reap(db, g.workspace_id, Grid)
        db.refresh(g)
    return g


def _rows(db: Session, ctx: Ctx, g: Grid) -> list[dict]:
    """Only the documents the owner can read today: a permission taken away, or a document deleted, takes its row with it."""
    docs = {d.id: d for d in db.query(Document).filter(Document.id.in_(g.doc_ids or [0]))}
    cells = (g.data or {}).get("cells") or {}
    return [{"doc_id": i, "filename": docs[i].filename, "version": docs[i].version, "current": docs[i].status == "ready", "cells": cells.get(str(i)) or []}
            for i in g.doc_ids if i in docs and rag.can_read(ctx, docs[i])]


def _summary(g: Grid) -> dict:
    cells = (g.data or {}).get("cells") or {}
    return {"id": g.id, "name": g.name, "status": g.status, "error": g.error, "created": g.created, "columns": g.columns, "documents": len(g.doc_ids),
            "done": sum(len(r) for r in cells.values()), "total": len(g.doc_ids) * len(g.columns)}


@router.get("")
def list_grids(workspace_id: int | None = None, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    from .api import get_ws  # api imports ingest, which this module's helpers reach through health
    ws = get_ws(db, ctx, workspace_id)
    health._reap(db, ws.id, Grid)
    return [_summary(g) for g in db.query(Grid).filter_by(org_id=ctx.user.org_id, workspace_id=ws.id, user_id=ctx.user.id).order_by(Grid.id.desc())]


@router.post("")
def create(body: GridIn, request: Request, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    """Ask every question of every document. Returns at once; the cells fill in as they are answered."""
    from .api import get_ws
    ws = get_ws(db, ctx, body.workspace_id)
    columns = [q.strip() for q in body.columns]
    if any(not 3 <= len(q) <= 500 for q in columns) or len(set(columns)) != len(columns):
        raise HTTPException(422, "Each question needs 3 to 500 characters, and no question twice")
    ids = list(dict.fromkeys(body.doc_ids))
    readable = {d.id for d in rag.readable_docs(db, ctx, ws.id)}
    if not set(ids) <= readable:  # not said which: a document you cannot read and one that does not exist look the same
        raise HTTPException(422, "Every document must be an indexed document of this workspace that you can read")
    health._reap(db, None, Grid)
    # one grid per person at a time. The place is taken before anything is stored and given back by the thread itself, so
    # neither two requests at once nor deleting and starting again can have several grids asking the model together
    release = hold(f"grid:{ctx.user.id}", 1, ttl=health.MAX_RUN_S + 120, who="your grids")
    try:
        with serialized(db, 741400 + ctx.user.id % 1000):
            if db.query(Grid).filter_by(user_id=ctx.user.id, status="running").count():
                raise HTTPException(409, "You already have a grid being filled in. Wait for it, or delete it")
            check_query_quota(db, db.get(Org, ctx.user.org_id), len(ids) * len(columns))  # each cell is one question
            g = Grid(org_id=ctx.user.org_id, workspace_id=ws.id, user_id=ctx.user.id, name=body.name.strip() or columns[0][:80], columns=columns, doc_ids=ids,
                     data={"cells": {}, "beat": now().isoformat()})
            db.add(g)
            db.commit()
    except BaseException:
        release()
        raise
    old = [i for (i,) in db.query(Grid.id).filter_by(user_id=ctx.user.id).order_by(Grid.id.desc()).offset(KEEP)]
    if old:
        db.query(Grid).filter(Grid.id.in_(old)).delete(synchronize_session=False)
        db.commit()
    audit(db, ctx, "grid.create", f"grid {g.id}", request, documents=len(ids), questions=len(columns))  # not its name: that is its maker's own wording
    threading.Thread(target=run, args=(g.id, ctx.user.id, set(ctx.scopes), ctx.via, release), daemon=True, name=f"grid-{g.id}").start()
    return {**_summary(g), "rows": _rows(db, ctx, g)}


@router.get("/{gid}")
def get_grid(gid: int, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    g = _mine(db, ctx, gid)
    return {**_summary(g), "rows": _rows(db, ctx, g)}


def _safe(v) -> str:
    """A spreadsheet runs a cell that starts like a formula. Answers are model output over untrusted documents."""
    s = str(v if v is not None else "")
    return "'" + s if s and s[0] in "=+-@\t\r" else s


@router.get("/{gid}/export")
def export(gid: int, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    """The grid as CSV: for every question its answer and the page it was taken from."""
    g = _mine(db, ctx, gid)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Document"] + [_safe(x) for q in g.columns for x in (q, "Page")])
    for r in _rows(db, ctx, g):
        cells = r["cells"] + [{}] * (len(g.columns) - len(r["cells"]))
        w.writerow([_safe(r["filename"])] + [_safe(x) for c in cells for x in ("Not stated" if c.get("abstained") else c.get("answer", ""), c.get("page") or "")])
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="grid-{g.id}.csv"', "Cache-Control": "no-store"})


@router.delete("/{gid}")
def delete(gid: int, request: Request, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    g = _mine(db, ctx, gid)
    db.delete(g)  # a grid still being filled in stops at its next write
    db.commit()
    audit(db, ctx, "grid.delete", f"grid {gid}", request)
    return {"deleted": gid}
