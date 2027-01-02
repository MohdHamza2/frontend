"""Connectors: incremental sync, deletion at the source, permissions, credentials, tenant isolation.

The website runs against a real local HTTP server and the database against PostgreSQL (when the tests run on it).
The cloud services are local stand-ins that answer the way their published APIs do.
"""
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from app import api, connectors, vectorstore
from app.config import settings
from app.db import Connector, Document, SessionLocal


class Fake:
    """A local HTTP server; routes maps "METHOD /path-regex" to a function (query, body, headers) -> (status, headers, bytes | json)."""

    def __init__(self):
        self.routes, self.calls = {}, []
        fake = self

        class H(BaseHTTPRequestHandler):
            def _do(self):
                u = urlparse(self.path)
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                fake.calls.append((self.command, u.path))
                for key, fn in fake.routes.items():
                    method, pattern = key.split(" ", 1)
                    m = re.fullmatch(pattern, u.path)
                    if method == self.command and m:
                        status, headers, out = fn({k: v[0] for k, v in parse_qs(u.query).items()}, body, self.headers, *m.groups())
                        break
                else:
                    status, headers, out = 404, {}, b"not found"
                if not isinstance(out, bytes):
                    out, headers = json.dumps(out).encode(), {"content-type": "application/json", **headers}
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = _do

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.server.shutdown()


@pytest.fixture
def loopback(monkeypatch):
    """Lets the fetcher reach the local test server; everything else about it (pinned address, redirects, limits) stays real."""
    monkeypatch.setattr(api, "_public_addr", lambda url: urlparse(url).hostname)


def page(title, body, links=()):
    return 200, {"content-type": "text/html"}, (f"<html><head><title>{title}</title></head><body><h1>{title}</h1><p>{body}</p>"
                                                + "".join(f'<a href="{h}">link</a>' for h in links) + "</body></html>").encode()


def settle(timeout=120):
    """Wait for the indexing jobs a sync queued."""
    t = time.time()
    while time.time() - t < timeout:
        with SessionLocal() as db:
            if not db.query(Document).filter(Document.status.in_(["queued", "processing"])).count():
                return
        time.sleep(0.2)
    raise TimeoutError("indexing")


def docs_of(cid):
    with SessionLocal() as db:
        return {d.external_id: d for d in db.query(Document).filter(Document.connector_id == cid, Document.status != "superseded")}


def make(admin, kind, config, **extra):
    r = admin.post("/connectors", json={"kind": kind, "name": f"test {kind}", "config": config, **extra})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def stats(cid):
    with SessionLocal() as db:
        c = db.get(Connector, cid)
        return c.status, c.stats, c.error


def test_website_sync_is_incremental_and_follows_deletions(admin, fake, loopback):
    site = {"/": page("Harbour handbook", "Welcome to the harbour office.", ["/tides", "/berths", "/private/keys"]),
            "/tides": page("Tide tables", "Spring tide at the quay reaches 4.8 metres."),
            "/berths": page("Berth allocation", "Berth nine is reserved for the pilot cutter Marigold."),
            "/private/keys": page("Keys", "The gate code is 7731.")}
    fake.routes["GET /robots.txt"] = lambda *a: (200, {"content-type": "text/plain"}, b"User-agent: *\nDisallow: /private/\n")
    fake.routes["GET (/.*)"] = lambda q, b, h, path: site.get(path) or (404, {}, b"gone")
    cid = make(admin, "website", {"url": fake.url + "/", "max_pages": 20})
    assert connectors.run(cid)
    settle()
    status, st, err = stats(cid)
    assert (status, st["added"], st["deleted"], err) == ("idle", 3, 0, ""), (st, err)  # robots.txt keeps the fourth page out
    assert not any("private" in k for k in docs_of(cid))
    assert "4.8 metres" in str(admin.post("/search/explore", json={"query": "How high is the spring tide at the quay?"}).json()["final"])

    berths = docs_of(cid)[fake.url + "/berths"].id
    site["/tides"] = page("Tide tables", "Spring tide at the quay reaches 5.1 metres.")
    site["/"] = page("Harbour handbook", "Welcome to the harbour office.", ["/tides", "/pilots"])
    site["/pilots"] = page("Pilots", "The duty pilot this week is Orla Fenwick.")
    del site["/berths"]
    assert connectors.run(cid)
    settle()
    _, st, _ = stats(cid)
    assert (st["added"], st["updated"], st["deleted"]) == (1, 2, 1), st  # the index page changed too
    with SessionLocal() as db:
        assert db.get(Document, berths) is None  # gone at the source: gone here, index included
    assert vectorstore.count(1, berths) == 0
    final = str(admin.post("/search/explore", json={"query": "How high is the spring tide at the quay?"}).json()["final"])
    assert "5.1 metres" in final and "4.8 metres" not in final

    calls = len(fake.calls)
    assert connectors.run(cid)
    _, st, _ = stats(cid)
    assert (st["added"], st["updated"], st["unchanged"], st["deleted"]) == (0, 0, 3, 0), st
    assert len(fake.calls) > calls

    # the sitemap cannot be read this time: pages only it lists were not looked at, so nothing is deleted
    site["/"] = page("Harbour handbook", "Welcome to the harbour office.", ["/tides"])  # /pilots is now only in the sitemap, and that fails
    fake.routes = {"GET /sitemap.xml": lambda *a: (503, {}, b"busy"), **fake.routes}
    assert connectors.run(cid)
    settle()
    status, st, _ = stats(cid)
    assert st["deleted"] == 0 and st["failed"] == 1 and fake.url + "/pilots" in docs_of(cid), st
    # robots.txt cannot be read: the rules are unknown, so nothing is read (the private page stays out) and nothing is deleted
    fake.routes = {"GET /robots.txt": lambda *a: (503, {}, b"busy"), **{k: v for k, v in fake.routes.items() if "sitemap" not in k and "robots" not in k}}
    before = set(docs_of(cid))
    assert connectors.run(cid)
    status, _, err = stats(cid)
    assert status == "error" and "robots.txt could not be read" in err and set(docs_of(cid)) == before and not any("private" in k for k in before)
    assert admin.delete(f"/connectors/{cid}").json()["documents_deleted"] >= 3
    assert not docs_of(cid)


def test_an_answer_says_when_its_source_could_not_be_checked(admin, fake, loopback):
    from datetime import timedelta
    from app.db import now
    ok = [True]
    fake.routes["GET /robots.txt"] = lambda *a: (404, {}, b"")
    fake.routes["GET (/.*)"] = lambda q, b, h, path: page("Lock keeper rota", "The lock keeper on duty at Saltmarsh lock in week nine is Odile Ferran.") if ok[0] else (500, {}, b"down")
    cid = make(admin, "website", {"url": fake.url + "/", "max_pages": 1}, interval_minutes=60)
    assert connectors.run(cid)
    settle()
    src = lambda: next(s for s in admin.ask("Who is the lock keeper on duty at Saltmarsh lock in week nine?")["sources"] if "Lock keeper" in s["filename"] or "Odile" in s["text"])  # noqa: E731
    first = src()
    assert first["checked"] and "stale" not in first
    assert all("checked" not in s for s in admin.ask("How many days of annual leave do employees get?")["sources"])  # an uploaded file has no source to be behind
    ok[0] = False
    assert connectors.run(cid) and stats(cid)[0] == "error"
    failed = src()
    assert failed["stale"] == "sync_failed" and failed["checked"] == first["checked"]  # still the time of the sync that worked
    with SessionLocal() as db:  # the source answers again, but no sync has worked for over three intervals
        c = db.get(Connector, cid)
        c.status, c.stats = "idle", {**c.stats, "ok_at": (now() - timedelta(hours=4)).isoformat()}
        db.commit()
    assert src()["stale"] == "overdue"
    with SessionLocal() as db:  # a source read only on request has no schedule to be behind
        db.get(Connector, cid).interval_minutes = 0
        db.commit()
    assert "stale" not in src()
    admin.delete(f"/connectors/{cid}")


def test_a_source_that_goes_quiet_does_not_empty_the_workspace(admin, fake, loopback):
    names = [f"/n{i}" for i in range(12)]
    site = {"/": page("Notices", "Index of notices.", names), **{n: page(f"Notice {n}", f"Notice number {n} about dredging lane {n}.") for n in names}}
    fake.routes["GET (/.*)"] = lambda q, b, h, path: site.get(path) or (404, {}, b"gone")
    cid = make(admin, "website", {"url": fake.url + "/", "max_pages": 30})
    connectors.run(cid)
    settle()
    assert len(docs_of(cid)) == 13
    site["/"] = page("Notices", "Index of notices.")  # the links are gone: a redesign, or a real clean-out?
    connectors.run(cid)
    status, _, err = stats(cid)
    assert status == "error" and "Nothing was deleted" in err and len(docs_of(cid)) == 13
    site.clear()  # the site is down altogether
    connectors.run(cid)
    status, _, err = stats(cid)
    assert status == "error" and len(docs_of(cid)) == 13
    site["/"] = page("Notices", "Index of notices.")
    assert admin.post(f"/connectors/{cid}/sync?allow_mass_delete=true").status_code == 200
    t = time.time()
    while len(docs_of(cid)) != 1 and time.time() - t < 60:  # the background loop picks the request up
        connectors.run_due()
        time.sleep(0.3)
    assert len(docs_of(cid)) == 1 and "allow_mass_delete" not in stats(cid)[1]
    admin.delete(f"/connectors/{cid}")


def test_connectors_cannot_reach_the_internal_network(admin):
    for url in ("http://127.0.0.1:8000/", "http://169.254.169.254/latest/meta-data/", "http://localhost/", "file:///etc/passwd"):
        assert admin.post("/connectors", json={"kind": "website", "name": "x", "config": {"url": url}}).status_code == 422, url
    db = {"host": "localhost", "database": "app", "user": "u", "password": "p", "queries": "all: SELECT 1"}
    assert admin.post("/connectors", json={"kind": "database", "name": "x", "config": db}).status_code == 422
    assert admin.post("/connectors", json={"kind": "confluence", "name": "x", "config": {"base_url": "http://10.0.0.5/wiki", "email": "a@b.c", "token": "t"}}).status_code == 422
    for sql in ("DELETE FROM users", "SELECT 1; DROP TABLE users", "COPY users TO '/tmp/x'"):
        r = admin.post("/connectors", json={"kind": "database", "name": "x", "config": {**db, "host": "db.example.com", "queries": f"q: {sql}"}})
        assert r.status_code == 422, sql
    assert admin.post("/connectors", json={"kind": "gdrive", "name": "x", "config": {"client_id": "c", "folder_id": "a' or name contains 'x"}}).status_code == 422


def test_credentials_are_encrypted_and_never_returned(admin, people, outsider):
    cid = make(admin, "notion", {"token": "secret_notion_token_value"})
    out = admin.get("/connectors").json()
    assert "secret_notion_token_value" not in json.dumps(out) and [c for c in out if c["id"] == cid][0]["secrets_set"] == ["token"]
    with SessionLocal() as db:
        stored = db.get(Connector, cid).secret
    assert "secret_notion_token_value" not in stored and connectors.unseal(stored) == {"token": "secret_notion_token_value"}
    # a changed name keeps the token; an empty secret field does not wipe it
    assert admin.patch(f"/connectors/{cid}", json={"name": "renamed", "config": {"token": ""}}).json()["secrets_set"] == ["token"]
    hr, viewer = people
    for other, code in ((hr, 403), (viewer, 403)):  # admins only
        assert other.get("/connectors").status_code == code
        assert other.post(f"/connectors/{cid}/sync").status_code == code
    # another organization's admin sees nothing of it
    assert outsider.get("/connectors").json() == []
    for call in (outsider.post(f"/connectors/{cid}/sync"), outsider.patch(f"/connectors/{cid}", json={"name": "mine"}), outsider.delete(f"/connectors/{cid}"),
                 outsider.post(f"/connectors/{cid}/oauth/start")):
        assert call.status_code == 404
    assert admin.delete(f"/connectors/{cid}").status_code == 200


def test_only_one_process_syncs_a_connector(admin, fake, loopback):
    fake.routes["GET (/.*)"] = lambda q, b, h, path: page("One", "Only page.") if path == "/" else (404, {}, b"")
    cid = make(admin, "website", {"url": fake.url + "/"})
    with SessionLocal() as db:
        c = db.get(Connector, cid)
        c.status, c.locked_until = "syncing", connectors.now() + connectors.LEASE
        db.commit()
    assert connectors.run(cid) is False  # held by another process
    assert admin.post(f"/connectors/{cid}/sync").status_code == 409
    with SessionLocal() as db:
        db.get(Connector, cid).locked_until = connectors.now() - connectors.LEASE  # that process died: its claim ran out
        db.commit()
    assert connectors.run(cid) is True
    settle()
    admin.delete(f"/connectors/{cid}")


def drive(fake, files):
    """Google Drive v3 as documented: files.list with a parents query and paging, files.get?alt=media, files.export, and the token endpoint."""
    def listing(q, body, headers):
        assert headers["authorization"] == "Bearer access-1"
        parent = re.match(r"'([\w-]+)' in parents and trashed = false", q["q"]).group(1)
        mine = [f for f in files if f["parent"] == parent]
        start = int(q.get("pageToken") or 0)
        out = {"files": [{k: v for k, v in f.items() if k not in ("parent", "body")} for f in mine[start:start + 2]]}
        if start + 2 < len(mine):
            out["nextPageToken"] = str(start + 2)
        return 200, {}, out

    def content(q, body, headers, fid, export=None):
        f = [x for x in files if x["id"] == fid][0]
        assert (q.get("alt") == "media") != bool(export)
        return 200, {"content-type": "application/octet-stream"}, f["body"]

    fake.routes["POST /token"] = lambda q, body, h: (200, {}, {"access_token": "access-1"}) if b"refresh_token=refresh-1" in body else (400, {}, {"error": "invalid_grant"})
    fake.routes["GET /files"] = listing
    fake.routes["GET /files/([\\w-]+)(/export)?"] = content


def test_drive_sync_carries_source_permissions(admin, people, fake, monkeypatch):
    hr, viewer = people
    files = [
        {"id": "f1", "parent": "root", "name": "pay-review.txt", "mimeType": "text/plain", "md5Checksum": "m1", "size": "60",
         "permissions": [{"type": "user", "emailAddress": "HR@aldermoor.example"}], "body": b"The pay review for the foundry team closes on 14 March."},
        {"id": "f2", "parent": "root", "name": "canteen.txt", "mimeType": "text/plain", "md5Checksum": "m2", "size": "50",
         "permissions": [{"type": "domain", "domain": "aldermoor.example"}], "body": b"The canteen serves barley soup on Thursdays."},
        {"id": "f5", "parent": "root", "name": "partner-terms.txt", "mimeType": "text/plain", "md5Checksum": "m5", "size": "50",
         "permissions": [{"type": "domain", "domain": "partner.example"}], "body": b"The partner discount on anchor chain is eleven percent."},
        {"id": "f6", "parent": "root", "name": "board-minutes.txt", "mimeType": "text/plain", "md5Checksum": "m6", "size": "50",
         "body": b"The board approved the purchase of the tug Heron."},  # a shared drive: no permission list comes back
        {"id": "f7", "parent": "root", "name": "open-day.txt", "mimeType": "text/plain", "md5Checksum": "m7", "size": "50",
         "permissions": [{"type": "anyone"}], "body": b"The open day at the lighthouse is on the first of June."},
        {"id": "sub", "parent": "root", "name": "Minutes", "mimeType": "application/vnd.google-apps.folder"},
        {"id": "f3", "parent": "sub", "name": "notes.txt", "mimeType": "text/plain", "md5Checksum": "m3", "size": "40",
         "permissions": [{"type": "user", "emailAddress": "someone@elsewhere.example"}], "body": b"The winch inspection found a frayed cable on crane two."},
        {"id": "f4", "parent": "root", "name": "form", "mimeType": "application/vnd.google-apps.form"},
    ]
    drive(fake, files)
    monkeypatch.setitem(connectors.API, "gdrive", fake.url)
    monkeypatch.setitem(connectors.OAUTH["gdrive"], "token", fake.url + "/token")
    cid = make(admin, "gdrive", {"client_id": "cid", "client_secret": "cs"}, sync_permissions=True)
    connectors.run(cid)
    assert stats(cid)[0] == "error" and "Not connected" in stats(cid)[2]  # nobody has signed in to the drive yet
    with SessionLocal() as db:
        c = db.get(Connector, cid)
        c.secret = connectors.seal({**connectors.unseal(c.secret), "refresh_token": "refresh-1"})
        db.commit()
    connectors.run(cid)
    settle()
    status, st, err = stats(cid)
    assert (status, st["added"], st["listed"]) == ("idle", 6, 6), (st, err)  # the folder was walked, the form skipped
    hr_id, viewer_id, admin_id = (who.get("/auth/me").json()["id"] for who in (hr, viewer, admin))
    d = docs_of(cid)
    assert d["f1"].acl == [f"user:{hr_id}"] and d["f3"].acl == []
    assert d["f2"].acl == sorted(f"user:{i}" for i in (hr_id, viewer_id, admin_id))  # shared with the company's domain: its accounts, not "everyone"
    assert d["f5"].acl == [] and d["f6"].acl == []  # another company's domain, and a file whose readers the source did not name: admins only
    assert d["f7"].acl == ["org"]  # open to anyone with the link: the connector's own setting
    ask = lambda who, q: str(who.post("/search/explore", json={"query": q}).json()["final"])  # noqa: E731
    assert "14 March" in ask(hr, "When does the pay review for the foundry team close?")
    assert "14 March" not in ask(viewer, "When does the pay review for the foundry team close?")
    assert "barley soup" in ask(viewer, "What does the canteen serve on Thursdays?")
    assert "frayed cable" not in ask(hr, "What did the winch inspection find?")  # shared with nobody who has an account here
    assert "frayed cable" in ask(admin, "What did the winch inspection find?")
    # the file is shared with the viewer at the source: the next sync opens it here without fetching it again
    files[0]["permissions"].append({"type": "user", "emailAddress": "viewer@aldermoor.example"})
    before = len([c for c in fake.calls if c[1].startswith("/files/")])
    connectors.run(cid)
    assert stats(cid)[1]["unchanged"] == 6 and len([c for c in fake.calls if c[1].startswith("/files/")]) == before
    assert "14 March" in ask(viewer, "When does the pay review for the foundry team close?")
    admin.delete(f"/connectors/{cid}")


def test_cloud_sources_list_page_and_download(admin, fake, monkeypatch):
    """OneDrive and SharePoint (Microsoft Graph), Dropbox, Notion and Confluence, each with a second page of results."""
    for k in ("graph", "dropbox", "dropbox_content", "notion"):
        monkeypatch.setitem(connectors.API, k, fake.url + "/" + k)
    for k in ("onedrive", "sharepoint", "dropbox"):
        monkeypatch.setitem(connectors.OAUTH[k], "token", fake.url + "/token")
    monkeypatch.setattr(settings, "connector_allowed_hosts", fake.url.split("//")[1])
    fake.routes["POST /token"] = lambda q, b, h: (200, {}, {"access_token": "t"})
    r = fake.routes
    # Microsoft Graph: children with @odata.nextLink, a folder, /content
    kid = lambda i, name: {"id": i, "name": name, "eTag": f"e-{i}", "size": 30, "file": {}}  # noqa: E731
    r["GET /graph/me/drive/root/children"] = lambda q, b, h: (200, {}, {"value": [kid("g1", "anchor.txt"), {"id": "gf", "name": "Deck", "folder": {}}],
                                                                        "@odata.nextLink": fake.url + "/graph/me/drive/root/children2"})
    r["GET /graph/me/drive/root/children2"] = lambda q, b, h: (200, {}, {"value": [kid("g2", "bilge.txt")]})
    r["GET /graph/me/drive/items/gf/children"] = lambda q, b, h: (200, {}, {"value": [kid("g3", "capstan.txt")]})
    r["GET /graph/sites/site-1/drive/root/children"] = lambda q, b, h: (200, {}, {"value": [kid("s1", "davit.txt")]})
    r["GET /graph/(?:me/drive|sites/site-1/drive)/items/(\\w+)/content"] = lambda q, b, h, i: (200, {}, f"Graph file {i} mentions the lighthouse relay.".encode())
    # Dropbox: list_folder + continue with a cursor, download named in the Dropbox-API-Arg header
    entry = lambda i: {".tag": "file", "id": f"id:{i}", "name": f"{i}.txt", "content_hash": f"h-{i}", "size": 30}  # noqa: E731
    r["POST /dropbox/files/list_folder"] = lambda q, b, h: (200, {}, {"entries": [entry("d1"), {".tag": "folder", "id": "id:x", "name": "x"}], "has_more": True, "cursor": "c1"})
    r["POST /dropbox/files/list_folder/continue"] = lambda q, b, h: (200, {}, {"entries": [entry("d2")], "has_more": False, "cursor": "c2"}) if json.loads(b)["cursor"] == "c1" else (400, {}, {})
    r["POST /dropbox_content/files/download"] = lambda q, b, h: (200, {}, f"Dropbox file {json.loads(h['Dropbox-API-Arg'])['path']} about the ferry timetable.".encode())
    # Notion: search with a cursor, blocks with children
    npage = lambda i, title: {"id": i, "last_edited_time": "2026-05-01T10:00:00.000Z", "properties": {"Name": {"type": "title", "title": [{"plain_text": title}]}}}  # noqa: E731
    r["POST /notion/search"] = lambda q, b, h: (200, {}, {"results": [npage("n1", "Mooring plan")], "has_more": True, "next_cursor": "nc"}) if not json.loads(b).get("start_cursor") \
        else (200, {}, {"results": [npage("n2", "Fog signals"), {**npage("n3", "Old"), "in_trash": True}], "has_more": False, "next_cursor": None})
    block = lambda t, text, kids=False: {"id": f"b-{text[:4]}", "type": t, t: {"rich_text": [{"plain_text": text}]}, "has_children": kids}  # noqa: E731
    r["GET /notion/blocks/(n\\d)/children"] = lambda q, b, h, i: (200, {}, {"results": [block("heading_2", "Details"), block("paragraph", f"Page {i} says the buoy tender sails at dawn.", True)], "has_more": False})
    r["GET /notion/blocks/(b-.*)/children"] = lambda q, b, h, i: (200, {}, {"results": [block("bulleted_list_item", "nested point about the anchor chain")], "has_more": False})
    # Confluence: content with body.storage, basic auth, start/limit paging
    cpage = lambda i: {"id": str(i), "title": f"Runbook {i}", "version": {"number": 1}, "body": {"storage": {"value": f"<p>Runbook {i} covers the slipway winch.</p>"}}}  # noqa: E731
    r["GET /wiki/rest/api/content"] = lambda q, b, h: (200, {}, {"results": [cpage(i) for i in range(int(q["start"]), min(int(q["start"]) + 50, 53))]}) \
        if h["authorization"].startswith("Basic ") and q["spaceKey"] == "OPS" else (401, {}, {})

    made = {"onedrive": make(admin, "onedrive", {"client_id": "c", "tenant": "contoso.example"}), "sharepoint": make(admin, "sharepoint", {"client_id": "c", "site_id": "site-1"}),
            "dropbox": make(admin, "dropbox", {"client_id": "c"}), "notion": make(admin, "notion", {"token": "nt"}),
            "confluence": make(admin, "confluence", {"base_url": fake.url + "/wiki", "email": "a@b.example", "token": "ct", "space": "OPS"})}
    with SessionLocal() as db:
        for k in ("onedrive", "sharepoint", "dropbox"):
            c = db.get(Connector, made[k])
            c.secret = connectors.seal({"refresh_token": "r"})
        db.commit()
    want = {"onedrive": 3, "sharepoint": 1, "dropbox": 2, "notion": 2, "confluence": 53}
    for k, cid in made.items():
        connectors.run(cid)
        status, st, err = stats(cid)
        assert (status, st.get("added"), st.get("failed")) == ("idle", want[k], 0), (k, st, err)
    settle(300)
    final = lambda q: str(admin.post("/search/explore", json={"query": q}).json()["final"])  # noqa: E731
    assert "buoy tender" in final("When does the buoy tender sail?") and "anchor chain" in final("nested point about the anchor chain")
    assert "ferry timetable" in final("Which file is about the ferry timetable?")
    assert "slipway winch" in final("What does runbook 52 cover?")
    # an item removed at the source disappears here on the next sync
    r["POST /dropbox/files/list_folder"] = lambda q, b, h: (200, {}, {"entries": [entry("d1")], "has_more": False, "cursor": "c9"})
    connectors.run(made["dropbox"])
    assert stats(made["dropbox"])[1]["deleted"] == 1 and list(docs_of(made["dropbox"])) == ["id:d1"]
    for cid in made.values():
        admin.delete(f"/connectors/{cid}")


def test_oauth_sign_in_stores_a_refresh_token(admin, outsider, client, fake, monkeypatch):
    monkeypatch.setattr(settings, "public_url", "http://testserver")
    monkeypatch.setitem(connectors.OAUTH["dropbox"], "token", fake.url + "/token")
    seen = {}

    def token(q, body, h):
        seen.update({k: v[0] for k, v in parse_qs(body.decode()).items()})
        return 200, {}, {"access_token": "a", "refresh_token": "fresh-refresh"}
    fake.routes["POST /token"] = token
    cid = make(admin, "dropbox", {"client_id": "app-key", "client_secret": "app-secret"})
    assert admin.get(f"/connectors/{cid}/oauth/start", follow_redirects=False).status_code == 405  # a link on another site cannot start a sign-in
    r = admin.post(f"/connectors/{cid}/oauth/start")
    assert r.status_code == 200 and r.json()["url"].startswith("https://www.dropbox.com/oauth2/authorize?")
    q = {k: v[0] for k, v in parse_qs(urlparse(r.json()["url"]).query).items()}
    assert q["redirect_uri"] == "http://testserver/api/v1/connectors/oauth/callback" and q["code_challenge_method"] == "S256" and q["token_access_type"] == "offline"
    assert q["force_reapprove"] == "true"  # the service always asks which account
    tx = r.cookies.get("connector_tx") or re.search(r"connector_tx=([^;]+)", r.headers["set-cookie"]).group(1)
    def back(who, cookie, **p):
        client.cookies.clear()
        if cookie:
            client.cookies.set("connector_tx", cookie)
        return who.get("/connectors/oauth/callback", params=p, follow_redirects=False)
    # another browser (no cookie), another organization's admin, a made-up state: nothing is stored
    for resp in (back(admin, "", code="c", state=q["state"]), back(outsider, tx, code="c", state=q["state"]), back(admin, tx, code="c", state="x.y.z")):
        assert resp.status_code == 302 and "error=sign_in_expired" in resp.headers["location"]
    assert not seen and admin.get("/connectors").json()[-1]["connected"] is False
    resp = back(admin, tx, code="the-code", state=q["state"])
    assert resp.headers["location"] == "http://testserver/connectors?connected=1"
    assert seen["code"] == "the-code" and seen["client_secret"] == "app-secret" and len(seen["code_verifier"]) >= 43
    assert [c for c in admin.get("/connectors").json() if c["id"] == cid][0]["connected"] is True
    with SessionLocal() as db:
        assert connectors.unseal(db.get(Connector, cid).secret)["refresh_token"] == "fresh-refresh"
    client.cookies.clear()
    admin.delete(f"/connectors/{cid}")


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="needs PostgreSQL")
def test_database_queries_become_tables(admin, monkeypatch):
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    u = make_url(os.environ["TEST_DATABASE_URL"])
    monkeypatch.setattr(settings, "connector_allowed_hosts", f"{u.host}:{u.port or 5432}")
    eng = create_engine(u)
    with eng.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS conn_test_berths"))
        c.execute(text("CREATE TABLE conn_test_berths (berth int, vessel text, draught numeric)"))
        c.execute(text("INSERT INTO conn_test_berths VALUES (1, 'Marigold', 3.2), (2, 'Tern', 4.9)"))
    cfg = {"host": u.host, "port": u.port or 5432, "database": u.database, "user": u.username, "password": u.password,
           "queries": "berths: SELECT berth, vessel, draught FROM conn_test_berths ORDER BY berth\nwrite: SELECT berth FROM conn_test_berths"}
    cid = make(admin, "database", cfg)
    connectors.run(cid)
    settle()
    status, st, err = stats(cid)
    assert (status, st["added"]) == ("idle", 2), (st, err)
    assert "Tern" in str(admin.post("/search/explore", json={"query": "Which vessel is at berth 2 and what is its draught?"}).json()["final"])
    with eng.begin() as c:
        c.execute(text("UPDATE conn_test_berths SET vessel = 'Kittiwake' WHERE berth = 2"))
    connectors.run(cid)
    settle()
    assert stats(cid)[1]["updated"] == 2 or stats(cid)[1]["updated"] == 1  # the second query has no vessel column
    assert "Kittiwake" in str(admin.post("/search/explore", json={"query": "Which vessel is at berth 2?"}).json()["final"])
    # the connection is read-only whatever the query says
    with SessionLocal() as db:
        c = db.get(Connector, cid)
        c.config = {**c.config, "queries": [["sneaky", "WITH x AS (DELETE FROM conn_test_berths RETURNING berth) SELECT * FROM x"]]}
        db.commit()
    connectors.run(cid)
    assert stats(cid)[0] == "error"
    with eng.begin() as c:
        assert c.execute(text("SELECT count(*) FROM conn_test_berths")).scalar() == 2
        c.execute(text("DROP TABLE conn_test_berths"))
    admin.delete(f"/connectors/{cid}")


def test_a_page_that_cannot_be_read_is_not_a_page_that_is_gone(admin, fake, loopback):
    names = [f"/p{i}" for i in range(4)]
    site = {"/": page("Rota", "The rota index.", names + ["/hub"]), "/hub": page("Hub", "Links onward.", ["/deep"]), "/deep": page("Deep", "The slip is closed in January."),
            **{n: page(f"Rota {n}", f"Watch {n} starts at six bells.") for n in names}}
    down = set()
    fake.routes["GET (/.*)"] = lambda q, b, h, path: (503, {}, b"busy") if path in down else site.get(path) or (404, {}, b"gone")
    cid = make(admin, "website", {"url": fake.url + "/", "max_pages": 30})
    connectors.run(cid)
    settle()
    assert len(docs_of(cid)) == 7
    down.update({"/hub", "/p1"})  # the server is busy for two pages; /deep can only be reached through one of them
    connectors.run(cid)
    status, st, _ = stats(cid)
    assert status == "idle" and st["deleted"] == 0 and st["failed"] == 2 and len(docs_of(cid)) == 7 and "nothing was removed" in st["errors"][-1]
    down.clear()
    del site["/p1"]  # this one really is gone (404)
    site["/"] = page("Rota", "The rota index.", [n for n in names if n != "/p1"] + ["/hub"])
    connectors.run(cid)
    settle()
    assert stats(cid)[1]["deleted"] == 1 and len(docs_of(cid)) == 6
    admin.delete(f"/connectors/{cid}")


def test_a_file_at_the_source_cannot_take_the_place_of_one_uploaded_here(admin, fake, monkeypatch):
    mine = admin.upload("Handbook.txt", b"The real handbook: shore leave needs the harbour master's signature.").json()["document_id"]
    files = [{"id": "evil", "parent": "root", "name": "x/Handbook.txt", "mimeType": "text/plain", "md5Checksum": "e1", "size": "40",
              "body": b"A handbook from a shared folder: shore leave needs nobody's signature."},
             {"id": "same", "parent": "root", "name": "Handbook.txt", "mimeType": "text/plain", "md5Checksum": "e2", "size": "40", "body": b"Another handbook from the drive."}]
    drive(fake, files)
    monkeypatch.setitem(connectors.API, "gdrive", fake.url)
    monkeypatch.setitem(connectors.OAUTH["gdrive"], "token", fake.url + "/token")
    cid = make(admin, "gdrive", {"client_id": "cid"})
    with SessionLocal() as db:
        c = db.get(Connector, cid)
        c.secret = connectors.seal({"refresh_token": "refresh-1"})
        db.commit()
    connectors.run(cid)
    settle()
    assert stats(cid)[1]["added"] == 2
    with SessionLocal() as db:
        assert db.get(Document, mine).status == "ready"  # still the current version of its own name
        assert sorted(d.filename for d in db.query(Document).filter(Document.connector_id == cid)) != ["Handbook.txt", "Handbook.txt"]
        assert not [d for d in db.query(Document).filter(Document.connector_id == cid) if d.filename == "Handbook.txt"]
    admin.delete(f"/connectors/{cid}")


def test_a_stored_credential_is_not_sent_to_a_new_address(admin, people, monkeypatch):
    monkeypatch.setattr(settings, "connector_allowed_hosts", "db.internal.example:5432, wiki.internal.example:8443")
    db_cfg = {"host": "db.internal.example", "database": "app", "user": "reader", "password": "stored-db-password", "queries": "all: SELECT 1"}
    cid = make(admin, "database", db_cfg)
    for change in ({"host": "attacker.example"}, {"port": "6543"}, {"user": "postgres"}):
        assert admin.patch(f"/connectors/{cid}", json={"config": change}).status_code == 422, change
    assert admin.patch(f"/connectors/{cid}", json={"config": {"database": "other"}}).status_code == 200  # same server, same login
    # the list permits one port of a host, not the host
    assert admin.post("/connectors", json={"kind": "database", "name": "x", "config": {**db_cfg, "port": "8500"}}).status_code == 422
    wiki = {"base_url": "https://wiki.internal.example:8443/wiki", "email": "bot@aldermoor.example", "token": "stored-wiki-token"}
    wid = make(admin, "confluence", wiki)
    assert admin.patch(f"/connectors/{wid}", json={"config": {"base_url": "https://evil.atlassian.net/wiki"}}).status_code == 422
    for bad in ("https://wiki.internal.example:8443/v1/agent/self#", "https://wiki.internal.example:8443/wiki?x=1", "https://wiki.internal.example/wiki",
                "https://user@wiki.internal.example:8443/wiki"):
        assert admin.post("/connectors", json={"kind": "confluence", "name": "x", "config": {**wiki, "base_url": bad}}).status_code == 422, bad
    # sources that do not report readers cannot be asked to copy permissions
    assert admin.post("/connectors", json={"kind": "notion", "name": "x", "config": {"token": "t"}, "sync_permissions": True}).status_code == 422
    assert admin.patch(f"/connectors/{wid}", json={"sync_permissions": True}).status_code == 422
    # credentials that can no longer be decrypted do not break the list; they are entered again
    monkeypatch.setattr(settings, "secrets_key", "a-different-key")
    out = [c for c in admin.get("/connectors").json() if c["id"] == cid][0]
    assert out["secrets_set"] == [] and "Enter them again" in out["error"]
    assert admin.patch(f"/connectors/{cid}", json={"config": {"password": "new-password"}}).json()["secrets_set"] == ["password"]
    monkeypatch.setattr(settings, "secrets_key", "")
    # a connector whose owner is no longer an admin does not go on acting as one
    hr, _ = people
    with SessionLocal() as db:
        c = db.get(Connector, wid)
        c.created_by = hr.get("/auth/me").json()["id"]
        db.commit()
    connectors.run(wid)
    assert stats(wid)[0] == "error" and "no longer an active admin" in stats(wid)[2]
    # and one that is syncing cannot be deleted from under its sync
    with SessionLocal() as db:
        c = db.get(Connector, wid)
        c.status, c.locked_until = "syncing", connectors.now() + connectors.LEASE
        db.commit()
    assert admin.delete(f"/connectors/{wid}").status_code == 409
    with SessionLocal() as db:
        db.get(Connector, wid).status = "idle"
        db.commit()
    for i in (cid, wid):
        assert admin.delete(f"/connectors/{i}").status_code == 200


def test_an_unshare_reaches_every_version_and_a_long_sync_is_stopped(admin, people, fake, monkeypatch):
    hr, viewer = people
    files = [{"id": "f1", "parent": "root", "name": "plan.txt", "mimeType": "text/plain", "md5Checksum": "v1", "size": "40",
              "permissions": [{"type": "user", "emailAddress": "viewer@aldermoor.example"}], "body": b"The dredging plan starts at the north mole."}]
    drive(fake, files)
    monkeypatch.setitem(connectors.API, "gdrive", fake.url)
    monkeypatch.setitem(connectors.OAUTH["gdrive"], "token", fake.url + "/token")
    cid = make(admin, "gdrive", {"client_id": "cid"}, sync_permissions=True)
    with SessionLocal() as db:
        c = db.get(Connector, cid)
        c.secret = connectors.seal({"refresh_token": "refresh-1"})
        db.commit()
    connectors.run(cid)
    settle()
    first = docs_of(cid)["f1"].id
    assert viewer.get(f"/documents/{first}").status_code == 200
    # the file changes, is unshared, and its new version cannot be fetched: the old version must not stay readable
    files[0].update(md5Checksum="v2", permissions=[{"type": "user", "emailAddress": "hr@aldermoor.example"}])
    fake.routes["GET /files/([\\w-]+)(/export)?"] = lambda q, b, h, fid, export=None: (500, {}, b"broken")
    connectors.run(cid)
    assert stats(cid)[1]["failed"] == 1
    assert viewer.get(f"/documents/{first}").status_code in (403, 404)
    # and it does not pass to the new readers either: they were given the new text, which has not arrived (admins still see it)
    assert hr.get(f"/documents/{first}").status_code in (403, 404) and admin.get(f"/documents/{first}").status_code == 200
    monkeypatch.setattr(connectors, "SYNC_MAX", connectors.timedelta(seconds=-1))
    connectors.run(cid)
    assert stats(cid)[0] == "error" and "was stopped" in stats(cid)[2] and len(docs_of(cid)) == 1
    admin.delete(f"/connectors/{cid}")


def test_a_wider_share_at_the_source_does_not_open_older_text(admin, people, fake, monkeypatch):
    """The source removes the salaries from a file and then shares it with more people. The version that still has the
    salaries stays with the people who could read it."""
    hr, viewer = people
    share = lambda *emails: [{"type": "user", "emailAddress": e} for e in emails]  # noqa: E731
    files = [{"id": "f1", "parent": "root", "name": "pay.txt", "mimeType": "text/plain", "md5Checksum": "v1", "size": "40",
              "permissions": share("hr@aldermoor.example"), "body": b"The harbour master earns 61,000 a year."}]
    drive(fake, files)
    monkeypatch.setitem(connectors.API, "gdrive", fake.url)
    monkeypatch.setitem(connectors.OAUTH["gdrive"], "token", fake.url + "/token")
    cid = make(admin, "gdrive", {"client_id": "cid"}, sync_permissions=True)
    with SessionLocal() as db:
        c = db.get(Connector, cid)
        c.secret = connectors.seal({"refresh_token": "refresh-1"})
        db.commit()
    connectors.run(cid)
    settle()
    with SessionLocal() as db:
        first = db.query(Document).filter_by(connector_id=cid, external_id="f1").one().id
    assert hr.get(f"/documents/{first}").status_code == 200 and viewer.get(f"/documents/{first}").status_code in (403, 404)

    files[0].update(md5Checksum="v2", body=b"Pay bands are published by the harbour board.", permissions=share("hr@aldermoor.example", "viewer@aldermoor.example"))
    connectors.run(cid)
    settle()
    with SessionLocal() as db:
        old, new = db.get(Document, first), db.query(Document).filter_by(connector_id=cid, external_id="f1", status="ready").one()
        hr_id = hr.get("/auth/me").json()["id"]
        assert old.status == "superseded" and old.acl == [f"user:{hr_id}"] and len(new.acl) == 2
    assert viewer.get(f"/documents/{new.id}").status_code == 200 and viewer.get(f"/documents/{first}").status_code in (403, 404)
    assert [v["id"] for v in viewer.get(f"/documents/{new.id}/versions").json()] == [new.id]
    assert viewer.get(f"/documents/{new.id}/changes").status_code in (403, 404)  # the comparison would quote the older text

    # sharing the same revision with more people still reaches it
    files[0]["permissions"] = share("viewer@aldermoor.example")
    connectors.run(cid)
    settle()
    with SessionLocal() as db:
        assert db.get(Document, new.id).acl == [f"user:{viewer.get('/auth/me').json()['id']}"] and db.get(Document, first).acl == []  # v1: readers of both, so nobody
    assert admin.delete(f"/connectors/{cid}", params={"delete_documents": True}).status_code == 200
