"""RAG evaluation: deterministic retrieval metrics + optional generation metrics with an LLM judge.

Dataset item: {question, expected?, qtype?, gold: [{"filename": "...", "page": 3?} | {"contains": "snippet"}]}
An item with an empty gold list is *unanswerable*: the correct behaviour is to abstain.
A retrieved chunk is relevant when it matches any gold entry.
"""
import math
import re
import statistics
import time
from datetime import timedelta

from sqlalchemy import or_

from . import providers, rag, trust
from .db import EvalDataset, EvalRun, SessionLocal, User, Workspace, now
from .security import Ctx

K_VALUES = (1, 3, 5)


def _match(res: dict, g: dict) -> bool:
    if "contains" in g:
        return g["contains"].lower() in (res.get("context") or res["text"]).lower()
    return res["filename"].lower() == str(g.get("filename", "")).lower() and (not g.get("page") or res["page"] == g["page"])


def retrieval_metrics(results: list[dict], gold: list[dict]) -> dict:
    """Recall@K, Precision@K, MRR and nDCG@K with binary relevance."""
    rel = [any(_match(r, g) for g in gold) for r in results]
    m = {}
    for k in K_VALUES:
        top = results[:k]
        m[f"recall@{k}"] = sum(any(_match(r, g) for r in top) for g in gold) / len(gold)
        m[f"precision@{k}"] = sum(rel[:k]) / k
        dcg = sum(1 / math.log2(i + 2) for i, x in enumerate(rel[:k]) if x)
        idcg = sum(1 / math.log2(i + 2) for i in range(min(k, max(1, sum(rel)))))
        m[f"ndcg@{k}"] = dcg / idcg if rel[:k] and any(rel[:k]) else 0.0
    m["mrr"] = next((1 / (i + 1) for i, x in enumerate(rel) if x), 0.0)
    return m


def token_f1(pred: str, ref: str) -> float:
    p, r = rag._tokens(re.sub(r"\[\d+\]", "", pred)), rag._tokens(ref)
    if not p or not r:
        return 0.0
    tp = len(p & r)
    return 0.0 if not tp else 2 * (tp / len(p)) * (tp / len(r)) / (tp / len(p) + tp / len(r))


def contains_expected(answer: str, expected: str) -> float:
    """1 when the expected answer appears in the answer as written (case, spacing and thousands separators aside).
    A check without a model, meant for short expected answers such as a table cell; long ones rarely appear verbatim."""
    flat = lambda t: re.sub(r"(?<=\d),(?=\d{3})", "", " ".join(t.lower().split()))  # noqa: E731
    return float(bool(re.search(rf"(?<![\w.]){re.escape(flat(expected))}(?![\w]|\.\d)", flat(answer))))


JUDGE = """You are grading a RAG answer. Reply as JSON with numbers between 0 and 1:
{"faithfulness": share of the answer's factual claims that are directly supported by the CONTEXT,
 "answer_relevance": how directly the answer addresses the QUESTION,
 "correctness": agreement of the answer with the REFERENCE (use 0.5 if there is no reference)}

QUESTION: %s
REFERENCE: %s
CONTEXT:
%s
ANSWER: %s"""


def judge(question: str, expected: str, results: list[dict], answer: str, usage: dict) -> dict:
    ctx = "\n---\n".join(r["context"][:1200] for r in results)[:6000]
    d = providers.chat_json([{"role": "user", "content": JUDGE % (question, expected or "(none)", ctx, answer)}], max_tokens=200, usage=usage)
    out = {}
    for k in ("faithfulness", "answer_relevance", "correctness"):
        try:
            out[k] = max(0.0, min(1.0, float(d.get(k))))
        except (TypeError, ValueError):
            pass
    return out


def reliability(rows: list[dict]) -> dict | None:
    """From the answers of a run that can be marked right or wrong (by the judge, else by the expected text; an answer to
    an unanswerable question is wrong): for each target share of wrong answers, the confidence from which answers can be
    relied on with 90% certainty (trust.risk_cut). A workspace's "min_confidence" setting takes such a cut."""
    marked = []
    for x in rows:
        if x.get("abstained") or x.get("confidence") is None:
            continue
        # only an answer with an expected text can be marked: without one the judge's "correctness" is a placeholder (0.5)
        ok = None if x.get("answer_exact") is None else x["correctness"] if x.get("correctness") is not None else x["answer_exact"]
        if not x["answerable"] or ok is not None:
            marked.append((x["confidence"], not x["answerable"] or ok < 0.5))
    if not marked:
        return None
    scores, wrong = [s for s, _ in marked], [w for _, w in marked]
    return {"answers_marked": len(marked), "wrong": sum(wrong), "cuts": {str(t): trust.risk_cut(scores, wrong, t) for t in (0.05, 0.1, 0.2)}}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.fmean(xs), 4) if xs else None


def fail_interrupted(startup: bool = True) -> int:
    """A run whose thread died with its process would otherwise count as in progress for ever. At startup: the runs this
    process started in a previous life (other replicas' runs are alive). Every minute after that: any run that has not saved
    a question for 15 minutes, which covers a replica that never came back."""
    from .ingest import WORKER
    dead = EvalRun.worker.in_(["", WORKER]) if startup else or_(EvalRun.updated.is_(None), EvalRun.updated < now() - timedelta(minutes=15))
    with SessionLocal() as db:
        n = db.query(EvalRun).filter(EvalRun.status.in_(["queued", "running"]), dead).update(
            {"status": "failed", "error": "Interrupted by a restart, start it again"}, synchronize_session=False)
        db.commit()
    return n


def run_eval(run_id: int, user_id: int, scopes: set[str], via: str):
    """Runs in a background thread. config: retrieval overrides + {generate: bool, judge: bool}."""
    db = SessionLocal()
    run = db.get(EvalRun, run_id)
    try:
        ds, user = db.get(EvalDataset, run.dataset_id), db.get(User, user_id)
        ws = db.get(Workspace, ds.workspace_id)
        ctx = Ctx(user, scopes, via)  # the run sees exactly what the credential that started it may read
        cfg = {**rag.ws_config(ws, run.config), "rewrite": False}
        gen, use_judge = bool(run.config.get("generate")), bool(run.config.get("judge"))
        from .ingest import WORKER
        run.status, run.worker = "running", WORKER
        db.commit()
        rows, usage = [], {}
        for i, item in enumerate(ds.items):
            tr, gold = rag.Tracer(), item.get("gold") or []
            t0 = time.perf_counter()
            r = rag.retrieve(db, ctx, ws, item["question"], cfg, tr)
            results = r["results"]
            row = {"question": item["question"], "qtype": item.get("qtype", "standard"), "answerable": bool(gold),
                   "retrieval_ms": round((time.perf_counter() - t0) * 1000), "abstained": not results,
                   "retrieved": [{"filename": x["filename"], "page": x["page"], "score": x.get("rerank", x["score"])} for x in results]}
            if gold:
                row.update(retrieval_metrics(results, gold))
            if gen and results:
                t1 = time.perf_counter()
                answer = providers.chat(rag.build_messages(r["query"], results), cfg.get("llm_model") or "", usage=tr.usage)
                ver = rag.verify(answer, results)
                row.update(answer=answer, generation_ms=round((time.perf_counter() - t1) * 1000), abstained=rag.ABSTAIN[:40] in answer,
                           citation_correctness=ver["citation_correctness"], answer_f1=token_f1(answer, item.get("expected", "")) if item.get("expected") else None,
                           answer_exact=contains_expected(answer, item["expected"]) if item.get("expected") else None)
                row["confidence"] = rag.confidence(results, ver)
                claims = [x for x in ver["sentences"] if x.get("verdict")]
                if claims:  # the entailment check ran: the share of the answer's claims its sources support, with no judge model
                    row["claim_support"] = sum(x["verdict"] == "supported" for x in claims) / len(claims)
                if gold and ver["sources_used"]:  # did the answer cite the evidence that is actually gold?
                    row["citation_precision"] = sum(any(_match(results[n - 1], g) for g in gold) for n in ver["sources_used"]) / len(ver["sources_used"])
                if use_judge and not row["abstained"]:
                    row.update(judge(item["question"], item.get("expected", ""), results, answer, tr.usage))
            row["abstain_correct"] = row["abstained"] == (not gold)
            row["tokens"] = tr.usage.get("in", 0) + tr.usage.get("out", 0)
            for k in ("in", "out"):
                usage[k] = usage.get(k, 0) + tr.usage.get(k, 0)
            rows.append(row)
            run.progress, run.results = (i + 1) / len(ds.items), list(rows)
            tr.save(db, ctx, "eval", ws.id, item["question"], abstained=row["abstained"])  # commits; counts towards the daily query quota
        keys = [f"{m}@{k}" for m in ("recall", "precision", "ndcg") for k in K_VALUES] + ["mrr", "citation_correctness", "claim_support", "citation_precision", "answer_f1", "answer_exact",
                                                                                          "faithfulness", "answer_relevance", "correctness"]
        ans = [x for x in rows if x["answerable"]]
        metrics = {k: _mean([x.get(k) for x in ans]) for k in keys}
        metrics["reliability"] = reliability(rows)
        lat = sorted(x["retrieval_ms"] for x in rows)
        cost = providers.cost(usage)
        ok = sum(1 for x in rows if x["abstain_correct"] and (not x["answerable"] or x.get("recall@5", 0) > 0))
        metrics.update(n=len(rows), answerable=len(ans), abstention_accuracy=_mean([float(x["abstain_correct"]) for x in rows]),
                       false_abstain_rate=_mean([float(x["abstained"]) for x in ans]),
                       unanswerable_abstain_rate=_mean([float(x["abstained"]) for x in rows if not x["answerable"]]),
                       retrieval_ms_p50=lat[len(lat) // 2] if lat else None, retrieval_ms_p95=lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else None,
                       generation_ms_avg=_mean([x.get("generation_ms") for x in rows]), tokens_in=usage.get("in", 0), tokens_out=usage.get("out", 0),
                       cost_usd=round(cost, 6), cost_per_successful_answer=round(cost / ok, 6) if ok else None,
                       by_type={t: {"n": len(g), "recall@5": _mean([x.get("recall@5") for x in g if x["answerable"]]), "mrr": _mean([x.get("mrr") for x in g if x["answerable"]]),
                                    "abstention_accuracy": _mean([float(x["abstain_correct"]) for x in g]),
                                    **({"answer_exact": _mean([x.get("answer_exact", 0.0) for x in g if x["answerable"]])} if gen else {})}
                                for t in sorted({x["qtype"] for x in rows}) for g in [[x for x in rows if x["qtype"] == t]]})
        run.metrics, run.status, run.progress = {k: v for k, v in metrics.items() if v is not None}, "done", 1.0
        db.commit()
    except Exception as e:
        db.rollback()
        run.status, run.error = "failed", f"{type(e).__name__}: {e}"[:1000]
        db.commit()
    finally:
        db.close()
