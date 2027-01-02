"""Claim-level groundedness on RAGTruth (public; real LLM answers with human-marked hallucinated spans).

A sentence of a response is hallucinated when a marked span overlaps it. Each method scores every sentence against the
response's source; reported: AUROC, and at the threshold fitted on the train split: balanced accuracy and precision /
recall / F1 for the hallucinated class, plus calibration (ECE, Brier) of the fitted probability, and time per sentence.

    python benchmarks/claims_eval.py --n 100 --methods lexical,small,base,modern
Data: https://github.com/ParticleMedia/RAGTruth (dataset/response.jsonl, dataset/source_info.jsonl) in data/bench/ragtruth.
"""
import argparse
import json
import math
import pathlib
import random
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app import rag, trust  # noqa: E402

D = pathlib.Path(__file__).resolve().parents[1] / "data" / "bench" / "ragtruth"
MODELS = {"small": "cross-encoder/nli-deberta-v3-small", "base": "cross-encoder/nli-deberta-v3-base",
          "modern": "onnx-community/ModernBERT-base-nli-ONNX", "modern8": "onnx-community/ModernBERT-base-nli-ONNX:onnx/model_int8.onnx",
          "zeroshot": "MoritzLaurer/deberta-v3-base-zeroshot-v2.0", "small8": "Xenova/nli-deberta-v3-small:onnx/model_int8.onnx"}


def load(split, tasks, n, seed=7):
    src = {}
    for line in open(D / "source_info.jsonl", encoding="utf8"):
        d = json.loads(line)
        si = d["source_info"]
        src[d["source_id"]] = (d["task_type"], si if isinstance(si, str) else si.get("passages") if isinstance(si, dict) and "passages" in si else json.dumps(si))
    by = {}
    for line in open(D / "response.jsonl", encoding="utf8"):
        r = json.loads(line)
        task, text = src[r["source_id"]]
        if r["split"] == split and task in tasks and r["quality"] == "good":
            by.setdefault(task, []).append((r, text))
    rows = []
    for task, items in sorted(by.items()):
        random.Random(seed).shuffle(items)
        for r, text in items[:n]:
            pos = 0
            for s in trust._SENT.split(r["response"]):
                if not s or not s.strip():
                    continue
                a = r["response"].find(s, pos)
                b = a + len(s)
                pos = b
                if len(trust._words(s)) < 4:
                    continue
                rows.append({"rid": r["id"], "task": task, "claim": s.strip(), "source": text,
                             "y": int(any(l["start"] < b and l["end"] > a for l in r["labels"]))})
    return rows


def score(rows, method, k, size):
    """Higher = more likely hallucinated."""
    t0 = time.perf_counter()
    if method == "lexical":
        out = []
        for x in rows:
            s = rag.verify(x["claim"] + " [1]", [{"context": x["source"], "filename": "", "section": ""}], lexical=True)["sentences"]
            out.append(1 - (s[0].get("overlap", 0) if s and s[0]["supported"] is not None else 0) * (1 if s and s[0]["supported"] else 0.5))
    else:
        out = []
        for i in range(0, len(rows), 64):
            got = trust.check([(x["claim"], [x["source"]]) for x in rows[i:i + 64]], k, size, MODELS[method])
            out += [1 - g["entail"] for g in got]
    return out, (time.perf_counter() - t0) * 1000 / max(1, len(rows))


def auroc(s, y):
    order = sorted(range(len(s)), key=lambda i: s[i])
    ranks, i = [0.0] * len(s), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and s[order[j + 1]] == s[order[i]]:
            j += 1
        for q in range(i, j + 1):
            ranks[order[q]] = (i + j) / 2 + 1
        i = j + 1
    p = sum(y)
    return (sum(r for r, v in zip(ranks, y) if v) - p * (p + 1) / 2) / max(1, p * (len(y) - p))


def platt(s, y, steps=400, lr=0.5):
    """Logistic fit p = sigmoid(a * logit(s) + b) by gradient descent: two numbers, no library."""
    z = [math.log(max(1e-6, min(1 - 1e-6, v)) / (1 - max(1e-6, min(1 - 1e-6, v)))) for v in s]
    a, b = 1.0, 0.0
    for _ in range(steps):
        ga = gb = 0.0
        for zi, yi in zip(z, y):
            e = 1 / (1 + math.exp(-max(-30, min(30, a * zi + b)))) - yi
            ga += e * zi
            gb += e
        a -= lr * ga / len(z)
        b -= lr * gb / len(z)
    return a, b, [1 / (1 + math.exp(-max(-30, min(30, a * zi + b)))) for zi in z]


def apply(a, b, s):
    return [1 / (1 + math.exp(-max(-30, min(30, a * math.log(max(1e-6, min(1 - 1e-6, v)) / (1 - max(1e-6, min(1 - 1e-6, v)))) + b)))) for v in s]


def ece(p, y, bins=10):
    tot = 0.0
    for i in range(bins):
        idx = [j for j, v in enumerate(p) if i / bins <= v < (i + 1) / bins or (i == bins - 1 and v == 1)]
        if idx:
            tot += len(idx) / len(p) * abs(sum(p[j] for j in idx) / len(idx) - sum(y[j] for j in idx) / len(idx))
    return tot


def at(p, y, th):
    tp = sum(1 for v, t in zip(p, y) if v >= th and t)
    fp = sum(1 for v, t in zip(p, y) if v >= th and not t)
    fn, tn = sum(y) - tp, len(y) - sum(y) - fp
    pr, rc = tp / max(1, tp + fp), tp / max(1, tp + fn)
    return {"bal_acc": (rc + tn / max(1, tn + fp)) / 2, "precision": pr, "recall": rc, "f1": 2 * pr * rc / max(1e-9, pr + rc)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100, help="responses per task and split")
    ap.add_argument("--tasks", default="QA,Summary,Data2txt")
    ap.add_argument("--methods", default="lexical,small")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--size", type=int, default=3)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    tasks = a.tasks.split(",")
    train, test = load("train", tasks, a.n), load("test", tasks, a.n)
    print(f"sentences: train {len(train)} ({sum(x['y'] for x in train)} hallucinated), test {len(test)} ({sum(x['y'] for x in test)} hallucinated)")
    res = {}
    for m in a.methods.split(","):
        cache = D / f"scores_{m}_{a.n}_{a.k}_{a.size}_{'-'.join(tasks)}.json"
        if cache.exists():
            s_tr, s_te, ms = json.loads(cache.read_text())
        else:
            s_tr, _ = score(train, m, a.k, a.size)
            s_te, ms = score(test, m, a.k, a.size)
            cache.write_text(json.dumps([s_tr, s_te, ms]))
        ca, cb, p_tr = platt(s_tr, [x["y"] for x in train])
        p_te = apply(ca, cb, s_te)
        th = max((at(p_tr, [x["y"] for x in train], t / 100)["f1"], t / 100) for t in range(5, 96))[1]
        y = [x["y"] for x in test]
        r = {"auroc": auroc(s_te, y), **at(p_te, y, th), "threshold": th, "platt": [round(ca, 4), round(cb, 4)], "ece_raw": ece(s_te, y), "ece_fitted": ece(p_te, y),
             "brier_raw": sum((v - t) ** 2 for v, t in zip(s_te, y)) / len(y), "brier_fitted": sum((v - t) ** 2 for v, t in zip(p_te, y)) / len(y), "ms_per_sentence": ms,
             "by_task": {t: auroc([v for v, x in zip(s_te, test) if x["task"] == t], [x["y"] for x in test if x["task"] == t]) for t in tasks}}
        # a whole answer, from its weakest claim: fitted on the train responses, checked on the test responses
        def weakest(rows, probs):
            worst = {}
            for v, x in zip(probs, rows):
                worst[x["rid"]] = max(worst.get(x["rid"], 0.0), v)
            ids = sorted(worst)
            return [worst[i] for i in ids], [int(any(x["y"] for x in rows if x["rid"] == i)) for i in ids]
        w_tr, ry_tr = weakest(train, p_tr)
        w_te, ry = weakest(test, p_te)
        ra, rb, rp_tr = platt(w_tr, ry_tr)
        rp = apply(ra, rb, w_te)
        rth = max((at(rp_tr, ry_tr, t / 100)["f1"], t / 100) for t in range(5, 96))[1]
        r["answer_level"] = {"n": len(ry), "hallucinated": sum(ry), "auroc": auroc(w_te, ry), **at(rp, ry, rth), "threshold": rth, "platt": [round(ra, 4), round(rb, 4)],
                             "ece_fitted": ece(rp, ry), "brier_fitted": sum((v - t) ** 2 for v, t in zip(rp, ry)) / len(ry)}
        r["operating_points"] = {str(t): {k: round(v, 3) for k, v in at(p_te, y, t).items()} for t in (0.1, 0.15, 0.2, 0.3, 0.5)}
        r["operating_points_QA"] = {str(t): {k: round(v, 3) for k, v in at([v for v, x in zip(p_te, test) if x["task"] == "QA"], [x["y"] for x in test if x["task"] == "QA"], t).items()} for t in (0.1, 0.15, 0.2, 0.3, 0.5)} if "QA" in tasks else {}
        missing = [int(any(n not in rag._tokens(x["source"]) for n in rag._tokens(x["claim"]) if n[0].isdigit())) for x in test]
        r["with_number_rule"] = {str(t): {k: round(v, 3) for k, v in at([max(v, float(m)) for v, m in zip(p_te, missing)], y, t).items()} for t in (0.15, 0.3, 0.5)}
        r["number_rule_alone"] = {k: round(v, 3) for k, v in at([float(m) for m in missing], y, 0.5).items()}
        # Learn-then-Test: the cut on "supported" that keeps the share of wrong claims under a target, fitted on the
        # train split with 90% confidence and then checked on the test split it never saw
        r["reliability_cut"] = {}
        for target in (0.05, 0.1, 0.15, 0.2):
            got = trust.risk_cut([1 - v for v in p_tr], [x["y"] for x in train], target)
            if got:
                kept = [t for v, t in zip(p_te, y) if 1 - v >= got["cut"]]
                got = {**got, "test_accepted": len(kept), "test_share_accepted": round(len(kept) / len(y), 3), "test_share_wrong": round(sum(kept) / max(1, len(kept)), 4)}
            r["reliability_cut"][str(target)] = got or {"cut": None}
        res[m] = r
        print(m, json.dumps({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items() if isinstance(v, (int, float, list))}))
        for k in ("by_task", "answer_level", "operating_points", "operating_points_QA", "with_number_rule", "number_rule_alone", "reliability_cut"):
            print("   ", k, json.dumps({a_: (round(b_, 3) if isinstance(b_, float) else b_) for a_, b_ in r[k].items()}))
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps({"args": vars(a), "n_test": len(test), "results": res}, indent=1))


if __name__ == "__main__":
    main()
