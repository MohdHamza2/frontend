"""Do two texts contradict each other? The entailment model (app.trust.contradiction) against the sentence test
(app.health.disagreements) on two public sets, neither written for this project and nothing tuned on them.

  VitaminC (tals/vitaminc, CC-BY-SA-3.0, test split, real Wikipedia revisions): a claim and an evidence sentence, labelled
  REFUTES (they contradict), SUPPORTS or NOT ENOUGH INFO (they do not). The agreeing pairs share most of their words, so
  they are hard negatives.
  WikiContradict (ibm-research/Wikipedia_contradict_benchmark, MIT): pairs of passages people marked as contradicting.
  Controls: the same passages paired across different articles.

    python benchmarks/contradiction_eval.py --n 400 [--model repo:file]
"""
import argparse
import json
import pathlib
import random
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from app import health, trust  # noqa: E402
from claims_eval import auroc  # noqa: E402
from health_eval import wiki  # noqa: E402

D = pathlib.Path(__file__).resolve().parents[1] / "data" / "bench"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=400, help="VitaminC pairs per label")
    ap.add_argument("--model", default="")
    a = ap.parse_args()
    by = {}
    for line in open(D / "vitaminc" / "test.jsonl", encoding="utf8"):
        r = json.loads(line)
        if r["revision_type"] == "real":
            by.setdefault(r["label"], []).append((r["evidence"], r["claim"]))
    pairs = []
    for label, items in sorted(by.items()):
        random.Random(7).shuffle(items)
        pairs += [(e, c, int(label == "REFUTES"), label) for e, c in items[:a.n]]
    y = [p[2] for p in pairs]
    from app import providers
    t0 = time.perf_counter()
    fwd = [c for _, c in providers.nli([(e, c) for e, c, _, _ in pairs], a.model or trust.DEFAULT_MODEL)]
    ms = (time.perf_counter() - t0) * 1000 / len(pairs)
    rev = [c for _, c in providers.nli([(c, e) for e, c, _, _ in pairs], a.model or trust.DEFAULT_MODEL)]
    print("  AUROC evidence->claim %.3f, either direction %.3f, both directions %.3f" % (auroc(fwd, y), auroc([max(u, v) for u, v in zip(fwd, rev)], y), auroc([min(u, v) for u, v in zip(fwd, rev)], y)))
    s = [trust.contradiction(e, c, a.model or trust.DEFAULT_MODEL)["score"] for e, c, _, _ in pairs]
    lex = [float(bool(health.disagreements(e, c))) for e, c, _, _ in pairs]
    print(f"VitaminC: {len(pairs)} pairs, {sum(y)} contradicting; model {a.model or 'default'}; {ms:.0f} ms a pair")
    print(f"  sentence test: found {sum(1 for v, t in zip(lex, y) if v and t)}/{sum(y)}, false alarms {sum(1 for v, t in zip(lex, y) if v and not t)}/{len(y) - sum(y)}")
    print(f"  entailment model: AUROC {auroc(s, y):.3f}")
    out = {}
    for th in (0.5, 0.8, 0.9, 0.95, 0.98, 0.99):
        tp = sum(1 for v, t in zip(s, y) if v >= th and t)
        fp = {lab: sum(1 for v, p in zip(s, pairs) if v >= th and p[3] == lab) for lab in ("SUPPORTS", "NOT ENOUGH INFO")}
        out[th] = (tp, fp)
        print(f"    at {th}: found {tp}/{sum(y)} ({tp / sum(y):.0%}); false alarms {fp['SUPPORTS']}/{a.n} on agreeing pairs, {fp['NOT ENOUGH INFO']}/{a.n} on pairs that do not settle it; precision {tp / max(1, tp + sum(fp.values())):.0%}")
    rows = wiki()
    t0 = time.perf_counter()
    ws = [trust.contradiction(r["context1"], r["context2"], a.model or trust.DEFAULT_MODEL)["score"] for r in rows]
    wms = (time.perf_counter() - t0) * 1000 / len(rows)
    ctrl = [trust.contradiction(r["context1"], rows[(i + len(rows) // 2) % len(rows)]["context2"], a.model or trust.DEFAULT_MODEL)["score"] for i, r in enumerate(rows)]
    print(f"WikiContradict: {len(rows)} contradicting passage pairs; {wms:.0f} ms a pair")
    for th in (0.5, 0.8, 0.9, 0.95, 0.98, 0.99):
        kinds = {}
        for r, v in zip(rows, ws):
            k = "explicit" if r["contradictType"].lower().startswith("explicit") else "reasoning"
            n, h = kinds.get(k, (0, 0))
            kinds[k] = (n + 1, h + (v >= th))
        print(f"    at {th}: found {sum(v >= th for v in ws)}/{len(rows)} ({', '.join(f'{k} {h}/{n}' for k, (n, h) in sorted(kinds.items()))}); false alarms on passages from different articles {sum(v >= th for v in ctrl)}/{len(rows)}")


if __name__ == "__main__":
    main()
