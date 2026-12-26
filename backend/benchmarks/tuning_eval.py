"""Does the retrieval tuner pick settings that hold up on questions it did not see? Run on a public BEIR set.

    DATA_DIR=/tmp/tune RATE_LIMIT_PER_MIN=100000 uvicorn app.main:app --port 8014      (a fresh instance)
    python benchmarks/tuning_eval.py --api http://localhost:8014 --data benchmarks/data/nfcorpus

Loads the corpus, makes one evaluation set of the questions, starts a tuning run and prints its table. The tuner picks
on the even-numbered questions; every figure reported as "held-out" is from the odd-numbered ones, which played no part
in the choice. Retrieval only, no language model.
"""
import argparse
import json
import secrets
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.tuning import GRID  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8014")
    ap.add_argument("--data", type=Path, default=Path(__file__).parent / "data" / "nfcorpus")
    ap.add_argument("--questions", type=int, default=0, help="use only the first N questions")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.api + "/api/v1", timeout=600)
    r = c.post("/auth/register", json={"org_name": "Tuning benchmark", "email": f"tune-{secrets.token_hex(4)}@example.com", "password": secrets.token_urlsafe(16)})
    assert r.status_code == 200, f"sign-up refused ({r.status_code}): use a fresh instance"
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    c.cookies.clear()
    files, items = sorted((a.data / "corpus").iterdir()), json.loads((a.data / "questions.json").read_text(encoding="utf-8"))
    items = items[:a.questions] if a.questions else items
    quotas = c.get("/admin/org").json()["quotas"]
    c.patch("/admin/org", json={"quotas": {**quotas, "max_docs": max(quotas["max_docs"], len(files) + 10), "daily_queries": len(items) * (len(GRID) + 2)}}).raise_for_status()
    t0 = time.time()
    for f in files:
        c.post("/documents/upload-doc", files={"file": (f.name, f.read_bytes())}).raise_for_status()
    while c.get("/dashboard").json()["by_status"]["ready"] < len(files):
        time.sleep(10)
    print(f"{len(files)} documents indexed in {time.time() - t0:.0f} s; {len(items)} questions", flush=True)
    ds = c.post("/evals/datasets", json={"name": a.data.name, "items": items}).json()
    t0 = time.time()
    rid = c.post(f"/evals/datasets/{ds['id']}/tune").json()["id"]
    while (run := c.get(f"/evals/runs/{rid}").json())["status"] not in ("done", "failed"):
        time.sleep(10)
    assert run["status"] == "done", run["error"]
    m = run["metrics"]
    print(f"tuning took {time.time() - t0:.0f} s\n")
    print("| settings | tuning half | held-out half | held-out recall@5 | held-out right refusals | median ms |\n|---|---|---|---|---|---|")
    for i, x in enumerate(run["results"]):
        g, h = x["config"], x["holdout"]
        tag = (" (current)" if x["current"] else "") + (" (picked)" if i == m["best"] else "")
        print(f"| {g['mode']}, rerank {'on' if g['rerank'] else 'off'}, refuse-when-thin {'on' if g['dynamic_k'] else 'off'}{tag} | {x['tune']['score']:.3f} | {h['score']:.3f} | {h['recall@5']:.3f} | {h['right_refusals']:.3f} | {h['ms']} |")
    print("\nrecommend:", m["recommend"], "| held-out gain:", m["gain"], "| why not:", m["why_not"])
    best_holdout = max(x["holdout"]["score"] for x in run["results"])
    print(f"best held-out score of any configuration (not knowable in advance): {best_holdout:.3f}; picked: {run['results'][m['best']]['holdout']['score']:.3f}")


if __name__ == "__main__":
    main()
