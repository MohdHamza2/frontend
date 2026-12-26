"""Self-tuning retrieval. The settings that decide retrieval quality (search mode, reranking, the refusal threshold) are
tried on one evaluation set. The best is picked on half of the questions and has to hold up on the other half before
it is recommended. Nothing is applied: an admin applies a recommendation in one click, or ignores it.

Also here: an evaluation set made from the answers people marked as good, so the questions are the ones really asked."""
import logging
import random
import statistics
import threading
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import evals, rag
from .db import ChatSession, EvalDataset, EvalRun, Feedback, Message, Org, SessionLocal, Trace, User, Workspace, get_db, now
from .security import Ctx, check_query_quota, require

log = logging.getLogger("tuning")
router = APIRouter(tags=["evaluation"])
KEYS = ("mode", "rerank", "dynamic_k")
GRID = [{"mode": m, "rerank": r, "dynamic_k": d} for m in ("hybrid", "dense", "sparse") for r in (True, False) for d in (True, False)]
MIN_QUESTIONS = 20  # under this, half of the set is too few questions to check a choice on
MIN_GAIN = 0.01  # a change has to be worth making
TOLERANCE = 0.02  # how much recall or refusal accuracy a recommended change may lose on the held-out half
SURE = 0.9  # share of resamples of the held-out questions in which the change still wins


def _ask(db: Session, ctx: Ctx, ws: Workspace, item: dict, cfg: dict) -> dict:
    """One question under one configuration. score: for a question with an answer, how well its evidence was ranked
    (nDCG@5, 0 when refused); for one without, whether it was refused."""
    tr, gold, t0 = rag.Tracer(), item.get("gold") or [], time.perf_counter()
    results = rag.retrieve(db, ctx, ws, item["question"], cfg, tr)["results"]
    ms = (time.perf_counter() - t0) * 1000
    m = evals.retrieval_metrics(results, gold) if gold else {}
    tr.save(db, ctx, "eval", ws.id, item["question"], abstained=not results)  # commits; every question counts towards the daily quota
    return {"score": m["ndcg@5"] if gold else float(not results), "recall": m.get("recall@5"), "right": (not results) == (not gold), "ms": ms}


def _summary(rows: list[dict]) -> dict:
    recall = [r["recall"] for r in rows if r["recall"] is not None]
    return {"n": len(rows), "score": round(statistics.fmean(r["score"] for r in rows), 4), "recall@5": round(statistics.fmean(recall), 4) if recall else None,
            "right_refusals": round(statistics.fmean(float(r["right"]) for r in rows), 4), "ms": round(statistics.median(r["ms"] for r in rows))}


def _sure(new: list[dict], old: list[dict]) -> float:
    """Share of 1,000 resamples of the held-out questions in which the new settings still score higher (paired bootstrap)."""
    diff, rnd = [a["score"] - b["score"] for a, b in zip(new, old)], random.Random(0)
    return sum(sum(rnd.choices(diff, k=len(diff))) > 0 for _ in range(1000)) / 1000


def decide(cands: list[dict], rows: list[list[dict]]) -> dict:
    """cands[0] is the current configuration. The winner on the tuning half is recommended only if, on the held-out half,
    it gains at least MIN_GAIN, keeps recall and refusal accuracy within TOLERANCE, and wins in SURE of the resamples.
    Scores within 0.01 on the tuning half count as equal, and the faster configuration wins."""
    cur = cands[0]
    best_i = max(range(len(cands)), key=lambda i: (round(cands[i]["tune"]["score"], 2), -cands[i]["tune"]["ms"]))
    best, why = cands[best_i], []
    gain = round(best["holdout"]["score"] - cur["holdout"]["score"], 4)
    faster = best["holdout"]["ms"] < 0.7 * cur["holdout"]["ms"] and gain > -MIN_GAIN  # equal quality, clearly faster, is also worth having
    if best_i == 0:
        why.append("The current settings are already the best of those tried.")
    else:
        sure = _sure(rows[best_i][1::2], rows[0][1::2])
        if gain < MIN_GAIN and not faster:
            why.append(f"The best settings on the tuning half changed the held-out score by {gain:+.3f}, under the {MIN_GAIN} that makes a change worth it.")
        elif gain >= MIN_GAIN and sure < SURE:
            why.append(f"The gain held in only {sure:.0%} of resamples of the held-out questions; {SURE:.0%} is needed. More questions would settle it.")
        for key, label in (("recall@5", "Recall@5"), ("right_refusals", "Refusal accuracy")):
            a, b = best["holdout"][key], cur["holdout"][key]
            if a is not None and b is not None and a < b - TOLERANCE:
                why.append(f"{label} on the held-out half would fall from {b:.3f} to {a:.3f}.")
    ok = not why
    return {"recommend": best["config"] if ok else None, "best": best_i, "gain": gain, "why_not": why,
            "ms_before": cur["holdout"]["ms"], "ms_after": best["holdout"]["ms"],
            "note": "Picked on the even-numbered questions, checked on the odd-numbered ones. Retrieval only: answers were not generated."}


def run(run_id: int, user_id: int, scopes: set[str], via: str):
    """In a background thread, like an evaluation run."""
    db = SessionLocal()
    job = db.get(EvalRun, run_id)
    try:
        ds, user = db.get(EvalDataset, job.dataset_id), db.get(User, user_id)
        ws, ctx = db.get(Workspace, ds.workspace_id), Ctx(user, scopes, via)
        base = {**rag.ws_config(ws), "rewrite": False}
        current = {k: base[k] for k in KEYS}
        grid = [current] + [g for g in GRID if g != current]
        from .ingest import WORKER
        job.status, job.worker = "running", WORKER
        db.commit()
        cands, rows = [], []
        for gi, g in enumerate(grid):
            got = []
            for qi, item in enumerate(ds.items):
                got.append(_ask(db, ctx, ws, item, {**base, **g}))
                job.progress = (gi * len(ds.items) + qi + 1) / (len(grid) * len(ds.items))  # saved by the next question's trace: the heartbeat
            rows.append(got)
            cands.append({"config": g, "current": gi == 0, "tune": _summary(got[::2]), "holdout": _summary(got[1::2])})
            job.results = list(cands)
            db.commit()
        job.metrics, job.status, job.progress = decide(cands, rows), "done", 1.0
        db.commit()
    except Exception as e:
        log.exception("tuning run %s failed", run_id)
        db.rollback()
        job.status, job.error = "failed", f"{type(e).__name__}: {e}"[:1000]
        db.commit()
    finally:
        db.close()


@router.post("/evals/datasets/{did}/tune")
def tune(did: int, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    """Try the retrieval settings on this dataset and say whether any is worth switching to. Applies nothing."""
    from .api import _own_eval  # api registers this router
    d = _own_eval(db, ctx, EvalDataset, did)
    if len(d.items) < MIN_QUESTIONS:
        raise HTTPException(422, f"Tuning needs at least {MIN_QUESTIONS} questions: half of them check the choice made on the other half")
    check_query_quota(db, db.get(Org, ctx.user.org_id), len(d.items) * len(GRID))
    if db.query(EvalRun).filter(EvalRun.org_id == ctx.user.org_id, EvalRun.status.in_(["queued", "running"])).count() >= 2:
        raise HTTPException(409, "Two evaluation runs are already in progress. Wait for one to finish.")
    job = EvalRun(org_id=ctx.user.org_id, dataset_id=d.id, user_id=ctx.user.id, name=f"Tuning on {d.name}"[:200], config={"tune": True})
    db.add(job)
    db.commit()
    threading.Thread(target=run, args=(job.id, ctx.user.id, set(ctx.scopes), ctx.via), daemon=True, name=f"tune-{job.id}").start()
    return job.dict("results")


class FromFeedback(BaseModel):
    workspace_id: int | None = None
    name: str = Field(default="Answers people marked as good", min_length=1, max_length=200)
    days: int = Field(default=90, ge=1, le=365)


@router.post("/evals/datasets/from-feedback")
def from_feedback(body: FromFeedback, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """A dataset of the questions whose answers got a thumbs-up, with the passages those answers cited as the evidence to
    find. Admin only: the questions are other people's. Documents since deleted are left out."""
    from .api import _clean_items, get_ws
    ws = get_ws(db, ctx, body.workspace_id)
    since = now() - timedelta(days=body.days)
    liked = {t for (t,) in db.query(Feedback.trace_id).filter(Feedback.org_id == ctx.user.org_id, Feedback.rating > 0, Feedback.created >= since)}
    liked -= {t for (t,) in db.query(Feedback.trace_id).filter(Feedback.org_id == ctx.user.org_id, Feedback.rating < 0, Feedback.created >= since)}
    asked = {t.id: t.query for t in db.query(Trace).filter(Trace.id.in_(liked), Trace.workspace_id == ws.id, Trace.org_id == ctx.user.org_id)} if liked else {}
    items, seen = [], set()
    msgs = db.query(Message).join(ChatSession, Message.session_id == ChatSession.id).filter(
        ChatSession.org_id == ctx.user.org_id, ChatSession.workspace_id == ws.id, Message.role == "assistant", Message.created >= since).order_by(Message.id.desc()).limit(5000)
    for m in msgs if asked else []:
        q = asked.get(m.meta.get("trace_id"))
        used = set((m.meta.get("verification") or {}).get("sources_used") or [])
        gold = [{"filename": s["filename"], "page": s["page"]} for s in m.meta.get("sources") or [] if s.get("n") in used]
        gold = [g for i, g in enumerate(gold) if g not in gold[:i]]
        if q and gold and q not in seen:
            seen.add(q)
            items.append({"question": q, "expected": "", "qtype": "feedback", "gold": gold})
    if not items:
        raise HTTPException(422, "No answer with a thumbs-up and a citation was found in this workspace for that period")
    d = EvalDataset(org_id=ctx.user.org_id, user_id=ctx.user.id, workspace_id=ws.id, name=body.name, items=_clean_items(items[:500]))
    db.add(d)
    db.commit()
    return {**d.dict("items"), "n": len(d.items)}
