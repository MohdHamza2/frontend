"""Document history: what changed between two versions, and the rules that keep older versions answerable ("as of" a date)
without letting them outlive a restriction. The times are when this system learned of a version, not when a policy took
effect in the world: "as of 1 March" means "from the documents as they stood here on 1 March"."""
import difflib
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from . import rag, vectorstore
from .db import Chunk, Document, get_db
from .security import Ctx, require

router = APIRouter(tags=["history"])


def parse_when(s) -> datetime | None:
    """An ISO date or time. A bare date means the end of that day (UTC), so "as of 1 March" includes what arrived on 1 March."""
    try:
        s = str(s).strip()
        day = len(s) == 10
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
        t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
        return t + timedelta(days=1) - timedelta(microseconds=1) if day else t
    except (TypeError, ValueError, OverflowError):  # OverflowError: the last day the calendar has
        return None


def utc(t: datetime) -> datetime:
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t  # SQLite hands timestamps back without their zone


def narrow(old: list[str], new: list[str]) -> list[str]:
    """An older version's readers after the current version's permissions changed. Never wider than either list: a file
    that was restricted takes its history with it, and one that was opened up does not expose what it used to say.
    An empty result leaves the old version to admins."""
    if "org" in new:
        return list(old)
    if "org" in old:
        return list(new)
    return [p for p in old if p in new]


def follow_acl(db: Session, doc: Document):
    for old in db.query(Document).filter(Document.workspace_id == doc.workspace_id, Document.filename == doc.filename, Document.status == "superseded"):
        acl = narrow(old.acl, doc.acl)
        if acl != list(old.acl):
            old.acl = acl
            if old.meta.get("history"):
                vectorstore.set_acl(old.id, acl)


def _units(db: Session, doc_id: int) -> list[str]:
    """A version as a list of sentences and lines, in order. Parent chunks when the document has them (they do not
    overlap); a sentence repeated by chunk overlap is kept once."""
    q = db.query(Chunk).filter(Chunk.doc_id == doc_id, Chunk.kind != "image")
    rows = q.filter(Chunk.kind == "parent").order_by(Chunk.idx.desc()).all() or q.order_by(Chunk.idx).all()
    out, seen = [], set()
    for c in rows:
        for s in re.split(r"(?<=[.!?])\s+|\n+", c.text):
            s = " ".join(s.split())
            if len(s) > 3 and s not in seen:
                seen.add(s)
                out.append(s)
    return out[:5000]  # shortcut: the first 5,000 sentences of a version; compare section by section for longer documents


PAIR_LIMIT = 2500  # 50 changed sentences against 50
MAX_SENTENCE = 600  # characters of a sentence that are compared
_VALUE = re.compile(r"\d[\d,.:/-]*\d%?|\d%?")


def diff(a: list[str], b: list[str]) -> dict:
    """Sentences added, removed, and changed (the same sentence with different words or figures), in document order."""
    added, removed, changed = [], [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        olds, news = a[i1:i2], b[j1:j2]
        # shortcut: a rewritten stretch larger than PAIR_LIMIT sentence pairs is reported as removed and added, not paired
        # up sentence by sentence; pairing costs a string comparison per pair, and a document can be built to make that hours
        for o in list(olds) if len(olds) * len(news) <= PAIR_LIMIT else []:
            m = difflib.SequenceMatcher(None, None, o[:MAX_SENTENCE])
            near = []
            for n in news:
                m.set_seq1(n[:MAX_SENTENCE])
                if m.real_quick_ratio() >= 0.6 and m.quick_ratio() >= 0.6:
                    near.append((m.ratio(), n))
            score, best = max(near, key=lambda x: x[0], default=(0, None))
            if score >= 0.6:
                was, now_ = _VALUE.findall(o), _VALUE.findall(best)
                changed.append({"before": o, "after": best, "values_before": [v for v in was if v not in now_], "values_after": [v for v in now_ if v not in was]})
                olds.remove(o)
                news.remove(best)
        removed += olds
        added += news
    return {"added": added, "removed": removed, "changed": changed, "unchanged": len(b) - len(added) - len(changed)}


def summary(db: Session, old: Document, new: Document) -> dict:
    d = diff(_units(db, old.id), _units(db, new.id))
    return {"from": old.id, "from_version": old.version, "added": len(d["added"]), "removed": len(d["removed"]), "changed": len(d["changed"])}


def _versions(db: Session, ctx: Ctx, doc: Document) -> list[Document]:
    return [d for d in db.query(Document).filter(Document.workspace_id == doc.workspace_id, Document.filename == doc.filename,
                                                 Document.status.in_(("ready", "superseded"))).order_by(Document.version.desc(), Document.id.desc())
            if rag.can_read(ctx, d)]


@router.get("/documents/{doc_id}/versions")
def versions(doc_id: int, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    from .api import get_doc  # api imports ingest, which imports this module
    return [{"id": d.id, "version": d.version, "current": d.status == "ready", "created": d.created, "superseded_at": d.meta.get("superseded_at"),
             "searchable": d.status == "ready" or bool(d.meta.get("history")), "changes": d.meta.get("changes"), "size": d.size}
            for d in _versions(db, ctx, get_doc(db, ctx, doc_id))]


@router.get("/documents/{doc_id}/changes")
def changes(doc_id: int, against: int | None = None, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    """What this version says differently from an earlier one (the one before it unless `against` names another)."""
    from .api import get_doc
    new = get_doc(db, ctx, doc_id)
    older = [d for d in _versions(db, ctx, new) if d.version < new.version and (against is None or d.id == against)]
    if not older:
        raise HTTPException(404, "There is no earlier version to compare with")
    old = older[0]
    a, b = _units(db, old.id), _units(db, new.id)
    if not a or not b:
        raise HTTPException(409, "The text of that version is no longer kept")
    out = diff(a, b)
    return {"filename": new.filename, "from": {"id": old.id, "version": old.version, "created": old.created},
            "to": {"id": new.id, "version": new.version, "created": new.created},
            **{k: out[k][:300] for k in ("added", "removed", "changed")}, "unchanged": out["unchanged"],
            "counts": {k: len(out[k]) for k in ("added", "removed", "changed")}}


@router.get("/changes")
def feed(workspace_id: int | None = None, limit: int = 30, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    """Documents of a workspace that were replaced by a new version, newest first, with how much changed."""
    from .api import get_ws
    ws = get_ws(db, ctx, workspace_id)
    docs = db.query(Document).filter(Document.workspace_id == ws.id, Document.status == "ready", Document.version > 1).order_by(Document.created.desc()).limit(500)
    return [{"id": d.id, "filename": d.filename, "version": d.version, "created": d.created, "changes": d.meta.get("changes")}
            for d in docs if rag.can_read(ctx, d)][:max(1, min(limit, 100))]
