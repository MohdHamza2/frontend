"""More than one process: the leased job queue, evaluation heartbeats, and rate limits shared through Redis.
The Redis tests run when TEST_REDIS_URL points at a throwaway local instance (it is flushed)."""
import os
import re
import subprocess
import sys
import threading
import time
from datetime import timedelta

import pytest
from fastapi import HTTPException

from app import evals, ingest, security
from app.config import settings
from app.db import EvalDataset, EvalRun, Job, SessionLocal, now
from conftest import ROOT, TMP

REDIS = os.environ.get("TEST_REDIS_URL", "")
assert not REDIS or "localhost" in REDIS or "127.0.0.1" in REDIS, "the test Redis is flushed: refusing a non-local URL"


@pytest.fixture
def idle_workers(monkeypatch):
    """Keeps this process's own worker threads from taking the jobs a test creates; yields the real claim function."""
    real = ingest.claim
    monkeypatch.setattr(ingest, "claim", lambda db, worker="": None)
    time.sleep(0.3)  # a claim already in flight finishes
    yield real
    with SessionLocal() as db:
        db.query(Job).filter(Job.stage == "dist-test").delete()
        db.commit()


def make_jobs(admin, n, **kw):
    did = admin.get("/documents").json()[0]["id"]
    with SessionLocal() as db:
        jobs = [Job(doc_id=did, stage="dist-test", **kw) for _ in range(n)]
        db.add_all(jobs)
        db.commit()
        return [j.id for j in jobs]


def test_each_job_is_claimed_by_exactly_one_worker(admin, idle_workers):
    ids, got = make_jobs(admin, 24), {}

    def worker(name):
        got[name] = []
        while True:
            with SessionLocal() as db:
                jid = idle_workers(db, worker=name)
            if not jid:
                return
            got[name].append(jid)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    claimed = [j for js in got.values() for j in js]
    assert sorted(claimed) == sorted(ids)  # every job once, none twice
    with SessionLocal() as db:
        rows = {j.id: j for j in db.query(Job).filter(Job.id.in_(ids))}
        assert all(rows[j].status == "running" and rows[j].locked_by == name and rows[j].locked_until for name, js in got.items() for j in js)
        assert idle_workers(db, worker="late") is None  # every lease is live: nothing to take
        dead = rows[ids[0]]
        dead.locked_until = now() - timedelta(seconds=1)  # its worker stopped renewing
        db.commit()
        assert idle_workers(db, worker="late") == ids[0] and idle_workers(db, worker="late") is None
        db.refresh(dead)
        assert dead.locked_by == "late"


def test_clean_stop_gives_the_attempt_back_and_a_crash_does_not(admin, idle_workers):
    lease = now() + timedelta(seconds=60)
    a, = make_jobs(admin, 1, status="running", locked_by=ingest.WORKER, locked_until=lease, attempts=2)
    other, = make_jobs(admin, 1, status="running", locked_by="another-host-1", locked_until=lease, attempts=2)
    assert ingest.release_mine(graceful=True) == 1
    with SessionLocal() as db:
        ja, jo = db.get(Job, a), db.get(Job, other)
        assert (ja.status, ja.attempts, ja.locked_by, ja.locked_until) == ("queued", 1, "", None)
        assert (jo.status, jo.attempts, jo.locked_by) == ("running", 2, "another-host-1")  # not ours: left alone
        ja.status, ja.locked_by, ja.attempts = "running", ingest.WORKER, 2
        db.commit()
    assert ingest.release_mine() == 1  # what startup does with the jobs of a previous life
    with SessionLocal() as db:
        assert db.get(Job, a).attempts == 2  # a file that kills the worker is still counted towards giving up


def test_worker_that_lost_its_job_stops_without_touching_it(admin, idle_workers, monkeypatch):
    jid, = make_jobs(admin, 1, status="running", locked_by="first", locked_until=now() + timedelta(seconds=60))
    with SessionLocal() as mine, SessionLocal() as theirs:
        job = mine.get(Job, jid)
        ingest._progress(mine, job, "dist-test", 0.1)  # still the owner: fine
        theirs.get(Job, jid).locked_by = "second"
        theirs.commit()
        job._shown = 0
        with pytest.raises(ingest.Superseded):
            ingest._progress(mine, job, "dist-test", 0.2)
    monkeypatch.setattr(ingest, "_ingest", lambda db, job, doc: (_ for _ in ()).throw(ingest.Superseded(job.id)))
    ingest.run_job(jid)
    with SessionLocal() as db:
        job = db.get(Job, jid)
        assert job.status == "running" and job.error == "" and job.locked_by == "second"  # not failed, not retried, not released


def test_only_dead_evaluation_runs_are_failed(admin):
    ds = admin.post("/evals/datasets", json={"name": "dist-hb", "items": [{"question": "q", "gold": []}]}).json()
    with SessionLocal() as db:
        org = db.get(EvalDataset, ds["id"]).org_id
        old = now() - timedelta(minutes=20)
        runs = {"mine": EvalRun(org_id=org, dataset_id=ds["id"], name="mine", status="running", worker=ingest.WORKER),
                "theirs": EvalRun(org_id=org, dataset_id=ds["id"], name="theirs", status="running", worker="another-host-1"),
                "theirs_dead": EvalRun(org_id=org, dataset_id=ds["id"], name="theirs dead", status="running", worker="another-host-2", updated=old)}
        db.add_all(runs.values())
        db.commit()
        ids = {k: r.id for k, r in runs.items()}
        status = lambda k: db.get(EvalRun, ids[k], populate_existing=True).status  # noqa: E731
        assert evals.fail_interrupted(startup=False) >= 1
        assert (status("mine"), status("theirs"), status("theirs_dead")) == ("running", "running", "failed")  # only the silent one
        evals.fail_interrupted()  # startup: this process's earlier runs, not a live replica's
        assert (status("mine"), status("theirs")) == ("failed", "running")
        db.query(EvalRun).filter(EvalRun.id.in_(ids.values())).delete()
        db.commit()
    assert admin.delete(f"/evals/datasets/{ds['id']}").status_code == 200


# ---------------------------------------------------------------- Redis
@pytest.fixture
def redis_on(monkeypatch):
    if not REDIS:
        pytest.skip("TEST_REDIS_URL is not set")
    import redis
    r = redis.Redis.from_url(REDIS, decode_responses=True)
    r.flushdb()
    monkeypatch.setattr(settings, "redis_url", REDIS)
    monkeypatch.setattr(security, "_redis", {"client": None, "down_until": 0.0})
    return r


def over(fn, *a):
    with pytest.raises(HTTPException) as e:
        fn(*a)
    return e.value.status_code == 429


def test_rate_limit_is_kept_in_redis_and_shared_with_another_process(redis_on):
    for _ in range(3):
        security.rate_limit("dist:shared", 5)
    assert "dist:shared" not in security._hits and redis_on.keys("rl:dist:shared:*")  # counted in Redis, not in this process
    code = ("from fastapi import HTTPException\nfrom app import security\nn = 0\n"
            "try:\n    for _ in range(10):\n        security.rate_limit('dist:shared', 5); n += 1\nexcept HTTPException:\n    pass\nprint('passed', n)")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120,
                         env={**os.environ, "REDIS_URL": REDIS, "DATA_DIR": TMP})
    assert "passed 2" in out.stdout, out.stdout + out.stderr  # a second replica gets what is left of the five, not five of its own
    assert over(security.rate_limit, "dist:shared", 5)


def test_concurrency_slots_are_kept_in_redis_and_expire(redis_on):
    a, b = security.hold("dist:slots", 2), security.hold("dist:slots", 2)
    assert over(security.hold, "dist:slots", 2) and redis_on.zcard("hold:dist:slots") == 2 and "dist:slots" not in security._held
    a()
    c = security.hold("dist:slots", 2)  # the freed slot is available again
    b(), c()
    assert redis_on.zcard("hold:dist:slots") == 0
    security.hold("dist:ttl", 1, ttl=1)  # never released, as when a stream is abandoned
    assert over(security.hold, "dist:ttl", 1, 1)
    time.sleep(2.2)
    security.hold("dist:ttl", 1, ttl=1)()


def test_limits_fall_back_to_this_process_when_redis_is_down(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")  # nothing listens there
    monkeypatch.setattr(security, "_redis", {"client": None, "down_until": 0.0})
    security.rate_limit("dist:down", 2)
    assert security.shared() is None and "dist:down" in security._hits  # failed once, now counted locally and not retried for 15 s
    security.rate_limit("dist:down", 2)
    assert over(security.rate_limit, "dist:down", 2)  # still a limit
    release = security.hold("dist:down", 1)
    assert over(security.hold, "dist:down", 1)
    release()


# ---------------------------------------------------------------- telemetry
def metric(text, metric_name, **labels):
    """The value of one sample in Prometheus text output, or None."""
    for line in text.splitlines():
        if line.startswith(metric_name + ("{" if labels else " ")) and all(f'{k}="{v}"' in line for k, v in labels.items()):
            return float(line.rsplit(" ", 1)[1])


def test_metrics_cover_requests_stages_queries_jobs_and_dependencies(admin, client):
    before = client.get("/metrics").text
    admin.upload("dist_metrics.txt", b"The telemetry fixture states that the reservoir valve is serviced every 14 months.")
    assert admin.ask("How often is the reservoir valve serviced?")["answer"]
    assert admin.get("/documents/999999").status_code == 404
    text = client.get("/metrics").text

    def grew(name, **labels):
        return (metric(text, name, **labels) or 0) > (metric(before, name, **labels) or 0)

    assert grew("http_request_duration_seconds_count", method="POST", route="/chat/ask", status="200")
    assert grew("http_request_duration_seconds_count", route="/documents/{doc_id}", status="404")  # the template, not /documents/999999
    labels = " ".join(re.findall(r"\{[^}]*\}", text))
    assert "999999" not in labels and "dist_metrics" not in labels and "reservoir" not in labels  # nothing a user typed becomes a label
    assert grew("rag_stage_duration_seconds_count", stage="search") and grew("rag_stage_duration_seconds_count", stage="generate")
    assert grew("rag_queries_total", kind="chat", outcome="ok")
    assert grew("job_duration_seconds_count", kind="ingest", outcome="done")
    assert metric(text, "jobs", state="queued") is not None and metric(text, "job_oldest_queued_seconds") is not None
    assert metric(text, "dependency_up", name="database") == 1 and metric(text, "dependency_up", name="vector_store") == 1
    assert client.get("/health").json()["database"] is True  # the same check feeds both


def test_model_calls_are_timed_and_failures_counted(monkeypatch):
    from app import providers, telemetry
    monkeypatch.undo()  # the real provider functions, not the suite's stand-in
    count = lambda outcome: telemetry.REGISTRY.get_sample_value("llm_request_duration_seconds_count", {"op": "chat", "outcome": outcome}) or 0  # noqa: E731
    ok, err = count("ok"), count("error")

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}

    tokens = telemetry.REGISTRY.get_sample_value("llm_tokens_total", {"direction": "in"}) or 0
    monkeypatch.setattr(providers.httpx, "post", lambda *a, **k: Resp())
    assert providers.chat([{"role": "user", "content": "x"}], usage={}) == "hi"
    monkeypatch.setattr(providers.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(providers.httpx.ConnectError("down")))
    down = telemetry.REGISTRY.get_sample_value("llm_unreachable_total") or 0
    try:
        with pytest.raises(providers.LLMDown):
            providers.chat([{"role": "user", "content": "x"}])
    finally:
        providers._llm_down_until.clear()  # the pause is for the next callers, not the next test
    assert (count("ok"), count("error")) == (ok + 1, err + 1)
    assert telemetry.REGISTRY.get_sample_value("llm_unreachable_total") == down + 1
    assert telemetry.REGISTRY.get_sample_value("llm_tokens_total", {"direction": "in"}) == tokens + 7


def test_job_carries_the_trace_of_the_request_that_queued_it(monkeypatch):
    """With an exporter configured, the upload request and the indexing job belong to one trace."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from app import telemetry
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "_tracer", provider.get_tracer("test"))
    assert telemetry.traceparent() == ""  # no request in progress
    with provider.get_tracer("test").start_as_current_span("POST /documents/upload-doc") as request:
        header = telemetry.traceparent()
        stage = telemetry.span("search", telemetry.context(), top_k=5, skipped=[1])  # non-scalar attributes are dropped, not sent
        stage.end()
    with telemetry.active_span("job.ingest", header, job_id="j1"):
        inner = trace.get_current_span().get_span_context()
    request_trace = request.get_span_context().trace_id
    assert format(request_trace, "032x") in header and inner.trace_id == request_trace
    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert spans["search"].parent.span_id == request.get_span_context().span_id and dict(spans["search"].attributes) == {"top_k": 5}
    assert spans["job.ingest"].context.trace_id == request_trace


def test_load_above_the_limit_is_refused_quickly_and_other_routes_stay_fast(admin, monkeypatch):
    """Under load beyond capacity the API used to queue every search until each took a minute and sign-in starved."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    from app import main, rag, telemetry
    from app.config import settings
    real = rag.retrieve

    def slow(*a, **k):
        time.sleep(1.2)
        return real(*a, **k)

    monkeypatch.setattr(rag, "retrieve", slow)
    monkeypatch.setattr(settings, "max_busy_requests", 2)
    monkeypatch.setattr(settings, "busy_wait_seconds", 0.3)
    before = telemetry.BUSY._value.get()
    from app import api
    # one organization may use every place; with the other tests' second organization counted (a 60 s cache) it gets half and the rest 429
    monkeypatch.setitem(api._orgs, "n", 1)
    monkeypatch.setitem(api._orgs, "at", time.monotonic())

    def search(_):
        t = time.perf_counter()
        r = admin.post("/search/explore", json={"query": "warranty period", "config": {"rerank": False}})
        return r.status_code, time.perf_counter() - t, r.headers.get("retry-after")

    with ThreadPoolExecutor(6) as pool:
        futures = [pool.submit(search, i) for i in range(6)]
        time.sleep(0.4)
        t = time.perf_counter()
        assert admin.get("/workspaces").status_code == 200  # not a limited route
        assert time.perf_counter() - t < 1
        results = [f.result() for f in futures]
    codes = sorted(c for c, _, _ in results)
    assert codes == [200, 200, 503, 503, 503, 503], codes
    assert all(took < 1 and retry == "2" for c, took, retry in results if c == 503), results  # refused fast, with a hint
    assert telemetry.BUSY._value.get() - before == 4
    assert main._busy == 0  # every place was given back
    monkeypatch.setattr(rag, "retrieve", real)
    assert admin.post("/search/explore", json={"query": "warranty period", "config": {"rerank": False}}).status_code == 200


def test_a_dependency_that_is_down_gives_503_and_the_vector_store_is_not_asked_again_at_once(admin, monkeypatch):
    """Measured under load: with the vector store stopped every search hung for seconds and failed as a 500."""
    import httpx
    from qdrant_client.http.exceptions import ResponseHandlingException
    from sqlalchemy.exc import OperationalError

    from app import rag, vectorstore
    calls = []

    def vector_store_gone(*a, **k):
        calls.append(1)
        vectorstore.client()  # what a real search does first
        raise ResponseHandlingException(httpx.ConnectError("name resolution failed"))

    monkeypatch.setattr(rag, "retrieve", vector_store_gone)
    q = {"query": "warranty period", "config": {"rerank": False}}
    r = admin.post("/search/explore", json=q)
    assert (r.status_code, r.headers["retry-after"]) == (503, "5") and "not answering" in r.json()["detail"]
    with pytest.raises(vectorstore.Unavailable):  # the breaker is open: no second slow failure
        vectorstore.client()
    assert admin.post("/search/explore", json=q).status_code == 503
    vectorstore._down_until = 0.0  # not monkeypatch: its undo would put the open breaker back for the next test
    vectorstore.client()

    def database_gone(*a, **k):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(rag, "retrieve", database_gone)
    r = admin.post("/search/explore", json=q)
    assert r.status_code == 503 and "connection refused" not in r.text  # no internals in the answer


# ---- findings of the review of this branch ----

def test_a_body_that_does_not_arrive_gets_408_and_takes_no_place(monkeypatch):
    """Eight unauthenticated connections sending one byte every few seconds could otherwise hold every place."""
    import asyncio

    from app import main
    monkeypatch.setattr(main, "BODY_SECONDS", 0.2)

    class Slow:
        method = "POST"

        class url:
            path = "/api/v1/chat/ask"

        async def body(self):
            await asyncio.sleep(30)

    async def handler(_):
        raise AssertionError("the request reached the application")

    r = asyncio.run(main.admission(Slow(), handler))
    assert r.status_code == 408 and main._busy == 0


def test_with_several_organizations_one_cannot_take_every_place(admin, monkeypatch):
    from app import api
    org = admin.get("/admin/org").json()["id"]
    q = {"query": "warranty period", "config": {"rerank": False}}
    monkeypatch.setattr(settings, "max_busy_requests", 2)  # the share of one organization is then one place
    monkeypatch.setattr(api, "_orgs", {"n": 2, "at": time.monotonic()})
    release = security.hold(f"busy:{org}", 1, local=True)  # a search of this organization is in progress
    try:
        r = admin.post("/search/explore", json=q)
        assert r.status_code == 429 and "your organization" in r.json()["detail"]
        r = admin.post("/chat/ask", json={"query": "What is the warranty period?"})
        assert r.status_code == 429
        assert admin.post("/chat/ask", json={"query": "What is the warranty period?"}).status_code == 429  # the user's own slot was given back
    finally:
        release()
    assert admin.post("/search/explore", json=q).status_code == 200
    monkeypatch.setattr(api, "_orgs", {"n": 1, "at": time.monotonic()})  # alone, it may use everything
    held = [security.hold(f"busy:{org}", 1, local=True)]
    try:
        assert admin.post("/search/explore", json=q).status_code == 200
    finally:
        held[0]()


def test_a_hung_job_stops_renewing_its_lease(admin, idle_workers, monkeypatch):
    fresh, hung = make_jobs(admin, 2, status="running", locked_by=ingest.WORKER, locked_until=now() + timedelta(seconds=5))
    monkeypatch.setattr(ingest, "_mine", {fresh: time.monotonic(), hung: time.monotonic() - settings.job_max_seconds - 1})
    ingest._renew()
    with SessionLocal() as db:
        left = lambda j: (db.get(Job, j).locked_until.replace(tzinfo=None) - now().replace(tzinfo=None)).total_seconds()  # noqa: E731
        assert left(fresh) > settings.job_lease_seconds - 10  # renewed
        assert left(hung) < 6  # left to run out: another worker takes the job


def test_the_method_label_of_request_metrics_is_a_fixed_set(client):
    from app import telemetry
    client.request("PROPFIND", "/health")
    text = telemetry.generate_latest().decode()
    assert 'method="OTHER"' in text and "PROPFIND" not in text


def test_a_place_is_given_back_when_the_response_cannot_be_sent(monkeypatch):
    """Found by review of the pull request: the place was released when the response body finished streaming, so a
    response whose headers could not be sent (or whose task was cancelled first) kept its place until a restart."""
    import asyncio

    from starlette.responses import StreamingResponse

    from app import main
    monkeypatch.setattr(main, "_busy", 0)

    class Search:
        method = "POST"

        class url:
            path = "/api/v1/search/explore"

        async def body(self):
            return b"{}"

    async def handler(_):
        async def chunks():
            yield b"x"
        return StreamingResponse(chunks())

    async def gone(message):
        raise RuntimeError("the client went away")

    async def run():
        response = await main.admission(Search(), handler)
        assert main._busy == 1  # held while the response is being sent
        with pytest.raises(RuntimeError):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, gone)

    asyncio.run(run())
    assert main._busy == 0


def test_a_model_is_loaded_from_the_cache_first_and_a_failed_fetch_can_be_retried():
    """Found on the Linux host check: a job failed for good while the model hub was not answering."""
    from app import providers
    calls = []

    class Cached:
        def __init__(self, name, local_files_only=False, **kw):
            calls.append(local_files_only)

    class Unreachable:
        def __init__(self, name, local_files_only=False, **kw):
            calls.append(local_files_only)
            raise ValueError("Could not load model from any source")

    providers._load(Cached, "m")
    assert calls == [True]  # no second call: nothing was asked of the hub
    with pytest.raises(RuntimeError, match="could not fetch the model m"):  # not ValueError: the job runner retries it
        providers._load(Unreachable, "m")
    assert calls == [True, True, False]
