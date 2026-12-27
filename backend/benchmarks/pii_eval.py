"""Sensitive-data detector against a public benchmark: NVIDIA Nemotron-PII (test split, CC-BY-4.0, synthetic documents).
    python -m benchmarks.pii_eval [--rows 1000]
Span level: a gold span counts as found when a match of the mapped kind overlaps it; a match counts as right when it
overlaps a gold span of a mapped label. Rows are fetched once through the Hugging Face dataset viewer and cached."""
import argparse
import ast
import json
import urllib.request
from collections import Counter
from pathlib import Path

from app import sensitive

CACHE = Path(__file__).resolve().parent.parent / "data" / "bench"
URL = "https://datasets-server.huggingface.co/rows?dataset=nvidia%2FNemotron-PII&config=default&split=test&offset={}&length=100"
# the labels the detector claims to cover, and the ones it knowingly does not (listed so the gap is in the report)
MAP = {"email": "email", "phone_number": "phone", "fax_number": "phone", "credit_debit_card": "card", "ssn": "national_id", "tax_id": "national_id",
       "api_key": "secret", "password": "secret", "http_cookie": "secret"}
NOT_COVERED = ("account_number", "bank_routing_number", "swift_bic", "national_id", "certificate_license_number", "pin", "cvv")


def rows(n: int, start: int = 0):
    CACHE.mkdir(parents=True, exist_ok=True)
    for off in range(start, start + n, 100):
        f = CACHE / f"nemotron_pii_{off}.json"
        if not f.exists():
            f.write_bytes(urllib.request.urlopen(urllib.request.Request(URL.format(off), headers={"User-Agent": "pii-eval"}), timeout=60).read())
        for r in json.loads(f.read_text(encoding="utf-8"))["rows"]:
            sp = r["row"]["spans"]
            yield r["row"]["text"], (ast.literal_eval(sp) if isinstance(sp, str) else sp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=1000)
    ap.add_argument("--start", type=int, default=0, help="first row; the rules were adjusted on rows 0-499, so report from 500")
    a = ap.parse_args()
    n = a.rows
    gold_n, hit, made, right, missed_labels, docs = Counter(), Counter(), Counter(), Counter(), Counter(), 0
    for text, spans in rows(n, a.start):
        docs += 1
        found = sensitive.find(text)
        for s in spans:
            k = MAP.get(s["label"])
            if k:
                gold_n[s["label"]] += 1
                hit[s["label"]] += any(fk == k and fs < s["end"] and s["start"] < fe for fk, fs, fe in found)
            elif s["label"] in NOT_COVERED:
                missed_labels[s["label"]] += 1
        for fk, fs, fe in found:
            made[fk] += 1
            right[fk] += any(MAP.get(s["label"]) == fk and fs < s["end"] and s["start"] < fe for s in spans)
    print(f"{docs} documents\n\nrecall by gold label")
    for lab in sorted(gold_n):
        print(f"  {lab:20} {hit[lab]:5}/{gold_n[lab]:<5} {hit[lab] / gold_n[lab]:.3f}")
    print("\nprecision by detector kind (a match on a gold span of a mapped label)")
    for k in sorted(made):
        print(f"  {k:20} {right[k]:5}/{made[k]:<5} {right[k] / made[k]:.3f}")
    print("\ngold labels the detector does not claim:", dict(missed_labels))


if __name__ == "__main__":
    main()
