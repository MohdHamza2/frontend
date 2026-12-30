"""The MCP endpoint: the protocol's handshake, the two tools, and that a key sees only what its owner may read."""
from conftest import Api

Q = "What is the range of salary band L4?"


def rpc(api, method, params=None, id=1):
    return api.post("/mcp", json={"jsonrpc": "2.0", "id": id, "method": method, **({"params": params} if params is not None else {})})


def key_of(client, who, scopes=("query",)):
    return Api(client, who.post("/apikeys", json={"name": "agent", "scopes": list(scopes)}).json()["key"])


def test_handshake_tools_and_refusals(client, admin):
    assert rpc(admin, "initialize", {"protocolVersion": "2025-06-18"}).status_code == 403  # a session, not a key
    assert client.post("/api/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    assert rpc(key_of(client, admin, ["read"]), "ping").status_code == 403  # a key without the query permission
    k = key_of(client, admin)
    init = rpc(k, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}).json()["result"]
    assert init["protocolVersion"] == "2025-03-26" and init["serverInfo"]["name"] == "lexiscan" and "tools" in init["capabilities"]
    assert rpc(k, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"] == "2025-06-18"
    assert k.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert rpc(k, "ping").json() == {"jsonrpc": "2.0", "id": 1, "result": {}}
    tools = rpc(k, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["search", "ask"] and all(t["inputSchema"]["type"] == "object" and t["annotations"]["readOnlyHint"] for t in tools)
    assert rpc(k, "resources/list").json()["error"]["code"] == -32601
    assert rpc(k, "tools/call", {"name": "delete_everything", "arguments": {}}).json()["error"]["code"] == -32602
    assert rpc(k, "tools/call", {"name": "search", "arguments": {"query": ""}}).json()["error"]["code"] == -32602
    assert rpc(k, "tools/call", {"name": "search", "arguments": {"query": "x" * 2001}}).json()["error"]["code"] == -32602
    for bad in ({"limit": [1]}, {"limit": True}, {"limit": 21}, {"limit": 1.5}, {"workspace_id": 2 ** 70}, {"workspace_id": True}, {"workspace_id": "1"}):
        r = rpc(k, "tools/call", {"name": "search", "arguments": {"query": "leave", **bad}})
        assert r.status_code == 200 and r.json()["error"]["code"] == -32602, bad  # a wrong type is an argument error, never a 500
    from app import main
    assert "/api/v1/mcp" in main.BUSY_ROUTES  # an agent in a loop is turned away like any other search when the process is full
    assert k.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}]).json()["error"]["code"] == -32600
    assert k.post("/mcp", json={"id": 1, "method": "ping"}).json()["error"]["code"] == -32600
    assert k.get("/mcp").status_code == 405 and k.delete("/mcp").status_code == 405
    closed = rpc(k, "tools/call", {"name": "search", "arguments": {"query": "leave", "workspace_id": 999999}}).json()["result"]
    assert closed["isError"] and "Workspace not found" in closed["content"][0]["text"]


def test_a_key_searches_and_asks_as_its_owner(client, people, outsider):
    hr, viewer = people
    call = lambda who, name, args: rpc(key_of(client, who), "tools/call", {"name": name, "arguments": args}).json()["result"]  # noqa: E731
    mine = call(hr, "search", {"query": Q, "limit": 3})
    assert not mine["isError"] and mine["structuredContent"]["passages"][0]["filename"] == "hr_salary_bands.txt" and len(mine["structuredContent"]["passages"]) <= 3
    assert mine["structuredContent"]["trace_id"] and '"hr_salary_bands.txt"' in mine["content"][0]["text"]
    theirs = call(viewer, "search", {"query": Q})["structuredContent"]["passages"]
    assert all(p["filename"] != "hr_salary_bands.txt" for p in theirs) and "salary" not in str(theirs).lower()  # the department file is not even a candidate
    assert all(p["filename"] != "hr_salary_bands.txt" for p in call(outsider, "search", {"query": Q})["structuredContent"]["passages"])  # another organization
    said = call(hr, "ask", {"question": Q})["structuredContent"]
    assert said["answer"] and not said["abstained"] and said["trace_id"] and any(s["filename"] == "hr_salary_bands.txt" for s in said["sources"])
    assert all(s["filename"] != "hr_salary_bands.txt" for s in call(viewer, "ask", {"question": Q})["structuredContent"]["sources"])
