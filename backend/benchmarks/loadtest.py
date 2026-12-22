"""Load test against a running instance, through its public entry point.

    LOAD_EMAIL=admin@... LOAD_PASSWORD=... python benchmarks/loadtest.py upload --base http://localhost:3100 --corpus benchmarks/data/scifact/corpus --count 1000
    LOAD_EMAIL=...       LOAD_PASSWORD=... python benchmarks/loadtest.py query  --base http://localhost:3100 --questions benchmarks/data/scifact/questions.json --rates 2,5,10,20 --seconds 60

`query` is open loop: requests are sent on a fixed schedule whether or not earlier ones have returned, and latency is counted
from the moment a request was due, not from when it was sent. A closed loop (send the next when the last returns) slows
down with the server and so hides exactly the delays a queueing user would see.
Load is spread over temporary viewer accounts, as in production: the per-user rate limit and stream limit stay on.
The accounts are switched off at the end. Raise the organization's daily query quota first; the tool does that when asked
(--raise-quota) and puts the old value back.
"""
import argparse
import asyncio
import json
import os
import secrets
import statistics
import sys
import time
from pathlib import Path

import httpx

API = "/api/v1"


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else 0.0


async def sign_in(c: httpx.AsyncClient, email: str, password: str) -> dict:
    r = await c.post(f"{API}/auth/login", data={"username": email, "password": password})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def upload(args):
    files = sorted(Path(args.corpus).iterdir())[args.offset:args.offset + args.count]
    async with httpx.AsyncClient(base_url=args.base, timeout=120, verify=args.verify) as c:
        admin = await sign_in(c, os.environ["LOAD_EMAIL"], os.environ["LOAD_PASSWORD"])
        old = (await c.get(f"{API}/admin/org", headers=admin)).json()["quotas"]
        if args.raise_quota:
            (await c.patch(f"{API}/admin/org", headers=admin, json={"quotas": {**old, "max_docs": 1_000_000, "max_storage_mb": 100_000}})).raise_for_status()
        sem, bad, t0 = asyncio.Semaphore(args.concurrency), [], time.perf_counter()

        async def one(f: Path):
            async with sem:
                for attempt in range(6):
                    r = await c.post(f"{API}/documents/upload-doc", headers=admin, files={"file": (f"{args.prefix}{f.name}", f.read_bytes())})
                    if r.status_code != 429:
                        break
                    await asyncio.sleep(2 + attempt * 2)  # the per-user rate limit: wait and go on
                if r.status_code != 200:
                    bad.append((f.name, r.status_code))

        await asyncio.gather(*(one(f) for f in files))
        dt = time.perf_counter() - t0
    print(json.dumps({"uploaded": len(files) - len(bad), "refused": len(bad), "seconds": round(dt, 1), "per_second": round((len(files) - len(bad)) / dt, 1), "first_refusals": bad[:3]}))


async def query(args):
    qs = [q["question"] for q in json.loads(Path(args.questions).read_text(encoding="utf-8"))]
    rates = [float(r) for r in args.rates.split(",")]
    limits = httpx.Limits(max_connections=args.max_in_flight, max_keepalive_connections=args.max_in_flight)
    async with httpx.AsyncClient(base_url=args.base, timeout=args.timeout, limits=limits, verify=args.verify) as c:
        admin = await sign_in(c, os.environ["LOAD_EMAIL"], os.environ["LOAD_PASSWORD"])
        old = (await c.get(f"{API}/admin/org", headers=admin)).json()["quotas"]
        if args.raise_quota:
            (await c.patch(f"{API}/admin/org", headers=admin, json={"quotas": {**old, "daily_queries": 10_000_000}})).raise_for_status()
        run, users = secrets.token_hex(3), []
        for i in range(args.users):
            email, pw = f"load-{run}-{i}@example.test", secrets.token_urlsafe(18)
            r = await c.post(f"{API}/admin/users", headers=admin, json={"email": email, "name": f"load {i}", "password": pw, "role": "viewer"})
            r.raise_for_status()
            users.append({"id": r.json()["id"], "headers": await sign_in(c, email, pw)})
        cfg = json.loads(args.config) if args.config else None
        report = []
        try:
            for rate in rates:
                n, sem = int(rate * args.seconds), asyncio.Semaphore(args.max_in_flight)
                rows, t0 = [], time.perf_counter()

                async def one(i: int):
                    due = t0 + i / rate
                    await asyncio.sleep(max(0, due - time.perf_counter()))
                    if sem.locked():  # the server is so far behind that the client would have to queue as well
                        rows.append(("shed", 0.0, 0.0))
                        return
                    async with sem:
                        user, sent = users[i % len(users)], time.perf_counter()
                        try:
                            if args.kind == "search":
                                r = await c.post(f"{API}/search/explore", headers=user["headers"], json={"query": qs[i % len(qs)], "config": cfg})
                                status, ok = r.status_code, r.status_code == 200
                            else:
                                async with c.stream("POST", f"{API}/chat/ask", headers=user["headers"], json={"query": qs[i % len(qs)], "config": cfg}) as r:
                                    body = (await r.aread()).decode("utf-8", "replace")
                                    status, ok = r.status_code, r.status_code == 200 and '"type": "final"' in body
                            rows.append((str(status) if not ok or status != 200 else "ok", time.perf_counter() - due, time.perf_counter() - sent))
                        except Exception as e:
                            rows.append((type(e).__name__, time.perf_counter() - due, time.perf_counter() - sent))

                await asyncio.gather(*(one(i) for i in range(n)))
                wall = time.perf_counter() - t0
                good = [r for r in rows if r[0] == "ok"]
                outcomes = {k: sum(r[0] == k for r in rows) for k in sorted({r[0] for r in rows})}
                row = {"offered_per_s": rate, "sent": n, "ok": len(good), "served_per_s": round(len(good) / wall, 2), "outcomes": outcomes,
                       "p50_ms": round(pct([r[1] for r in good], .5) * 1000), "p95_ms": round(pct([r[1] for r in good], .95) * 1000),
                       "p99_ms": round(pct([r[1] for r in good], .99) * 1000), "max_ms": round(max([r[1] for r in good], default=0) * 1000),
                       "service_p50_ms": round(statistics.median([r[2] for r in good]) * 1000) if good else 0}
                report.append(row)
                print(json.dumps(row), flush=True)
                await asyncio.sleep(args.pause)
        finally:
            for u in users:
                await c.patch(f"{API}/admin/users/{u['id']}", headers=admin, json={"active": False})
            if args.raise_quota:
                await c.patch(f"{API}/admin/org", headers=admin, json={"quotas": old})
    if args.out:
        Path(args.out).write_text(json.dumps({"kind": args.kind, "users": args.users, "seconds": args.seconds, "config": cfg, "steps": report}, indent=1), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("upload", "query"):
        p = sub.add_parser(name)
        p.add_argument("--base", default="http://localhost:3000")
        p.add_argument("--raise-quota", action="store_true")
        p.add_argument("--verify", default=True, type=lambda v: v if v not in ("0", "false") else False, help="CA bundle path, or 0 to skip TLS verification")
    u, q = sub.choices["upload"], sub.choices["query"]
    u.add_argument("--corpus", required=True)
    u.add_argument("--count", type=int, default=1000)
    u.add_argument("--offset", type=int, default=0)
    u.add_argument("--prefix", default="")
    u.add_argument("--concurrency", type=int, default=8)
    q.add_argument("--questions", required=True)
    q.add_argument("--kind", choices=["search", "chat"], default="search")
    q.add_argument("--rates", default="2,5,10")
    q.add_argument("--seconds", type=int, default=60)
    q.add_argument("--users", type=int, default=20)
    q.add_argument("--config", default="", help='retrieval overrides as JSON, e.g. {"rerank": false}')
    q.add_argument("--max-in-flight", type=int, default=200)
    q.add_argument("--timeout", type=float, default=120)
    q.add_argument("--pause", type=float, default=10, help="seconds between rate steps")
    q.add_argument("--out", default="")
    args = ap.parse_args()
    if not os.environ.get("LOAD_EMAIL") or not os.environ.get("LOAD_PASSWORD"):
        sys.exit("set LOAD_EMAIL and LOAD_PASSWORD to an admin account of the instance under test")
    asyncio.run(upload(args) if args.cmd == "upload" else query(args))


if __name__ == "__main__":
    main()
