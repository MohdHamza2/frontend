"""Regression tests for the security review of the merged platform (one test per finding, then the wider audit)."""
import json
from contextlib import contextmanager

import pytest
from fastapi import HTTPException

from app import api, providers
from app.db import User
from app.security import ROLE_SCOPES, Ctx
from conftest import Api

PAGE = b"<html><body><h1>On-call</h1><p>The on-call bonus for the payroll rota is 412 credits per week.</p></body></html>"


def events(resp):
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


def doc_id(api_, name):
    return next(d["id"] for d in api_.get("/documents").json() if d["filename"] == name)


# ---------------------------------------------------------------- 1. URL import keeps the chosen visibility
def test_url_import_keeps_department_acl(admin, people, monkeypatch):
    hr, viewer = people
    monkeypatch.setattr(api, "fetch_public", lambda url, limit: (PAGE, "text/html", url))
    r = admin.post("/documents/import-url", json={"url": "https://wiki.example.com/payroll/oncall", "visibility": "department", "department": "HR"})
    assert r.status_code == 200, r.text
    admin.wait(r.json()["task_id"])
    d = admin.get(f"/documents/{r.json()['document_id']}").json()
    assert d["acl"][0] == "dept:hr" and "org" not in d["acl"]
    assert viewer.get(f"/documents/{d['id']}").status_code == 404 and hr.get(f"/documents/{d['id']}").status_code == 200
    hits = viewer.post("/search/explore", json={"query": "on-call bonus payroll rota"}).json()
    assert all(x["filename"] != d["filename"] for stage in hits["stages"].values() for x in stage)
    assert admin.post("/documents/import-url", json={"url": "https://wiki.example.com/x", "visibility": "everyone"}).status_code == 422


def test_blank_department_is_not_a_shared_principal():
    nobody = Ctx(User(id=7, org_id=1, role="editor", department="  "), ROLE_SCOPES["editor"], "session")
    assert not any(p.startswith("dept:") for p in nobody.principals)
    with pytest.raises(HTTPException) as e:
        api._acl(nobody, "department", "")
    assert e.value.status_code == 422
    assert Ctx(User(id=8, org_id=1, role="viewer", department="HR"), ROLE_SCOPES["viewer"], "session").principals[-1] == "dept:hr"


# ---------------------------------------------------------------- 2. SSRF: the fetch goes to the address that was checked
class FakeResp:
    def __init__(self, status=200, headers=None, body=PAGE):
        self.status_code, self.headers, self.body = status, headers or {"content-type": "text/html"}, body

    def iter_bytes(self):
        yield self.body


def fake_net(monkeypatch, dns, responses):
    """dns: host -> list of addresses per successive lookup. responses: one FakeResp per request. Returns the recorded calls."""
    calls = {"dns": [], "http": []}

    def getaddrinfo(host, port, *a, **k):
        calls["dns"].append(host)
        answers = dns.get(host, [[host]])
        addrs = answers[min(len(answers) - 1, calls["dns"].count(host) - 1)]
        return [(2, 1, 6, "", (addr, port)) for addr in addrs]

    class Client:
        def __init__(self, **kw):
            calls["client"] = kw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        @contextmanager
        def stream(self, method, url, **kw):
            calls["http"].append({"url": url, **kw})
            yield responses[len(calls["http"]) - 1]

    monkeypatch.setattr(api.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(api.httpx, "Client", Client)
    return calls


def test_url_fetch_is_pinned_against_dns_rebinding(monkeypatch):
    # an attacker's resolver answers with a public address first and a private one on every later lookup
    calls = fake_net(monkeypatch, {"rebind.example": [["93.184.216.34"], ["127.0.0.1"]]}, [FakeResp()])
    data, ctype, final = api.fetch_public("https://rebind.example/page", 10**6)
    req = calls["http"][0]
    assert data == PAGE and calls["dns"] == ["rebind.example"]  # resolved once; the connection never re-resolves the name
    assert req["url"].host == "93.184.216.34" and req["headers"]["Host"] == "rebind.example" and req["extensions"]["sni_hostname"] == "rebind.example"
    assert calls["client"]["follow_redirects"] is False and calls["client"]["trust_env"] is False


@pytest.mark.parametrize("addrs", [["127.0.0.1"], ["93.184.216.34", "10.0.0.8"], ["100.64.0.1"], ["::ffff:127.0.0.1"], ["::1"], ["169.254.169.254"], ["0.0.0.0"], []])
def test_non_public_addresses_are_refused(monkeypatch, addrs):
    calls = fake_net(monkeypatch, {"evil.example": [addrs]}, [FakeResp()])
    with pytest.raises(HTTPException) as e:
        api.fetch_public("http://evil.example/", 10**6)
    assert e.value.status_code == 422 and calls["http"] == []  # refused before any connection is made


def test_redirects_are_revalidated_and_bounded(monkeypatch):
    calls = fake_net(monkeypatch, {"pub.example": [["93.184.216.34"]]}, [FakeResp(302, {"location": "http://169.254.169.254/latest/meta-data"})])
    with pytest.raises(HTTPException) as e:
        api.fetch_public("http://pub.example/", 10**6)
    assert e.value.status_code == 422 and len(calls["http"]) == 1  # the internal hop is never requested
    calls = fake_net(monkeypatch, {"pub.example": [["93.184.216.34"]]}, [FakeResp(301, {"location": "/next"})] * 5)
    with pytest.raises(HTTPException, match="Too many redirects"):
        api.fetch_public("http://pub.example/", 10**6)
    calls = fake_net(monkeypatch, {"pub.example": [["93.184.216.34"]]}, [FakeResp(301, {"location": "https://pub.example/final"}), FakeResp()])
    assert api.fetch_public("http://pub.example/", 10**6)[2] == "https://pub.example/final"
    fake_net(monkeypatch, {"pub.example": [["93.184.216.34"]]}, [FakeResp()])
    with pytest.raises(HTTPException) as e:
        api.fetch_public("http://pub.example/", 10)  # size cap still applies
    assert e.value.status_code == 413


# ---------------------------------------------------------------- 3. search exploration counts against the daily quota
def test_search_explore_respects_daily_quota(admin):
    assert admin.patch("/admin/org", json={"quotas": {"daily_queries": 0}}).status_code == 200
    try:
        assert admin.post("/search/explore", json={"query": "annual leave"}).status_code == 402
        assert admin.post("/compare", json={"doc_a": 1, "doc_b": 2}).status_code == 402
    finally:
        admin.patch("/admin/org", json={"quotas": {"daily_queries": 100000}})
    assert admin.post("/search/explore", json={"query": "annual leave"}).status_code == 200


# ---------------------------------------------------------------- 4. agent table tools honour the selected documents
def test_agent_table_tools_respect_selected_documents(admin, monkeypatch):
    assert admin.upload("sec_orders.csv", b"region,amount\nnorth,10\nsouth,32\n").status_code == 200
    assert admin.upload("sec_note.txt", b"The quarterly review meeting for the orders team is on the third Tuesday.").status_code == 200
    orders, note = doc_id(admin, "sec_orders.csv"), doc_id(admin, "sec_note.txt")

    def scripted(messages, model="", max_tokens=0, usage=None):
        step = sum(m["role"] == "assistant" for m in messages)
        return [{"tool": "list_tables"}, {"tool": "sql", "doc_id": orders, "query": "SELECT 1"}, {"tool": "final", "answer": "done"}][step]

    monkeypatch.setattr(providers, "chat_json", scripted)
    limited = [e for e in admin.ask("total orders?", mode="agent", doc_ids=[note])["events"] if e["type"] == "tool"]
    assert limited[0]["output"] == "[]" and "inaccessible" in limited[1]["output"]
    free = [e for e in admin.ask("total orders?", mode="agent", doc_ids=[note, orders])["events"] if e["type"] == "tool"]
    assert "sec_orders.csv" in free[0]["output"] and free[1]["output"].startswith('{"columns"')


# ---------------------------------------------------------------- 5. a chat session never crosses workspaces
def test_chat_session_is_bound_to_its_workspace(admin):
    other = admin.post("/workspaces", json={"name": "Second space"}).json()["id"]
    try:
        first = admin.ask("How many days of annual leave do employees get?")
        sid = next(e["session_id"] for e in first["events"] if e["type"] == "session")
        same = admin.ask("And sick days?", session_id=sid)
        assert next(e["session_id"] for e in same["events"] if e["type"] == "session") == sid
        crossed = admin.ask("And sick days?", session_id=sid, workspace_id=other)
        new_sid = next(e["session_id"] for e in crossed["events"] if e["type"] == "session")
        assert new_sid != sid
        assert len(admin.get(f"/chat/sessions/{sid}").json()["messages"]) == 4  # nothing was appended to the old workspace's session
        assert admin.get(f"/chat/sessions/{new_sid}").json()["workspace_id"] == other
    finally:
        assert admin.delete(f"/workspaces/{other}").status_code == 200


# ---------------------------------------------------------------- 6. editors change only what they uploaded
def test_only_uploader_or_admin_can_change_a_document(client, admin, people):
    hr, viewer = people
    shared = doc_id(admin, "sec_note.txt")  # org-visible, uploaded by the admin
    assert hr.get(f"/documents/{shared}").status_code == 200
    before = admin.get(f"/documents/{shared}").json()["meta"]
    for call in (hr.post(f"/documents/{shared}/reindex", json={"chunk_size": 150}), hr.post(f"/documents/{shared}/graph"),
                 hr.patch(f"/documents/{shared}", json={"visibility": "private"}), hr.delete(f"/documents/{shared}")):
        assert call.status_code == 403, call.text
    assert admin.get(f"/documents/{shared}").json()["meta"] == before
    assert viewer.post(f"/documents/{shared}/reindex", json={}).status_code == 403
    assert hr.upload("sec_hr_own.txt", b"The HR helpdesk is open from nine to five on weekdays.").status_code == 200
    own = doc_id(hr, "sec_hr_own.txt")
    r = hr.post(f"/documents/{own}/reindex", json={"chunk_size": 200})
    assert r.status_code == 200 and hr.wait(r.json()["task_id"])["status"] == "SUCCESS"
    # an admin's write-only API key is an editor credential, not an admin one
    key = admin.post("/apikeys", json={"name": "writer", "scopes": ["read", "query", "write"]}).json()
    k = Api(client, key["key"])
    assert k.post(f"/documents/{own}/reindex", json={}).status_code == 403 and k.delete(f"/documents/{own}").status_code == 403
    r = admin.post(f"/documents/{own}/reindex", json={})
    assert r.status_code == 200 and admin.wait(r.json()["task_id"])["status"] == "SUCCESS"
    admin.delete(f"/apikeys/{key['id']}")
