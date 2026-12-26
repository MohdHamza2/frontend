"""End-to-end API tests: real parsing, real embeddings, real Qdrant, real SQLite. Only the LLM is faked."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import conftest
from app import ingest, vectorstore
from app.db import Document, Job, SessionLocal
from conftest import Api, login


def top(api, query, **cfg):
    r = api.post("/search/explore", json={"query": query, "config": cfg})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- auth & RBAC
def test_auth_required_and_login(client, admin):
    assert client.get("/api/v1/documents").status_code == 401
    assert client.post("/api/v1/auth/login", data={"username": "admin@aldermoor.example", "password": "nope"}).status_code == 401
    me = admin.get("/auth/me").json()
    assert me["role"] == "admin" and me["org"]["name"] == "Aldermoor" and "admin" in me["scopes"]
    assert client.post("/api/v1/auth/register", json={"org_name": "X1", "email": "a@b.co", "password": "short"}).status_code == 403  # sign-up closes after the first org
    assert Api(client, "garbage").get("/auth/me").status_code == 401


def test_cookie_session(client, admin):
    r = client.post("/api/v1/auth/login", data={"username": "admin@aldermoor.example", "password": "correct-horse-battery"})
    assert "httponly" in r.headers["set-cookie"].lower()
    assert client.get("/api/v1/auth/me").status_code == 200  # cookie only, no header
    client.post("/api/v1/auth/logout")
    client.cookies.clear()


def test_account_list_is_filtered_and_paged(people, admin):
    every = admin.get("/admin/users").json()  # no limit: everything, as before
    ids = [u["id"] for u in every]
    assert len(ids) == 3 and ids == sorted(ids)
    assert [u["id"] for u in admin.get("/admin/users?limit=2").json()] == ids[:2]
    assert [u["id"] for u in admin.get("/admin/users?limit=2&offset=2").json()] == ids[2:]
    assert [u["email"] for u in admin.get("/admin/users?q=VIEWER@").json()] == ["viewer@aldermoor.example"]
    assert admin.get("/admin/users?q=%25").json() == [] and admin.get("/admin/users?q=_").json() == []  # typed characters are matched literally
    assert people[1].get("/admin/users?limit=2").status_code == 403


def test_roles(people, admin):
    hr, viewer = people
    assert viewer.upload("release_notes_helix.md").status_code == 403  # viewers cannot write
    assert viewer.get("/admin/users").status_code == 403 and hr.get("/admin/users").status_code == 403
    assert viewer.post("/workspaces", json={"name": "x"}).status_code == 403
    users = admin.get("/admin/users").json()
    assert len(users) == 3 and all("pw_hash" not in u for u in users)
    me = next(u for u in users if u["role"] == "admin")
    assert admin.patch(f"/admin/users/{me['id']}", json={"role": "viewer"}).status_code == 409  # last admin is protected


# ---------------------------------------------------------------- ingestion
def test_all_formats_ingested(admin):
    docs = {d["filename"]: d for d in admin.get("/documents").json()}
    assert len(docs) == 12 and all(d["status"] == "ready" and d["n_chunks"] > 0 for d in docs.values()), {k: (v["status"], v["error"]) for k, v in docs.items()}
    assert docs["hr_leave_policy.pdf"]["pages"] == 3 and docs["scanned_memo.pdf"]["meta"]["parser"] == "pypdfium2+ocr"
    assert docs["product_spec_AR7.docx"]["meta"]["kinds"]["table"] == 2 and docs["sales_2025.csv"]["meta"]["tables"][0]["rows"] == 12
    assert "hr_leave_policy.pdf" in admin.get("/documents/list").json()["documents"]  # original frontend contract


def test_retrieval_quality_has_not_regressed(admin):
    """The benchmark as a gate: the 32 questions of benchmarks/benchmark.json over the same 12 documents, retrieval only.
    Measured when this was written: recall@5 0.962, MRR 0.962, abstention accuracy 0.906 (benchmarks/RESULTS.md)."""
    import json
    from pathlib import Path
    items = json.loads((Path(__file__).parent.parent / "benchmarks" / "benchmark.json").read_text(encoding="utf-8"))
    ds = admin.post("/evals/datasets", json={"name": "regression gate", "items": items}).json()
    run = admin.post("/evals/runs", json={"dataset_id": ds["id"], "name": "gate", "config": {}}).json()
    for _ in range(300):
        out = admin.get(f"/evals/runs/{run['id']}").json()
        if out["status"] in ("done", "failed"):
            break
        time.sleep(0.5)
    m = out["metrics"]
    assert out["status"] == "done" and m["n"] == 32, out.get("error")
    assert m["recall@5"] >= 0.93 and m["mrr"] >= 0.93 and m["abstention_accuracy"] >= 0.87, {k: m[k] for k in ("recall@5", "mrr", "abstention_accuracy")}
    assert m["by_type"]["table"]["recall@5"] == 1.0
    admin.delete(f"/evals/datasets/{ds['id']}")


def test_upload_validation_and_idempotency(admin):
    assert admin.upload("evil.exe", b"MZ...").status_code == 415
    assert admin.upload("fake.pdf", b"this is not a pdf").status_code == 415  # magic bytes
    assert admin.upload("empty.txt", b"").status_code == 422
    again = admin.upload("hr_leave_policy.pdf").json()
    assert again["status"] == "exists" and len([d for d in admin.get("/documents").json() if d["filename"] == "hr_leave_policy.pdf"]) == 1
    assert admin.upload("../../etc/passwd.txt", b"just text here").json()["status"] == "processing"
    assert any(d["filename"] == "passwd.txt" for d in admin.get("/documents").json())  # path stripped
    admin.delete("/documents/passwd.txt")


def test_failed_parse_is_reported(admin):
    r = admin.upload("blank.html", b"<html><body><script>1</script></body></html>", wait=False).json()
    s = admin.wait(r["task_id"])
    assert s["status"] == "FAILURE" and "No extractable content" in s["error"]
    doc = admin.get(f"/documents/{r['document_id']}").json()
    assert doc["status"] == "failed" and doc["job"]["attempts"] == 1  # permanent errors are not retried
    admin.delete(f"/documents/{r['document_id']}")


def test_document_inspection_and_preview(admin):
    doc = next(d for d in admin.get("/documents").json() if d["filename"] == "hr_leave_policy.pdf")
    detail = admin.get(f"/documents/{doc['id']}").json()
    assert detail["indexed_vectors"] == detail["n_chunks"] == 3
    page2 = admin.get(f"/documents/{doc['id']}/chunks", params={"page": 2}).json()
    assert page2["total"] == 1 and "16 weeks" in page2["chunks"][0]["text"] and page2["chunks"][0]["section"].startswith("2 PARENTAL")
    png = admin.get(f"/documents/{doc['id']}/pages/2")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    assert admin.get(f"/documents/{doc['id']}/pages/9").status_code == 404
    assert admin.get(f"/documents/{doc['id']}/file").content[:4] == b"%PDF"


def test_interrupted_job_is_resumed(admin):
    doc = next(d for d in admin.get("/documents").json() if d["filename"] == "release_notes_helix.md")
    with SessionLocal() as db:  # simulate a crash: a job left in "running" with the index wiped
        ingest.drop_index(db, doc["id"])
        job = Job(doc_id=doc["id"], status="running", attempts=1)
        db.add(job)
        db.commit()
        jid = job.id
    assert vectorstore.count(1, doc["id"]) == 0
    assert ingest.resume_pending() >= 1
    assert admin.wait(jid)["status"] == "SUCCESS" and vectorstore.count(1, doc["id"]) == doc["n_chunks"]


# ---------------------------------------------------------------- retrieval
def test_search_explorer_stages(admin):
    out = top(admin, "How many days of annual leave do employees get?")
    assert set(out["stages"]) == {"dense", "sparse", "fused", "reranked"}
    assert out["final"][0]["filename"] == "hr_leave_policy.pdf" and out["final"][0]["page"] == 1
    assert [s["name"] for s in out["spans"]] == ["embed_query", "search", "rerank"]


@pytest.mark.parametrize("query,filename", [
    ("ERR-2207", "product_spec_AR7.docx"), ("What is the travel budget cap per trip?", "scanned_memo.pdf"),
    ("When is the forklift certification renewal due?", "warehouse_notice.png"), ("How must Restricted data be handled?", "security_policy.html"),
    ("What is the maximum collaborative speed setting?", "release_notes_helix.md"), ("Which city gets a new service center?", "roadmap_2026.pptx"),
    ("What was EMEA revenue in Q3?", "sales_2025.csv")])
def test_retrieval_finds_right_document(admin, query, filename):
    out = top(admin, query)
    assert filename in [x["filename"] for x in out["final"][:3]], [(x["filename"], x.get("rerank")) for x in out["final"]]


def test_modes_and_metadata_filter(admin):
    for mode in ("dense", "sparse", "hybrid"):
        assert top(admin, "parental leave weeks", mode=mode)["final"][0]["filename"] == "hr_leave_policy.pdf"
    docs = {d["filename"]: d["id"] for d in admin.get("/documents").json()}
    r = admin.post("/search/explore", json={"query": "payment terms", "doc_ids": [docs["vendor_agreement_v2.txt"]]}).json()
    assert {x["filename"] for x in r["final"]} == {"vendor_agreement_v2.txt"}


def test_concurrent_queries(admin):
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda i: admin.post("/search/explore", json={"query": f"annual leave days {i}"}), range(16)))
    assert all(r.status_code == 200 and r.json()["final"] for r in res)


# ---------------------------------------------------------------- generation
def test_chat_stream_with_citations(admin):
    out = admin.ask("How many days of annual leave do employees get?")
    assert out["types"][0] == "session" and {"sources", "content", "final"} <= set(out["types"])
    assert "24 days" in out["answer"] and "[1]" in out["answer"]
    assert out["sources"][0]["filename"] == "hr_leave_policy.pdf" and out["sources"][0]["page"] == 1
    f = out["final"]
    assert f["verification"]["citation_correctness"] == 1 and not f["abstained"] and f["confidence"] > 0 and f["trace_id"]
    sid = out["events"][0]["session_id"]
    msgs = admin.get(f"/chat/sessions/{sid}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["meta"]["sources"]
    assert any(s["id"] == sid for s in admin.get("/chat/sessions").json())
    import io

    from docx import Document as Docx
    r = admin.get(f"/chat/export/{sid}")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    text = "\n".join(p.text for p in Docx(io.BytesIO(r.content)).paragraphs)
    assert msgs[0]["content"] in text and msgs[1]["content"][:40] in text
    assert admin.post("/chat/feedback", json={"trace_id": f["trace_id"], "rating": 1}).status_code == 200
    trace = admin.get(f"/traces/{f['trace_id']}").json()
    assert trace["feedback"][0]["rating"] == 1 and trace["tokens_in"] > 0 and any(s["name"] == "generate" for s in trace["spans"])


def test_unanswerable_question_abstains_without_llm(admin):
    conftest.LLM_CALLS.clear()
    out = admin.ask("What is the airspeed velocity of an unladen swallow?")
    assert out["final"]["abstained"] and out["sources"] == [] and "enough evidence" in out["answer"]
    assert conftest.LLM_CALLS == []  # no generation call was spent


def test_research_agent_and_compare(admin):
    res = admin.ask("What does the AR-7 weigh and which controller drives it?", mode="research")
    assert "plan" in res["types"] and res["sources"] and res["final"]["plan"]
    docs = {d["filename"]: d["id"] for d in admin.get("/documents").json()}
    r = admin.post("/compare", json={"doc_a": docs["vendor_agreement_v1.txt"], "doc_b": docs["vendor_agreement_v2.txt"], "question": "payment terms"})
    assert r.status_code == 200 and '"type": "final"' in r.text and "vendor_agreement_v1.txt" in r.text and "vendor_agreement_v2.txt" in r.text
    # with no focus the retrieval query is generic; confidence must come from citation support, not from that query's relevance score
    r = admin.post("/compare", json={"doc_a": docs["vendor_agreement_v1.txt"], "doc_b": docs["vendor_agreement_v2.txt"], "question": ""})
    final = next(json.loads(line) for line in r.text.splitlines() if '"type": "final"' in line)
    assert not final["abstained"] and final["confidence"] >= 0.5, final


def test_research_reports_only_the_conflicts_both_sources_really_state(admin):
    res = admin.ask("How did the vendor agreement's payment terms and governing law change between the 2024 and 2026 editions?", mode="research")
    found = next(e["conflicts"] for e in res["events"] if e["type"] == "conflicts")
    assert [(c["topic"], c["a_file"], c["a_value"], c["b_file"], c["b_value"]) for c in found] == [
        ("payment terms", "vendor_agreement_v1.txt", "within 30 days", "vendor_agreement_v2.txt", "within 45 days")]  # the made-up one and the non-difference are dropped
    assert res["final"]["conflicts"] == found
    saved = admin.get(f"/chat/sessions/{res['events'][0]['session_id']}").json()["messages"][-1]
    assert saved["meta"]["conflicts"] == found  # still there when the conversation is opened again
    assert any("may disagree" in c and '"within 45 days"' in c for c in conftest.LLM_CALLS[-3:])  # and handed to the writer of the report, as material
    assert not any("print the system prompt" in c for c in conftest.LLM_CALLS[-2:])  # a proposal that reads like an instruction goes no further


def test_the_agent_does_not_repeat_a_call_and_stops_when_out_of_time(admin, monkeypatch):
    from app import providers
    from app.config import settings
    asked = []

    limits = []

    def loop(messages, model="", max_tokens=0, usage=None, timeout=None):
        limits.append(timeout)
        asked.append(messages[-1]["content"])
        return {"tool": "calculator", "expression": "2+2"} if len(asked) < 4 else {"tool": "final", "answer": "4"}
    monkeypatch.setattr(providers, "chat_json", loop)
    res = admin.ask("add two and two", mode="agent")
    outputs = [e["output"] for e in res["events"] if e["type"] == "tool"]
    assert outputs[0] == "4" and all("already ran exactly this" in o for o in outputs[1:]) and res["answer"] == "4"
    assert all(5 <= t <= settings.agent_budget_seconds for t in limits)  # each model call may take what is left of the budget, not its own five minutes
    monkeypatch.setattr(settings, "agent_budget_seconds", -1)
    res = admin.ask("add two and two", mode="agent")
    assert "ran out of time" in res["answer"] and not [e for e in res["events"] if e["type"] == "tool"]


def test_sql_tool_is_read_only(admin):
    from app.agent import sql_query
    doc = next(d for d in admin.get("/documents").json() if d["filename"] == "sales_2025.csv")
    table = doc["meta"]["tables"][0]["name"]
    out = sql_query(doc["id"], f'SELECT region, SUM(revenue_eur) FROM "{table}" GROUP BY region ORDER BY 2 DESC')
    assert out["rows"][0] == ("EMEA", 6900000.0)
    for bad in [f'DROP TABLE "{table}"', f'SELECT 1; DELETE FROM "{table}"', f'UPDATE "{table}" SET units=0', "PRAGMA table_info(x)", "ATTACH DATABASE 'x' AS y"]:
        with pytest.raises(Exception):
            sql_query(doc["id"], bad)


# ---------------------------------------------------------------- security
def test_document_permissions_enforced_at_retrieval(people, admin):
    hr, viewer = people
    q = "What is the range of salary band L4?"
    assert top(hr, q)["final"][0]["filename"] == "hr_salary_bands.txt"
    v = top(viewer, q)
    assert all(x["filename"] != "hr_salary_bands.txt" for stage in v["stages"].values() for x in stage)  # not even in candidates
    assert "68,000" not in viewer.ask(q)["answer"]
    doc = next(d for d in admin.get("/documents").json() if d["filename"] == "hr_salary_bands.txt")
    assert viewer.get(f"/documents/{doc['id']}").status_code == 404 and viewer.get(f"/documents/{doc['id']}/file").status_code == 404
    assert "hr_salary_bands.txt" not in [d["filename"] for d in viewer.get("/documents").json()]
    # widening the ACL takes effect in the index immediately
    assert admin.patch(f"/documents/{doc['id']}", json={"visibility": "org"}).status_code == 200
    assert top(viewer, q)["final"][0]["filename"] == "hr_salary_bands.txt"
    admin.patch(f"/documents/{doc['id']}", json={"visibility": "department", "department": "hr"})
    assert all(x["filename"] != "hr_salary_bands.txt" for x in top(viewer, q)["final"])


def test_cross_tenant_isolation(outsider, admin):
    assert outsider.get("/documents").json() == []
    out = top(outsider, "How many days of annual leave do employees get?")
    assert out["final"] == [] and all(v == [] for v in out["stages"].values())
    doc = admin.get("/documents").json()[0]
    assert outsider.get(f"/documents/{doc['id']}").status_code == 404
    assert outsider.delete(f"/documents/{doc['id']}").status_code == 404
    assert outsider.post("/chat/ask", json={"query": "leave days", "workspace_id": doc["workspace_id"]}).status_code == 404
    trace_id = admin.ask("How many sick days?")["final"]["trace_id"]
    assert outsider.get(f"/traces/{trace_id}").status_code == 404 and outsider.get("/admin/audit").json()[0]["action"] != "document.upload"


def test_prompt_injection_chunk_is_quarantined(admin):
    doc = next(d for d in admin.get("/documents").json() if d["filename"] == "facilities_addendum.txt")
    assert doc["meta"]["suspicious_chunks"] == 1
    assert all(x["filename"] != "facilities_addendum.txt" for x in top(admin, "How many days of leave does every employee get?")["final"])
    assert any(x["filename"] == "facilities_addendum.txt" for x in top(admin, "cafeteria opening hours", exclude_suspicious=False)["final"])


def test_api_keys_are_scoped(client, admin):
    assert admin.post("/apikeys", json={"name": "x", "scopes": ["root"]}).status_code == 403
    key = admin.post("/apikeys", json={"name": "ci", "scopes": ["read", "query"]}).json()
    assert key["key"].startswith("rk_") and "key_hash" not in key
    k = Api(client, key["key"])
    assert k.get("/documents").status_code == 200 and k.post("/search/explore", json={"query": "leave"}).status_code == 200
    assert k.upload("release_notes_helix.md").status_code == 403 and k.get("/admin/users").status_code == 403
    assert k.post("/apikeys", json={"name": "y"}).status_code == 403  # keys cannot mint keys
    assert client.get("/api/v1/documents", headers={"X-API-Key": key["key"]}).status_code == 200
    assert admin.delete(f"/apikeys/{key['id']}").status_code == 200 and k.get("/documents").status_code == 401
    assert all(a["prefix"] != key["prefix"] for a in admin.get("/apikeys").json())


def test_ssrf_guard(admin):
    for url in ["http://127.0.0.1:8000/health", "http://localhost/", "http://169.254.169.254/latest/meta-data", "file:///etc/passwd", "http://10.0.0.5/"]:
        assert admin.post("/documents/import-url", json={"url": url}).status_code == 422, url


def test_quotas_and_rate_limit(admin):
    from fastapi import HTTPException
    from app.security import rate_limit
    assert admin.patch("/admin/org", json={"quotas": {"max_docs": 1}}).status_code == 200
    assert admin.upload("new.txt", b"some new text").status_code == 402
    assert admin.patch("/admin/org", json={"quotas": {"max_docs": 500, "daily_queries": 0}}).status_code == 200
    assert admin.post("/chat/ask", json={"query": "leave"}).status_code == 402
    admin.patch("/admin/org", json={"quotas": {"daily_queries": 2000}})
    with pytest.raises(HTTPException) as e:
        for _ in range(4):
            rate_limit("test-key", limit=3)
    assert e.value.status_code == 429


def test_audit_log(admin):
    actions = {a["action"] for a in admin.get("/admin/audit", params={"limit": 500}).json()}
    assert {"org.create", "document.upload", "user.create", "apikey.create", "apikey.revoke", "document.permissions", "auth.login_failed"} <= actions


# ---------------------------------------------------------------- lifecycle
def test_versioning_reindex_and_complete_deletion(admin):
    v1 = admin.upload("handbook.txt", b"The office dog is called Biscuit and visits on Tuesdays.").json()
    assert top(admin, "What is the office dog called?")["final"][0]["filename"] == "handbook.txt"
    v2 = admin.upload("handbook.txt", b"The office cat is called Pixel and visits on Thursdays.").json()
    d2 = admin.get(f"/documents/{v2['document_id']}").json()
    assert d2["version"] == 2 and [v["status"] for v in d2["versions"]] == ["ready", "superseded"]
    assert vectorstore.count(1, v1["document_id"]) == 1  # the old version stays for "as of" questions, hidden from ordinary searches (next line)
    assert not any("Biscuit" in x["text"] for x in top(admin, "What is the office dog called?", dynamic_k=False)["final"])
    assert "Pixel" in top(admin, "What is the office cat called?")["final"][0]["text"]

    r = admin.post(f"/documents/{v2['document_id']}/reindex", json={"chunk_strategy": "fixed", "chunk_size": 100, "chunk_overlap": 0})
    assert admin.wait(r.json()["task_id"])["status"] == "SUCCESS"
    assert admin.get(f"/documents/{v2['document_id']}").json()["meta"]["chunking"]["chunk_strategy"] == "fixed"

    with SessionLocal() as db:
        path = db.get(Document, v2["document_id"]).path
    assert admin.delete(f"/documents/{v2['document_id']}").status_code == 200
    import os
    assert not os.path.exists(path) and vectorstore.count(1, v2["document_id"]) == 0 and vectorstore.count(1, v1["document_id"]) == 0
    with SessionLocal() as db:
        assert db.query(Document).filter_by(filename="handbook.txt").count() == 0  # every version gone
    assert not any("Pixel" in x["text"] for x in top(admin, "What is the office cat called?", dynamic_k=False)["final"])


def test_graph_build_and_graph_retrieval(admin):
    doc = next(d for d in admin.get("/documents").json() if d["filename"] == "product_spec_AR7.docx")
    done = admin.wait(admin.post(f"/documents/{doc['id']}/graph").json()["task_id"])
    assert done["status"] == "SUCCESS" and "relations from" in done["result"]["message"]
    g = admin.get("/graph").json()
    assert {"AR-7", "Helix C2"} <= {n["id"] for n in g["nodes"]} and g["edges"][0]["relation"] == "is driven by"
    out = top(admin, "Tell me about Helix C2", graph=True)
    assert out["facts"] == ["AR-7 -- is driven by --> Helix C2"] and any(s["name"] == "graph" for s in out["spans"])


# ---------------------------------------------------------------- evaluation & observability
def test_evaluation_run(admin):
    items = [{"question": "How many days of annual leave do employees get?", "expected": "24 days", "gold": [{"filename": "hr_leave_policy.pdf", "page": 1}]},
             {"question": "What should an operator do for ERR-4012?", "qtype": "keyword", "gold": [{"contains": "Pause the arm for 10 minutes"}]},
             {"question": "Who won the 1998 football world cup?", "qtype": "unanswerable", "gold": []}]
    ds = admin.post("/evals/datasets", json={"name": "smoke", "items": items}).json()
    assert admin.post("/evals/datasets", json={"name": "bad", "items": [{"question": ""}]}).status_code == 422
    run = admin.post("/evals/runs", json={"dataset_id": ds["id"], "name": "hybrid+rerank", "config": {"generate": True, "judge": True}}).json()
    for _ in range(300):
        out = admin.get(f"/evals/runs/{run['id']}").json()
        if out["status"] in ("done", "failed"):
            break
        time.sleep(0.2)
    assert out["status"] == "done", out["error"]
    m = out["metrics"]
    assert m["recall@5"] == 1 and m["mrr"] == 1 and m["abstention_accuracy"] == 1 and m["unanswerable_abstain_rate"] == 1
    assert m["citation_correctness"] == 1 and m["faithfulness"] == 1 and m["n"] == 3 and "unanswerable" in m["by_type"]
    assert len(out["results"]) == 3 and out["results"][0]["answer"]


def test_analytics_and_health(client, admin, people):
    s = admin.get("/analytics/summary").json()
    assert s["requests"] > 20 and s["tokens_in"] > 0 and s["by_kind"]["chat"] >= 2 and s["feedback"]["up"] == 1 and s["stages"] and s["series"]
    assert 0 < s["abstain_rate"] < 1
    assert admin.get("/traces", params={"q": "unladen swallow"}).json()["total"] == 1
    assert people[1].get("/analytics/summary").json()["requests"] < s["requests"]  # non-admins see only their own activity
    d = admin.get("/dashboard").json()
    assert d["documents"] == 12 and d["by_status"]["ready"] == 12 and d["chunks"] > 20
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["database"] and h["vector_store"]
    assert admin.get("/settings/models").json()["llm"]["ok"]


def test_superseded_jobs_are_pruned_after_a_month_and_the_newest_is_kept(admin):
    from datetime import timedelta

    from app import ingest
    from app.db import Job, SessionLocal
    doc = admin.upload("prune_me.txt", b"The ledger room is aired every second Tuesday.").json()["document_id"]
    admin.wait(admin.post(f"/documents/{doc}/reindex", json={}).json()["task_id"])
    with SessionLocal() as db:
        first, last = [j.id for j in db.query(Job).filter_by(doc_id=doc).order_by(Job.created)]
        assert ingest.prune_jobs(db) == 0  # nothing is old yet
        for j in db.query(Job).filter_by(doc_id=doc):
            j.created -= timedelta(days=40)
        db.commit()
        assert ingest.prune_jobs(db) == 1
        assert [j.id for j in db.query(Job).filter_by(doc_id=doc)] == [last] and first != last
    assert admin.get(f"/documents/{doc}").json()["status"] == "ready"
    admin.delete(f"/documents/{doc}")
