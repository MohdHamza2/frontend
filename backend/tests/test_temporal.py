"""Version history: what changed, answers "as of" a date, and history that never outlives a restriction."""
from datetime import timedelta

from app import temporal, vectorstore
from app.config import settings
from app.db import Document, SessionLocal, now

V = ["Leave policy\n\nEmployees receive 20 days of annual leave. Unused leave expires on 31 March. Requests go to the line manager.\n",
     "Leave policy\n\nEmployees receive 25 days of annual leave. Unused leave expires on 31 March. Requests go to the line manager. Carry-over needs director approval.\n",
     "Leave policy\n\nEmployees receive 28 days of annual leave. Requests go to the line manager. Carry-over needs director approval.\n"]
Q = "How many days of annual leave do employees receive?"


def _backdate(ids):
    """Versions uploaded seconds apart become 30, 20 and 10 days old, each replaced when the next arrived."""
    with SessionLocal() as db:
        docs = [db.get(Document, i) for i in ids]
        for n, d in enumerate(docs):
            d.created = now() - timedelta(days=30 - 10 * n)
        for d, nxt in zip(docs, docs[1:]):
            d.meta = {**d.meta, "superseded_at": temporal.utc(nxt.created).isoformat()}
        db.commit()


def _docs(api, **body):
    r = api.post("/search/explore", json={"query": Q, **body})
    assert r.status_code == 200, r.text
    return {x["doc_id"] for x in r.json()["final"]}, " ".join(x["text"] for x in r.json()["final"])


def test_diff_pairs_changed_sentences_and_names_the_figures():
    d = temporal.diff(["Employees receive 20 days.", "Requests go to the manager.", "Leave expires on 31 March."],
                      ["Employees receive 25 days.", "Requests go to the manager.", "Carry-over needs approval."])
    assert d["changed"] == [{"before": "Employees receive 20 days.", "after": "Employees receive 25 days.", "values_before": ["20"], "values_after": ["25"]}]
    assert d["removed"] == ["Leave expires on 31 March."] and d["added"] == ["Carry-over needs approval."] and d["unchanged"] == 1
    assert temporal.narrow(["org"], ["dept:hr", "user:1"]) == ["dept:hr", "user:1"] and temporal.narrow(["dept:hr", "user:1"], ["org"]) == ["dept:hr", "user:1"]
    assert temporal.narrow(["dept:hr", "user:1"], ["dept:eng", "user:1"]) == ["user:1"]


def test_answers_as_of_a_date_use_the_version_that_stood_then(admin, people, outsider):
    hr, viewer = people
    ids = [admin.upload("leave_policy.md", v.encode(), visibility="org").json()["document_id"] for v in V[:2]]
    _backdate(ids)
    v1, v2 = ids
    when = lambda days: (now() - timedelta(days=days)).isoformat()  # noqa: E731

    got, text = _docs(viewer)
    assert v2 in got and v1 not in got and "25 days" in text and "20 days" not in text  # an ordinary question never sees a replaced version
    got, text = _docs(viewer, as_of=when(25))
    assert got == {v1} and "20 days" in text
    assert _docs(viewer, as_of=when(15))[0] == {v2}
    assert _docs(viewer, as_of=when(40))[0] == set()  # before the first version arrived
    assert _docs(viewer, as_of=when(25), doc_ids=[v2])[0] == {v1}  # naming today's file asks about that file as it was
    assert _docs(outsider, as_of=when(25))[0] == set()

    a = viewer.ask(Q, as_of=when(25))
    assert {s["doc_id"] for s in a["sources"]} == {v1} and a["sources"][0]["version"] == 1
    assert viewer.post("/chat/ask", json={"query": Q, "as_of": "last spring"}).status_code == 422
    assert viewer.post("/chat/ask", json={"query": Q, "as_of": when(25), "mode": "agent"}).status_code == 422

    vs = viewer.get(f"/documents/{v2}/versions").json()
    assert [(x["version"], x["current"], x["searchable"]) for x in vs] == [(2, True, True), (1, False, True)]
    assert vs[0]["changes"]["changed"] == 1 and vs[0]["changes"]["added"] == 1
    ch = viewer.get(f"/documents/{v2}/changes").json()
    assert ch["changed"][0]["values_before"] == ["20"] and ch["changed"][0]["values_after"] == ["25"] and "Carry-over needs director approval." in ch["added"]
    assert any(f["id"] == v2 and f["changes"]["from"] == v1 for f in viewer.get("/changes").json())
    assert outsider.get(f"/documents/{v2}/changes").status_code == 404

    # restricting the file restricts its history, in the database and in the index
    assert admin.patch(f"/documents/{v2}", json={"visibility": "department", "department": "hr"}).status_code == 200
    assert _docs(viewer, as_of=when(25))[0] == set() and _docs(viewer)[0].isdisjoint(ids)
    assert viewer.get(f"/documents/{v1}").status_code == 404 and viewer.get(f"/documents/{v2}/versions").status_code == 404
    assert _docs(hr, as_of=when(25))[0] == {v1}
    # opening it up again does not hand the old wording to people who never had it
    assert admin.patch(f"/documents/{v2}", json={"visibility": "org"}).status_code == 200
    assert v2 in _docs(viewer)[0] and _docs(viewer, as_of=when(25))[0] == set() and _docs(hr, as_of=when(25))[0] == {v1}

    # only so many old versions stay in the index
    keep, settings.history_versions = settings.history_versions, 1
    try:
        v3 = admin.upload("leave_policy.md", V[2].encode(), visibility="org").json()["document_id"]
    finally:
        settings.history_versions = keep
    _backdate([v1, v2, v3])
    vs = {x["version"]: x["searchable"] for x in admin.get(f"/documents/{v3}/versions").json()}
    assert vs == {3: True, 2: True, 1: False} and vectorstore.count(1, v1) == 0 and vectorstore.count(1, v2) > 0
    assert _docs(admin, as_of=when(25))[0] == set() and _docs(admin, as_of=when(15))[0] == {v2} and _docs(admin)[0] >= {v3}

    assert admin.delete(f"/documents/{v3}").status_code == 200  # every version goes
    assert vectorstore.count(1, v2) == 0 and vectorstore.count(1, v3) == 0 and _docs(admin, as_of=when(15))[0] == set()
