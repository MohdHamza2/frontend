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
    # without naming a workspace a caller lands in the first one they may open, never in a closed one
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
