"""Answers "as of" a date, measured at the retrieval step (no language model involved).

    python benchmarks/temporal_eval.py

SYNTHETIC: 20 policy documents written by this script, each uploaded in three versions that differ in one figure and one
sentence. It shows that the mechanism returns the version that stood at a date and nothing from another era; it says
nothing about real documents, whose versions differ in messier ways. For each document and era it asks the same question
"as of" a date inside that era, and once more with no date (what a system that only knows the current version returns).
"""
import os
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.update(DATA_DIR=tempfile.mkdtemp(prefix="rag-temporal-"), RATE_LIMIT_PER_MIN="1000000", VISION_MODEL="", STORAGE_ENCRYPTION_KEY="", DATABASE_URL="", QDRANT_URL="")

TOPICS = [("travel", "daily meal allowance", "euros", (40, 45, 55)), ("leave", "annual leave entitlement", "days", (20, 25, 28)),
          ("expenses", "receipt-free expense limit", "euros", (15, 25, 30)), ("laptops", "laptop replacement cycle", "months", (48, 36, 30)),
          ("passwords", "minimum password length", "characters", (8, 12, 14)), ("backups", "backup retention period", "days", (30, 60, 90)),
          ("oncall", "on-call response time", "minutes", (30, 20, 15)), ("probation", "probation period", "weeks", (12, 16, 26)),
          ("training", "yearly training budget", "euros", (800, 1200, 1500)), ("parking", "monthly parking fee", "euros", (35, 50, 65)),
          ("overtime", "overtime approval threshold", "hours", (5, 8, 10)), ("visitors", "visitor badge validity", "hours", (4, 8, 12)),
          ("refunds", "customer refund window", "days", (14, 21, 30)), ("invoices", "invoice payment term", "days", (30, 45, 60)),
          ("mileage", "mileage reimbursement rate", "cents", (30, 38, 42)), ("remote", "remote working allowance", "days", (2, 3, 4)),
          ("notice", "resignation notice period", "weeks", (4, 6, 8)), ("audits", "internal audit interval", "months", (12, 6, 3)),
          ("support", "support ticket first reply target", "hours", (24, 12, 4)), ("shipping", "free shipping threshold", "euros", (50, 75, 100))]
EXTRA = ["Exceptions need written approval from the department head.", "The finance team reviews this policy every quarter.", "Questions go to the service desk."]


def text(topic, what, unit, v, n):
    return (f"{topic.title()} policy\n\nThis policy applies to all staff and contractors. The {what} is {v} {unit}. "
            f"Line managers are responsible for applying it. {EXTRA[n]}\n").encode()


def main():
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.db import Document, SessionLocal, now
    from app.main import app
    from app import temporal
    settings.allow_registration = True
    with TestClient(app) as c:
        tok = c.post("/api/v1/auth/register", json={"org_name": "Temporal Bench", "email": "bench@example.org", "password": "a-long-bench-password"}).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        ids = {}
        for topic, what, unit, vals in TOPICS:
            for n, v in enumerate(vals):
                r = c.post("/api/v1/documents/upload-doc", headers=h, files={"file": (f"{topic}_policy.md", text(topic, what, unit, v, n))}).json()
                while c.get(f"/api/v1/documents/task/{r['task_id']}", headers=h).json()["status"] == "PROGRESS":
                    time.sleep(0.2)
                ids.setdefault(topic, []).append(r["document_id"])
        with SessionLocal() as db:  # versions become 30, 20 and 10 days old
            for vs in ids.values():
                docs = [db.get(Document, i) for i in vs]
                for n, d in enumerate(docs):
                    d.created = now() - timedelta(days=30 - 10 * n)
                for d, nxt in zip(docs, docs[1:]):
                    d.meta = {**d.meta, "superseded_at": temporal.utc(nxt.created).isoformat()}
            db.commit()

        def ask(what, **body):
            t = time.perf_counter()
            out = c.post("/api/v1/search/explore", headers=h, json={"query": f"What is the {what}?", **body}).json()["final"]
            return out, (time.perf_counter() - t) * 1000

        rows, ms_asof, ms_now = [], [], []
        for topic, what, unit, vals in TOPICS:
            for era, v in enumerate(vals):
                when = (now() - timedelta(days=25 - 10 * era)).isoformat()
                got, ms = ask(what, as_of=when)
                ms_asof.append(ms)
                plain, ms2 = ask(what)
                ms_now.append(ms2)
                says = lambda res, val: bool(res) and f"is {val} {unit}" in res[0]["text"]  # noqa: E731
                rows.append({"era": era, "asof_top1": says(got, v), "asof_right_doc": bool(got) and got[0]["doc_id"] == ids[topic][era],
                             "asof_other_era": any(x["doc_id"] in ids[topic] and x["doc_id"] != ids[topic][era] for x in got),
                             "plain_top1": says(plain, v)})
        n = len(rows)
        rate = lambda k, rs=rows: f"{sum(r[k] for r in rs)}/{len(rs)}"  # noqa: E731
        print(f"{len(TOPICS)} documents x 3 versions, {n} questions (synthetic)\n")
        print("                                         as of the date   no date (current version only)")
        for era, name in enumerate(["two versions ago", "previous version", "current version"]):
            rs = [r for r in rows if r["era"] == era]
            print(f"top result states the figure of the {name:17} {rate('asof_top1', rs):>8}   {rate('plain_top1', rs):>8}")
        print(f"\ntop result is the version that stood then: {rate('asof_right_doc')}")
        print(f"answers that included a version from another era: {rate('asof_other_era')}")
        med = lambda xs: sorted(xs)[len(xs) // 2]  # noqa: E731
        print(f"median retrieval time: {med(ms_asof):.0f} ms as of a date, {med(ms_now):.0f} ms without")


if __name__ == "__main__":
    main()
