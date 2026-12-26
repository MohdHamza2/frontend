"""Sensitive-data discovery, exposure, and the access reports."""
from app import sensitive
from app.db import Document, SessionLocal

CARD = "4111 1111 1111 1111"
PAYROLL = f"Payroll note\n\nCorporate card {CARD} is held by finance. Contact pay@aldermoor.example or +44 20 7946 0958.\n".encode()


def test_detector_validates_what_it_finds():
    found = sensitive.scan(f"card {CARD}, IBAN GB82 WEST 1234 5698 7654 32, SSN 123-45-6789, PAN ABCDE1234F, key AKIAIOSFODNN7EXAMPLE, "
                           "password = hunter2secret9, jo@example.org, (415) 555-0132")
    assert found == {"secret": 2, "card": 1, "bank_account": 1, "national_id": 2, "email": 1, "phone": 1}
    assert sensitive._verhoeff("2363") and not sensitive._verhoeff("2364")
    # a number the text calls a card or a password is taken at its word, check digit or not; an IMEI passes the card check digit but is no card
    assert sensitive.scan("card number 4111 1111 1111 1112") == {"card": 1} and sensitive.scan("Your temporary password is R9!pXk$8tMw5.") == {"secret": 1}
    assert sensitive.scan("**API Key**: b7a5f380-12c3-4e5a-b9d6-3f4e8a2b6c1d") == {"secret": 1}
    for prose in ["ref 4111 1111 1111 1112", "device identifier 490154203237518", "IBAN GB82 WEST 1234 5698 7654 33", "token: required for every request",
                  "the password policy and the API key rotation schedule", "password must be at least 12 characters",
                  "password: at least twelve characters", "2024-01-15 1234 5678 9012, ref 1000000000000000", "version 10.0.26300 build 4521 3364 7785"]:
        assert sensitive.scan(prose) == {}, prose


def test_exposure_follows_permissions_and_never_quotes_values(admin, people, outsider):
    hr, viewer = people
    doc = admin.upload("payroll_note.md", PAYROLL, visibility="org").json()
    with SessionLocal() as db:
        assert db.get(Document, doc["document_id"]).meta["sensitive"] == {"card": 1, "email": 1, "phone": 1}
    for who in (hr, viewer, outsider):  # the reports are for admins of this organization
        assert who.get("/admin/governance").status_code in (403, 404) or who is outsider
    assert hr.get("/admin/governance").status_code == 403 and viewer.get(f"/admin/governance/documents/{doc['document_id']}/audience").status_code == 403

    over = admin.get("/admin/governance")
    assert CARD not in over.text and "4111" not in over.text  # counts and pages, never the number
    row = next(e for e in over.json()["exposed"] if e["id"] == doc["document_id"])
    assert row["level"] == "high" and row["found"] == {"card": 1} and row["readers"] == over.json()["people"]
    assert over.json()["totals"]["card"]["documents"] >= 1

    # what a change would do, before making it
    aud = admin.get(f"/admin/governance/documents/{doc['document_id']}/audience?visibility=department&department=hr").json()
    lost = {p["email"] for p in aud["proposed"]["lost"]}
    assert "viewer@aldermoor.example" in lost and "hr@aldermoor.example" not in lost and aud["proposed"]["gained"] == []
    assert aud["proposed"]["readers"] == aud["readers"] - aud["proposed"]["lost_total"]
    assert admin.get(f"/documents/{doc['document_id']}").json()["acl"] == ["org"]  # nothing was changed
    assert viewer.get(f"/documents/{doc['document_id']}").status_code == 200

    assert admin.patch(f"/documents/{doc['document_id']}", json={"visibility": "department", "department": "hr"}).status_code == 200
    row = next(e for e in admin.get("/admin/governance").json()["exposed"] if e["id"] == doc["document_id"])
    assert row["level"] != "high" and row["readers"] == aud["proposed"]["readers"]  # the preview was right

    # one person's reach
    vid = next(u["id"] for u in admin.get("/admin/users?q=viewer@aldermoor").json())
    hid = next(u["id"] for u in admin.get("/admin/users?q=hr@aldermoor").json())
    see = lambda uid: {d["id"] for d in admin.get(f"/admin/governance/access/{uid}").json()["sensitive_documents"]}  # noqa: E731
    assert doc["document_id"] in see(hid) and doc["document_id"] not in see(vid)
    assert admin.get(f"/admin/governance/access/{vid}").json()["sees_everything"] is False

    # another organization's ids are not found, in either direction
    theirs = outsider.get("/admin/users").json()[0]["id"]
    assert admin.get(f"/admin/governance/access/{theirs}").status_code == 404
    assert outsider.get(f"/admin/governance/documents/{doc['document_id']}/audience").status_code == 404
    assert all(e["id"] != doc["document_id"] for e in outsider.get("/admin/governance").json()["exposed"])
    assert admin.delete(f"/documents/{doc['document_id']}").status_code == 200


def test_documents_indexed_earlier_are_scanned_on_request(admin):
    from app.db import Document, SessionLocal
    doc = admin.upload("old_keys.md", b"Deploy notes\n\nThe staging key is AKIAIOSFODNN7EXAMPLE and must be rotated.\n", visibility="private").json()
    with SessionLocal() as db:  # as if it had been indexed before the scan existed
        d = db.get(Document, doc["document_id"])
        d.meta = {k: v for k, v in d.meta.items() if not k.startswith("sensitive")}
        db.commit()
    before = admin.get("/admin/governance").json()
    assert before["unscanned"] >= 1 and all(e["id"] != doc["document_id"] for e in before["exposed"])
    assert admin.post("/admin/governance/scan").json()["remaining"] == 0
    after = admin.get("/admin/governance").json()
    row = next(e for e in after["exposed"] if e["id"] == doc["document_id"])
    assert after["unscanned"] == 0 and row["found"] == {"secret": 1} and row["level"] == "low"  # private: owner and admins only
    assert admin.delete(f"/documents/{doc['document_id']}").status_code == 200
