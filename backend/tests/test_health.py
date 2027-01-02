"""Knowledge health: refused questions, documents that disagree, passed dates, answers whose source changed."""
import time

from app import health
from app.db import SessionLocal, Webhook, WebhookDelivery

GAP = ["Who won the regional chess olympiad of 1987?", "Which team won the 1987 regional chess olympiad?"]


def _report(api, **params):
    r = api.post("/knowledge/health", params=params)
    assert r.status_code == 200, r.text
    for _ in range(300):
        got = api.get("/knowledge/health").json()
        if got["latest"]["id"] == r.json()["id"] and got["latest"]["status"] != "running":
            assert got["latest"]["status"] == "done", got["latest"]
            return got["latest"]["data"]
        time.sleep(0.2)
    raise TimeoutError


def test_sentence_test_and_dates():
    one = health.disagreements("Our terms. Invoices are payable within 30 days of receipt.", "Invoices are payable within 45 days of receipt. Thank you.")
    assert [(d["a_values"], d["b_values"]) for d in one] == [(["30"], ["45"])]
    assert health.disagreements("Invoices are payable within 30 days of receipt.", "Invoices are payable within 30 days of receipt.") == []
    assert health.disagreements("Page 3 of 10", "Page 4 of 10") == []  # a figure, but not a statement
    assert health.disagreements("The meeting room on floor 3 seats 12 people.", "Backups of the main database are kept for 35 days.") == []
    assert health._date("31 March 2024").date().isoformat() == "2024-03-31" and health._date("March 3rd, 2024").day == 3 and health._date("31 Smarch 2024") is None


def test_report_finds_gaps_disagreements_passed_dates_and_outdated_answers(admin, people, outsider):
    hr, viewer = people
    up = lambda name, text: admin.upload(name, text.encode(), visibility="org").json()["document_id"]  # noqa: E731
    a = up("supplier_terms_north.md", "Supplier terms, north region\n\nInvoices are payable within 30 days of receipt. Deliveries are made on weekdays.\n")
    b = up("supplier_terms_south.md", "Supplier terms, south region\n\nInvoices are payable within 45 days of receipt. Deliveries are made on weekdays.\n")
    c = up("fire_certificate.md", "Fire safety certificate\n\nThis certificate is valid until 31 March 2024. The inspector was satisfied.\n")
    rota = up("shift_rota.md", "Shift rota\n\nThe night shift starts at 22:00 and ends at 06:00. Handover takes fifteen minutes.\n")
    for q in GAP:
        assert viewer.ask(q)["final"]["abstained"]
    said = viewer.ask("When does the night shift start?")
    assert rota in {s["doc_id"] for s in said["sources"]}
    rota2 = up("shift_rota.md", "Shift rota\n\nThe night shift starts at 23:00 and ends at 07:00. Handover takes fifteen minutes.\n")

    assert hr.post("/knowledge/health").status_code == 403 and viewer.get("/knowledge/health").status_code == 403
    d = _report(admin)
    gap = next(g for g in d["gaps"] if "chess olympiad" in g["question"])
    assert gap["asked"] == 2 and gap["people"] == 1 and len(gap["also"]) == 1  # two wordings, one gap
    con = next(x for x in d["conflicts"] if {x["a"]["doc_id"], x["b"]["doc_id"]} == {a, b})
    assert {tuple(con["a_values"]), tuple(con["b_values"])} == {("30",), ("45",)} and "Deliveries" not in con["a_text"]
    assert not any({x["a"]["doc_id"], x["b"]["doc_id"]} == {rota, rota2} for x in d["conflicts"])  # two versions of one file are history, not a disagreement
    assert next(e for e in d["expired"] if e["doc_id"] == c)["date"] == "2024-03-31"
    old = next(o for o in d["outdated_answers"] if o["question"] == "When does the night shift start?")
    assert old["asked_by"] == "viewer@aldermoor.example" and old["changed"][0]["filename"] == "shift_rota.md" and "22:00" in " ".join(old["changed"][0]["no_longer_says"])
    assert d["summary"]["conflicts"] == len(d["conflicts"]) and d["scanned"]["documents"] >= 5

    theirs = _report(outsider)  # another organization sees nothing of this one
    assert theirs["summary"] == {"gaps": 0, "conflicts": 0, "expired": 0, "outdated_answers": 0, "duplicates": 0}

    # an organization that listens for the event gets a scheduled report once per period
    with SessionLocal() as db:
        hook = Webhook(org_id=1, url="https://hooks.example.org/x", events=[health.EVENT], secret="x", enabled=True)
        db.add(hook)
        db.query(health.HealthReport).delete()
        db.commit()
        hid = hook.id
    try:
        health.scheduled()
        health.scheduled()
        with SessionLocal() as db:
            sent = db.query(WebhookDelivery).filter_by(webhook_id=hid).all()
            assert len(sent) == 1 and sent[0].event == "knowledge.report" and sent[0].payload["summary"]["conflicts"] >= 1 and "question" not in str(sent[0].payload)
    finally:
        with SessionLocal() as db:
            db.query(Webhook).filter_by(id=hid).with_for_update().all()  # the application's loop may be recording this delivery: same lock order as it
            db.query(WebhookDelivery).filter_by(webhook_id=hid).delete()
            db.query(Webhook).filter_by(id=hid).delete()
            db.commit()
    for i in (a, b, c, rota2):
        assert admin.delete(f"/documents/{i}").status_code == 200


def test_the_entailment_model_finds_a_disagreement_that_is_not_about_a_figure(admin, monkeypatch):
    from app import providers
    from app.config import settings
    up = lambda name, text: admin.upload(name, text.encode(), visibility="org").json()["document_id"]  # noqa: E731
    a = up("depot_hours_east.md", "Depot opening hours, east site\n\nThe east depot is open to customers on Sundays throughout the year. Collections need a booking reference.\n")
    b = up("depot_hours_notice.md", "Depot opening hours, notice\n\nThe east depot is closed to customers on Sundays throughout the year. Collections need a booking reference.\n")
    assert not any({x["a"]["doc_id"], x["b"]["doc_id"]} == {a, b} for x in _report(admin)["conflicts"])  # no figure differs: the sentence test is silent
    monkeypatch.setattr(settings, "nli_model", "fake")
    pair = lambda: [x for x in _report(admin)["conflicts"] if {x["a"]["doc_id"], x["b"]["doc_id"]} == {a, b}]  # noqa: E731
    scores = lambda hi: monkeypatch.setattr(providers, "nli", lambda pairs, model="", max_len=512: [  # noqa: E731
        (0.0, hi if ("open to" in p and "closed to" in h) or ("closed to" in p and "open to" in h) else 0.01) for p, h in pairs])
    reply, prompts = {"same": True, "contradict": True}, []
    monkeypatch.setattr(providers, "chat_json", lambda messages, model="", max_tokens=0, usage=None, timeout=None: prompts.append(messages[0]["content"]) or reply)
    # the entailment model proposes, the language model has to agree: "same thing, cannot both be true"
    scores(0.99)
    con = pair()[0]
    assert con["how"] == "read by the entailment model, confirmed by the language model" and con["score"] == 0.99 and {"open to" in con["a_text"], "open to" in con["b_text"]} == {True, False}  # "open to": the titles say "opening"
    assert "open to customers on Sundays" in prompts[0] and "closed to customers on Sundays" in prompts[0]
    # however sure the entailment model is: on a real corpus it scored separate studies on one topic at 0.98 and more
    reply["contradict"] = False
    data = _report(admin)
    assert not any({x["a"]["doc_id"], x["b"]["doc_id"]} == {a, b} for x in data["conflicts"]) and data["scanned"]["pairs_asked"] >= 1 and data["scanned"]["pairs_likely"] >= 1
    reply["contradict"] = True
    scores(0.7)  # likely but not certain: treated the same way
    assert pair()[0]["score"] == 0.7
    scores(0.4)  # below the floor: the language model is not asked
    asked = len(prompts)
    assert not pair() and len(prompts) == asked
    scores(0.99)
    monkeypatch.setattr(settings, "health_confirm_pairs", 1)  # the reports above have used this hour's allowance for the workspace
    data = _report(admin)
    assert data["scanned"]["pairs_asked"] == 0 and data["scanned"]["pairs_likely"] >= 1 and not any({x["a"]["doc_id"], x["b"]["doc_id"]} == {a, b} for x in data["conflicts"])
    monkeypatch.setattr(settings, "health_confirm_pairs", 40)
    monkeypatch.setattr(settings, "health_confirm_floor", 0)  # no second reader: the entailment model alone, from HEALTH_CONTRADICTION
    assert pair()[0]["how"] == "read by the entailment model"
    scores(0.7)
    assert not pair()
    monkeypatch.setattr(providers, "nli", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("could not fetch the model")))
    assert isinstance(_report(admin)["conflicts"], list)  # a model that cannot load leaves the rest of the report standing
