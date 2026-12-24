"""Runs the benchmark against a live API and writes benchmarks/RESULTS.md.

    python benchmarks/run_benchmark.py [--api http://localhost:8000] [--generate] [--corpus DIR --questions FILE --out FILE]

Registers an organization, ingests the corpus, then evaluates the same question set under several
retrieval configurations. --generate adds answer generation + LLM-judged metrics for the final
configuration (slow on a local model).

Sign-up is closed once an instance has an organization, so point --api at a fresh instance, e.g.
    DATA_DIR=/tmp/bench RATE_LIMIT_PER_MIN=100000 uvicorn app.main:app --port 8010
"""
import argparse
import json
import math
import secrets
import time
from pathlib import Path

import httpx

HERE = Path(__file__).parent
CONFIGS = [("dense only", {"mode": "dense", "rerank": False, "dynamic_k": False}),
           ("sparse (BM25) only", {"mode": "sparse", "rerank": False, "dynamic_k": False}),
           ("hybrid RRF", {"mode": "hybrid", "rerank": False, "dynamic_k": False}),
           ("hybrid RRF + rerank", {"mode": "hybrid", "rerank": True, "dynamic_k": False}),
           ("hybrid + rerank + dynamic-K (default)", {"mode": "hybrid", "rerank": True, "dynamic_k": True})]
COLS = ["recall@1", "recall@3", "recall@5", "precision@5", "mrr", "ndcg@5", "abstention_accuracy", "unanswerable_abstain_rate", "false_abstain_rate", "retrieval_ms_p50", "retrieval_ms_p95"]
JUDGED = ["faithfulness", "answer_relevance", "correctness"]
GEN = ["citation_correctness", "citation_precision", *JUDGED, "answer_f1", "answer_exact", "abstention_accuracy",
       "unanswerable_abstain_rate", "false_abstain_rate", "generation_ms_avg", "tokens_in", "tokens_out", "cost_usd"]


STAGES = {"dense": "dense only", "sparse": "sparse (BM25) only", "fused": "hybrid RRF", "reranked": "hybrid RRF + rerank"}


def beir(c, items, k=10, depth=50):
    """nDCG@k and recall@k per document, as BEIR computes them: gains are the judgments' grades, the ideal ranking is over
    every judged document, and a document counts once however many of its passages were found. One search per question
    gives all four rankings (the stages of the search explorer), each `depth` passages deep."""
    tot = {s: [0.0, 0.0] for s in STAGES}
    for it in items:
        gains = {g["filename"].lower(): g.get("score", 1) for g in it["gold"]}
        stages = c.post("/search/explore", json={"query": it["question"], "config": {"mode": "hybrid", "rerank": True, "dynamic_k": False, "candidate_k": depth}}).raise_for_status().json()["stages"]
        ideal = sum(g / math.log2(i + 2) for i, g in enumerate(sorted(gains.values(), reverse=True)[:k]))
        for s in STAGES:
            docs = list(dict.fromkeys(h["filename"].lower() for h in stages.get(s, [])))[:k]
            tot[s][0] += sum(gains.get(d, 0) / math.log2(i + 2) for i, d in enumerate(docs)) / ideal
            tot[s][1] += len(set(docs) & set(gains)) / len(gains)
    return {s: (n / len(items), r / len(items)) for s, (n, r) in tot.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--generate", action="store_true")
    ap.add_argument("--corpus", type=Path, default=HERE / "corpus")
    ap.add_argument("--questions", type=Path, default=HERE / "benchmark.json")
    ap.add_argument("--out", type=Path, default=HERE / "RESULTS.md")
    ap.add_argument("--title", default="Benchmark results")
    ap.add_argument("--graph", action="store_true", help="extract a knowledge graph from every document (one model call per chunk) and retrieve with it")
    ap.add_argument("--quick", action="store_true", help="only the default configuration, and no judge: a few minutes instead of an hour with --generate")
    ap.add_argument("--beir", action="store_true", help="also report document-level nDCG@10 and recall@10 the way BEIR computes them (for its datasets)")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.api + "/api/v1", timeout=600)
    r = c.post("/auth/register", json={"org_name": "Benchmark", "email": f"bench-{secrets.token_hex(4)}@example.com", "password": secrets.token_urlsafe(16)})
    assert r.status_code == 200, f"sign-up refused ({r.status_code}): use a fresh instance, see the top of this file"
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    c.cookies.clear()
    files, items = sorted(a.corpus.iterdir()), json.loads(a.questions.read_text(encoding="utf-8"))
    quotas = c.get("/admin/org").json()["quotas"]
    need = {"max_docs": len(files) + 10, "daily_queries": len(items) * (len(CONFIGS) + 3)}
    if any(quotas[k] < v for k, v in need.items()):
        c.patch("/admin/org", json={"quotas": {**quotas, **{k: max(quotas[k], v) for k, v in need.items()}}}).raise_for_status()
    t0 = time.time()
    for f in files:
        c.post("/documents/upload-doc", files={"file": (f.name, f.read_bytes())}).raise_for_status()
    while True:
        docs = c.get("/documents").json()
        if not any(d["status"] in ("queued", "processing") for d in docs):
            break
        time.sleep(1 if len(files) < 100 else 10)
    ingest_s = time.time() - t0
    assert all(d["status"] == "ready" for d in docs), [(d["filename"], d["error"]) for d in docs if d["status"] != "ready"][:5]
    if a.graph:
        tasks = [c.post(f"/documents/{d['id']}/graph").json()["task_id"] for d in docs]
        while any(c.get(f"/documents/task/{t}").json()["status"] == "PROGRESS" for t in tasks):
            time.sleep(3)
        CONFIGS.append(("default + knowledge graph", {**CONFIGS[-1][1], "graph": True}))
        CONFIGS.append(("default + knowledge graph, two steps, names matched literally", {**CONFIGS[-1][1], "graph_two_hop": True, "graph_resolve": False}))
        CONFIGS.append(("default + knowledge graph, two steps", {**CONFIGS[-1][1], "graph_resolve": True}))
        print("graph:", sum((d["meta"].get("graph") or {}).get("triples", 0) for d in c.get("/documents").json()), "relations")
    ds = c.post("/evals/datasets", json={"name": "benchmark", "items": items}).json()

    def run(name, cfg):
        rid = c.post("/evals/runs", json={"dataset_id": ds["id"], "name": name, "config": cfg}).json()["id"]
        while (r := c.get(f"/evals/runs/{rid}").json())["status"] not in ("done", "failed"):
            time.sleep(2)
        assert r["status"] == "done", r["error"]
        print(f"{name}: recall@5={r['metrics'].get('recall@5')} mrr={r['metrics'].get('mrr')}")
        return r

    runs = [(n, run(n, cfg)) for n, cfg in (CONFIGS[4:] if a.quick else CONFIGS)]  # quick: the default, and the graph configurations if any
    fmt = lambda v: "-" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))  # noqa: E731
    out = [f"# {a.title}", "",
           f"Corpus: {len(docs)} documents, {sum(d['n_chunks'] for d in docs)} chunks, ingested in {ingest_s:.1f}s "
           f"({len(docs) / ingest_s:.1f} documents/s). "
           f"{len(ds['items'])} questions ({sum(1 for i in ds['items'] if not i['gold'])} unanswerable). Generated by `benchmarks/run_benchmark.py`.", "",
           "## Retrieval (no LLM involved)", "", "| configuration | " + " | ".join(COLS) + " |", "|---|" + "---|" * len(COLS)]
    out += [f"| {n} | " + " | ".join(fmt(r["metrics"].get(k)) for k in COLS) + " |" for n, r in runs]
    best = runs[-1][1]
    out += ["", "## Default configuration by question type", "", "| type | n | recall@5 | mrr | abstention accuracy |", "|---|---|---|---|---|"]
    out += [f"| {t} | {v['n']} | {fmt(v.get('recall@5'))} | {fmt(v.get('mrr'))} | {fmt(v.get('abstention_accuracy'))} |" for t, v in best["metrics"]["by_type"].items()]
    if a.beir:
        answerable = [i for i in items if i["gold"]]
        out += ["", "## Document-level nDCG@10 and recall@10 (the BEIR measures)", "",
                "Computed per document with graded gains, so these are the numbers to hold against published BEIR results. The tables above "
                "count passages, with a relevant passage worth 1 and the ideal taken over what was retrieved: they compare configurations here "
                "and are not BEIR's nDCG. Rankings are 50 passages deep before documents are counted.", "",
                "| configuration | ndcg@10 | recall@10 |", "|---|---|---|"]
        out += [f"| {STAGES[s]} | {n:.3f} | {r:.3f} |" for s, (n, r) in beir(c, answerable).items()]
    if a.generate:
        g = run(CONFIGS[-1][0] + " + generation" + ("" if a.quick else " + judge"), {**CONFIGS[-1][1], "generate": True, "judge": not a.quick})
        if a.graph:  # the same questions answered without the graph, to compare
            base = run("default + generation", {**CONFIGS[4][1], "generate": True})
            out += ["", f"Expected answer present: {fmt(base['metrics'].get('answer_exact'))} without the graph, {fmt(g['metrics'].get('answer_exact'))} with it "
                        f"(recall@5 {fmt(base['metrics'].get('recall@5'))} and {fmt(g['metrics'].get('recall@5'))})."]
        model = c.get("/settings/models").json()["llm"]["model"]
        out += ["", f"## End-to-end generation (model: {model}" + (")" if a.quick else ", judged by the same model)"), "", "| metric | value |", "|---|---|"]
        out += [f"| {k} | {fmt(g['metrics'].get(k))} |" for k in GEN if not (a.quick and k in JUDGED)]
        out += ["", "Expected answer present in the answer, by question type (checked without a model):", "", "| type | n | expected answer present |", "|---|---|---|"]
        out += [f"| {t} | {v['n']} | {fmt(v.get('answer_exact'))} |" for t, v in g["metrics"]["by_type"].items()]
        out += ["", "### Answers", ""] + [f"- **{x['question']}** ({x['qtype']}{', abstained' if x['abstained'] else ''}) — {(x.get('answer') or 'no evidence retrieved: abstained before generation').replace(chr(10), ' ')}" for x in g["results"]]
    a.out.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("wrote", a.out)


if __name__ == "__main__":
    main()
