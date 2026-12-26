"""Restricted workspaces: a member list decides who can open a workspace at all, before any document permission."""
import pytest


@pytest.fixture()
def board(admin, people):
    ws = admin.post("/workspaces", json={"name": "Board papers", "members": ["dept:HR"]})
    assert ws.status_code == 200 and ws.json()["members"] == ["dept:hr"]
    wid = ws.json()["id"]
    up = admin.upload("board_minutes.txt", b"The board approved the Corvane acquisition at 41 million on 3 March.", workspace_id=wid).json()
    yield wid, up["document_id"], up["task_id"]
    admin.delete(f"/workspaces/{wid}")


def opens(api, wid):
    return {w["id"] for w in api.get("/workspaces").json()} >= {wid}


def test_only_members_and_admins_can_open_a_restricted_workspace(admin, people, outsider, board):
    hr, viewer = people
    wid, doc, task = board
    assert opens(admin, wid) and opens(hr, wid) and not opens(viewer, wid) and not opens(outsider, wid)
    mine = next(w for w in hr.get("/workspaces").json() if w["id"] == wid)
    assert mine["restricted"] is True and "members" not in mine  # who else is on the list is for admins
    # the document is readable by the whole organization, and still closed to somebody who cannot open its workspace
    doors = [("get", "/documents", {"params": {"workspace_id": wid}}), ("get", f"/documents/{doc}", {}), ("get", f"/documents/{doc}/chunks", {}),
             ("get", f"/documents/{doc}/file", {}), ("get", f"/documents/task/{task}", {}), ("get", "/dashboard", {"params": {"workspace_id": wid}}),
             ("get", "/graph", {"params": {"workspace_id": wid}}), ("post", "/search/explore", {"json": {"query": "Corvane acquisition", "workspace_id": wid}}),
             ("post", "/chat/ask", {"json": {"query": "What did the board approve?", "workspace_id": wid}})]
    for method, path, kw in doors:  # each door is open to a member, so a 404 below is the workspace and not a mistyped path
        assert getattr(hr, method)(path, **kw).status_code == 200, path
        for who in (viewer, outsider):
            assert getattr(who, method)(path, **kw).status_code == 404, path
    assert viewer.post("/documents/upload-doc", files={"file": ("x.txt", b"x")}, data={"workspace_id": str(wid)}).status_code in (403, 404)
    # the organization's default workspace is open, so a request that names none still works and never reaches the closed one
    assert all(d["id"] != doc for d in viewer.get("/documents").json())
    assert "Corvane" not in viewer.ask("What did the board approve about Corvane?")["answer"]
    assert "41 million" in hr.ask("At what price did the board approve the Corvane acquisition?", workspace_id=wid)["answer"]


def test_taking_somebody_off_the_list_closes_what_they_made_there(admin, people, board):
    hr, viewer = people
    wid, doc, _ = board
    asked = hr.ask("At what price did the board approve the Corvane acquisition?", workspace_id=wid)
    sid = asked["events"][0]["session_id"]
    ds = hr.post("/evals/datasets", json={"name": "board set", "workspace_id": wid, "items": [{"question": "Price of Corvane?", "expected_answer": "41 million"}]}).json()["id"]
    assert any(s["id"] == sid for s in hr.get("/chat/sessions").json()) and hr.get(f"/evals/datasets/{ds}").status_code == 200
    assert any(t["workspace_id"] == wid for t in hr.get("/traces").json()["traces"])
    r = admin.patch(f"/workspaces/{wid}", json={"members": ["user:Viewer@aldermoor.example", "group:Directors"]})
    assert r.status_code == 200
    assert next(w for w in admin.get("/workspaces").json() if w["id"] == wid)["members"] == ["user:viewer@aldermoor.example", "group:directors"]
    assert opens(viewer, wid) and not opens(hr, wid) and viewer.get(f"/documents/{doc}").status_code == 200
    assert all(s["id"] != sid for s in hr.get("/chat/sessions").json())
    assert hr.get(f"/chat/sessions/{sid}").status_code == 404 and hr.get(f"/chat/export/{sid}").status_code == 404
    assert hr.get(f"/evals/datasets/{ds}").status_code == 404 and all(d["id"] != ds for d in hr.get("/evals/datasets").json())
    assert all(t["workspace_id"] != wid for t in hr.get("/traces").json()["traces"])
    assert hr.post("/chat/ask", json={"query": "And the date?", "workspace_id": wid, "session_id": sid}).status_code == 404
    # an empty list opens it to the organization again, and what was made there is back
    assert admin.patch(f"/workspaces/{wid}", json={"members": []}).status_code == 200
    assert opens(hr, wid) and hr.get(f"/chat/sessions/{sid}").status_code == 200


def test_member_lists_are_validated_and_only_admins_set_them(admin, people, outsider, board):
    hr, _ = people
    wid, _, _ = board
    for bad in (["role:admin"], ["org"], ["user:nobody@aldermoor.example"], ["user:eve@rival.example"], ["dept:"], ["group:" + "x" * 201]):
        assert admin.patch(f"/workspaces/{wid}", json={"members": bad}).status_code == 422, bad
    assert hr.patch(f"/workspaces/{wid}", json={"members": []}).status_code == 403
    assert outsider.patch(f"/workspaces/{wid}", json={"members": []}).status_code == 404
    # an admin's API key is a credential, not the admin: it opens a restricted workspace only when its owner is on the list
    key = admin.post("/apikeys", json={"name": "ws", "scopes": ["read"]}).json()
    h = {"X-API-Key": key["key"]}
    assert admin.c.get("/api/v1/documents", params={"workspace_id": wid}, headers=h).status_code == 404
    me = admin.get("/auth/me").json()["email"]
    admin.patch(f"/workspaces/{wid}", json={"members": [f"user:{me}"]})
    assert admin.c.get("/api/v1/documents", params={"workspace_id": wid}, headers=h).status_code == 200
    admin.delete(f"/apikeys/{key['id']}")


def test_an_organization_export_holds_the_files_and_respects_who_may_read(admin, people, outsider, board):
    import io
    import json
    import zipfile
    hr, viewer = people
    wid, doc, _ = board
    assert hr.get("/admin/export").status_code == 403 and viewer.get("/admin/export").status_code == 403
    r = admin.get("/admin/export")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    docs = json.loads(z.read("documents.json"))
    mine = next(d for d in docs if d["id"] == doc)
    assert z.read(mine["file"]) == b"The board approved the Corvane acquisition at 41 million on 3 March." and mine["acl"] and "path" not in mine
    accounts = json.loads(z.read("accounts.json"))
    assert "hr@aldermoor.example" in {u["email"] for u in accounts} and not any("pw_hash" in u for u in accounts) and "$argon2" not in r.text and "$2b$" not in z.read("accounts.json").decode()
    assert {w["id"] for w in json.loads(z.read("workspaces.json"))} >= {wid} and json.loads(z.read("manifest.json"))["files_missing"] == []
    theirs = json.loads(zipfile.ZipFile(io.BytesIO(outsider.get("/admin/export").content)).read("documents.json"))
    assert all(d["id"] != doc for d in theirs)  # another organization's export
    # an admin's API key is not on the restricted workspace's list: its export leaves that workspace out
    key = admin.post("/apikeys", json={"name": "export", "scopes": ["read", "admin"]}).json()
    by_key = zipfile.ZipFile(io.BytesIO(admin.c.get("/api/v1/admin/export", headers={"X-API-Key": key["key"]}).content))
    assert all(d["id"] != doc for d in json.loads(by_key.read("documents.json"))) and all(w["id"] != wid for w in json.loads(by_key.read("workspaces.json")))
    admin.delete(f"/apikeys/{key['id']}")
    assert any(a["action"] == "org.export" for a in admin.get("/admin/audit", params={"action": "org.export"}).json())


def test_review_findings_stay_fixed(admin, people, board):
    from app import scim
    from app.db import Org, SessionLocal
    hr, viewer = people
    wid, doc, _ = board
    # comparing by id must not write the name of a closed workspace's document into a trace the caller can read
    r = viewer.post("/compare", json={"doc_a": doc, "doc_b": doc})
    assert r.status_code == 200 and "not found or not accessible" in r.text and "board_minutes" not in r.text
    assert all("board_minutes" not in t["query"] for t in viewer.get("/traces").json()["traces"])
    # an admin's API key whose owner is not on the list does not read what was asked in the restricted workspace
    hr.ask("At what price did the board approve the Corvane acquisition?", workspace_id=wid)
    key = admin.post("/apikeys", json={"name": "t", "scopes": ["read", "admin"]}).json()
    h = {"X-API-Key": key["key"]}
    seen = admin.c.get("/api/v1/traces", headers=h).json()["traces"]
    assert all(t["workspace_id"] != wid for t in seen) and any(t["workspace_id"] == wid for t in admin.get("/traces").json()["traces"])
    assert admin.c.get("/api/v1/analytics/summary", headers=h).status_code == 200
    admin.delete(f"/apikeys/{key['id']}")
    # a directory renaming or removing a group: member lists follow, and a list is never left empty (empty means everyone)
    admin.patch(f"/workspaces/{wid}", json={"members": ["group:Directors", "dept:hr"]})
    with SessionLocal() as db:
        org = db.get(Org, admin.get("/admin/org").json()["id"])
        scim._regroup_documents(db, org, "Directors", "Board")
    members = lambda: next(w for w in admin.get("/workspaces").json() if w["id"] == wid)["members"]  # noqa: E731
    assert members() == ["group:board", "dept:hr"]
    admin.patch(f"/workspaces/{wid}", json={"members": ["group:board"]})
    with SessionLocal() as db:
        scim._regroup_documents(db, db.get(Org, org.id), "board", None)
    assert members() == ["nobody"] and not opens(hr, wid) and not opens(viewer, wid) and opens(admin, wid)


def test_no_workspace_named_means_the_default_one_or_nothing(admin, people):
    hr, viewer = people
    first = min(w["id"] for w in admin.get("/workspaces").json())
    try:
        assert admin.patch(f"/workspaces/{first}", json={"members": ["dept:hr"]}).status_code == 200
        other = admin.post("/workspaces", json={"name": "Open to all"}).json()["id"]
        assert hr.get("/documents").status_code == 200
        r = viewer.get("/documents")
        assert r.status_code == 404 and "workspace_id" in r.json()["detail"]
        # the upload is refused instead of landing in the next workspace the sender may open
        assert viewer.post("/chat/ask", json={"query": "anything"}).status_code == 404
        assert viewer.get("/documents", params={"workspace_id": other}).status_code == 200
        admin.delete(f"/workspaces/{other}")
    finally:
        admin.patch(f"/workspaces/{first}", json={"members": []})
