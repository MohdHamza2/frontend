"""Does the knowledge health report find passages that disagree?

    python benchmarks/health_eval.py              the sentence test (no language model)
    python benchmarks/health_eval.py --model 60   also puts 60 contradicting and 60 unrelated pairs to the configured model

Two sets, reported separately:
  SYNTHETIC  the policy notes of conflicts_eval.py: half state the same rule with a different value, half reword it.
  PUBLIC     WikiContradict (ibm-research/Wikipedia_contradict_benchmark, MIT): pairs of Wikipedia passages that people
             marked as contradicting each other. It has no agreeing pairs, so the false-alarm rate is taken on pairs of
             passages from different articles, which is an easy control: it shows the model does not invent conflicts
             between unrelated text, not how it does on passages that agree in other words.
"""
import argparse
import json
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="raghealth-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import agent, health, rag  # noqa: E402
from app.config import DEFAULT_RETRIEVAL  # noqa: E402
from benchmarks.conflicts_eval import cases  # noqa: E402

CACHE = Path(__file__).resolve().parent.parent / "data" / "bench"
URL = "https://datasets-server.huggingface.co/rows?dataset=ibm-research%2FWikipedia_contradict_benchmark&config=default&split=train&offset={}&length=100"


def wiki():
    CACHE.mkdir(parents=True, exist_ok=True)
    seen, out = set(), []
    for off in range(0, 600, 100):
        f = CACHE / f"wikicontradict_{off}.json"
        if not f.exists():
            f.write_bytes(urllib.request.urlopen(urllib.request.Request(URL.format(off), headers={"User-Agent": "health-eval"}), timeout=60).read())
        for r in json.loads(f.read_text(encoding="utf-8")).get("rows", []):
            r = r["row"]
            if (r["context1"], r["context2"]) not in seen:
                seen.add((r["context1"], r["context2"]))
                out.append(r)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=int, default=0)
    n_model = ap.parse_args().model

    cs = cases(40)
    said = [(differs, bool(health.disagreements(pool[0]["context"], pool[1]["context"]))) for differs, _, pool, _ in cs]
    tp, fp, pos = sum(d and s for d, s in said), sum(s and not d for d, s in said), sum(d for d, _ in said)
    print(f"SYNTHETIC ({len(cs)} pairs of policy notes, {pos} with a different value)")
    print(f"  sentence test: found {tp}/{pos} of the real differences, {fp} false alarms on {len(cs) - pos} reworded pairs\n")

    rows = wiki()
    kinds = {}
    for r in rows:
        k = kinds.setdefault(r["contradictType"], [0, 0])
        k[0] += 1
        k[1] += bool(health.disagreements(r["context1"], r["context2"]))
    print(f"PUBLIC WikiContradict ({len(rows)} distinct contradicting passage pairs)")
    for k, (n, hit) in sorted(kinds.items()):
        print(f"  sentence test, {k}: {hit}/{n}")
    false = sum(bool(health.disagreements(r["context1"], rows[(i + 7) % len(rows)]["context2"])) for i, r in enumerate(rows))
    print(f"  sentence test, false alarms on passages from different articles: {false}/{len(rows)}")

    if n_model:
        model, usage = DEFAULT_RETRIEVAL.get("llm_model") or "", {}

        def ask(c1, c2):
            pool = [{"filename": "a.txt", "context": c1, "text": c1}, {"filename": "b.txt", "context": c2, "text": c2}]
            return bool(agent.find_conflicts(pool, model, usage))
        step = max(1, len(rows) // n_model)
        sample = rows[::step][:n_model]
        found = {}
        for r in sample:
            k = found.setdefault(r["contradictType"], [0, 0])
            k[0] += 1
            k[1] += ask(r["context1"], r["context2"])
        alarms = sum(ask(r["context1"], rows[(rows.index(r) + 7) % len(rows)]["context2"]) for r in sample)
        print(f"\n  language model ({model or 'default'}), {len(sample)} contradicting pairs:")
        for k, (n, hit) in sorted(found.items()):
            print(f"    {k}: {hit}/{n}")
        print(f"    all: {sum(h for _, h in found.values())}/{len(sample)}; false alarms on {len(sample)} pairs from different articles: {alarms}/{len(sample)}")
        print(f"    tokens: {usage}")
    _ = rag


if __name__ == "__main__":
    main()
