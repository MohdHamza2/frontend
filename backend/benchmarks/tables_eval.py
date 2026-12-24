"""Scores the PDF parser on the table benchmark, without a model: for every cell of every ground-truth table, does the
parser's output say the same value for that row and column?

    python benchmarks/make_tables.py && python benchmarks/tables_eval.py        (PDF_TABLES=off for the text-only parser, PDF_TABLES=docling for Docling)

Also counts tables reported in PDFs that contain none, and the parsing time per page.
"""
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from app import parsing  # noqa: E402

HERE = Path(__file__).parent
norm = lambda v: " ".join(str(v or "").split()).lower()  # noqa: E731


def cells(parsed) -> dict:
    """(row key, column name) -> value, from the tables as they are indexed (markdown, header on every page)."""
    got = {}
    for e in parsed.elements:
        if e.kind != "table":
            continue
        rows = [[c.strip() for c in line.strip("|").split("|")] for line in e.text.split("\n") if not line.startswith("|---")]
        for r in rows[1:]:
            for j in range(1, min(len(rows[0]), len(r))):
                got[(norm(r[0]), norm(rows[0][j]))] = norm(r[j])
    return got


def score() -> dict:
    root = HERE / "data" / os.environ.get("TABLES_DIR", "tables")  # tables_embedded: the same tables with their font embedded
    by, pages, t0 = defaultdict(lambda: [0, 0]), 0, time.perf_counter()
    for gt in json.loads((root / "tables.json").read_text(encoding="utf-8")):
        parsed = parsing.parse((root / "corpus" / gt["filename"]).read_bytes(), "pdf")
        pages += parsed.pages
        got = cells(parsed)
        for r in gt["rows"]:
            for j in range(1, len(gt["header"])):
                by[gt["style"]][1] += 1
                by[gt["style"]][0] += got.get((norm(r[0]), norm(gt["header"][j]))) == norm(r[j])
    ms = (time.perf_counter() - t0) / pages * 1000
    prose = [parsing.parse(f.read_bytes(), "pdf") for f in sorted((HERE / "corpus").glob("*.pdf"))]
    out = {k: round(a / b, 3) for k, (a, b) in by.items()}
    out.update(all=round(sum(a for a, _ in by.values()) / sum(b for _, b in by.values()), 3), ms_per_page=round(ms),
               tables_reported_in_pdfs_without_tables=sum(e.kind == "table" for p in prose for e in p.elements), pdfs_without_tables=len(prose))
    return out


if __name__ == "__main__":
    print(json.dumps(score(), indent=1))
