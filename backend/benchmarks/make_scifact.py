"""Downloads the public BEIR SciFact retrieval benchmark and writes it in this repository's benchmark format.

    python benchmarks/make_scifact.py            # -> benchmarks/data/scifact/{corpus/,questions.json}
    python benchmarks/run_benchmark.py --api http://localhost:8010 --corpus benchmarks/data/scifact/corpus \\
        --questions benchmarks/data/scifact/questions.json --out benchmarks/RESULTS_SCIFACT.md --title "SciFact (BEIR) results"

5,183 paper abstracts, 300 test claims, each judged against the abstracts that support or refute it.
Source: the BEIR distribution (https://github.com/beir-cellar/beir), CC BY-NC 2.0. The data is not committed.
"""
import csv
import io
import json
import zipfile
from pathlib import Path

import httpx

URL = "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/scifact.zip"
OUT = Path(__file__).parent / "data" / "scifact"


def main():
    z = zipfile.ZipFile(io.BytesIO(httpx.get(URL, timeout=120, follow_redirects=True).raise_for_status().content))  # read in memory: nothing from the archive picks its own path
    lines = lambda name: z.read(f"scifact/{name}").decode("utf-8").splitlines()  # noqa: E731
    (OUT / "corpus").mkdir(parents=True, exist_ok=True)
    for d in map(json.loads, lines("corpus.jsonl")):
        (OUT / "corpus" / f"{int(d['_id'])}.txt").write_text(f"{d['title']}\n\n{d['text']}", encoding="utf-8")
    queries = {q["_id"]: q["text"] for q in map(json.loads, lines("queries.jsonl"))}
    gold = {}
    for r in csv.DictReader(lines("qrels/test.tsv"), delimiter="\t"):
        if int(r["score"]) > 0:
            gold.setdefault(r["query-id"], []).append({"filename": f"{int(r['corpus-id'])}.txt"})
    items = [{"question": queries[q], "qtype": "scifact", "gold": g} for q, g in gold.items()]
    (OUT / "questions.json").write_text(json.dumps(items, indent=1), encoding="utf-8")
    print(len(list((OUT / "corpus").iterdir())), "documents,", len(items), "questions ->", OUT)


if __name__ == "__main__":
    main()
