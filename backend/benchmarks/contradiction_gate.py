"""Sweep the same-subject condition of app.trust.contradiction: contradictions kept on VitaminC and WikiContradict, false
alarms kept on their negatives and, optionally, on pairs a health report flagged on a real corpus (a JSON list of its
"conflicts" entries). Readings are saved to data/bench/gate_sweep.json; delete it to read again.

    python benchmarks/contradiction_gate.py 300 [flagged_pairs.json]
"""
import json, pathlib, random, sys
sys.path.insert(0, "."); sys.path.insert(0, "benchmarks")
from app import trust
import contradiction_eval as ce
M = trust.DEFAULT_MODEL
out = pathlib.Path("data/bench/gate_sweep.json")
if out.exists():
    d = json.loads(out.read_text())
else:
    d = {}
    by = {}
    for line in open("data/bench/vitaminc/test.jsonl", encoding="utf8"):
        r = json.loads(line)
        if r["revision_type"] == "real":
            by.setdefault(r["label"], []).append((r["evidence"], r["claim"]))
    n = int(sys.argv[1])
    for lab, items in sorted(by.items()):
        random.Random(7).shuffle(items)
        d["vitaminc " + lab] = [trust.contradiction(e, c, M, same=0)["read"] for e, c in items[:n]]
        print(lab, "done", flush=True)
    rows = ce.wiki()
    d["wiki contradicting"] = [trust.contradiction(r["context1"], r["context2"], M, same=0)["read"] for r in rows]
    d["wiki unrelated"] = [trust.contradiction(r["context1"], rows[(i + len(rows) // 2) % len(rows)]["context2"], M, same=0)["read"] for i, r in enumerate(rows)]
    seen, st = set(), []
    for x in json.load(open(sys.argv[2], encoding="utf8")) if len(sys.argv) > 2 else []:
        k = (x["a"]["doc_id"], x["b"]["doc_id"])
        if k not in seen:
            seen.add(k); st.append(trust.contradiction(x["a_text"], x["b_text"], M, same=0)["read"])
    d["separate studies, flagged before"] = st
    out.write_text(json.dumps(d))
for th in (0.9, 0.95, 0.98, 0.99):
    for gate in (0, 0.3, 0.5, 0.7):
        print(f"score >= {th}, shared >= {gate}: " + " | ".join(f"{k} {sum(1 for read in v if any(c >= th and s >= gate for c, s in read))}/{len(v)}" for k, v in d.items() if v))
