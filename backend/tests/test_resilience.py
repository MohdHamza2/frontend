"""What the platform does when a part of it is missing: the language model, or the process that was working out a report."""
import threading
import time
from datetime import timedelta

import pytest

from app import health, providers, rag
from app.config import settings
from app.db import HealthReport, SessionLocal, now

REAL_STREAM, REAL_CHAT = providers.chat_stream, providers.chat  # taken at import, before conftest's stand-in replaces them


@pytest.fixture
def no_model(monkeypatch):
    monkeypatch.setattr(providers, "chat_stream", REAL_STREAM)
    monkeypatch.setattr(providers, "chat", REAL_CHAT)
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:9/v1")  # nothing listens on the discard port
    providers._llm_down_until = 0.0
    yield
    providers._llm_down_until = 0.0


def test_without_the_model_a_question_gets_the_passages_themselves(admin, no_model):
    out = admin.ask("How many days of annual leave do employees get?")
    assert out["types"][-1] == "final" and "error" not in out["types"]
    assert out["answer"].startswith(rag.DEGRADED) and "24 days of paid annual leave" in out["answer"] and "[1]" in out["answer"]
    final = out["final"]
    assert final["degraded"] == "model_unavailable" and not final["abstained"]
    assert final["verification"]["citation_correctness"] == 1 and not final["verification"]["uncited"]  # quotes, each with its source
    t = time.time()  # the second caller is told at once, without trying the address again
    with pytest.raises(providers.LLMDown):
        providers.chat([{"role": "user", "content": "x"}], timeout=30)
    assert time.time() - t < 0.5
    # a follow-up needs the model to rewrite it; without the model the search runs on the words as asked
    hist = admin.ask("And how is it approved?", history=[{"role": "user", "content": "How many days of annual leave do employees get?"}, {"role": "assistant", "content": "25 days."}])
    assert hist["final"]["degraded"] == "model_unavailable"


def test_work_that_needs_the_model_says_so(admin, no_model):
    out = admin.ask("What does the AR-7 weigh and which controller drives it?", mode="research")
    assert out["types"][-1] == "error" and "language model cannot be reached" in out["events"][-1]["content"]


def test_a_gateway_error_counts_as_unreachable_and_an_answer_cut_short_is_an_error(monkeypatch):
    import httpx

    class Gone:
        status_code = 503
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(providers, "chat_stream", REAL_STREAM)
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Gone())
    providers._llm_down_until = 0.0
    try:
        with pytest.raises(providers.LLMDown):
            list(providers.chat_stream([{"role": "user", "content": "x"}]))
        assert providers._llm_down_until > time.monotonic()
        providers._llm_down_until = 0.0

        class Cut(Gone):
            status_code = 200
            def iter_lines(self):
                yield 'data: {"choices": [{"delta": {"content": "Employees get"}}]}'
                raise httpx.ReadError("connection reset")

        monkeypatch.setattr(httpx, "stream", lambda *a, **k: Cut())
        got = []
        with pytest.raises(providers.LLMDown):
            for d in providers.chat_stream([{"role": "user", "content": "x"}]):
                got.append(d)
        assert got == ["Employees get"]
    finally:
        providers._llm_down_until = 0.0


def test_a_report_whose_process_died_is_noticed_and_can_be_run_again(admin, monkeypatch):
    ws = admin.get("/workspaces").json()[0]["id"]
    with SessionLocal() as db:
        db.query(HealthReport).filter_by(workspace_id=ws).delete()
        dead = HealthReport(org_id=1, workspace_id=ws, status="running", data={"scanned": {"deep": False}, "beat": (now() - timedelta(seconds=health.STALE_S + 5)).isoformat()})
        db.add(dead)
        db.commit()
        dead_id = dead.id
    seen = admin.get("/knowledge/health").json()["latest"]
    assert seen["id"] == dead_id and seen["status"] == "failed" and "Interrupted" in seen["error"]

    # one that is alive says so while it works, and a second cannot be started beside it
    monkeypatch.setattr(health, "BEAT_S", 0.05)
    go, beats = threading.Event(), []

    def slow(db, ws, deep=False):
        go.wait(10)
        return {"summary": {}, "scanned": {}}

    monkeypatch.setattr(health, "build", slow)
    r = admin.post("/knowledge/health")
    assert r.status_code == 200, r.text
    try:
        for _ in range(100):
            with SessionLocal() as db:
                beats.append(db.get(HealthReport, r.json()["id"]).data.get("beat"))
            if beats[-1]:
                break
            time.sleep(0.05)
        assert beats[-1], "a running report wrote no sign of life"
        assert admin.post("/knowledge/health").status_code == 409
    finally:
        go.set()
    for _ in range(100):
        if admin.get("/knowledge/health").json()["latest"]["status"] == "done":
            break
        time.sleep(0.05)
    assert admin.get("/knowledge/health").json()["latest"]["status"] == "done"
