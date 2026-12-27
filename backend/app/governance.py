"""Governance: where sensitive data sits, who can read it, and what a permission change would do before it is made."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from . import rag, sensitive
from .db import Chunk, Document, User, Workspace, get_db
from .security import Ctx, ROLE_SCOPES, audit, signed_in_admin

router = APIRouter(prefix="/admin/governance", tags=["governance"])


class _As:
    """A user as the permission checks see them, with the principals worked out once: the reports ask about every person
    for every document. Only rag.ws_open and rag.can_read are called with it, so the rules stay in one place."""

    def __init__(self, user: User):
        self.user, self.principals = user, Ctx(user, ROLE_SCOPES.get(user.role, set()), "session").principals


def _person(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "department": u.department}


def _people(db: Session, org_id: int) -> list[_As]:
    return [_As(u) for u in db.query(User).filter_by(org_id=org_id, active=True).order_by(User.id)]


def _readers(people: list[_As], ws: Workspace, doc: Document, acl: list[str] | None = None) -> list[User]:
    if acl is not None:  # a proposed permission list, tried on a copy
        doc = Document(org_id=doc.org_id, acl=acl)
    return [p.user for p in people if rag.ws_open(p, ws) and rag.can_read(p, doc)]


def _mine(db: Session, ctx: Ctx, model, id_: int):
    row = db.get(model, id_)
    if not row or row.org_id != ctx.user.org_id:
        raise HTTPException(404, "Not found")
    return row


@router.get("")
def overview(ctx: Ctx = Depends(signed_in_admin), db: Session = Depends(get_db)):
    org = ctx.user.org_id
    wss = {w.id: w for w in db.query(Workspace).filter_by(org_id=org)}
    people = _people(db, org)
    admins = sum(1 for p in people if p.principals is None)
    totals = {k: {"documents": 0, "matches": 0} for k in sensitive.KINDS}
    exposed, unscanned, scanned = [], 0, 0
    for d in db.query(Document).filter_by(org_id=org, status="ready"):
        found = d.meta.get("sensitive")
        if found is None:
            unscanned += 1
            continue
        scanned += 1
        for k, n in found.items():
            if k in totals:
                totals[k]["documents"] += 1
                totals[k]["matches"] += n
        if not any(found.get(k) for k in sensitive.HIGH):
            continue
        ws = wss[d.workspace_id]
        readers = len(_readers(people, ws, d))
        if "org" in d.acl and not ws.members:
            level, why = "high", "Readable by everyone in the organization"
        elif readers > admins + 1:
            level, why = "medium", f"Shared with {readers} people"
        else:
            level, why = "low", "Readable by its owner and admins only"
        exposed.append({"id": d.id, "filename": d.filename, "workspace": ws.name, "found": {k: found[k] for k in sensitive.HIGH if found.get(k)},
                        "pages": d.meta.get("sensitive_pages", []), "readers": readers, "level": level, "why": why})
    exposed.sort(key=lambda e: (("high", "medium", "low").index(e["level"]), -e["readers"], e["id"]))
    return {"people": len(people), "scanned": scanned, "unscanned": unscanned, "totals": totals,
            "exposed_total": len(exposed), "exposed": exposed[:200]}


@router.post("/scan")
def scan_existing(request: Request, ctx: Ctx = Depends(signed_in_admin), db: Session = Depends(get_db)):
    """Documents indexed before the scan existed. Up to 1,000 a call; `remaining` says whether to call again."""
    todo = [d for d in db.query(Document).filter_by(org_id=ctx.user.org_id, status="ready") if "sensitive" not in d.meta]
    for d in todo[:1000]:
        d.meta = {**d.meta, **sensitive.scan_chunks(db.query(Chunk).filter(Chunk.doc_id == d.id, Chunk.kind != "parent"))}
    db.commit()
    audit(db, ctx, "org.sensitive_scan", "", request, documents=min(len(todo), 1000))
    return {"scanned": min(len(todo), 1000), "remaining": max(len(todo) - 1000, 0)}


@router.get("/access/{user_id}")
def access(user_id: int, ctx: Ctx = Depends(signed_in_admin), db: Session = Depends(get_db)):
    """What one person can open: workspace by workspace, and how much of it is sensitive."""
    u = _mine(db, ctx, User, user_id)
    p, rows, names = _As(u), [], []
    for ws in db.query(Workspace).filter_by(org_id=u.org_id).order_by(Workspace.id):
        docs = [d for d in db.query(Document).filter_by(workspace_id=ws.id, status="ready") if rag.can_read(p, d)] if rag.ws_open(p, ws) else []
        hot = [d for d in docs if any((d.meta.get("sensitive") or {}).get(k) for k in sensitive.HIGH)]
        names += [{"id": d.id, "filename": d.filename, "workspace": ws.name} for d in hot]
        rows.append({"id": ws.id, "name": ws.name, "open": rag.ws_open(p, ws), "restricted": bool(ws.members), "documents": len(docs), "sensitive": len(hot)})
    return {"user": {**_person(u), "active": u.active}, "sees_everything": p.principals is None, "workspaces": rows,
            "sensitive_total": len(names), "sensitive_documents": names[:50]}


@router.get("/documents/{doc_id}/audience")
def audience(doc_id: int, visibility: str = "", department: str = "", group: str = "", ctx: Ctx = Depends(signed_in_admin), db: Session = Depends(get_db)):
    """Who can read a document now, and, with `visibility`, who would gain and lose it. Nothing is changed."""
    d = _mine(db, ctx, Document, doc_id)
    ws, people = db.get(Workspace, d.workspace_id), _people(db, d.org_id)
    now_ = _readers(people, ws, d)
    out = {"document": {"id": d.id, "filename": d.filename, "workspace": ws.name, "acl": d.acl}, "readers": len(now_), "people": [_person(u) for u in now_[:100]]}
    if visibility:
        from .api import _acl  # here, not at the top: api imports ingest, which imports the scanner next to this module
        new = _acl(ctx, visibility, department, d.uploaded_by, group)
        after = _readers(people, ws, d, new)
        was, will = {u.id for u in now_}, {u.id for u in after}
        out["proposed"] = {"acl": new, "readers": len(after), "gained": [_person(u) for u in after if u.id not in was][:100],
                           "lost": [_person(u) for u in now_ if u.id not in will][:100],
                           "gained_total": len(will - was), "lost_total": len(was - will)}
    return out
