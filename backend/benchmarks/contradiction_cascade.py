"""The two-step contradiction check of app.trust on public data: the entailment model alone (score >= 0.98, as before)
against the same plus the language model's decision on the pairs the entailment model scored lower.

    python benchmarks/contradiction_cascade.py [pairs per VitaminC label = 300] [CONFLICTS queries = 120] [flagged_pairs.json]

VitaminC and WikiContradict are pairs. CONFLICTS (Cattan et al. 2025, expert labels per question over real web pages) is
judged per question: the first five pages of a question are compared pairwise, and the question counts as flagged when
any pair is. Its "No conflict" and "Complementary information" questions are the hard negatives: same topic, no conflict.
Readings and the language model's answers are saved to data/bench/cascade.json as they are made; delete it to start again.
"""
import json, pathlib, random, sys, time
sys.path.insert(0, "."); sys.path.insert(0, "benchmarks")
from app import trust
from app.config import settings
import contradiction_eval as ce

M, out = trust.DEFAULT_MODEL, pathlib.Path("data/bench/cascade.json")
n_vc, n_q = int(sys.argv[1]) if len(sys.argv) > 1 else 300, int(sys.argv[2]) if len(sys.argv) > 2 else 120
items = []  # (set, key, a, b)
by = {}
for line in open("data/bench/vitaminc/test.jsonl", encoding="utf8"):
    r = json.loads(line)
    if r["revision_type"] == "real":
        by.setdefault(r["label"], []).append((r["evidence"], r["claim"]))
for lab, rows in sorted(by.items()):
    random.Random(7).shuffle(rows)  # the same sample as contradiction_gate.py
    items += [(f"vitaminc {lab}", str(i), e, c) for i, (e, c) in enumerate(rows[:n_vc])]
rows = ce.wiki()
items += [("wiki contradicting", str(i), r["context1"], r["context2"]) for i, r in enumerate(rows)]
items += [("wiki unrelated", str(i), r["context1"], rows[(i + len(rows) // 2) % len(rows)]["context2"]) for i, r in enumerate(rows)]
seen = set()
for x in json.load(open(sys.argv[3], encoding="utf8")) if len(sys.argv) > 3 else []:
    k = (x["a"]["doc_id"], x["b"]["doc_id"])
    if k not in seen:
        seen.add(k)
        items.append(("separate studies, flagged before", f"{k[0]}-{k[1]}", x["a_text"], x["b_text"]))
qs = [json.loads(line) for line in open("data/bench/conflicts/conflicts.jsonl", encoding="utf8")]
random.Random(7).shuffle(qs)
for qi, q in enumerate(qs[:n_q]):
    pages = [s["short_text"] for s in q["search_results"][:5]]
    items += [(f"conflicts {q['conflict_type']}", f"{qi}:{i}-{j}", pages[i], pages[j]) for i in range(len(pages)) for j in range(i + 1, len(pages))]

d = json.loads(out.read_text()) if out.exists() else {}
t0, new = time.time(), 0
for name, key, a, b in items:
    got = d.setdefault(name, {})
    if key in got:
        continue
    k = trust.contradiction(a, b, M)
    got[key] = {"score": k["score"], "a": k["a_text"][:600], "b": k["b_text"][:600],
                "llm": trust.confirm(k["a_text"], k["b_text"]) if k["score"] >= 0.5 else None}
    new += 1
    if new % 50 == 0:
        out.write_text(json.dumps(d))
        print(f"{new} new readings, {time.time() - t0:.0f} s", flush=True)
out.write_text(json.dumps(d))
if new:
    print(f"{new} readings in {time.time() - t0:.0f} s, language model: {settings.llm_model}")

CONFIGS = [("entailment >= 0.98 (before)", lambda r: r["score"] >= 0.98)]
CONFIGS += [(f"+ language model decides {f} to 0.98", lambda r, f=f: r["score"] >= 0.98 or (r["score"] >= f and r["llm"] is True)) for f in (0.9, 0.7, 0.5)]
CONFIGS += [("language model must agree, from 0.5", lambda r: r["score"] >= 0.5 and r["llm"] is True)]
pairs = [k for k in d if not k.startswith("conflicts ")]
print("\npairs flagged | " + " | ".join(f"{k} ({len(d[k])})" for k in pairs))
for label, rule in CONFIGS:
    print(f"{label} | " + " | ".join(str(sum(rule(r) for r in d[k].values())) for k in pairs))
asked = [r for k in d for r in d[k].values() if r["score"] >= 0.5]
print(f"\nlanguage model asked about {len(asked)} pairs, no answer for {sum(r['llm'] is None for r in asked)}")
kinds = [k for k in d if k.startswith("conflicts ")]
print("\nCONFLICTS, questions flagged | " + " | ".join(f"{k[10:]} ({len({key.split(':')[0] for key in d[k]})})" for k in kinds) + " | precision | recall")
for label, rule in CONFIGS:
    hit = {k: len({key.split(":")[0] for key, r in d[k].items() if rule(r)}) for k in kinds}
    pos = sum(v for k, v in hit.items() if "Conflict" in k[10:18]); neg = sum(hit.values()) - pos
    npos = sum(len({key.split(":")[0] for key in d[k]}) for k in kinds if "Conflict" in k[10:18])
    print(f"{label} | " + " | ".join(str(hit[k]) for k in kinds) + f" | {pos / max(1, pos + neg):.2f} | {pos / max(1, npos):.2f}")

# Research mode reads the sources of one question together (app.agent.find_conflicts: the language model proposes, and a
# proposal is kept only when each source carries the value it is said to). The same CONFLICTS questions, five pages each.
from app import agent  # noqa: E402
fc = d.setdefault("find_conflicts", {})
for qi, q in enumerate(qs[:n_q]):
    if str(qi) not in fc:
        pool = [{"filename": s["title"][:80] or f"page {i}", "context": s["short_text"]} for i, s in enumerate(q["search_results"][:5], 1)]
        try:
            fc[str(qi)] = {"type": q["conflict_type"], "found": len(agent.find_conflicts(pool, ""))}
        except Exception as e:  # one unreadable reply must not lose the run
            fc[str(qi)] = {"type": q["conflict_type"], "found": 0, "error": type(e).__name__}
        if len(fc) % 20 == 0:
            out.write_text(json.dumps(d))
out.write_text(json.dumps(d))
types = sorted({v["type"] for v in fc.values()})
hit = {t: sum(v["found"] > 0 for v in fc.values() if v["type"] == t) for t in types}
n = {t: sum(v["type"] == t for v in fc.values()) for t in types}
pos, npos = sum(hit[t] for t in types if t.startswith("Conflict")), sum(n[t] for t in types if t.startswith("Conflict"))
print("\nCONFLICTS, research mode's reading of five pages at once | " + " | ".join(f"{t} {hit[t]}/{n[t]}" for t in types)
      + f" | precision {pos / max(1, sum(hit.values())):.2f} | recall {pos / max(1, npos):.2f} | replies that failed {sum('error' in v for v in fc.values())}")
