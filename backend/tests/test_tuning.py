"""Self-tuning retrieval: the gate that decides whether a change is recommended, and the run end to end."""
import time

from app import tuning


def _c(cfg, tune, hold, ms=100, recall=0.9, right=1.0, current=False):
    half = lambda s: {"n": 10, "score": s, "recall@5": recall, "right_refusals": right, "ms": ms}  # noqa: E731
    return {"config": cfg, "current": current, "tune": half(tune), "holdout": half(hold)}


def _rows(hold_scores):
    """Per-question rows whose odd-numbered (held-out) questions have these scores."""
    return [{"score": x, "recall": 1.0, "right": True, "ms": 1.0} for s in hold_scores for x in (0.0, s)]


def test_gate_recommends_only_what_holds_up():
    A, B = {"mode": "hybrid", "rerank": True, "dynamic_k": True}, {"mode": "hybrid", "rerank": True, "dynamic_k": False}
    lo, hi = _rows([0.5] * 10), _rows([0.7] * 10)
    # better on both halves, on every held-out question
    d = tuning.decide([_c(A, 0.5, 0.5, current=True), _c(B, 0.7, 0.7)], [lo, hi])
    assert d["recommend"] == B and d["gain"] == 0.2 and d["why_not"] == []
    # better on the tuning half only: the held-out half does not confirm it
    d = tuning.decide([_c(A, 0.5, 0.5, current=True), _c(B, 0.7, 0.5)], [lo, lo])
    assert d["recommend"] is None and "under the 0.01" in d["why_not"][0]
    # a gain carried by one question does not survive resampling
    # a gain that half of the held-out questions contradict does not survive resampling
    d = tuning.decide([_c(A, 0.5, 0.5, current=True), _c(B, 0.7, 0.55)], [_rows([0.5] * 5 + [0.0] * 5), _rows([0.0] * 5 + [0.6] * 5)])
    assert d["recommend"] is None and "resamples" in d["why_not"][0]
    # a gain that costs recall is refused
    d = tuning.decide([_c(A, 0.5, 0.5, current=True), _c(B, 0.7, 0.7, recall=0.8)], [lo, hi])
    assert d["recommend"] is None and "Recall@5" in d["why_not"][-1]
    # the current settings win: nothing to do
    d = tuning.decide([_c(A, 0.7, 0.7, current=True), _c(B, 0.5, 0.5)], [hi, lo])
    assert d["recommend"] is None and "already the best" in d["why_not"][0]
    # equal quality, much faster: worth having
    d = tuning.decide([_c(A, 0.7, 0.7, ms=1000, current=True), _c(B, 0.7, 0.7, ms=200)], [hi, hi])
    assert d["recommend"] == B and d["ms_after"] == 200


def _wait(api, rid):
    for _ in range(600):
        r = api.get(f"/evals/runs/{rid}").json()
        if r["status"] in ("done", "failed"):
            return r
        time.sleep(0.2)
    raise TimeoutError


def test_tuning_run_and_dataset_from_feedback(admin, people, outsider):
    hr, viewer = people
    docs = {f"tune_note_{i}.md": f"Note {i}\n\nThe access code for storeroom {i} is ZX{i}Q{i * 7}. Ask the caretaker for the key.\n" for i in range(12)}
    ids = [admin.upload(n, t.encode(), visibility="org").json()["document_id"] for n, t in docs.items()]
    items = [{"question": f"What is the access code for storeroom {i}?", "gold": [{"filename": f"tune_note_{i}.md"}]} for i in range(12)]
    items += [{"question": f"What is the wingspan of the {b} in furlongs?", "gold": []} for b in ("albatross", "condor", "heron", "kestrel", "osprey", "petrel", "plover", "swift")]
    small = admin.post("/evals/datasets", json={"name": "too small", "items": items[:5]}).json()
    assert admin.post(f"/evals/datasets/{small['id']}/tune").status_code == 422
    ds = admin.post("/evals/datasets", json={"name": "storerooms", "items": items}).json()
    assert viewer.post(f"/evals/datasets/{ds['id']}/tune").status_code == 403 and outsider.post(f"/evals/datasets/{ds['id']}/tune").status_code == 404
    assert hr.post(f"/evals/datasets/{ds['id']}/tune").status_code == 403  # an editor, but not its author

    before = admin.get("/workspaces").json()[0]["settings"]
    job = admin.post(f"/evals/datasets/{ds['id']}/tune").json()
    done = _wait(admin, job["id"])
    assert done["status"] == "done", done
    cands, m = done["results"], done["metrics"]
    assert len(cands) == 12 and cands[0]["current"] and cands[0]["config"] == {k: before[k] for k in tuning.KEYS}
    assert all(c["tune"]["n"] == 10 and c["holdout"]["n"] == 10 and 0 <= c["holdout"]["score"] <= 1 for c in cands)
    assert (m["recommend"] is None) == bool(m["why_not"]) and "odd-numbered" in m["note"]
    assert admin.get("/workspaces").json()[0]["settings"] == before  # nothing was applied
    assert job["id"] not in [r["id"] for r in admin.get("/evals/runs").json()]  # not mixed in with evaluation runs
    assert [r["id"] for r in admin.get("/evals/runs", params={"tune": True}).json()][0] == job["id"]

    # a dataset from the answers people liked
    said = viewer.ask("What is the access code for storeroom 3?")
    assert said["sources"] and not said["final"]["abstained"]
    assert viewer.post("/chat/feedback", json={"trace_id": said["final"]["trace_id"], "rating": 1}).status_code == 200
    assert hr.post("/evals/datasets/from-feedback", json={}).status_code == 403
    made = admin.post("/evals/datasets/from-feedback", json={"name": "liked"})
    assert made.status_code == 200, made.text
    got = admin.get(f"/evals/datasets/{made.json()['id']}").json()["items"]
    mine = next(i for i in got if i["question"] == "What is the access code for storeroom 3?")
    assert mine["qtype"] == "feedback" and "tune_note_3.md" in [g["filename"] for g in mine["gold"]]
    assert outsider.post("/evals/datasets/from-feedback", json={}).status_code == 422  # nothing of this organization reaches another

    for d in (small["id"], ds["id"], made.json()["id"]):
        admin.delete(f"/evals/datasets/{d}")
    for i in ids:
        assert admin.delete(f"/documents/{i}").status_code == 200
