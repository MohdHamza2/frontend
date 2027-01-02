"""The Python client in sdk/python against the real application (in process)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "sdk" / "python"))
from rag_client import RagClient, RagError  # noqa: E402


@pytest.fixture
def key(admin):
    made = admin.post("/apikeys", json={"name": "sdk test", "scopes": ["read", "query", "write"]}).json()
    yield made["key"]
    admin.delete(f"/apikeys/{made['id']}")


def test_client_uploads_searches_asks_and_deletes(client, admin, key):
    rag = RagClient("", key, client=client)
    doc = rag.upload("sdk_pump.txt", b"The SDK test pump SP-77 is inspected every 45 days by the facilities team.")
    assert doc["status"] == "SUCCESS" and any(d["filename"] == "sdk_pump.txt" for d in rag.documents())
    hits = rag.search("How often is pump SP-77 inspected?", rerank=False)
    assert hits and hits[0]["filename"] == "sdk_pump.txt"
    answer = rag.ask("How often is the SDK test pump SP-77 inspected?")
    assert answer.text and answer.session_id and any(s["filename"] == "sdk_pump.txt" for s in answer.sources) and "confidence" in answer.meta
    follow = rag.ask("And who inspects it?", session_id=answer.session_id)
    assert follow.session_id == answer.session_id
    events = [e["type"] for e in rag.ask_stream("How often is pump SP-77 inspected?")]
    assert events[0] == "session" and events[-1] == "final" and "content" in events
    grid = rag.grid([doc["document_id"]], ["How often is pump SP-77 inspected?"])
    assert grid["status"] == "done" and "45 days" in grid["rows"][0]["cells"][0]["answer"]
    kept = rag.watch("How often is pump SP-77 inspected?", every_hours=12)
    assert kept["every_hours"] == 12 and kept["id"] in [w["id"] for w in rag.watches()]
    with pytest.raises(RagError) as e:
        rag.grid([10**9], ["How often is pump SP-77 inspected?"])
    assert e.value.status == 422
    client.delete(f"/api/v1/watches/{kept['id']}", headers={"Authorization": f"Bearer {key}"})
    rag.delete(doc["document_id"])
    assert not any(d["filename"] == "sdk_pump.txt" for d in rag.documents())


def test_client_names_a_workspace_and_saves_the_export(client, admin, tmp_path):
    import zipfile
    made = admin.post("/apikeys", json={"name": "sdk admin", "scopes": ["read", "write", "admin"]}).json()
    rag = RagClient("", made["key"], client=client)
    wid = admin.post("/workspaces", json={"name": "SDK space"}).json()["id"]
    try:
        assert wid in {w["id"] for w in rag.workspaces()}
        doc = rag.upload("sdk_space.txt", b"The SDK space note says valve V-9 is green.", workspace_id=wid)
        assert [d["filename"] for d in rag.documents(wid)] == ["sdk_space.txt"] and all(d["id"] != doc["document_id"] for d in rag.documents())
        z = zipfile.ZipFile(rag.export(tmp_path / "out.zip"))
        assert any(n.endswith("sdk_space.txt") for n in z.namelist()) and "manifest.json" in z.namelist()
    finally:
        admin.delete(f"/workspaces/{wid}")
        admin.delete(f"/apikeys/{made['id']}")


def test_client_reports_refusals_and_waits_when_told_to(client, key, admin, monkeypatch):
    with pytest.raises(RagError) as bad:
        RagClient("", "rk_not_a_key", client=client).documents()
    assert bad.value.status == 401
    with pytest.raises(RagError) as kind:
        RagClient("", key, client=client).upload("tool.exe", b"MZ")
    assert kind.value.status == 415 and kind.value.detail
    read_only = admin.post("/apikeys", json={"name": "sdk read", "scopes": ["read"]}).json()
    with pytest.raises(RagError) as scope:
        RagClient("", read_only["key"], client=client).search("pump")
    assert scope.value.status == 403
    admin.delete(f"/apikeys/{read_only['id']}")
    # busy: the server says when to come back, the client waits that long and tries again
    import rag_client
    from app import main
    waits = []
    # the client's own clock only: rag_client.time is the time module, and patching its sleep makes every background loop
    # of the application (a running job's heartbeat sleeps 30 s) spin without pause for as long as this test runs
    import time
    import types
    monkeypatch.setattr(rag_client, "time", types.SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=lambda s: (waits.append(s), monkeypatch.setattr(main, "_busy", 0))))
    monkeypatch.setattr(main.settings, "busy_wait_seconds", 0)
    monkeypatch.setattr(main, "_busy", main.settings.max_busy_requests)
    assert isinstance(RagClient("", key, client=client).search("pump", rerank=False), list) and waits == [2]
