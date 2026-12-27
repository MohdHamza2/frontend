"""Regression tests for the security review of governance, document history, knowledge health and tuning."""
import threading
import time

from app import chunking, health, sensitive, temporal
from app.db import HealthReport, SessionLocal


def _took(fn) -> float:
    t0 = time.perf_counter()
    fn()
    return time.perf_counter() - t0


def test_text_built_to_be_slow_is_scanned_in_bounded_time():
    # each of these made a pattern rescan the same run again and again (quadratic) before the repeats were bounded
    hostile = ["password=" * 60_000, "a." * 250_000, "eyJ" * 150_000, "api key " + "-" * 400_000, "secret: " + "x" * 400_000]
    for text in hostile:
        assert _took(lambda: sensitive.find(text)) < 3, text[:12]
    assert _took(lambda: list(health._EXPIRY.finditer("valid until" + " " * 300_000 + "x"))) < 2
    # the real things are still found
    assert sensitive.scan("mail jo.bloggs+x@example.co.uk, password: hunter2Zebra, key AKIAIOSFODNN7EXAMPLE") == {"secret": 2, "email": 1}
    assert health._EXPIRY.search("This certificate is valid until: 31 March 2024.")
    # and no passage is unbounded: a table that is one enormous row is cut
    row = "|" + "-|" * 200_000
    assert max(map(len, chunking.split_table(f"|a|\n|---|\n{row}", 800))) <= 8000


def test_comparing_two_large_unrelated_versions_is_bounded():
    a = [f"The {i}th clause of the first agreement concerns matter number {i * 7}." for i in range(3000)]
    b = [f"Entirely different wording about topic {i * 13} in the second contract, part {i}." for i in range(3000)]
    assert _took(lambda: temporal.diff(a, b)) < 10
    d = temporal.diff(a, b)
    assert len(d["removed"]) == 3000 and len(d["added"]) == 3000 and d["changed"] == []  # too large to pair: reported as removed and added
    small = temporal.diff(["Invoices are payable within 30 days.", "Unchanged."], ["Invoices are payable within 45 days.", "Unchanged."])
    assert small["changed"][0]["values_after"] == ["45"]
    assert temporal.parse_when("9999-12-31") is None and temporal.parse_when("2026-03-01").hour == 23


def test_reports_across_everything_are_for_signed_in_admins(admin, people):
    key = admin.post("/apikeys", json={"name": "ops", "scopes": ["admin"]}).json()["key"]
    by_key = lambda method, path: admin.c.request(method, "/api/v1" + path, headers={"X-API-Key": key}).status_code  # noqa: E731
    assert [by_key("GET", p) for p in ("/admin/governance", "/knowledge/health", "/admin/governance/access/1")] == [403, 403, 403]
    assert by_key("POST", "/knowledge/health") == 403 and by_key("POST", "/admin/governance/scan") == 403
    assert admin.get("/admin/governance").status_code == 200 and admin.get("/knowledge/health").status_code == 200


def test_replaced_versions_keep_their_permissions_and_deletion_is_whole(admin, people):
    hr, viewer = people
    v1 = hr.upload("rota_plan.md", b"The summer rota has the bridge crew on six hour watches.", visibility="department").json()["document_id"]
    v2 = hr.upload("rota_plan.md", b"The summer rota has the bridge crew on four hour watches.", visibility="org").json()["document_id"]
    # the replaced version was for one department: nobody can open it up, not even the person who uploaded it
    assert hr.patch(f"/documents/{v1}", json={"visibility": "org"}).status_code == 409
    assert viewer.get(f"/documents/{v1}").status_code in (403, 404) and viewer.get(f"/documents/{v2}").status_code == 200
    # findings of the sensitive-data scan are not part of what a reader of the document gets
    card = admin.upload("card_note.md", b"Card on file 4111 1111 1111 1111 for the chandlery account.", visibility="org").json()["document_id"]
    assert not any(k.startswith("sensitive") for k in viewer.get(f"/documents/{card}").json()["meta"])
    assert admin.get("/admin/governance").json()["totals"]["card"]["documents"] >= 1
    # an admin's key opens the current version but not the department's older one: it cannot delete half of the file
    key = admin.post("/apikeys", json={"name": "cleanup", "scopes": ["admin", "write", "read"]}).json()["key"]
    assert admin.c.get(f"/api/v1/documents/{v2}", headers={"X-API-Key": key}).status_code == 200
    assert admin.c.delete(f"/api/v1/documents/{v2}", headers={"X-API-Key": key}).status_code == 403
    assert admin.get(f"/documents/{v2}").status_code == 200 and hr.get(f"/documents/{v1}").status_code == 200
    with SessionLocal() as db:
        db.add(HealthReport(org_id=1, workspace_id=1, status="done", data={"conflicts": [{"a_text": "six hour watches"}]}))
        db.commit()
    assert admin.delete(f"/documents/{v2}").status_code == 200 and admin.get(f"/documents/{v1}").status_code == 404
    with SessionLocal() as db:
        assert db.query(HealthReport).filter_by(workspace_id=1).count() == 0  # a report quoting a deleted document goes with it
    assert admin.post("/search/explore", json={"query": "bridge crew watches", "as_of": "9999-12-31"}).status_code == 422
    assert admin.delete(f"/documents/{card}").status_code == 200


def test_runs_started_together_cannot_all_pass_the_limit(admin, monkeypatch):
    from app import evals
    monkeypatch.setattr(evals, "run_eval", lambda *a: None)  # the runs stay "queued": every accepted one counts for the whole test
    items = [{"question": f"What is rule {i}?", "gold": []} for i in range(3)]
    ds = admin.post("/evals/datasets", json={"name": "race", "items": items}).json()
    codes = []

    def go(i):
        codes.append(admin.post("/evals/runs", json={"dataset_id": ds["id"], "name": f"r{i}", "config": {}}).status_code)
    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        assert sorted(codes) == [200, 200] + [409] * 6, codes
    finally:
        assert admin.delete(f"/evals/datasets/{ds['id']}").status_code == 200  # takes its queued runs with it


def test_a_deep_report_is_limited_to_one_an_hour(admin):
    first = admin.post("/knowledge/health", params={"deep": True})
    assert first.status_code == 200
    for _ in range(300):
        if admin.get("/knowledge/health").json()["latest"]["status"] != "running":
            break
        time.sleep(0.1)
    assert admin.post("/knowledge/health", params={"deep": True}).status_code == 429
    assert admin.post("/knowledge/health").status_code == 200
