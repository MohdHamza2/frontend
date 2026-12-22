"""Multi-user, agent and scale behaviour a pilot depends on. Runs against the real pipeline; only the LLM is faked."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import conftest
from app import providers

SALARY_Q = "What is the range of salary band L4?"


def doc_id(api, name):
    return next(d["id"] for d in api.get("/documents").json() if d["filename"] == name)


def session_of(res):
    return next(e["session_id"] for e in res["events"] if e["type"] == "session")


# ---------------------------------------------------------------- conversations, traces and feedback belong to their user
def test_conversations_traces_and_feedback_are_private(admin, people, outsider):
    hr, viewer = people
    sid = session_of(hr.ask(SALARY_Q))
    for other in (viewer, outsider):
        assert other.get(f"/chat/sessions/{sid}").status_code == 404 and other.get(f"/chat/export/{sid}").status_code == 404
        assert other.delete(f"/chat/sessions/{sid}").status_code == 404
        assert sid not in [s["id"] for s in other.get("/chat/sessions").json()]
    # naming someone else's conversation starts a fresh one instead of continuing (and reading) theirs
    mine = session_of(viewer.ask("And how many days of annual leave do employees get?", session_id=sid))
    assert mine != sid and len(viewer.get(f"/chat/sessions/{mine}").json()["messages"]) == 2
    assert len(hr.get(f"/chat/sessions/{sid}").json()["messages"]) == 2  # nothing was appended to the original

    trace = next(t for t in admin.get("/traces", params={"q": "salary band L4"}).json()["traces"] if t["query"] == SALARY_Q)
    assert all(t["query"] != SALARY_Q or t["id"] != trace["id"] for t in viewer.get("/traces", params={"q": "salary band L4"}).json()["traces"])
    assert viewer.get(f"/traces/{trace['id']}").status_code == 404
    assert outsider.get(f"/traces/{trace['id']}").status_code == 404
    for other in (viewer, outsider):  # rating an answer you cannot see would also confirm that it exists
        assert other.post("/chat/feedback", json={"trace_id": trace["id"], "rating": -1}).status_code == 404
    assert hr.post("/chat/feedback", json={"trace_id": trace["id"], "rating": 1}).status_code == 200


# ---------------------------------------------------------------- every answer mode enforces document permissions
def test_research_agent_and_compare_cannot_reach_restricted_documents(admin, people):
    _, viewer = people
    secret, public = doc_id(admin, "hr_salary_bands.txt"), doc_id(admin, "hr_leave_policy.pdf")
    for mode, extra in [("research", {}), ("agent", {}), ("agent", {"doc_ids": [secret]}), ("chat", {"doc_ids": [secret]})]:
        conftest.LLM_CALLS.clear()
        res = viewer.ask(SALARY_Q, mode=mode, **extra)
        seen = json.dumps(res["events"]) + "".join(conftest.LLM_CALLS)
        assert "68,000" not in seen and "hr_salary_bands" not in seen, (mode, extra)
    conftest.LLM_CALLS.clear()
    r = viewer.post("/compare", json={"doc_a": secret, "doc_b": public, "question": "salary"})
    assert "68,000" not in r.text + "".join(conftest.LLM_CALLS) and "hr_salary_bands" not in r.text and '"type": "error"' in r.text
    for path in ("", "/chunks", "/pages/1", "/file"):
        assert viewer.get(f"/documents/{secret}{path}").status_code == 404
    for call in (viewer.post(f"/documents/{secret}/reindex", json={}), viewer.post(f"/documents/{secret}/graph"), viewer.delete(f"/documents/{secret}")):
        assert call.status_code in (403, 404)


def test_graph_facts_follow_document_permissions(admin, people):
    _, viewer = people
    assert admin.upload("wf_private_design.txt", b"Design note. The AR-7 is driven by Helix C2 in the unreleased cleanroom variant.", visibility="private").status_code == 200
    did = doc_id(admin, "wf_private_design.txt")
    assert admin.wait(admin.post(f"/documents/{did}/graph").json()["task_id"])["status"] == "SUCCESS"
    assert any(e["doc_id"] == did for e in admin.get("/graph").json()["edges"])
    assert all(e["doc_id"] != did for e in viewer.get("/graph").json()["edges"])
    conftest.LLM_CALLS.clear()
    viewer.ask("Which controller drives the AR-7?", config={"graph": True})
    assert all("cleanroom" not in call for call in conftest.LLM_CALLS)
    admin.delete(f"/documents/{did}")


# ---------------------------------------------------------------- concurrency, size and recovery
def test_concurrent_uploads_all_index_and_identical_ones_collapse(admin):
    distinct = {f"wf_batch_{i}.txt": f"Batch note {i}. Depot {4100 + i} stores the calibration fixture numbered {7000 + i * 13}.".encode() for i in range(8)}
    same = b"Duplicate notice. The loading dock at gate 12 is closed for resurfacing on the first Monday of each quarter."
    jobs = list(distinct.items()) + [("wf_same.txt", same)] * 4
    with ThreadPoolExecutor(12) as pool:
        out = list(pool.map(lambda j: admin.upload(j[0], j[1], wait=False), jobs))
    assert all(r.status_code == 200 for r in out), [r.text for r in out if r.status_code != 200]
    for r in out:
        if r.json().get("task_id"):
            assert admin.wait(r.json()["task_id"])["status"] == "SUCCESS"
    docs = [d for d in admin.get("/documents").json() if d["filename"].startswith("wf_")]
    assert sorted(d["filename"] for d in docs) == sorted([*distinct, "wf_same.txt"]) and all(d["status"] == "ready" for d in docs)
    hit = admin.post("/search/explore", json={"query": "Which depot stores calibration fixture 7065?"}).json()["final"][0]
    assert hit["filename"] == "wf_batch_5.txt"
    dup = admin.post("/search/explore", json={"query": "When is the loading dock at gate 12 closed?"}).json()["final"]
    assert [x["filename"] for x in dup].count("wf_same.txt") == 1  # one copy in the index, not four
    for d in docs:
        admin.delete(f"/documents/{d['id']}")


def test_large_document_is_indexed_and_searchable(admin):
    para = "Section {i}. Routine inspection of conveyor line {i} found belt tension within tolerance and no abnormal wear on the idler bearings."
    body = "\n\n".join(para.format(i=i) for i in range(2500)) + "\n\nSection 2500. The vault access phrase for depot 3977 is marmalade kestrel."
    t0 = time.time()
    r = admin.upload("wf_inspection_log.txt", body.encode(), wait=False)
    assert r.status_code == 200 and admin.wait(r.json()["task_id"], timeout=600)["status"] == "SUCCESS"
    doc = next(d for d in admin.get("/documents").json() if d["filename"] == "wf_inspection_log.txt")
    assert doc["n_chunks"] > 500, doc["n_chunks"]
    print(f"\nlarge document: {len(body) // 1000} KB, {doc['n_chunks']} chunks, indexed in {time.time() - t0:.1f}s")
    top = admin.post("/search/explore", json={"query": "What is the vault access phrase for depot 3977?"}).json()["final"][0]
    assert top["filename"] == "wf_inspection_log.txt" and "marmalade kestrel" in top["text"]
    admin.delete(f"/documents/{doc['id']}")
    assert admin.post("/search/explore", json={"query": "vault access phrase depot 3977"}).json()["final"] == []


def test_indexing_retries_then_reports_failure_and_reindex_recovers(admin, monkeypatch):
    from app.config import settings
    real, calls, state = providers.embed_dense, [], {"fail": 1}

    def flaky(texts, **kw):
        calls.append(1)
        if len(calls) <= state["fail"]:
            raise RuntimeError("embedding backend unavailable")
        return real(texts, **kw)

    monkeypatch.setattr(providers, "embed_dense", flaky)
    r = admin.upload("wf_blip.txt", b"The spare parts cage on level 2 is audited every other Thursday.", wait=False)
    assert admin.wait(r.json()["task_id"])["status"] == "SUCCESS" and len(calls) >= 2  # one transient error: retried without anyone noticing
    admin.delete(f"/documents/{doc_id(admin, 'wf_blip.txt')}")

    calls.clear()
    state["fail"] = 10**6  # the backend stays down
    r = admin.upload("wf_flaky.txt", b"The night shift handover for furnace 9 happens at a quarter to six.", wait=False)
    failed = admin.wait(r.json()["task_id"])
    did = doc_id(admin, "wf_flaky.txt")
    assert failed["status"] == "FAILURE" and len(calls) == settings.ingest_max_attempts and admin.get(f"/documents/{did}").json()["status"] == "failed"
    state["fail"] = 0  # the backend is back
    assert admin.post("/search/explore", json={"query": "furnace 9 night shift handover"}).json()["final"] == []  # nothing half-indexed
    assert admin.wait(admin.post(f"/documents/{did}/reindex", json={}).json()["task_id"])["status"] == "SUCCESS"
    assert admin.post("/search/explore", json={"query": "furnace 9 night shift handover"}).json()["final"][0]["filename"] == "wf_flaky.txt"
    admin.delete(f"/documents/{did}")


def test_document_list_can_be_searched_and_paged(admin, people):
    _, viewer = people
    everything = admin.get("/documents").json()
    page = admin.get("/documents", params={"limit": 5}).json()
    assert [d["id"] for d in page] == [d["id"] for d in everything[:5]] and len(everything) > 5
    assert [d["id"] for d in admin.get("/documents", params={"limit": 5, "offset": 5}).json()] == [d["id"] for d in everything[5:10]]
    assert {d["filename"] for d in admin.get("/documents", params={"q": "VENDOR_agreement"}).json()} == {"vendor_agreement_v1.txt", "vendor_agreement_v2.txt"}
    assert admin.get("/documents", params={"q": "%"}).json() == []  # wildcards in the search text are literal
    assert viewer.get("/documents", params={"q": "salary"}).json() == []  # searching does not reveal what the caller cannot read


def test_the_graph_follows_a_second_step_only_when_asked_and_skips_hubs(admin):
    """'Which office does the lead of X work from' names X only: the office is one entity further."""
    from app.db import Chunk, Document, SessionLocal, Triple
    from app.graph import graph_search
    with SessionLocal() as db:
        doc = db.query(Document).filter_by(filename="hr_leave_policy.pdf").one()
        chunks = [c.id for c in db.query(Chunk).filter_by(doc_id=doc.id).order_by(Chunk.idx).limit(3)]
        add = lambda c, s, r, o: db.add(Triple(org_id=doc.org_id, workspace_id=doc.workspace_id, doc_id=doc.id, chunk_id=c, subj=s, rel=r, obj=o))  # noqa: E731
        add(chunks[0], "Kestrel programme", "led by", "Mateo Alvarez")
        add(chunks[1], "Mateo Alvarez", "works from", "Lyon office")
        add(chunks[0], "Kestrel programme", "run by", "Acme")
        for i in range(8):  # an entity everything mentions
            add(chunks[2], "Acme", "owns", f"Site {i}")
        db.commit()
        try:
            q, docs = "Which office does the lead of the Kestrel programme work from?", {doc.id}
            ids, facts = graph_search(db, doc.workspace_id, q, docs)
            assert ids == [chunks[0]] and not any("Lyon" in f for f in facts)
            ids, facts = graph_search(db, doc.workspace_id, q, docs, hops=2)
            assert ids == [chunks[0], chunks[1]] and "Mateo Alvarez -- works from --> Lyon office" in facts
            assert not any("Site" in f for f in facts)  # the hub's eight facts are left out
            assert graph_search(db, doc.workspace_id, q, set(), hops=2) == ([], [])  # documents the caller may not read contribute nothing
        finally:
            db.query(Triple).filter(Triple.doc_id == doc.id, Triple.subj.in_(["Kestrel programme", "Mateo Alvarez", "Acme"])).delete(synchronize_session=False)
            db.commit()


def test_a_chunk_reached_through_the_graph_survives_the_relevance_cut(admin):
    """The second document of a two-step question shares no word with the question; only the relation makes it evidence."""
    from app.db import Chunk, Document, SessionLocal, Triple
    note = admin.upload("programme_kestrel.txt", b"Programme note: Kestrel\n\nThe Kestrel programme is led by Mateo Alvarez. It reports to the steering group every six weeks.\n").json()
    staff = admin.upload("staff_01.txt", b"Staff note\n\nMateo Alvarez works from the Lyon office and reports to Ines Petrov. Travel is booked through the regional coordinator.\n").json()
    q = "Which office does the lead of the Kestrel programme work from?"
    try:
        with SessionLocal() as db:
            for doc_id, (s, r, o) in ((note["document_id"], ("Kestrel programme", "led by", "Mateo Alvarez")), (staff["document_id"], ("Mateo Alvarez", "works from", "Lyon office"))):
                d, c = db.get(Document, doc_id), db.query(Chunk).filter_by(doc_id=doc_id).first()
                db.add(Triple(org_id=d.org_id, workspace_id=d.workspace_id, doc_id=d.id, chunk_id=c.id, subj=s, rel=r, obj=o))
            db.commit()
        found = lambda **cfg: [x["filename"] for x in admin.post("/search/explore", json={"query": q, "config": cfg}).json()["final"]]  # noqa: E731
        assert "staff_01.txt" not in found()  # without the graph nothing connects the staff note to the question
        assert "staff_01.txt" not in found(graph=True)  # one step reaches only the programme note
        both = found(graph=True, graph_two_hop=True)
        assert both[0] == "programme_kestrel.txt" and "staff_01.txt" in both
    finally:
        for d in (note, staff):
            admin.delete(f"/documents/{d['document_id']}")
