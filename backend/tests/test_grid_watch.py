"""Document grids, standing questions, and the fair order of the indexing queue."""
import time
from datetime import timedelta

from conftest import LLM_CALLS, login

from app import ingest, watches
from app.db import Document, Grid, Job, SessionLocal, Watch, Webhook, WebhookDelivery, now


def _grid(api, **body):
    r = api.post("/grids", json=body)
    assert r.status_code == 200, r.text
    for _ in range(300):
        g = api.get(f"/grids/{r.json()['id']}").json()
        if g["status"] != "running":
            return g
        time.sleep(0.2)
    raise TimeoutError


def _ids(api, *names):
    docs = {d["filename"]: d["id"] for d in api.get("/documents").json()}
    return [docs[n] for n in names]


def test_grid_answers_each_question_from_each_document_alone(admin, people, outsider):
    hr, viewer = people
    v1, v2 = _ids(admin, "vendor_agreement_v1.txt", "vendor_agreement_v2.txt")
    g = _grid(admin, name="Vendor terms", doc_ids=[v1, v2], columns=["What is the payment term?", "Who won the 1987 chess olympiad?"])
    assert g["status"] == "done" and g["done"] == g["total"] == 4, g
    rows = {r["doc_id"]: r for r in g["rows"]}
    for did in (v1, v2):
        cell, none = rows[did]["cells"]
        assert cell["answer"] and not cell["abstained"] and cell["quote"] and cell["trace_id"] and cell["verdict"] in ("supported", "unverified")
        assert none["abstained"] and none["answer"] == "" and none["verdict"] is None  # nothing in the document: a blank, not a guess
    with SessionLocal() as db:  # every cell is a counted, traced question, answered from its own document only
        assert db.query(Job).count() and all(c["trace_id"] for r in g["rows"] for c in r["cells"])
    csv = admin.get(f"/grids/{g['id']}/export")
    assert csv.status_code == 200 and "vendor_agreement_v1.txt" in csv.text and "Not stated" in csv.text and csv.text.splitlines()[0].startswith("Document,What is the payment term?,Page")
    # private to its maker: not a colleague, not another organization, and the list shows only one's own
    for other in (hr, viewer, outsider):
        assert other.get(f"/grids/{g['id']}").status_code == 404 and other.get(f"/grids/{g['id']}/export").status_code == 404
        assert other.delete(f"/grids/{g['id']}").status_code == 404 and other.get("/grids").json() == []
    assert [x["id"] for x in admin.get("/grids").json()] == [g["id"]]


def test_grid_refuses_documents_the_caller_cannot_read_and_bad_questions(admin, people, outsider):
    hr, viewer = people
    salary = _ids(admin, "hr_salary_bands.txt")[0]  # HR only
    v1 = _ids(admin, "vendor_agreement_v1.txt")[0]
    for body in ({"doc_ids": [salary], "columns": ["What is the range of salary band L4?"]}, {"doc_ids": [v1, 10**9], "columns": ["What is the term?"]}):
        r = viewer.post("/grids", json=body)
        assert r.status_code == 422 and "can read" in r.text, r.text  # unreadable and missing look the same
    assert outsider.post("/grids", json={"doc_ids": [v1], "columns": ["What is the term?"]}).status_code == 422
    for cols in (["ab"], ["Same question?", "Same question?"], [], ["q?"] * 9):
        assert admin.post("/grids", json={"doc_ids": [v1], "columns": cols}).status_code == 422
    assert admin.post("/grids", json={"doc_ids": list(range(1, 27)), "columns": ["What is the term?"]}).status_code == 422
    assert _grid(hr, doc_ids=[salary], columns=["What is the range of salary band L4?"])["rows"][0]["cells"][0]["answer"]


def test_a_deleted_or_closed_document_leaves_the_grid(admin, people):
    hr, viewer = people
    a = admin.upload("grid_kept.md", b"Kept note\n\nThe canteen opens at 07:30 on weekdays.\n", visibility="org").json()["document_id"]
    b = admin.upload("grid_gone.md", b"Gone note\n\nThe loading bay closes at 19:45 on weekdays.\n", visibility="org").json()["document_id"]
    g = _grid(viewer, doc_ids=[a, b], columns=["When does it open or close?"])
    assert [r["doc_id"] for r in g["rows"]] == [a, b] and "19:45" in g["rows"][1]["cells"][0]["quote"]
    assert admin.delete(f"/documents/{b}").status_code == 200
    with SessionLocal() as db:  # gone from the stored grid, not only hidden
        row = db.get(Grid, g["id"])
        assert row.doc_ids == [a] and list(row.data["cells"]) == [str(a)] and "19:45" not in str(row.data)
    assert admin.patch(f"/documents/{a}", json={"visibility": "private"}).status_code == 200  # a permission taken away hides the row at once
    got = viewer.get(f"/grids/{g['id']}")
    assert got.status_code == 200 and got.json()["rows"] == [] and "07:30" not in viewer.get(f"/grids/{g['id']}/export").text


def test_formula_cells_are_defused_in_the_export():
    from app.grids import _safe
    assert _safe("=HYPERLINK(1)") == "'=HYPERLINK(1)" and _safe("+1") == "'+1" and _safe("@x") == "'@x" and _safe("30 days") == "30 days" and _safe(None) == ""


def _watch(api, question, **body):
    r = api.post("/watches", json={"question": question, **body})
    assert r.status_code == 200, r.text
    for _ in range(300):
        w = next(x for x in api.get("/watches").json() if x["id"] == r.json()["id"])
        if not w["pending"]:
            return w
        time.sleep(0.2)
    raise TimeoutError


def _recheck(api, wid):
    with SessionLocal() as db:  # the endpoint allows one check a minute
        db.get(Watch, wid).last_run = now() - timedelta(minutes=5)
        db.commit()
    r = api.post(f"/watches/{wid}/check")
    assert r.status_code == 200, r.text
    return r.json()


def test_standing_question_reports_a_change_of_evidence_and_nothing_else(admin, people, outsider):
    hr, viewer = people
    with SessionLocal() as db:  # an endpoint of the organization that asked to hear about changed answers
        org = db.query(Document).filter_by(filename="vendor_agreement_v1.txt").first().org_id
        hook = Webhook(org_id=org, url="https://hooks.example.org/in", events=["watch.changed"], secret="unused-in-this-test")
        db.add(hook)
        db.commit()
        hook_id = hook.id
    first = admin.upload("gate_hours.md", b"Gate hours\n\nThe north gate closes at 18:00 every evening.\n", visibility="org").json()["document_id"]
    w = _watch(viewer, "When does the north gate close?", every_hours=6)
    assert "18:00" in w["answer"] and w["changes"] == [] and w["unseen"] == 0 and w["sources"][0]["doc_id"] == first and not w["error"]
    # an unrelated document: the search is run, the model is not, and nothing is reported
    admin.upload("unrelated_menu.md", b"Canteen menu\n\nSoup of the day is leek and potato.\n", visibility="org")
    calls = len(LLM_CALLS)
    with SessionLocal() as db:
        assert watches.check(db, w["id"]) is False and len(LLM_CALLS) == calls
    # the document is replaced: the figure moves, one change is kept, and the organization's endpoint is told what changed but not what it says
    admin.upload("gate_hours.md", b"Gate hours\n\nThe north gate closes at 20:30 every evening.\n", visibility="org")
    got = _recheck(viewer, w["id"])
    assert got["changed"] is True and "20:30" in got["answer"] and got["unseen"] == 1
    ch = got["changes"][0]
    assert "18:00" in ch["before"] and "20:30" in ch["after"] and ch["figures_changed"] and ch["added"] and ch["removed"]
    with SessionLocal() as db:
        sent = [d.payload for d in db.query(WebhookDelivery).filter_by(webhook_id=hook_id)]
        assert len(sent) == 1 and "20:30" not in str(sent[0]) and "watch_id" in str(sent[0]) and "gate" not in str(sent[0]).lower()  # not the question either
        db.delete(db.get(Webhook, hook_id))  # nothing is listening at that address: later tests must not wait on it
        db.commit()
    assert _recheck(viewer, w["id"])["changed"] is False  # asked again with nothing new: no second change
    assert viewer.post(f"/watches/{w['id']}/check").status_code == 429
    assert viewer.post(f"/watches/{w['id']}/seen").json()["unseen"] == 0
    # private to its owner
    for other in (hr, admin, outsider):
        assert all(x["id"] != w["id"] for x in other.get("/watches").json())
        assert other.post(f"/watches/{w['id']}/check").status_code == 404 and other.delete(f"/watches/{w['id']}").status_code == 404
        assert other.patch(f"/watches/{w['id']}", json={"active": False}).status_code == 404
    # deleting the document takes the stored answer and the quoted history with it
    cur = next(d["id"] for d in admin.get("/documents").json() if d["filename"] == "gate_hours.md")
    assert admin.delete(f"/documents/{cur}").status_code == 200
    left = next(x for x in viewer.get("/watches").json() if x["id"] == w["id"])
    assert "20:30" not in str(left) and left["sources"] == [] and left["answer"] == ingest.GONE
    assert viewer.delete(f"/watches/{w['id']}").json() == {"deleted": w["id"]}


def test_standing_question_runs_as_its_owner_today_and_pauses_when_the_owner_is_disabled(admin, people, client):
    assert admin.post("/admin/users", json={"email": "temp@aldermoor.example", "password": "pass-word-123", "role": "viewer", "department": "hr"}).status_code == 200
    temp = login(client, "temp@aldermoor.example", "pass-word-123")
    w = _watch(temp, "What is the range of salary band L4?", every_hours=1)
    assert w["sources"] and w["sources"][0]["filename"] == "hr_salary_bands.txt"  # readable through the HR department
    uid = next(u["id"] for u in admin.get("/admin/users").json() if u["email"] == "temp@aldermoor.example")
    with SessionLocal() as db:  # moved out of HR
        from app.db import User
        db.get(User, uid).department = "engineering"
        db.commit()
    # at once, before any new check: what was read under yesterday's permissions is withheld, text and sources
    now_ = next(x for x in temp.get("/watches").json() if x["id"] == w["id"])
    assert now_["answer"] == watches.WITHHELD and now_["sources"] == [] and w["answer"] not in str(now_)
    with SessionLocal() as db:  # the next check answers from what the person may read now
        assert watches.check(db, w["id"], force=True) is True
        row = db.get(Watch, w["id"])
        assert all(s["filename"] != "hr_salary_bands.txt" for s in row.data["sources"]) and "salary" not in row.answer.lower().replace("salary bands?", "")
        later = next(x for x in temp.get("/watches").json() if x["id"] == w["id"])  # the old answer is now history, and stays withheld there
        assert later["changes"][0]["before"] == watches.WITHHELD and later["answer"] != watches.WITHHELD and "hr_salary_bands" not in str(later)
        db.get(User, uid).active = False
        db.commit()
        row.next_run = now() - timedelta(minutes=1)
        db.commit()
        watches.run_due()
        db.refresh(row)
        assert row.active is False and row.error.startswith("Paused")


def test_watch_limits(admin):
    for q, every in (("ab", 24), ("A fine question?", 0), ("A fine question?", 24 * 31)):
        assert admin.post("/watches", json={"question": q, "every_hours": every}).status_code == 422
    assert admin.post("/watches", json={"question": "A fine question?", "workspace_id": 10**9}).status_code == 404


def test_due_watch_is_claimed_once():
    with SessionLocal() as db:
        w = Watch(org_id=1, workspace_id=1, user_id=10**6, question="Nobody asks this", every_hours=2, next_run=now() - timedelta(minutes=1))
        db.add(w)
        db.commit()
        wid = w.id
    assert watches.run_due() >= 1
    with SessionLocal() as db:
        w = db.get(Watch, wid)
        assert w.active is False  # no such owner: paused, not asked
        assert w.next_run.replace(tzinfo=None) > now().replace(tzinfo=None) + timedelta(hours=1)
        db.delete(w)
        db.commit()
    assert watches.run_due() == 0


def test_the_queue_takes_the_least_busy_organization_first(admin, outsider):
    """One organization's backlog must not hold up another's single file."""
    with SessionLocal() as db:
        mine = db.query(Document).filter_by(filename="vendor_agreement_v1.txt").first()
        theirs = outsider.upload("rival_note.md", b"Rival note\n\nThe depot opens at 05:00.\n").json()["document_id"]
        assert db.query(Job).filter(Job.status.in_(["queued", "running"])).count() == 0
        t = now()
        held = Job(doc_id=mine.id, status="running", locked_by="someone-else", locked_until=t + timedelta(minutes=5), created=t - timedelta(minutes=9))
        older = [Job(doc_id=mine.id, status="queued", created=t - timedelta(minutes=8 - i)) for i in range(3)]
        newer = Job(doc_id=theirs, status="queued", created=t)
        db.add_all([held, *older, newer])
        db.commit()
        ids = [held.id, *[j.id for j in older], newer.id]
        try:
            assert ingest.claim(db, "test-worker") == newer.id  # their only job, although the three others have waited longer
            assert ingest.claim(db, "test-worker") == older[0].id  # then the oldest of what is left
        finally:
            db.query(Job).filter(Job.id.in_(ids)).delete(synchronize_session=False)
            db.commit()


def test_an_answer_read_from_a_document_goes_with_it_cited_or_not(admin):
    doc = admin.upload("watch_uncited.md", b"Depot note\n\nThe east depot holds 340 pallets.\n", visibility="org").json()["document_id"]
    with SessionLocal() as db:
        ws = db.get(Document, doc).workspace_id
        w = Watch(org_id=db.get(Document, doc).org_id, workspace_id=ws, user_id=1, question="How many pallets?", answer="The east depot holds 340 pallets.",
                  last_run=now(), fingerprint="x", data={"sources": [], "read": [doc], "cited": "", "figures": ["340"],
                                                       "changes": [{"at": now().isoformat(), "before": "It holds 300 pallets.", "after": "It holds 340 pallets.", "docs": [doc], "added": [], "removed": []}]})
        db.add(w)
        db.commit()
        wid = w.id
    assert admin.delete(f"/documents/{doc}").status_code == 200
    with SessionLocal() as db:
        w = db.get(Watch, wid)
        assert "340" not in w.answer + str(w.data) and "300" not in str(w.data) and w.data["read"] == [] and w.data["changes"][0]["docs"] == []
        db.delete(w)
        db.commit()


def test_a_check_does_not_keep_an_answer_whose_document_was_deleted_while_the_model_wrote_it(admin, people, monkeypatch):
    hr, viewer = people
    doc = admin.upload("watch_race.md", b"Pier note\n\nThe west pier is closed for 17 days in March.\n", visibility="org").json()["document_id"]
    w = _watch(viewer, "For how long is the west pier closed?", every_hours=6)
    assert "17 days" in w["answer"]
    from app import agent
    real = agent.answer_once

    def slow(*a, **k):
        out = real(*a, **k)
        assert admin.delete(f"/documents/{doc}").status_code == 200  # while the answer is on its way back
        return out

    monkeypatch.setattr(agent, "answer_once", slow)
    with SessionLocal() as db:
        assert watches.check(db, w["id"], force=True) is None
        row = db.get(Watch, w["id"])
        assert "17 days" not in row.answer + str(row.data) and row.answer == ingest.GONE
    assert viewer.delete(f"/watches/{w['id']}").status_code == 200


def test_a_first_check_that_failed_is_not_a_change_and_ids_are_not_reused(admin, monkeypatch):
    from app import providers

    def down(*a, **k):
        raise providers.LLMDown("no model")

    stand_in = providers.chat  # the suite's stand-in model; undoing every patch would take it away too and reach for a real one
    monkeypatch.setattr(providers, "chat", down)
    w = _watch(admin, "What is the payment term of the vendor agreement?")
    assert w["error"] and w["answer"] == "" and w["changes"] == []
    monkeypatch.setattr(providers, "chat", stand_in)
    got = _recheck(admin, w["id"])
    assert got["changed"] is False and got["changes"] == [] and got["answer"] and not got["error"]
    assert admin.delete(f"/watches/{w['id']}").status_code == 200
    again = admin.post("/watches", json={"question": "What is the payment term of the vendor agreement?"}).json()
    assert again["id"] > w["id"]  # a check still running for the deleted one cannot land in this one
    for _ in range(300):
        if not next(x for x in admin.get("/watches").json() if x["id"] == again["id"])["pending"]:
            break
        time.sleep(0.2)
    assert admin.delete(f"/watches/{again['id']}").status_code == 200


def test_one_grid_at_a_time_per_person_and_a_check_never_queues(admin):
    from app.security import hold
    me = admin.get("/auth/me").json()["id"]
    v1 = _ids(admin, "vendor_agreement_v1.txt")[0]
    release = hold(f"grid:{me}", 1)  # as while a grid of this person is being filled in, or its thread has not stopped yet
    try:
        assert admin.post("/grids", json={"doc_ids": [v1], "columns": ["What is the payment term?"]}).status_code == 429
    finally:
        release()
    g = _grid(admin, doc_ids=[v1], columns=["What is the payment term?"])
    g2 = _grid(admin, doc_ids=[v1], columns=["What is the payment term?"])  # the place was given back
    assert g2["id"] > g["id"] and all(admin.delete(f"/grids/{x['id']}").status_code == 200 for x in (g, g2))
    w = _watch(admin, "What is the payment term of the vendor agreement?")
    with SessionLocal() as db:
        db.get(Watch, w["id"]).last_run = now() - timedelta(minutes=5)
        db.commit()
    assert watches._checking.acquire(blocking=False)  # another check is in progress in this process
    try:
        r = admin.post(f"/watches/{w['id']}/check")
        assert r.status_code == 429 and "being checked" in r.text
    finally:
        watches._checking.release()
    assert admin.delete(f"/watches/{w['id']}").status_code == 200
