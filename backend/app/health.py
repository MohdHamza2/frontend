"""Knowledge health: what the knowledge base could not answer, where two documents disagree, what says it has expired, and
which past answers rest on text that has since changed. A report is worked out in the background and kept. Nothing is
changed by it, and every finding is a lead for a person to check, not a verdict."""
import difflib
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from . import providers, rag, temporal, trust, vectorstore, webhooks
from .config import settings
from .db import ChatSession, Chunk, Document, HealthReport, Message, Org, SessionLocal, Trace, User, Webhook, Workspace, get_db, now, only_one
from .security import Ctx, audit, signed_in_admin

log = logging.getLogger("health")
BEAT_S = 20  # a report being worked out says so this often
STALE_S = 90  # with no word for this long it is taken to have died with its process (a restart, a crash) and can be run again
MAX_RUN_S = 3600  # a report still "running" after this is hung, whatever its process says
router = APIRouter(prefix="/knowledge/health", tags=["knowledge health"])
EVENT = "knowledge.report"


# ------------------------------------------------------------------ questions nobody could answer
def gaps(db: Session, ws: Workspace, days: int = 30) -> list[dict]:
    """Refused questions of the last weeks, grouped when they ask the same thing. The most-asked group is the document
    most worth writing."""
    rows = [t for t in db.query(Trace).filter(Trace.org_id == ws.org_id, Trace.workspace_id == ws.id, Trace.abstained.is_(True), Trace.status == "ok",
                                              Trace.kind.in_(("chat", "research", "agent")), Trace.created >= now() - timedelta(days=days))
            .order_by(Trace.created.desc()).limit(400) if rag.classify(t.query) != "chitchat"]
    if not rows:
        return []
    vecs = np.array(providers.embed_dense([t.query for t in rows], query=True), dtype=float)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9
    groups: list[list[int]] = []
    for i in range(len(rows)):  # greedy: a question joins the first group whose first question it resembles
        for g in groups:
            if float(vecs[i] @ vecs[g[0]]) >= settings.health_same_question:
                g.append(i)
                break
        else:
            groups.append([i])
    out = [{"question": rows[g[0]].query[:300], "asked": len(g), "people": len({rows[i].user_id for i in g}), "last_asked": rows[g[0]].created.isoformat(),
            "also": list(dict.fromkeys(rows[i].query[:200] for i in g[1:] if rows[i].query != rows[g[0]].query))[:3]} for g in groups]
    return sorted(out, key=lambda x: (-x["asked"], -x["people"]))[:50]


# ------------------------------------------------------------------ documents that disagree
_NUM = re.compile(r"\d[\d,.:/-]*\d%?|\d%?")
_SENT = re.compile(r"(?<=[.!?])\s+|\n+")


def _statements(text: str) -> list[tuple[str, str, list[str]]]:
    """(sentence, the sentence with its figures masked, the figures) for sentences that state a figure in words."""
    out = []
    for s in _SENT.split(text):
        s = " ".join(s.split())
        vals = _NUM.findall(s)
        masked = _NUM.sub("#", s).lower()
        if vals and len(s) <= 400 and len(re.findall(r"[a-z]{3,}", masked)) >= 4:  # a number in a real sentence, not "Page 3 of 10" or a table row
            out.append((s, masked, vals))
            if len(out) == 40:  # per passage: sentences are compared pairwise
                break
    return out


def disagreements(a: str, b: str) -> list[dict]:
    """Sentences of two passages that say the same thing with different figures."""
    out = []
    for s1, m1, v1 in _statements(a):
        for s2, m2, v2 in _statements(b):
            if v1 != v2 and len(v1) == len(v2) and difflib.SequenceMatcher(None, m1, m2).ratio() >= 0.85:
                out.append({"a_text": s1, "b_text": s2, "a_values": [x for x in v1 if x not in v2], "b_values": [x for x in v2 if x not in v1]})
    return out


def conflicts(db: Session, ws: Workspace, deep: bool = False, usage: dict | None = None) -> tuple[list[dict], int]:
    """Pairs of passages in different documents that state the same thing with different figures. Each passage's nearest
    neighbours in other documents are compared sentence by sentence; with `deep`, the closest pairs that the sentence
    test did not settle are also put to the language model. Returns (findings, passages looked at, passages that state a figure)."""
    docs = {d.id: d for d in db.query(Document).filter_by(org_id=ws.org_id, workspace_id=ws.id, status="ready").order_by(Document.created.desc()).limit(settings.health_max_documents)}
    if len(docs) < 2:
        return [], 0, 0, (0, None, 0, 0)
    model = settings.nli_model  # with an entailment model every passage is compared, those that state a figure first
    rows = db.query(Chunk).filter(Chunk.doc_id.in_(docs), Chunk.kind.in_(("text", "table")), Chunk.suspicious.is_(False)).limit(20000).all()
    chunks = {c.id: c for c in sorted(rows, key=lambda c: not _NUM.search(trust.unmarked(c.text))) if model or _NUM.search(trust.unmarked(c.text))}
    flt = vectorstore.build_filter(ws.org_id, ws.id, None, list(docs))
    found, seen, unsettled, looked = [], set(), [], 0
    t0 = time.monotonic()
    for c in list(chunks.values())[:settings.health_max_passages]:
        if time.monotonic() - t0 > settings.health_budget_s:  # the report says how far it got
            break
        looked += 1
        for h in vectorstore.neighbours(c.id, flt, 6):
            o = chunks.get(h["chunk_id"])
            pair = tuple(sorted((c.id, h["chunk_id"])))
            if not o or pair in seen or docs[o.doc_id].filename == docs[c.doc_id].filename or h["score"] < settings.health_same_topic:
                continue
            seen.add(pair)
            hits = disagreements(trust.unmarked(c.text), trust.unmarked(o.text))  # a time mark is a figure, but not one two recordings can disagree about
            for d in hits[:3]:
                key = (d["a_text"], d["b_text"])
                if key not in seen and key[::-1] not in seen:
                    seen.add(key)
                    found.append({**d, "how": "same sentence, different figures", "similarity": round(h["score"], 3),
                                  "a": {"doc_id": c.doc_id, "filename": docs[c.doc_id].filename, "page": c.page},
                                  "b": {"doc_id": o.doc_id, "filename": docs[o.doc_id].filename, "page": o.page}})
            if not hits:
                unsettled.append((h["score"], c, o))
    # The sentence test above is cheap and has now seen every passage. What time is left goes to the entailment model, most
    # similar pairs first. Reading as it went, the model used the whole budget on the first 2% of a 5,000-document workspace.
    on_topic, read, rest, likely, asked = len(unsettled) if model else None, 0, [], [], 0
    llm = rag.ws_config(ws).get("llm_model") or ""
    # On a real corpus the entailment model is not enough however sure it is: separate studies on one topic scored 0.98
    # and more. So it only proposes, and the language model has to agree before a pair is reported. Those questions are
    # not counted as queries and have their own limit: so many per workspace and hour, however many reports are started.
    reader = settings.health_confirm_floor > 0
    lately = db.query(HealthReport).filter(HealthReport.workspace_id == ws.id, HealthReport.created > now() - timedelta(hours=1)).all()
    allowance = settings.health_confirm_pairs - sum(int((r.data or {}).get("scanned", {}).get("pairs_asked") or 0) for r in lately)
    reading_s = settings.health_budget_s * (0.6 if reader else 1)  # the rest of the budget is for the language model's answers
    order = sorted(unsettled, key=lambda x: -x[0]) if model else []
    for n, (score, c, o) in enumerate(order):
        if time.monotonic() - t0 > reading_s:
            rest += order[n:]
            break
        try:
            k = trust.contradiction(trust.unmarked(c.text), trust.unmarked(o.text), model)
        except Exception as e:  # a model that cannot load: the sentence test and the deep pass still stand
            log.warning("entailment check skipped: %s: %s", type(e).__name__, e)
            rest += order[n:]
            break
        read += 1
        if k["score"] >= (settings.health_confirm_floor if reader else settings.health_contradiction):
            likely.append((score, c, o, k))
        else:
            rest.append((score, c, o))
    for score, c, o, k in sorted(likely, key=lambda x: -x[3]["score"]):  # the surest first, while the allowance lasts
        if reader:
            said = None
            if asked < allowance and time.monotonic() - t0 <= settings.health_budget_s:
                asked += 1
                said = trust.confirm(k["a_text"], k["b_text"], llm, usage)
                if said is None:
                    allowance = 0  # the model cannot be reached: no more questions in this report
            if not said:
                rest.append((score, c, o))
                continue
        found.append({"a_text": k["a_text"][:400], "b_text": k["b_text"][:400], "a_values": [], "b_values": [],
                      "how": "read by the entailment model, confirmed by the language model" if reader else "read by the entailment model",
                      "score": k["score"], "similarity": round(score, 3),
                      "a": {"doc_id": c.doc_id, "filename": docs[c.doc_id].filename, "page": c.page},
                      "b": {"doc_id": o.doc_id, "filename": docs[o.doc_id].filename, "page": o.page}})
    rest.sort(key=lambda x: -x[0])
    if model:
        unsettled = rest
    if deep:
        from .agent import find_conflicts  # agent imports the tools; only a deep scan needs it
        model = rag.ws_config(ws).get("llm_model") or ""
        for score, c, o in sorted(unsettled, key=lambda x: -x[0])[:settings.health_deep_pairs]:
            pool = [{"filename": docs[x.doc_id].filename, "page": x.page, "text": x.text, "context": x.text, "doc_id": x.doc_id} for x in (c, o)]
            for k in find_conflicts(pool, model, usage):
                if {k.get("a"), k.get("b")} == {1, 2}:
                    first = c if k["a"] == 1 else o
                    second = o if first is c else c
                    found.append({"a_text": k["a_value"], "b_text": k["b_value"], "a_values": [], "b_values": [], "topic": k.get("topic", ""),
                                  "how": "read by the language model", "similarity": round(score, 3),
                                  "a": {"doc_id": first.doc_id, "filename": docs[first.doc_id].filename, "page": first.page},
                                  "b": {"doc_id": second.doc_id, "filename": docs[second.doc_id].filename, "page": second.page}})
    return found[:200], looked, len(chunks), (read, on_topic, asked, len(likely))


# ------------------------------------------------------------------ text that says it has expired
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE = r"(\d{4}-\d{2}-\d{2}|\d{1,2}(?:st|nd|rd|th)? [A-Z][a-z]{2,8},? \d{4}|[A-Z][a-z]{2,8} \d{1,2}(?:st|nd|rd|th)?,? \d{4})"
_EXPIRY = re.compile(r"(?i:\b(valid (?:until|through|till)|expir(?:es|y|ation)(?: date)?(?: on)?|effective until|ends on|review (?:by|before|date)|superseded on|no longer valid after))\s{0,5}[:\-]?\s{0,5}" + _DATE)


def _date(s: str) -> datetime | None:
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        day, month, year = None, None, int(s[-4:])
        for tok in re.findall(r"[A-Za-z]+|\d+", s[:-4]):
            if tok[:3].lower() in _MONTHS:
                month = _MONTHS[tok[:3].lower()]
            elif tok.isdigit():
                day = int(tok)
        return datetime(year, month, day, tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def expired(db: Session, ws: Workspace) -> list[dict]:
    docs = {d.id: d for d in db.query(Document).filter_by(org_id=ws.org_id, workspace_id=ws.id, status="ready")}
    words = ("%valid until%", "%valid through%", "%expir%", "%effective until%", "%review by%", "%review date%", "%review before%", "%ends on%", "%superseded on%", "%no longer valid%")
    out, today = [], now()
    for c in db.query(Chunk).filter(Chunk.doc_id.in_(docs), Chunk.kind != "parent", or_(*[Chunk.text.ilike(w) for w in words])).limit(5000):
        for m in _EXPIRY.finditer(c.text):
            when = _date(m.group(2))
            if when and when < today:
                out.append({"doc_id": c.doc_id, "filename": docs[c.doc_id].filename, "page": c.page, "says": " ".join(m.group(0).split())[:120], "date": when.date().isoformat()})
    best: dict[int, dict] = {}
    for e in out:  # one line per document: its most recent passed date
        if e["doc_id"] not in best or e["date"] > best[e["doc_id"]]["date"]:
            best[e["doc_id"]] = e
    return sorted(best.values(), key=lambda e: e["date"])[:200]


# ------------------------------------------------------------------ answers whose sources have changed since
def outdated_answers(db: Session, ws: Workspace, days: int = 90) -> list[dict]:
    """Answers given in conversations that quoted a passage which the current version of the document no longer contains,
    or a document that was deleted. Each names the sentences that are gone."""
    rows = db.query(Message, ChatSession).join(ChatSession, Message.session_id == ChatSession.id).filter(
        ChatSession.org_id == ws.org_id, ChatSession.workspace_id == ws.id, Message.role == "assistant", Message.created >= now() - timedelta(days=days)
    ).order_by(Message.id.desc()).limit(2000).all()
    cited = {s.get("doc_id") for m, _ in rows for s in (m.meta.get("sources") or [])}
    docs = {d.id: d for d in db.query(Document).filter(Document.id.in_(cited))} if cited else {}
    current: dict[str, set[str] | None] = {}  # filename -> the sentences of its current version (None: there is none)

    def now_says(name: str):
        if name not in current:
            cur = db.query(Document).filter_by(workspace_id=ws.id, filename=name, status="ready").first()
            current[name] = set(temporal._units(db, cur.id)) if cur else None
        return current[name]

    people = {u.id: u.email for u in db.query(User).filter_by(org_id=ws.org_id)}
    out = []
    for m, s in rows:
        gone, deleted = [], []
        for src in m.meta.get("sources") or []:
            d = docs.get(src.get("doc_id"))
            if d is None:
                deleted.append(src.get("filename", ""))
            elif d.status == "superseded":
                has = now_says(d.filename)
                missing = [x for x in (" ".join(p.split()) for p in _SENT.split(src.get("text", ""))) if len(x) > 3 and (has is None or x not in has)]
                if missing:
                    gone.append({"filename": d.filename, "version": d.version, "no_longer_says": missing[:3]})
        if gone or deleted:
            q = db.query(Message).filter(Message.session_id == s.id, Message.role == "user", Message.id < m.id).order_by(Message.id.desc()).first()
            out.append({"session_id": s.id, "asked_by": people.get(s.user_id, ""), "question": (q.content if q else "")[:300], "answered": m.created.isoformat(),
                        "changed": gone, "deleted": sorted(set(deleted))})
            if len(out) >= 100:
                break
    return out


def duplicates(db: Session, ws: Workspace) -> list[dict]:
    seen: dict[str, list[Document]] = {}
    for d in db.query(Document).filter_by(org_id=ws.org_id, workspace_id=ws.id, status="ready"):
        seen.setdefault(d.sha256, []).append(d)
    return [{"files": [{"id": d.id, "filename": d.filename} for d in ds]} for ds in seen.values() if len(ds) > 1][:100]


# ------------------------------------------------------------------ the report
def build(db: Session, ws: Workspace, deep: bool = False) -> dict:
    t0, usage = time.perf_counter(), {}
    found, looked, with_figures, (read, on_topic, asked, likely) = conflicts(db, ws, deep, usage)
    data = {"gaps": gaps(db, ws), "conflicts": found, "expired": expired(db, ws), "outdated_answers": outdated_answers(db, ws), "duplicates": duplicates(db, ws),
            "scanned": {"documents": db.query(Document).filter_by(workspace_id=ws.id, status="ready").count(), "passages_compared": looked, "passages_with_figures": min(with_figures, settings.health_max_passages), "deep": deep,
                        "pairs_read": read, "pairs_on_topic": on_topic, "pairs_likely": likely, "pairs_asked": asked}}  # by the entailment model; None when it is off
    data["summary"] = {k: len(data[k]) for k in ("gaps", "conflicts", "expired", "outdated_answers", "duplicates")}
    data["took_ms"] = round((time.perf_counter() - t0) * 1000)
    return data


def _alive(rep: HealthReport) -> bool:
    last = (rep.data or {}).get("beat")
    return now() - (datetime.fromisoformat(last) if last else temporal.utc(rep.created)) < timedelta(seconds=STALE_S)


def _reap(db: Session, workspace_id: int | None = None, model=HealthReport):
    """Reports marked as running that nobody is working out any more: their process was restarted or died. `model` is any
    table that keeps its status, its error and a beat in `data` the same way (a grid does)."""
    q = db.query(model).filter(model.status == "running")
    for rep in q.filter(model.workspace_id == workspace_id) if workspace_id else q:
        if not _alive(rep):
            rep.status, rep.error = "failed", "Interrupted when the server restarted. Run it again."
    db.commit()


def _beat(report_id: int, done: threading.Event):
    t0 = time.monotonic()
    # a beat says the process is alive, not that the report is getting anywhere: after MAX_RUN_S it stops, and the report is reaped
    while not done.wait(BEAT_S) and time.monotonic() - t0 < MAX_RUN_S:
        try:
            with SessionLocal() as db:
                rep = db.get(HealthReport, report_id)
                if not rep or rep.status != "running":
                    return
                # one guarded statement: a report that finished between the read above and this write keeps its result
                wrote = db.execute(update(HealthReport).where(HealthReport.id == report_id, HealthReport.status == "running")
                                   .values(data={**(rep.data or {}), "beat": now().isoformat()})).rowcount
                db.commit()
                if not wrote:
                    return
        except Exception as e:  # a missed beat is not worth losing the report for
            log.warning("health report %s: beat not written: %s", report_id, e)


def run(report_id: int, deep: bool = False):
    """In a background thread, or inline from the schedule."""
    done = threading.Event()
    threading.Thread(target=_beat, args=(report_id, done), daemon=True, name=f"health-beat-{report_id}").start()
    try:
        _run(report_id, deep)
    finally:
        done.set()


def _run(report_id: int, deep: bool):
    with SessionLocal() as db:
        rep = db.get(HealthReport, report_id)
        try:
            rep.data, rep.status = build(db, db.get(Workspace, rep.workspace_id), deep), "done"
        except Exception as e:  # the row must not stay "running" for ever
            log.exception("knowledge health report %s failed", report_id)
            db.rollback()
            rep = db.get(HealthReport, report_id)
            if rep:
                rep.status, rep.error = "failed", str(e)[:500]
        try:
            db.commit()
        except StaleDataError:  # deleting a document removes its workspace's reports, this one included: nothing to keep
            db.rollback()
            log.info("knowledge health report %s was removed while it was being worked out", report_id)
            return
        if not rep:
            return
        old = [r.id for r in db.query(HealthReport.id).filter_by(workspace_id=rep.workspace_id).order_by(HealthReport.id.desc()).offset(20)]
        if old:
            db.query(HealthReport).filter(HealthReport.id.in_(old)).delete(synchronize_session=False)
            db.commit()


_scheduling = threading.Lock()


def scheduled():
    """A report per workspace for organizations that asked to be told (a webhook on knowledge.report), at most every
    health_report_hours. Nobody listening means no work. Housekeeping starts it on its own thread: a long report must
    not hold up retention or the clean-up of interrupted runs."""
    if not _scheduling.acquire(blocking=False):
        return
    try:
        _scheduled()
    finally:
        _scheduling.release()


def _scheduled():
    with only_one(741102) as mine:
        if not mine:
            return
        with SessionLocal() as db:
            _reap(db)
            orgs = {h.org_id for h in db.query(Webhook).filter_by(enabled=True) if EVENT in (h.events or [])}
            for ws in db.query(Workspace).filter(Workspace.org_id.in_(orgs)) if orgs else []:
                last = db.query(HealthReport).filter(HealthReport.workspace_id == ws.id, HealthReport.status != "failed").order_by(HealthReport.id.desc()).first()
                if last and temporal.utc(last.created) > now() - timedelta(hours=settings.health_report_hours):
                    continue
                rep = HealthReport(org_id=ws.org_id, workspace_id=ws.id, status="running")
                db.add(rep)
                db.commit()
                run(rep.id)
                db.refresh(rep)
                if rep.status == "done":
                    webhooks.emit(db, ws.org_id, EVENT, {"workspace_id": ws.id, "workspace": ws.name, "report_id": rep.id, "summary": rep.data["summary"]})
                    db.commit()


def _out(rep: HealthReport | None) -> dict | None:
    return rep and {"id": rep.id, "status": rep.status, "error": rep.error, "created": rep.created, "data": rep.data if rep.status == "done" else None}


@router.get("")
def latest(workspace_id: int | None = None, ctx: Ctx = Depends(signed_in_admin), db: Session = Depends(get_db)):
    from .api import get_ws  # api imports ingest, which starts this module's schedule
    ws = get_ws(db, ctx, workspace_id)
    _reap(db, ws.id)  # so the page says "interrupted" within STALE_S of a restart, not "being worked out"
    reps = db.query(HealthReport).filter_by(org_id=ctx.user.org_id, workspace_id=ws.id).order_by(HealthReport.id.desc()).limit(10).all()
    done = [r for r in reps if r.status == "done"]
    return {"workspace": ws.name, "latest": _out(reps[0]) if reps else None, "last_done": _out(done[0]) if done else None,
            "history": [{"id": r.id, "created": r.created, "summary": r.data.get("summary")} for r in done]}


@router.post("")
def start(request: Request, workspace_id: int | None = None, deep: bool = False, ctx: Ctx = Depends(signed_in_admin), db: Session = Depends(get_db)):
    """Start a report. `deep` also puts the closest unsettled passage pairs to the language model (slower)."""
    from .api import get_ws
    ws = get_ws(db, ctx, workspace_id)
    _reap(db, ws.id)
    if db.query(HealthReport).filter_by(workspace_id=ws.id, status="running").count():
        raise HTTPException(409, "A report for this workspace is already being worked out")
    if deep:
        from .security import check_query_quota
        check_query_quota(db, db.get(Org, ctx.user.org_id), settings.health_deep_pairs)  # each pair is one model call
        recent = db.query(HealthReport).filter(HealthReport.workspace_id == ws.id, HealthReport.created > now() - timedelta(hours=1)).all()
        if any((r.data or {}).get("scanned", {}).get("deep") for r in recent):  # the model calls are not counted as queries: this is their limit
            raise HTTPException(429, "A report that asks the language model can be made once an hour per workspace")
    rep = HealthReport(org_id=ctx.user.org_id, workspace_id=ws.id, status="running", data={"scanned": {"deep": deep}})
    db.add(rep)
    db.commit()
    audit(db, ctx, "workspace.health_report", ws.name, request, report_id=rep.id, deep=deep)
    threading.Thread(target=run, args=(rep.id, deep), daemon=True, name=f"health-{rep.id}").start()
    return _out(rep)
