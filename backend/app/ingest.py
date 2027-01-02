"""Asynchronous ingestion: stored file -> parse -> chunk -> embed -> index.

Jobs live in the database, which is also the queue: a worker claims a job by writing its name and a lease on the row,
renews the lease while it works, and a job whose lease ran out (its worker died) is claimed by another. Workers are threads
of the API process (WORKERS_INLINE, the default) or separate `python -m app.worker` processes, on any number of machines
that share the database, the vector store and the file directory. Failures are retried with backoff. Point ids are derived
from (doc, chunk index), so a job that runs twice overwrites instead of duplicating.
"""
import logging
import os
import random
import socket
import sqlite3
import re
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from . import providers, telemetry, temporal, vectorstore, sensitive
from .chunking import chunk
from .config import DEFAULT_RETRIEVAL, settings
from .db import (ChatSession, Chunk, Connector, Document, EvalDataset, EvalRun, Feedback, Grid, Job, Message, Org, SessionLocal, Trace, Triple, Watch, Workspace,
                 HealthReport, now, only_one)
from .parsing import VISUAL_ONLY, parse
from .security import looks_like_injection

log = logging.getLogger("ingest")
WORKER = f"{socket.gethostname()}-{os.getpid()}"  # a restarted container keeps this name, which is how it finds what it left behind
_wake, _mine, _start_lock, _started = threading.Event(), {}, threading.Lock(), []  # _mine: job id -> when this process took it


class Superseded(Exception):
    """Another worker holds the job now (this one stalled past its lease): stop without touching the job."""
NS = uuid.UUID("6f1d2c3e-8a4b-4c5d-9e6f-7a8b9c0d1e2f")


def _fernet():
    if not settings.storage_encryption_key:
        return None
    from cryptography.fernet import Fernet
    return Fernet(settings.storage_encryption_key.encode())


def store_file(doc: Document, data: bytes):
    p = settings.data / "files" / str(doc.org_id) / f"{doc.id}.{doc.ext}"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = _fernet()
    p.write_bytes(f.encrypt(data) if f else data)
    doc.path = str(p)


def load_file(doc: Document) -> bytes:
    data, f = Path(doc.path).read_bytes(), _fernet()
    return f.decrypt(data) if f else data


def tables_path(doc_id: int) -> Path:
    p = settings.data / "tables"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{doc_id}.db"


def _ident(s: str, fallback: str) -> str:
    s = re.sub(r"\W+", "_", str(s or "")).strip("_").lower()
    return (("c_" + s) if s[:1].isdigit() else s) or fallback


def _num(v):
    if isinstance(v, (int, float)) or v is None:
        return v
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return str(v)


def _store_tables(doc: Document, elements) -> list[dict]:
    """Load CSV/XLSX/DOCX/PPTX tables into a per-document SQLite file for the read-only SQL tool."""
    tabs = [e for e in elements if e.kind == "table" and e.rows and len(e.rows) > 1]
    path = tables_path(doc.id)
    path.unlink(missing_ok=True)
    if not tabs:
        return []
    con, schema = sqlite3.connect(path), []
    for n, e in enumerate(tabs, 1):
        cols, seen = [], set()
        for i, h in enumerate(e.rows[0]):
            c = _ident(h, f"col{i + 1}")
            while c in seen:
                c += "_"
            seen.add(c)
            cols.append(c)
        name = _ident(e.name or e.section, "table") + f"_{n}"
        con.execute('CREATE TABLE "%s" (%s)' % (name, ", ".join('"%s"' % c for c in cols)))
        rows = [[_num(v) for v in (list(r) + [None] * len(cols))[:len(cols)]] for r in e.rows[1:]]
        con.executemany(f'INSERT INTO "{name}" VALUES ({",".join("?" * len(cols))})', rows)  # nosec B608: name comes from _ident (letters, digits and _ only); values are bound
        schema.append({"name": name, "columns": cols, "rows": len(rows)})
    con.commit()
    con.close()
    return schema


def drop_index(db: Session, doc_id: int):
    vectorstore.delete_doc(doc_id)
    db.query(Chunk).filter_by(doc_id=doc_id).delete()
    db.query(Triple).filter_by(doc_id=doc_id).delete()
    tables_path(doc_id).unlink(missing_ok=True)


GONE = "[source document deleted]"


def _section(s: str) -> str:
    """A heading is shown to the model next to every passage under it, so one that reads like an instruction is dropped."""
    return "" if looks_like_injection(s) else s[:300]


def _redact_quotes(db: Session, doc: Document):
    """Chat history keeps the passages an answer cited. Once the document is deleted those verbatim quotes go too."""
    # shortcut: scans the workspace's assistant messages in Python; index (doc_id -> message) if deletions become frequent
    q = db.query(Message).join(ChatSession, ChatSession.id == Message.session_id).filter(ChatSession.workspace_id == doc.workspace_id, Message.role == "assistant")
    for m in q:
        srcs = (m.meta or {}).get("sources") or []
        if any(s.get("doc_id") == doc.id for s in srcs):
            gone = {i for i, s in enumerate(srcs, 1) if s.get("doc_id") == doc.id}
            m.meta = {**m.meta, "sources": [{**s, "text": GONE} if s.get("doc_id") == doc.id else s for s in srcs],
                      "steps": [{**s, "output": GONE} for s in m.meta.get("steps") or []],  # tool output quotes what was retrieved
                      # a reported disagreement quotes both sides: it goes when either side's document does
                      **({"conflicts": [c for c in m.meta["conflicts"] if c.get("a") not in gone and c.get("b") not in gone]} if m.meta.get("conflicts") else {})}


def _forget(db: Session, doc: Document):
    """Grids and standing questions keep answers taken from documents. The row of a deleted document leaves every grid,
    and a standing question whose answer was read from it, cited or not, loses that answer and is asked afresh at its
    next turn. The rows are locked first: a grid or a check that is writing at this moment finishes before they are read,
    and one that writes afterwards finds the document gone."""
    for g in db.query(Grid).filter_by(workspace_id=doc.workspace_id).order_by(Grid.id).with_for_update().populate_existing():
        if doc.id in (g.doc_ids or []):
            g.doc_ids = [i for i in g.doc_ids if i != doc.id]
            g.data = {**(g.data or {}), "cells": {k: v for k, v in ((g.data or {}).get("cells") or {}).items() if k != str(doc.id)}}
    other = lambda xs: [x for x in xs or [] if x.get("doc_id") != doc.id]  # noqa: E731
    for w in db.query(Watch).filter_by(workspace_id=doc.workspace_id).order_by(Watch.id).with_for_update().populate_existing():
        d = w.data or {}
        hit = doc.id in (d.get("read") or []) or any(s.get("doc_id") == doc.id for s in d.get("sources") or [])
        changes = [{**c, "before": GONE, "after": GONE, "docs": [i for i in c["docs"] if i != doc.id], "added": other(c.get("added")), "removed": other(c.get("removed"))}
                   if doc.id in (c.get("docs") or []) else c for c in d.get("changes") or []]
        if hit:
            w.answer, w.fingerprint, d = GONE, "", {**d, "sources": [], "read": [], "cited": "", "figures": []}
        if hit or changes != (d.get("changes") or []):
            w.data = {**d, "changes": changes}


def _tell(db: Session, doc: Document, event: str):
    """Queue the event for the organization's webhooks; it is committed together with what it reports."""
    from . import webhooks  # imports the API module, which imports this one
    webhooks.emit(db, doc.org_id, event, {"document_id": doc.id, "filename": doc.filename, "workspace_id": doc.workspace_id, "version": doc.version,
                                          "status": doc.status, "pages": doc.pages, "chunks": doc.n_chunks, **({"error": doc.error} if doc.error else {})})


def prune_jobs(db: Session, days: int = 30) -> int:
    """Finished jobs are history. A document keeps its newest one, which is where its pages read the outcome from; the
    older ones go after a month."""
    newer = aliased(Job)
    n = db.query(Job).filter(Job.status.in_(["done", "failed"]), Job.created < now() - timedelta(days=days),
                             exists().where(newer.doc_id == Job.doc_id, newer.created > Job.created)).delete(synchronize_session=False)
    db.commit()
    return n


def purge_document(db: Session, doc: Document):
    """Complete deletion: vectors, chunks, graph triples, structured tables, jobs, quoted passages in chat history, stored original, row."""
    drop_index(db, doc.id)
    _redact_quotes(db, doc)
    _forget(db, doc)
    db.query(HealthReport).filter_by(workspace_id=doc.workspace_id).delete()  # its reports quote sentences of its documents; the next one is made without this one
    _tell(db, doc, "document.deleted")
    db.query(Job).filter_by(doc_id=doc.id).delete()
    if doc.path:
        Path(doc.path).unlink(missing_ok=True)
    db.delete(doc)
    db.commit()


def purge_workspace(db: Session, ws: Workspace):
    """Everything that belongs to a workspace: documents, conversations, evaluation data and traces."""
    for doc in db.query(Document).filter_by(workspace_id=ws.id).all():
        purge_document(db, doc)
    db.query(Connector).filter_by(workspace_id=ws.id).delete()
    db.query(Grid).filter_by(workspace_id=ws.id).delete()
    db.query(Watch).filter_by(workspace_id=ws.id).delete()
    sids = [s.id for s in db.query(ChatSession.id).filter_by(workspace_id=ws.id)]
    tids = [t.id for t in db.query(Trace.id).filter_by(workspace_id=ws.id)]
    dids = [d.id for d in db.query(EvalDataset.id).filter_by(workspace_id=ws.id)]
    for model, col, ids in ((Message, Message.session_id, sids), (ChatSession, ChatSession.id, sids), (Feedback, Feedback.trace_id, tids),
                            (Trace, Trace.id, tids), (EvalRun, EvalRun.dataset_id, dids), (EvalDataset, EvalDataset.id, dids)):
        if ids:
            db.query(model).filter(col.in_(ids)).delete(synchronize_session=False)
    db.delete(ws)
    db.commit()


def _progress(db: Session, job: Job, stage: str, pct: float):
    job.stage, job.progress = stage, pct
    if time.monotonic() - getattr(job, "_shown", 0) > 1:  # progress is for the UI; a commit per step was a fifth of a small document's indexing time
        db.commit()
        job._shown = time.monotonic()
        if job.locked_by and db.scalar(select(Job.locked_by).where(Job.id == job.id)) != job.locked_by:
            raise Superseded(job.id)


def _ingest(db: Session, job: Job, doc: Document):
    ws = db.get(Workspace, doc.workspace_id)
    cfg = {**DEFAULT_RETRIEVAL, **(ws.settings or {}), **(doc.meta.get("chunking") or {})}
    _progress(db, job, "Parsing document", 0.05)
    parsed = parse(load_file(doc), doc.ext)
    _progress(db, job, "Chunking", 0.25)
    parents, kids = chunk(parsed.elements, cfg["chunk_strategy"], int(cfg["chunk_size"]), int(cfg["chunk_overlap"]), bool(cfg["parent_child"]))
    if not kids:
        raise ValueError("Document produced no chunks")
    drop_index(db, doc.id)  # idempotent re-run / re-index
    pids = [str(uuid.uuid5(NS, f"{doc.id}:p{i}")) for i in range(len(parents))]
    db.add_all(Chunk(id=pids[i], doc_id=doc.id, idx=-1 - i, page=p.page, section=_section(p.section), kind="parent", text=p.text) for i, p in enumerate(parents))
    rows, flagged = [], 0
    for i, k in enumerate(kids):
        bad = looks_like_injection(k.text)
        flagged += bad
        rows.append(Chunk(id=str(uuid.uuid5(NS, f"{doc.id}:{i}")), doc_id=doc.id, idx=i, page=k.page, section=_section(k.section), kind=k.kind,
                          text=k.text, parent_id=pids[k.parent] if k.parent is not None else None, suspicious=bad))
    db.add_all(rows)
    db.commit()
    B, written = 32, []
    for s in range(0, len(rows), B):
        batch = [c for c in rows[s:s + B] if c.text != VISUAL_ONLY]  # a picture without words has nothing for the text index
        if not batch:
            continue
        # contextual header: embedding and BM25 both see which document / section the chunk came from
        texts = [f"{doc.filename} | {c.section}\n{c.text}" if c.section else f"{doc.filename}\n{c.text}" for c in batch]
        dense, sparse = providers.embed_dense(texts), providers.embed_sparse(texts)
        db.refresh(doc, ["acl"])  # permissions may have changed while this job was running
        written.append(list(doc.acl))
        vectorstore.upsert([{"id": c.id, "dense": d, "sparse": sp, "payload": {
            "chunk_id": c.id, "org_id": str(doc.org_id), "workspace_id": doc.workspace_id, "doc_id": doc.id, "filename": doc.filename,
            "page": c.page, "kind": c.kind, "acl": doc.acl, "suspicious": c.suspicious}} for c, d, sp in zip(batch, dense, sparse)])
        _progress(db, job, f"Embedding and indexing ({min(s + B, len(rows))}/{len(rows)} chunks)", 0.3 + 0.65 * min(s + B, len(rows)) / len(rows))
    pics = [(rows[i], k.image) for i, k in enumerate(kids) if k.image]
    for s in range(0, len(pics), 16):
        part = pics[s:s + 16]
        vecs = providers.embed_images([img for _, img in part])
        db.refresh(doc, ["acl"])
        written.append(list(doc.acl))
        vectorstore.upsert_images([{"id": c.id, "vector": v, "payload": {
            "chunk_id": c.id, "org_id": str(doc.org_id), "workspace_id": doc.workspace_id, "doc_id": doc.id, "filename": doc.filename,
            "page": c.page, "kind": c.kind, "acl": doc.acl, "suspicious": c.suspicious}} for (c, _), v in zip(part, vecs)])
        _progress(db, job, f"Indexing pictures ({min(s + 16, len(pics))}/{len(pics)})", 0.96)
    kinds: dict[str, int] = {}
    for k in kids:
        kinds[k.kind] = kinds.get(k.kind, 0) + 1
    doc.meta = {**doc.meta, **parsed.media, "parser": parsed.parser, "warnings": parsed.warnings, "kinds": kinds, "suspicious_chunks": flagged, "pictures": len(pics),
                **sensitive.scan_chunks(kids),  # counts and pages only, never the values
                "tables": _store_tables(doc, parsed.elements),
                "chunking": {"chunk_strategy": cfg["chunk_strategy"], "chunk_size": cfg["chunk_size"], "chunk_overlap": cfg["chunk_overlap"], "parent_child": cfg["parent_child"]}}
    db.refresh(doc, ["acl"])
    if any(acl != doc.acl for acl in written):
        vectorstore.set_acl(doc.id, doc.acl)  # earlier batches carry an ACL that was changed since
    doc.pages, doc.n_chunks, doc.status, doc.error = parsed.pages, len(rows), "ready", ""
    _tell(db, doc, "document.indexed")  # in the commit that makes the document ready: the event exists exactly when the document does
    # a new version replaces older ones only after it indexed successfully
    for old in db.query(Document).filter(Document.workspace_id == doc.workspace_id, Document.filename == doc.filename,
                                         Document.id != doc.id, Document.status == "ready"):
        doc.meta = {**doc.meta, "changes": temporal.summary(db, old, doc)}
        if settings.history_versions > 0:  # the old version stays answerable "as of" a date; the graph and the SQL tables describe the current one
            db.query(Triple).filter_by(doc_id=old.id).delete()
            tables_path(old.id).unlink(missing_ok=True)
            old.acl = temporal.narrow(old.acl, doc.acl)
            vectorstore.retire(old.id, old.acl)
            old.meta = {**old.meta, "superseded_at": temporal.utc(doc.created).isoformat(), "history": True}  # from the moment the newer one arrived
        else:
            drop_index(db, old.id)
        old.status = "superseded"
    kept = db.query(Document).filter(Document.workspace_id == doc.workspace_id, Document.filename == doc.filename, Document.status == "superseded").order_by(Document.version.desc(), Document.id.desc()).all()
    for old in [d for d in kept if d.meta.get("history")][max(settings.history_versions, 0):]:
        drop_index(db, old.id)
        old.meta = {**old.meta, "history": False}
    db.commit()


def run_job(job_id: str):
    db, scope = SessionLocal(), None
    try:
        job = db.get(Job, job_id)
        doc = db.get(Document, job.doc_id) if job else None
        if not job or not doc or job.status == "done":
            return
        t0, scope = time.monotonic(), telemetry.active_span(f"job.{job.kind}", job.traceparent, job_id=job.id, doc_id=job.doc_id)
        scope.__enter__()
        while True:
            if job.attempts >= settings.ingest_max_attempts:
                # attempts is saved before each run, so a file that kills the process is not picked up again for ever
                job.status, job.stage, job.error = "failed", "Failed", job.error or f"Gave up after {job.attempts} attempts that did not finish"
                if job.kind == "ingest":
                    doc.status, doc.error = "failed", job.error
                    _tell(db, doc, "document.failed")
                db.commit()
                return
            job.status, job.attempts, job.error = "running", job.attempts + 1, ""
            if job.kind == "ingest":
                doc.status = "processing"
            db.commit()
            try:
                if job.kind == "graph":
                    from .graph import build_graph
                    build_graph(db, job, doc)
                else:
                    _ingest(db, job, doc)
                job.status, job.stage, job.progress = "done", "Completed", 1.0
                db.commit()
                return
            except Superseded:
                db.rollback()
                log.warning("job %s was taken over by another worker, stopping here", job_id)
                return
            except Exception as e:
                db.rollback()
                log.exception("job %s failed (attempt %s)", job_id, job.attempts)
                permanent = isinstance(e, ValueError) or job.attempts >= settings.ingest_max_attempts
                # a ValueError is a message for the uploader (unsupported or damaged file); anything else stays in the server log
                job.error = str(e)[:1000] if isinstance(e, ValueError) else f"Indexing failed ({type(e).__name__}). The details are in the server log for job {job.id}."
                if permanent:
                    job.status, job.stage = "failed", "Failed"
                    if job.kind == "ingest":
                        doc.status, doc.error = "failed", job.error
                        _tell(db, doc, "document.failed")
                    db.commit()
                    return
                job.stage = f"Retrying after error (attempt {job.attempts})"
                db.commit()
                time.sleep(2 ** job.attempts)
    finally:
        if scope:
            scope.__exit__(None, None, None)
            telemetry.JOBS.labels(job.kind, job.status).observe(time.monotonic() - t0)
        db.close()


def _free(t):
    return or_(Job.status == "queued", and_(Job.status == "running", or_(Job.locked_until.is_(None), Job.locked_until < t)))


def claim(db: Session, worker: str = WORKER) -> str | None:
    """Take a runnable job: queued, or running under a lease that ran out. The organization with the fewest jobs being
    worked on goes first and the oldest job within it, so one organization's thousand files do not hold up another's one.
    The conditional UPDATE decides the owner, on SQLite as on PostgreSQL; SKIP LOCKED only keeps PostgreSQL workers from
    queueing up behind the same row."""
    t = now()
    j, d = aliased(Job), aliased(Document)
    busy = (select(func.count()).select_from(j).join(d, d.id == j.doc_id)
            .where(d.org_id == Document.org_id, j.status == "running", j.locked_until >= t).correlate(Document).scalar_subquery())
    jid = db.scalar(select(Job.id).join(Document, Document.id == Job.doc_id).where(_free(t)).order_by(busy, Job.created).limit(1)
                    .with_for_update(skip_locked=True, of=Job))
    won = jid and db.execute(update(Job).where(Job.id == jid, _free(t)).values(
        status="running", locked_by=worker, locked_until=t + timedelta(seconds=settings.job_lease_seconds))).rowcount
    db.commit()
    return jid if won else None


def release_mine(graceful: bool = False) -> int:
    """Hand back the jobs this process holds, so they are taken at once instead of when the lease runs out. At startup these are
    jobs a previous life of this process left behind. `graceful` (a clean shutdown) also gives the attempt back; a crash does
    not, so a file that kills the worker is still given up after INGEST_MAX_ATTEMPTS."""
    with SessionLocal() as db:
        vals = {"status": "queued", "stage": "Queued", "locked_by": "", "locked_until": None}
        n = db.execute(update(Job).where(Job.status == "running", Job.locked_by == WORKER).values(
            **vals, **({"attempts": Job.attempts - 1} if graceful else {}))).rowcount
        db.commit()
    return n


def _work():
    while True:
        jid = None
        try:
            with SessionLocal() as db:
                jid = claim(db)
        except Exception:
            log.exception("could not claim a job")
            time.sleep(5)
        if not jid:
            _wake.wait(1 + random.random())  # polled: a job queued by another process is seen within two seconds
            _wake.clear()
            continue
        _mine[jid] = time.monotonic()
        try:
            run_job(jid)
        except Exception:
            log.exception("job %s crashed outside its own error handling", jid)
        finally:
            _mine.pop(jid, None)


def _heartbeat():
    while True:
        time.sleep(settings.job_lease_seconds / 4)
        _renew()


def _renew():
    try:
        # a job past job_max_seconds is hung (a parser or a model call that never returns): let its lease run out
        alive = [j for j, t in list(_mine.items()) if time.monotonic() - t < settings.job_max_seconds]
        if alive:
            with SessionLocal() as db:
                db.execute(update(Job).where(Job.id.in_(alive), Job.locked_by == WORKER).values(
                    locked_until=now() + timedelta(seconds=settings.job_lease_seconds)))
                db.commit()
    except Exception:
        log.exception("could not renew job leases")


def start_workers():
    with _start_lock:
        if _started:
            return
        _started.append(True)
        for i in range(settings.ingest_workers):
            threading.Thread(target=_work, daemon=True, name=f"ingest-{i}").start()
        threading.Thread(target=_heartbeat, daemon=True, name="lease").start()


def enqueue(job_id: str):
    """The job row is the queue entry; this only wakes the workers of this process, if it has any."""
    if settings.workers_inline:
        start_workers()
    _wake.set()


def resume_pending() -> int:
    """Called at startup: jobs this process left behind are released, and everything runnable is counted and picked up."""
    release_mine()
    with SessionLocal() as db:
        n = db.query(Job).filter(_free(now())).count()
    start_workers()
    from . import connectors  # imports the API module, which imports this one
    connectors.start()
    from . import webhooks
    webhooks.start()
    _wake.set()
    return n



def purge_expired():
    """Retention policy: delete documents older than the org's retention_days."""
    with SessionLocal() as db:
        for org in db.query(Org).filter(Org.retention_days > 0):
            cutoff = now() - timedelta(days=org.retention_days)
            for doc in db.query(Document).filter(Document.org_id == org.id, Document.created < cutoff).all():
                log.info("retention: purging doc %s (%s)", doc.id, doc.filename)
                purge_document(db, doc)
            # conversations and traces hold answers derived from those documents: the same clock applies
            db.query(Grid).filter(Grid.org_id == org.id, Grid.created < cutoff).delete(synchronize_session=False)  # answers from those documents
            for w in db.query(Watch).filter_by(org_id=org.id):
                kept = [c for c in (w.data or {}).get("changes") or [] if c["at"] >= cutoff.isoformat()]
                if len(kept) != len((w.data or {}).get("changes") or []):
                    w.data = {**w.data, "changes": kept}
            sids = [s.id for s in db.query(ChatSession.id).filter(ChatSession.org_id == org.id, ChatSession.updated_at < cutoff)]
            tids = [t.id for t in db.query(Trace.id).filter(Trace.org_id == org.id, Trace.created < cutoff)]
            for model, col, ids in ((Message, Message.session_id, sids), (ChatSession, ChatSession.id, sids), (Feedback, Feedback.trace_id, tids), (Trace, Trace.id, tids)):
                if ids:
                    db.query(model).filter(col.in_(ids)).delete(synchronize_session=False)
            db.commit()


def start_housekeeping():
    """Every process runs this; the advisory lock keeps two of them from sweeping at the same moment."""
    from . import evals

    def loop():
        n = 0
        while True:
            try:
                evals.fail_interrupted(startup=False)
                from . import watches  # reaches the API module, which imports this one
                watches.run_due()
                if n % 360 == 0:  # every six hours
                    with only_one(741101) as mine:
                        if mine:
                            purge_expired()
                    from . import health  # health imports the API helpers, which import this module
                    threading.Thread(target=health.scheduled, daemon=True, name="health-schedule").start()  # returns at once if the last one is still going
            except Exception:
                log.exception("housekeeping failed")
            n += 1
            time.sleep(60)

    threading.Thread(target=loop, daemon=True, name="housekeeping").start()
