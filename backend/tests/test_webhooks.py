"""Webhooks: signed, per organization, to public addresses only, retried and given up. The receiver is a real local server."""
import sys
import time
from pathlib import Path

import pytest

from app import connectors, webhooks
from app.db import SessionLocal, WebhookDelivery, now
from test_connectors import fake, loopback, make, page  # noqa: F401  (fake and loopback are fixtures)

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "sdk" / "python"))
from rag_client import verify_webhook  # noqa: E402


def until(done, timeout=15):
    """Deliver what is due until the condition holds (the application's own loop may get there first)."""
    t = time.time()
    while time.time() - t < timeout:
        webhooks.deliver_due()
        if done():
            return
        time.sleep(0.1)
    raise TimeoutError("webhook delivery")


def delivery(did) -> WebhookDelivery:
    with SessionLocal() as db:
        return db.get(WebhookDelivery, did)


@pytest.fixture
def hook(admin, fake):  # noqa: F811
    """A webhook of the first organization to the local receiver, and what the receiver got."""
    got = []
    fake.answer = 204
    fake.routes["POST /hook"] = lambda q, body, headers: (got.append((body, dict(headers.items()))) or (fake.answer, {}, b""))
    made = admin.post("/admin/webhooks", json={"url": fake.url + "/hook", "events": ["document.indexed", "document.deleted", "connector.synced"]})
    assert made.status_code == 200, made.text
    yield made.json(), got
    admin.delete(f"/admin/webhooks/{made.json()['id']}")


def test_events_are_signed_and_go_only_to_the_organization_they_happened_in(admin, people, outsider, fake, loopback, hook):  # noqa: F811
    made, got = hook
    secret, hid = made["secret"], made["id"]
    assert secret.startswith("whsec_") and "secret" not in str(admin.get("/admin/webhooks").json())
    assert people[1].get("/admin/webhooks").status_code == 403  # admins only
    assert outsider.get("/admin/webhooks").json()["webhooks"] == []
    for call in (outsider.delete(f"/admin/webhooks/{hid}"), outsider.post(f"/admin/webhooks/{hid}/test"), outsider.get(f"/admin/webhooks/{hid}/deliveries")):
        assert call.status_code == 404
    for bad in ({"url": "http://example.com/hook", "events": ["document.indexed"]}, {"url": "https://user:pw@example.com/hook", "events": ["document.indexed"]},
                {"url": "https://example.com/hook", "events": ["document.read"]}, {"url": "https://example.com/hook", "events": []}):
        assert admin.post("/admin/webhooks", json=bad).status_code == 422, bad

    doc = admin.upload("harbour_notice.txt", data=b"The harbour office closes at noon on the last Friday of each month.").json()
    until(lambda: got)
    body, headers = got[0]
    event = verify_webhook(secret, body, headers["X-Rag-Signature"])
    assert event["event"] == headers["X-Rag-Event"] == "document.indexed" and str(event["id"]) == headers["X-Rag-Delivery"]
    assert event["data"]["filename"] == "harbour_notice.txt" and event["data"]["document_id"] == doc["document_id"] and "noon" not in body.decode()  # which document, never its text
    for wrong in (lambda: verify_webhook("whsec_other", body, headers["X-Rag-Signature"]), lambda: verify_webhook(secret, body + b" ", headers["X-Rag-Signature"]),
                  lambda: verify_webhook(secret, body, headers["X-Rag-Signature"], tolerance=-1), lambda: verify_webhook(secret, body, "v1=abc")):
        with pytest.raises(ValueError):
            wrong()

    # another organization's documents are not this endpoint's business
    theirs = outsider.upload("rival_notice.txt", data=b"The rival office opens at nine.").json()
    assert webhooks.deliver_due() == 0 and len(got) == 1
    outsider.delete(f"/documents/{theirs['document_id']}")

    assert admin.delete(f"/documents/{doc['document_id']}").status_code == 200
    until(lambda: len(got) == 2)
    gone = verify_webhook(secret, *[got[1][0], got[1][1]["X-Rag-Signature"]])
    assert gone["event"] == "document.deleted" and gone["data"]["document_id"] == doc["document_id"]
    listed = admin.get(f"/admin/webhooks/{hid}/deliveries").json()
    assert [(d["event"], d["status"], d["attempts"], d["response_code"]) for d in listed] == [("document.deleted", "delivered", 1, 204), ("document.indexed", "delivered", 1, 204)]
    assert admin.get("/admin/webhooks").json()["webhooks"][0]["last_error"] == ""


def test_a_failing_endpoint_is_tried_again_then_given_up_and_can_be_sent_once_more(admin, fake, loopback, hook, monkeypatch):  # noqa: F811
    made, got = hook
    hid, fake.answer = made["id"], 500
    did = admin.post(f"/admin/webhooks/{hid}/test").json()["delivery_id"]
    until(lambda: delivery(did).attempts == 1 and delivery(did).locked_until is None)  # the attempt is over, whoever made it
    d = delivery(did)
    assert d.status == "pending" and d.error == "the endpoint answered HTTP 500" and (d.next_try.replace(tzinfo=None) - now().replace(tzinfo=None)).total_seconds() > 40  # the first pause is about a minute
    assert webhooks.deliver_due() == 0 and len(got) == 1  # not before its time
    monkeypatch.setattr(webhooks, "PAUSES", [0, 0])
    with SessionLocal() as db:
        db.get(WebhookDelivery, did).next_try = now()
        db.commit()
    until(lambda: delivery(did).status == "failed")
    assert delivery(did).attempts == 3 and len(got) == 3
    assert admin.get("/admin/webhooks").json()["webhooks"][0]["last_error"] == "the endpoint answered HTTP 500"
    # the receiver is repaired: the delivery that was given up is sent again, and only that kind can be
    fake.answer = 200
    assert admin.post(f"/admin/webhooks/{hid}/deliveries/{did}/retry").status_code == 200
    until(lambda: delivery(did).status == "delivered")
    assert admin.post(f"/admin/webhooks/{hid}/deliveries/{did}/retry").status_code == 409
    # a switched-off endpoint gets nothing, and what was waiting for it is dropped
    assert admin.patch(f"/admin/webhooks/{hid}", params={"enabled": False}).json()["enabled"] is False
    calls = len(got)
    waiting = admin.post(f"/admin/webhooks/{hid}/test").json()["delivery_id"]
    until(lambda: delivery(waiting).status == "failed")
    assert len(got) == calls and delivery(waiting).error == "the endpoint was switched off"


def test_a_webhook_reaches_public_addresses_only_and_follows_no_redirect(admin, fake, hook, monkeypatch):  # noqa: F811
    made, got = hook
    monkeypatch.setattr(webhooks, "PAUSES", [])
    # without the test's exemption the guard is the real one: the local server is an internal address
    did = admin.post(f"/admin/webhooks/{made['id']}/test").json()["delivery_id"]
    until(lambda: delivery(did).status == "failed")
    assert "private or internal" in delivery(did).error and got == [] and not [c for c in fake.calls if c[0] == "POST"]
    # an endpoint that answers with a redirect is not followed to wherever it points
    from app import api
    monkeypatch.setattr(api, "_public_addr", lambda url: "127.0.0.1")
    fake.routes["POST /hook"] = lambda q, body, headers: (302, {"location": fake.url + "/internal"}, b"")
    did = admin.post(f"/admin/webhooks/{made['id']}/test").json()["delivery_id"]
    until(lambda: delivery(did).status == "failed")
    assert delivery(did).error == "the endpoint answered HTTP 302" and ("POST", "/internal") not in fake.calls


def test_an_endpoint_removed_while_a_delivery_is_on_its_way_does_not_stop_the_others(admin, fake, loopback, hook):  # noqa: F811
    made, got = hook
    other = admin.post("/admin/webhooks", json={"url": fake.url + "/second", "events": ["document.indexed"]}).json()
    seen = []
    fake.routes["POST /second"] = lambda q, body, headers: (seen.append(body) or (200, {}, b""))
    fake.routes["POST /hook"] = lambda q, body, headers: (admin.delete(f"/admin/webhooks/{made['id']}") and None) or (200, {}, b"")  # removed mid-delivery
    first = admin.post(f"/admin/webhooks/{made['id']}/test").json()["delivery_id"]
    second = admin.post(f"/admin/webhooks/{other['id']}/test").json()["delivery_id"]
    until(lambda: delivery(second) is not None and delivery(second).status == "delivered")
    assert delivery(first) is None and len(seen) == 1
    admin.delete(f"/admin/webhooks/{other['id']}")


def test_a_finished_sync_is_reported_and_test_deliveries_are_limited(admin, fake, loopback, hook, monkeypatch):  # noqa: F811
    made, got = hook
    fake.routes["GET /site/(.*)"] = lambda q, b, h, path: page("Quay rules", "Mooring lines are checked at every tide.") if path == "" else (404, {}, b"gone")
    cid = make(admin, "website", {"url": fake.url + "/site/", "max_pages": 3})
    try:
        assert connectors.run(cid)
        until(lambda: any(verify_webhook(made["secret"], b, h["X-Rag-Signature"])["event"] == "connector.synced" for b, h in got), timeout=60)
        synced = next(e for e in (verify_webhook(made["secret"], b, h["X-Rag-Signature"]) for b, h in got) if e["event"] == "connector.synced")
        monkeypatch.setattr(webhooks, "SENDS", (1, 600))  # an organization cannot use test deliveries to pour requests on an address
        assert 429 in [admin.post(f"/admin/webhooks/{made['id']}/test").status_code for _ in range(2)]
        assert synced["data"]["connector_id"] == cid and synced["data"]["status"] == "idle" and synced["data"]["stats"]["added"] == 1
    finally:
        admin.delete(f"/connectors/{cid}")
