"""Connectors: keep a workspace in step with an outside source (a website, a database, a cloud drive, a wiki).

A sync lists everything the source has, fetches only what is new or changed since the last sync, updates permissions,
and removes the documents whose source item is gone. Documents go through the same path as an upload (type checks,
quota, versions, indexing jobs), so nothing a connector brings in skips a check an upload gets.

Sources this was run against: website (a real HTTP server), database (PostgreSQL) and the OAuth sign-in (Keycloak).
The cloud sources (Google Drive, OneDrive, SharePoint, Dropbox, Notion, Confluence) are written to the published APIs
and tested against local stand-ins of them; see DEPLOYMENT.md for what that does and does not show.
"""
import base64
import csv
import hashlib
import html
import io
import json
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import timedelta, timezone
from typing import Callable, Iterator
from urllib import robotparser
from urllib.parse import urldefrag, urlencode, urljoin, urlparse

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from . import api, ingest, parsing, telemetry, temporal, vectorstore
from .config import settings
from .db import Connector, Document, SessionLocal, User, get_db, now
from .security import ROLE_SCOPES, Ctx, audit, require

log = logging.getLogger("connectors")
router = APIRouter(prefix="/connectors", tags=["connectors"])
UA = "rag-platform-connector"
LEASE = timedelta(minutes=30)
SYNC_MAX = timedelta(hours=2)  # one sync may run this long; past it the sync fails and deletes nothing
MAX_ROWS = 50_000  # per database query

# Where each service lives. The tests point these at local stand-ins; nothing a user enters can change them.
API = {"gdrive": "https://www.googleapis.com/drive/v3", "graph": "https://graph.microsoft.com/v1.0", "dropbox": "https://api.dropboxapi.com/2",
       "dropbox_content": "https://content.dropboxapi.com/2", "notion": "https://api.notion.com/v1"}
_MS = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/"
OAUTH = {
    "gdrive": {"auth": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
               "scope": "https://www.googleapis.com/auth/drive.readonly", "extra": {"access_type": "offline", "prompt": "consent"}},
    "onedrive": {"auth": _MS + "authorize", "token": _MS + "token", "scope": "offline_access Files.Read.All", "extra": {"prompt": "select_account"}},
    "sharepoint": {"auth": _MS + "authorize", "token": _MS + "token", "scope": "offline_access Sites.Read.All", "extra": {"prompt": "select_account"}},
    "dropbox": {"auth": "https://www.dropbox.com/oauth2/authorize", "token": "https://api.dropboxapi.com/oauth2/token", "scope": "",
                "extra": {"token_access_type": "offline", "force_reapprove": "true"}},  # always ask: a silent redirect could bind whatever account the browser holds
}
GOOGLE_EXPORT = {"application/vnd.google-apps.document": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                 "application/vnd.google-apps.spreadsheet": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                 "application/vnd.google-apps.presentation": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation")}
# What the form for each kind asks for: (key, label, secret?). The UI is drawn from this, and it is the list of accepted keys.
PERMISSIONS = {"gdrive", "onedrive", "sharepoint"}  # the sources that say who can read each item
# Settings a stored credential belongs to: changing one without entering the credential again would send it somewhere new.
BOUND = {"database": ("host", "port", "user"), "confluence": ("base_url", "email")}
KINDS = {
    "website": {"label": "Website", "oauth": False, "fields": [("url", "Start address", False), ("max_pages", "Pages at most (up to 500)", False)]},
    "database": {"label": "PostgreSQL database", "oauth": False, "fields": [
        ("host", "Host", False), ("port", "Port", False), ("database", "Database", False), ("user", "User (read-only)", False),
        ("password", "Password", True), ("queries", "Queries, one per line as name: SELECT ...", False)]},
    "gdrive": {"label": "Google Drive", "oauth": True, "fields": [("client_id", "OAuth client ID", False), ("client_secret", "OAuth client secret", True),
                                                                    ("folder_id", "Folder ID (empty = My Drive)", False)]},
    "onedrive": {"label": "OneDrive", "oauth": True, "fields": [("client_id", "Application (client) ID", False), ("client_secret", "Client secret", True),
                                                                 ("tenant", "Tenant ID or domain", False), ("drive_id", "Drive ID (empty = signed-in user's)", False),
                                                                 ("folder_id", "Folder item ID (empty = root)", False)]},
    "sharepoint": {"label": "SharePoint", "oauth": True, "fields": [("client_id", "Application (client) ID", False), ("client_secret", "Client secret", True),
                                                                     ("tenant", "Tenant ID or domain", False), ("site_id", "Site ID", False),
                                                                     ("folder_id", "Folder item ID (empty = root)", False)]},
    "dropbox": {"label": "Dropbox", "oauth": True, "fields": [("client_id", "App key", False), ("client_secret", "App secret", True), ("path", "Folder path (empty = all)", False)]},
    "notion": {"label": "Notion", "oauth": False, "fields": [("token", "Integration secret", True)]},
    "confluence": {"label": "Confluence", "oauth": False, "fields": [("base_url", "Address, e.g. https://example.atlassian.net/wiki", False), ("email", "Account email", False),
                                                                      ("token", "API token", True), ("space", "Space key (empty = all)", False)]},
}
_ID = re.compile(r"^[\w,.!\-]*$")  # ids that end up in a URL path or a query: letters, digits and the punctuation the services use


# ------------------------------------------------------------------ secrets
def _box() -> Fernet:
    """Connector passwords and tokens are encrypted with a key derived from SECRETS_KEY (or, without one, the session secret)."""
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"connector-secrets").derive((settings.secrets_key or settings.secret).encode())
    return Fernet(base64.urlsafe_b64encode(key))


def seal(d: dict) -> str:
    return _box().encrypt(json.dumps(d).encode()).decode()


def unseal(s: str) -> dict:
    if not s:
        return {}
    try:
        return json.loads(_box().decrypt(s.encode()))
    except InvalidToken:
        raise RuntimeError("The stored credentials cannot be read: SECRETS_KEY (or the session secret) changed. Enter them again.")


# ------------------------------------------------------------------ sources
@dataclass
class Item:
    id: str  # stable at the source
    name: str  # file name with its extension
    rev: str  # changes whenever the content does
    fetch: Callable[[], bytes]
    people: list[str] | None = None  # who may read it at the source: emails, "@domain" for a whole domain, "*" for anyone; None = the source did not say
    size: int = 0


@dataclass
class Unreadable:
    """Something the source still has but that could not be read this time. It is kept, and so is everything else:
    what could only be reached through it was never looked at, so nothing is deleted after an incomplete pass."""
    id: str
    why: str


def _safe(name: str) -> str:
    return re.sub(r"[^\w.\- ]+", "_", name).strip(" ._")[:120] or "untitled"


def _listed(host: str, port: int) -> bool:
    """CONNECTOR_ALLOWED_HOSTS names internal services as host:port. The port is part of the permission: a listed database
    does not open the admin interface next to it. The list is for the whole deployment, every organization's admins included."""
    return f"{host.lower()}:{port}" in {h.strip().lower() for h in settings.connector_allowed_hosts.split(",") if h.strip()}


def _allowed_host(host: str, port: int) -> str | None:
    """An address the server may connect to: public, or one the operator listed in CONNECTOR_ALLOWED_HOSTS.
    Returns the checked IP for a public host, so the connection cannot be re-resolved elsewhere; None for a listed host."""
    if _listed(host, port):
        return None
    return api._public_addr(f"https://{host}")


def _call(c: httpx.Client, method: str, url: str, quiet: bool = False, **kw) -> httpx.Response:
    """quiet: leave the answer's text out of the error (an internal service's words are not for every admin to read)."""
    for attempt in range(4):
        r = c.request(method, url, **kw)
        if r.status_code not in (429, 502, 503, 504) or attempt == 3:
            break
        try:
            wait = float(r.headers.get("retry-after", ""))
        except ValueError:
            wait = 2 ** attempt
        time.sleep(min(wait, 30))
    if r.status_code >= 400:
        raise RuntimeError(f"{urlparse(url).netloc} answered HTTP {r.status_code}" + ("" if quiet else f": {r.text[:200]}"))
    return r


def _client(token: str = "", headers: dict | None = None, **kw) -> httpx.Client:
    return httpx.Client(timeout=30, trust_env=False, headers={"User-Agent": UA, **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}, **kw)


def _download(token: str, url: str, method: str = "GET", **kw) -> bytes:
    limit, data = settings.max_upload_mb * 1024 * 1024, b""
    with _client(token, follow_redirects=True) as c, c.stream(method, url, **kw) as r:
        if r.status_code >= 400:
            raise RuntimeError(f"download answered HTTP {r.status_code}")
        for part in r.iter_bytes():
            data += part
            if len(data) > limit:
                raise RuntimeError(f"larger than the {settings.max_upload_mb} MB upload limit")
    return data


def _token(kind: str, cfg: dict, secret: dict) -> str:
    """An access token from the stored refresh token."""
    if not secret.get("refresh_token"):
        raise RuntimeError("Not connected yet: use Connect to sign in to the service")
    o = OAUTH[kind]
    with _client() as c:
        r = _call(c, "POST", o["token"].format(tenant=cfg.get("tenant") or "common"), data={
            "grant_type": "refresh_token", "refresh_token": secret["refresh_token"], "client_id": cfg.get("client_id", ""),
            **({"client_secret": secret["client_secret"]} if secret.get("client_secret") else {})})
    return r.json()["access_token"]


def _website(cfg: dict, secret: dict) -> Iterator[Item]:
    start, limit = cfg["url"], max(1, min(int(cfg.get("max_pages") or 50), 500))
    host, size = urlparse(start).netloc, settings.max_upload_mb * 1024 * 1024
    rp = robotparser.RobotFileParser()
    absent = lambda e: re.search(r"HTTP 4\d\d$", str(e.detail))  # noqa: E731  the site says there is none; busy, broken or slow says nothing
    try:
        rp.parse(api.fetch_public(urljoin(start, "/robots.txt"), 500_000)[0].decode("utf-8", "replace").splitlines())
    except HTTPException as e:
        if not absent(e):  # the rules exist but cannot be read: reading on would take pages the site keeps out (RFC 9309 says the same)
            raise RuntimeError(f"{start}: robots.txt could not be read ({e.detail}). Nothing was read or deleted.")
        rp.parse([])  # no robots.txt: everything may be read
    queue, seen = [start], set()
    try:
        queue += re.findall(r"<loc>\s*([^<\s]+)", api.fetch_public(urljoin(start, "/sitemap.xml"), 5_000_000)[0].decode("utf-8", "replace"))
    except HTTPException as e:
        if not absent(e):  # pages only the sitemap lists were not looked at this time: they are not gone
            yield Unreadable(urljoin(start, "/sitemap.xml"), str(e.detail))
    while queue and len(seen) < limit:
        url = urldefrag(queue.pop(0))[0]
        if url in seen or urlparse(url).netloc != host or urlparse(url).scheme not in ("http", "https") or not rp.can_fetch(UA, url):
            continue
        seen.add(url)
        try:
            data, ctype, final = api.fetch_public(url, size)
        except HTTPException as e:
            if url == start:  # the site itself is unreachable: fail the sync instead of reading it as "every page was removed"
                raise RuntimeError(f"{start}: {e.detail}")
            if not re.search(r"HTTP (404|410)$", str(e.detail)):  # busy, broken or slow is not gone
                yield Unreadable(url, str(e.detail))
            continue
        if urlparse(final).netloc != host or not ("html" in ctype or "pdf" in ctype):
            continue
        ext = "pdf" if "pdf" in ctype else "html"
        name = _safe((host + urlparse(url).path).strip("/").replace("/", "_"))
        yield Item(url, name if name.endswith("." + ext) else f"{name}.{ext}", hashlib.sha256(data).hexdigest(), lambda data=data: data)
        if ext == "html":
            from bs4 import BeautifulSoup
            queue += [urljoin(final, a["href"]) for a in BeautifulSoup(data, "html.parser").find_all("a", href=True)]
        time.sleep(0.1)  # be a polite reader


def _database(cfg: dict, secret: dict) -> Iterator[Item]:
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import URL
    from sqlalchemy.pool import NullPool
    port = int(cfg.get("port") or 5432)
    addr, limit = _allowed_host(cfg["host"], port), settings.max_upload_mb * 1024 * 1024
    # read-only and time-limited on the connection itself; the database user should also only have SELECT
    args = {"connect_timeout": 10, "options": "-c default_transaction_read_only=on -c statement_timeout=60000", **({"hostaddr": addr} if addr else {})}
    eng = create_engine(URL.create("postgresql+psycopg", cfg.get("user"), secret.get("password"), cfg["host"], port, cfg.get("database")),
                        connect_args=args, poolclass=NullPool)
    try:
        with eng.connect() as conn:
            for name, sql in cfg["queries"]:
                # the limit is part of the statement and the rows arrive in batches, so a query cannot fill the worker's memory with rows.
                # shortcut: one enormous cell is still read whole (PostgreSQL allows 1 GB); give the connector a role that cannot produce one
                res = conn.execution_options(stream_results=True, max_row_buffer=500).execute(text(f"SELECT * FROM ({sql}) AS connector_query LIMIT {MAX_ROWS}"))  # nosec B608 - the query is the admin's own text by design; the connection is read-only and time-limited
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(res.keys())
                for row in res:
                    w.writerow(row)
                    if buf.tell() > limit:
                        raise RuntimeError(f"Query {name} returns more than the {settings.max_upload_mb} MB upload limit; select fewer rows or columns")
                data = buf.getvalue().encode()
                yield Item(f"query:{name}", f"{_safe(name)}.csv", hashlib.sha256(data).hexdigest(), lambda data=data: data)
    finally:
        eng.dispose()


def _gdrive(cfg: dict, secret: dict) -> Iterator[Item]:
    tok, base, folders = _token("gdrive", cfg, secret), API["gdrive"], [cfg.get("folder_id") or "root"]
    with _client(tok) as c:
        while folders:
            fid, page = folders.pop(), ""
            while True:
                r = _call(c, "GET", f"{base}/files", params={
                    "q": f"'{fid}' in parents and trashed = false", "pageSize": 200, "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
                    "fields": "nextPageToken,files(id,name,mimeType,modifiedTime,md5Checksum,size,permissions(type,emailAddress,domain))",
                    **({"pageToken": page} if page else {})}).json()
                for f in r.get("files", []):
                    mt, exp = f["mimeType"], GOOGLE_EXPORT.get(f["mimeType"])
                    if mt == "application/vnd.google-apps.folder":
                        folders.append(f["id"])
                        continue
                    if mt.startswith("application/vnd.google-apps.") and not exp:
                        continue  # forms, drawings, sites: nothing to export as a document
                    name = f["name"] if not exp or f["name"].lower().endswith("." + exp[0]) else f"{f['name']}.{exp[0]}"
                    url, params = (f"{base}/files/{f['id']}/export", {"mimeType": exp[1]}) if exp else (f"{base}/files/{f['id']}", {"alt": "media", "supportsAllDrives": "true"})
                    people = None if "permissions" not in f else \
                        ["*" if p.get("type") == "anyone" else "@" + p.get("domain", "").lower() if p.get("type") == "domain" else p.get("emailAddress", "").lower()
                         for p in f["permissions"]]
                    yield Item(f["id"], name, f.get("md5Checksum") or f.get("modifiedTime", ""), lambda url=url, params=params: _download(tok, url, params=params),
                               people, int(f.get("size") or 0))
                page = r.get("nextPageToken", "")
                if not page:
                    break


def _graph(kind: str):
    def source(cfg: dict, secret: dict) -> Iterator[Item]:
        tok, base = _token(kind, cfg, secret), API["graph"]
        root = f"/sites/{cfg['site_id']}/drive" if kind == "sharepoint" else f"/drives/{cfg['drive_id']}" if cfg.get("drive_id") else "/me/drive"
        urls = [f"{base}{root}/items/{cfg['folder_id']}/children" if cfg.get("folder_id") else f"{base}{root}/root/children"]
        with _client(tok) as c:
            while urls:
                url = urls.pop()
                while url:
                    if not url.startswith(base + "/"):  # the next page is an address the service hands back: followed only while it is the service
                        raise RuntimeError("The service pointed to another address for the next page; the listing was stopped")
                    r = _call(c, "GET", url).json()
                    for f in r.get("value", []):
                        if "folder" in f:
                            urls.append(f"{base}{root}/items/{f['id']}/children")
                        if "file" not in f:
                            continue
                        people = None
                        if cfg.get("sync_permissions"):
                            people = []
                            for p in _call(c, "GET", f"{base}{root}/items/{f['id']}/permissions").json().get("value", []):
                                if (p.get("link") or {}).get("scope") in ("organization", "anonymous"):
                                    people.append("*")
                                for who in [p.get("grantedToV2") or {}] + (p.get("grantedToIdentitiesV2") or []):
                                    people.append(((who.get("user") or {}).get("email") or "").lower())
                        yield Item(f["id"], f["name"], f.get("eTag") or f.get("lastModifiedDateTime", ""),
                                   lambda i=f["id"]: _download(tok, f"{base}{root}/items/{i}/content"), people, int(f.get("size") or 0))
                    url = r.get("@odata.nextLink", "")
    return source


def _dropbox(cfg: dict, secret: dict) -> Iterator[Item]:
    tok = _token("dropbox", cfg, secret)
    with _client(tok) as c:
        r = _call(c, "POST", f"{API['dropbox']}/files/list_folder", json={"path": cfg.get("path") or "", "recursive": True, "limit": 1000}).json()
        while True:
            for e in r.get("entries", []):
                if e.get(".tag") == "file":
                    yield Item(e["id"], e["name"], e.get("content_hash") or e.get("rev", ""), lambda i=e["id"]: _download(
                        tok, f"{API['dropbox_content']}/files/download", "POST", headers={"Dropbox-API-Arg": json.dumps({"path": i})}), None, int(e.get("size") or 0))
            if not r.get("has_more"):
                break
            r = _call(c, "POST", f"{API['dropbox']}/files/list_folder/continue", json={"cursor": r["cursor"]}).json()


_NOTION_PREFIX = {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ", "bulleted_list_item": "- ", "numbered_list_item": "1. ", "to_do": "- [ ] ", "quote": "> "}


def _notion_text(c: httpx.Client, block: str, depth: int = 0) -> list[str]:
    out, cursor = [], ""
    while True:
        r = _call(c, "GET", f"{API['notion']}/blocks/{block}/children", params={"page_size": 100, **({"start_cursor": cursor} if cursor else {})}).json()
        for b in r.get("results", []):
            body = b.get(b.get("type", ""), {}) or {}
            text = "".join(t.get("plain_text", "") for t in body.get("rich_text", []))
            if text:
                out.append("  " * depth + _NOTION_PREFIX.get(b["type"], "") + text)
            if b.get("has_children") and depth < 3 and b.get("type") != "child_page":  # a sub-page is its own item in the listing
                out += _notion_text(c, b["id"], depth + 1)
        cursor = r.get("next_cursor") or ""
        if not r.get("has_more") or not cursor:
            return out


def _notion(cfg: dict, secret: dict) -> Iterator[Item]:
    version = {"Notion-Version": "2022-06-28"}

    def page(i: str, title: str) -> bytes:
        with _client(secret["token"], headers=version) as c:
            return ("# " + title + "\n\n" + "\n\n".join(_notion_text(c, i))).encode()

    cursor = ""
    with _client(secret.get("token", ""), headers=version) as c:
        while True:
            r = _call(c, "POST", f"{API['notion']}/search", json={"filter": {"property": "object", "value": "page"}, "page_size": 100,
                                                                   **({"start_cursor": cursor} if cursor else {})}).json()
            for p in r.get("results", []):
                if p.get("archived") or p.get("in_trash"):
                    continue
                title = "".join(t.get("plain_text", "") for prop in (p.get("properties") or {}).values() if prop.get("type") == "title"
                                for t in prop.get("title", [])) or "Untitled"
                yield Item(p["id"], f"{_safe(title)}.md", p.get("last_edited_time", ""), lambda i=p["id"], t=title: page(i, t))
            cursor = r.get("next_cursor") or ""
            if not r.get("has_more") or not cursor:
                break


def _confluence(cfg: dict, secret: dict) -> Iterator[Item]:
    base, start = cfg["base_url"].rstrip("/"), 0
    _check_confluence(base)
    with httpx.Client(timeout=30, trust_env=False, headers={"User-Agent": UA}, auth=(cfg.get("email", ""), secret.get("token", ""))) as c:
        while True:
            r = _call(c, "GET", f"{base}/rest/api/content", quiet=True, params={"type": "page", "expand": "body.storage,version", "limit": 50, "start": start,
                                                                                 **({"spaceKey": cfg["space"]} if cfg.get("space") else {})}).json()
            for p in r.get("results", []):
                t = html.escape(p.get("title") or "Untitled")
                doc = f"<html><head><title>{t}</title></head><body><h1>{t}</h1>{p.get('body', {}).get('storage', {}).get('value', '')}</body></html>"
                yield Item(str(p["id"]), f"{_safe(p.get('title') or 'Untitled')}.html", str((p.get("version") or {}).get("number", "")), lambda d=doc: d.encode())
            n = len(r.get("results", []))  # a server may give fewer than asked for on every page: the next link, where it sends one, says whether there is more
            if not n or ("next" not in r["_links"] if "_links" in r else n < int(r.get("limit") or 50)):
                break
            start += n


def _check_confluence(base: str):
    u = urlparse(base)
    if u.query or u.fragment or "?" in base or "#" in base or u.username:  # "#" would cut off the path the connector adds
        raise RuntimeError("The Confluence address must be a plain address without ?, # or a user name")
    try:
        listed = _listed(u.hostname or "", u.port or (443 if u.scheme == "https" else 80)) and u.scheme in ("http", "https")
    except ValueError:
        listed = False
    if not listed and not (u.scheme == "https" and (u.hostname or "").lower().endswith(".atlassian.net")):
        raise RuntimeError("Confluence Cloud addresses end in .atlassian.net; a self-hosted address has to be listed in CONNECTOR_ALLOWED_HOSTS as host:port")


SOURCES: dict[str, Callable[[dict, dict], Iterator[Item]]] = {
    "website": _website, "database": _database, "gdrive": _gdrive, "onedrive": _graph("onedrive"), "sharepoint": _graph("sharepoint"),
    "dropbox": _dropbox, "notion": _notion, "confluence": _confluence}


# ------------------------------------------------------------------ sync
def _acl(db: Session, conn: Connector, item: Item) -> list[str]:
    """Who may read the document here. With permission sync on, the people who can read it at the source (matched by
    email to accounts of this organization) and nobody else: a share with a whole domain reaches the accounts of that
    domain, and only something open to anyone with the link gets the connector's own setting. Where the source does not
    say who can read an item, admins only."""
    if not conn.config.get("sync_permissions"):
        return list(conn.acl)
    if item.people is None:
        return []
    if "*" in item.people:
        return list(conn.acl)
    emails, domains = [e for e in item.people if e and not e.startswith("@")], [e for e in item.people if len(e) > 1 and e.startswith("@")]
    q = db.query(User).filter(User.org_id == conn.org_id, User.active.is_(True))
    ids = [u.id for u in q if u.email in emails or any(u.email.endswith(d) for d in domains)] if emails or domains else []  # shortcut: reads the organization's users per item; cache per sync past a few thousand users
    return sorted(f"user:{i}" for i in ids)  # empty = admins only


def sync(db: Session, conn: Connector, allow_mass_delete: bool = False) -> dict:
    """One pass over the source. Raises when the listing fails, and then deletes nothing."""
    owner = db.get(User, conn.created_by)
    if not owner or not owner.active or owner.org_id != conn.org_id or owner.role != "admin":
        raise RuntimeError("The person who set this connector up is no longer an active admin; an admin has to save it again")
    ctx, ws = Ctx(owner, ROLE_SCOPES["admin"], "connector"), api.get_ws(db, Ctx(owner, set(), "connector"), conn.workspace_id)
    mine = db.query(Document).filter(Document.connector_id == conn.id, Document.org_id == conn.org_id).order_by(Document.id).all()
    have = {d.external_id: d for d in mine if d.status != "superseded"}  # the newest version of each item wins
    stats, errors, seen = {k: 0 for k in ("listed", "added", "updated", "unchanged", "deleted", "skipped", "failed")}, [], set()
    began, renewed, incomplete, full = time.monotonic(), time.monotonic(), False, False
    for item in SOURCES[conn.kind](conn.config, unseal(conn.secret)):
        if time.monotonic() - began > SYNC_MAX.total_seconds():
            raise RuntimeError(f"The sync ran longer than {int(SYNC_MAX.total_seconds() // 3600)} hours and was stopped. Nothing was deleted; narrow what the connector reads.")
        if time.monotonic() - renewed > 300:  # a long sync keeps its claim
            conn.locked_until, renewed = now() + LEASE, time.monotonic()
            db.commit()
        if len(item.id) > 600:  # the column's width: a longer id is kept by its hash
            item.id = "sha256:" + hashlib.sha256(item.id.encode()).hexdigest()
        stats["listed"] += 1
        seen.add(item.id)
        if isinstance(item, Unreadable):
            incomplete = True
            stats["failed"] += 1
            errors.append(f"{item.id[:120]}: {item.why}")
            continue
        item.name = re.sub(r"[\x00-\x1f]", "", item.name.replace("\\", "/").replace("/", "_"))[:200] or "untitled"  # a name is never a path: "x/Handbook.pdf" must not land on Handbook.pdf
        cur, acl = have.get(item.id), _acl(db, conn, item)
        for d in mine:  # every version of the item, also one that is being replaced or whose replacement fails: an unshare at the source holds for all of them
            if d.external_id != item.id:
                continue
            # the sharing at the source is for the revision it holds now: text it no longer holds (an older version, or
            # one this sync is about to replace) can lose readers by it, never gain them
            want = acl if d.status != "superseded" and d.external_rev == item.rev else temporal.narrow(list(d.acl), acl)
            if list(d.acl) != want:
                d.acl = want
                db.commit()
                vectorstore.set_acl(d.id, want)
        if cur and cur.external_rev == item.rev and cur.status != "failed":
            stats["unchanged"] += 1
            continue
        if full:  # nothing more fits, but the listing goes on: what is still at the source must not be read as deleted
            stats["failed"] += 1
            continue
        ext = item.name.rsplit(".", 1)[-1].lower() if "." in item.name else ""
        if ext not in parsing.SUPPORTED or item.size > settings.max_upload_mb * 1024 * 1024:
            stats["skipped"] += 1
            continue
        # two items with one name (different folders) must not become versions of each other
        clash = db.query(Document.id).filter(Document.workspace_id == ws.id, Document.filename == item.name, Document.status != "superseded",
                                             or_(Document.connector_id != conn.id, Document.connector_id.is_(None), Document.external_id != item.id)).first()
        name = cur.filename if cur else f"{item.name.rsplit('.', 1)[0]}~{hashlib.sha256(item.id.encode()).hexdigest()[:8]}.{ext}" if clash else item.name
        try:
            res = api._create_document(db, ctx, ws, name, item.fetch(), acl, {}, None)
        except HTTPException as e:
            db.rollback()
            stats["failed"] += 1
            errors.append(f"{item.name}: {e.detail}")
            full = e.status_code == 402  # the organization's quota: the rest would fail the same way, so they are not downloaded
            continue
        except Exception as e:
            db.rollback()
            stats["failed"] += 1
            errors.append(f"{item.name}: {str(e)[:200]}")
            continue
        doc = db.get(Document, res["document_id"])
        doc.connector_id, doc.external_id, doc.external_rev = conn.id, item.id, item.rev
        if list(doc.acl) != acl:  # identical content that was already here: the permissions still follow the source
            doc.acl = acl
            vectorstore.set_acl(doc.id, acl)
        db.commit()
        stats["updated" if cur else "added"] += 1
    if incomplete:  # some of the source could not be read: what was not seen may only be unreachable
        return {**stats, "errors": errors[:20] + ["Part of the source could not be read, so nothing was removed this time"]}
    gone = [d for d in mine if d.external_id not in seen]
    live = [d for d in gone if d.status != "superseded"]
    if len(live) > 10 and len(live) > len(have) / 2 and not allow_mass_delete:
        raise RuntimeError(f"The source no longer lists {len(live)} of {len(have)} documents. Nothing was deleted: check the source, "
                           "or run the sync with deleting allowed if that is right.")
    for d in gone:
        ingest.purge_document(db, d)
    stats["deleted"] = len(live)
    return {**stats, "errors": errors[:20]}


def run(conn_id: int, allow_mass_delete: bool = False) -> bool:
    """Claim the connector and sync it. False when another process holds it."""
    with SessionLocal() as db:
        t = now()
        got = db.execute(update(Connector).where(Connector.id == conn_id, or_(Connector.status != "syncing", Connector.locked_until < t))
                         .values(status="syncing", locked_until=t + LEASE)).rowcount
        db.commit()
        if not got:
            return False
        conn = db.get(Connector, conn_id)
        told = ""
        try:
            conn.stats, conn.error, status = sync(db, conn, allow_mass_delete or bool((conn.stats or {}).get("allow_mass_delete"))), "", "idle"
            conn.stats = {**conn.stats, "ok_at": now().isoformat()}  # kept through later failures: what rag.source_freshness tells a reader
        except Exception as e:
            db.rollback()
            log.warning("connector %s failed: %s", conn_id, e)
            conn = db.get(Connector, conn_id)
            conn.error, status = str(e)[:1000], "error"
            # an endpoint outside the platform gets a message written for people, not the text of whatever was raised (a statement, an address)
            told = conn.error if isinstance(e, RuntimeError) else "The sync failed. The details are on the Connectors page."
            conn.stats = {k: v for k, v in (conn.stats or {}).items() if k != "allow_mass_delete"}  # permission to delete is for one sync
        conn.status, conn.locked_until, conn.last_sync = status, None, now()
        telemetry.SYNCS.labels(conn.kind, "ok" if status == "idle" else "error").inc()
        conn.next_sync = now() + timedelta(minutes=conn.interval_minutes) if conn.interval_minutes else None
        from . import webhooks  # imports this module
        webhooks.emit(db, conn.org_id, "connector.synced", {"connector_id": conn.id, "name": conn.name, "kind": conn.kind, "status": status, "error": told if status == "error" else "",
                                                            "stats": {k: v for k, v in (conn.stats or {}).items() if k not in ("errors", "allow_mass_delete")}})
        db.commit()
        audit(db, None, "connector.sync", conn.name, org_id=conn.org_id, connector_id=conn.id, status=status, **{k: v for k, v in (conn.stats or {}).items() if k != "errors"})
        return True


_wake = threading.Event()


def run_due() -> int:
    with SessionLocal() as db:
        t = now()
        ids = [i for (i,) in db.query(Connector.id).filter(Connector.next_sync.is_not(None), Connector.next_sync <= t,
                                                          or_(Connector.status != "syncing", Connector.locked_until < t)).limit(5)]
    return sum(run(i) for i in ids)


def start():
    """In every process that runs jobs: syncs what is due. The claim in run() keeps two processes off one connector."""
    def loop():
        while True:
            try:
                run_due()
            except Exception:
                log.exception("connector loop failed")
            _wake.wait(10)
            _wake.clear()

    threading.Thread(target=loop, daemon=True, name="connectors").start()


# ------------------------------------------------------------------ API (admins only)
class ConnectorIn(BaseModel):
    kind: str
    name: str = Field(min_length=1, max_length=200)
    workspace_id: int | None = None
    config: dict = Field(default_factory=dict)
    visibility: str = "org"
    department: str = ""
    interval_minutes: int = Field(0, ge=0, le=10080)
    sync_permissions: bool = False


class ConnectorPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    config: dict | None = None
    interval_minutes: int | None = Field(None, ge=0, le=10080)
    sync_permissions: bool | None = None


def _split(kind: str, values: dict, old_cfg: dict | None = None, old_secret: dict | None = None) -> tuple[dict, dict]:
    """Form values -> (plain settings, secrets), validated. A secret left empty keeps the stored one."""
    if kind not in KINDS:
        raise HTTPException(422, f"Unknown connector kind. Known: {', '.join(KINDS)}")
    cfg, secret, entered = dict(old_cfg or {}), dict(old_secret or {}), set()
    for key, _, is_secret in KINDS[kind]["fields"]:
        if key not in values:
            continue
        v = values[key]
        if is_secret:
            if v:
                secret[key] = str(v)
                entered.add(key)
        else:
            cfg[key] = v
    stored = [k for k, _, is_secret in KINDS[kind]["fields"] if is_secret and (old_secret or {}).get(k) and k not in entered]
    if stored and any(str(cfg.get(k) or "") != str((old_cfg or {}).get(k) or "") for k in BOUND.get(kind, ())):
        raise HTTPException(422, "Enter the password or token again when changing where it is sent")  # or the stored one would go to the new address
    if old_cfg is not None and str(cfg.get("client_id") or "") != str(old_cfg.get("client_id") or ""):
        secret.pop("refresh_token", None)  # issued to the other application
    for key in ("folder_id", "drive_id", "site_id", "tenant", "space", "client_id"):
        if not _ID.match(str(cfg.get(key) or "")):
            raise HTTPException(422, f"{key} has characters that are not allowed")
    if kind == "website":
        api._public_addr(str(cfg.get("url") or ""))
    elif kind == "database":
        if not cfg.get("host") or not cfg.get("database"):
            raise HTTPException(422, "Host and database are required")
        try:
            _allowed_host(str(cfg["host"]), int(cfg.get("port") or 5432))
        except ValueError:
            raise HTTPException(422, "The port must be a number")
        q = cfg.get("queries")
        if isinstance(q, str):
            q = [[p.strip() for p in line.split(":", 1)] for line in q.splitlines() if ":" in line]
        if not q or len(q) > 50:
            raise HTTPException(422, "Give 1 to 50 queries, one per line as name: SELECT ...")
        for name, sql in q:
            if not name or not re.match(r"^\s*(select|with)\b", sql, re.I) or ";" in sql.strip().rstrip(";"):
                raise HTTPException(422, f"Query {name or '(unnamed)'} must be a single SELECT statement")
        cfg["queries"] = [[n, s.strip().rstrip(";")] for n, s in q]
    elif kind == "confluence":
        try:
            _check_confluence(str(cfg.get("base_url") or ""))
        except RuntimeError as e:
            raise HTTPException(422, str(e))
    elif kind == "dropbox" and cfg.get("path") and not str(cfg["path"]).startswith("/"):
        raise HTTPException(422, "A Dropbox path starts with /")
    return cfg, secret


def _secret(c: Connector) -> dict:
    """The stored credentials, or none when they can no longer be read (the key changed): they are then entered again."""
    try:
        return unseal(c.secret)
    except RuntimeError:
        return {}


def _out(c: Connector) -> dict:
    secret, unreadable = _secret(c), bool(c.secret) and not _secret(c)
    return {"id": c.id, "kind": c.kind, "name": c.name, "workspace_id": c.workspace_id, "config": c.config, "acl": c.acl,
            "interval_minutes": c.interval_minutes, "status": c.status, "stats": c.stats, "last_sync": c.last_sync,
            "error": "The stored credentials cannot be read (the encryption key changed). Enter them again." if unreadable else c.error,
            "next_sync": c.next_sync, "oauth": KINDS[c.kind]["oauth"], "connected": not KINDS[c.kind]["oauth"] or bool(secret.get("refresh_token")),
            "permissions": c.kind in PERMISSIONS, "secrets_set": sorted(k for k in secret if k != "refresh_token")}


def _get(db: Session, ctx: Ctx, cid: int) -> Connector:
    c = db.query(Connector).filter_by(id=cid, org_id=ctx.user.org_id).first()
    if not c:
        raise HTTPException(404, "Connector not found")
    return c


@router.get("/kinds")
def kinds(ctx: Ctx = Depends(require("admin"))):
    return [{"kind": k, "label": v["label"], "oauth": v["oauth"], "permissions": k in PERMISSIONS, "fields": [{"key": f, "label": lab, "secret": s} for f, lab, s in v["fields"]]} for k, v in KINDS.items()]


@router.get("")
def list_connectors(ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    return [_out(c) for c in db.query(Connector).filter_by(org_id=ctx.user.org_id).order_by(Connector.id)]


@router.post("")
def create(body: ConnectorIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    ws = api.get_ws(db, ctx, body.workspace_id)
    if db.query(Connector).filter_by(org_id=ctx.user.org_id).count() >= 50:
        raise HTTPException(409, "An organization can have 50 connectors")
    cfg, secret = _split(body.kind, body.config)
    if body.sync_permissions and body.kind not in PERMISSIONS:
        raise HTTPException(422, "This source does not say who can read each item, so its permissions cannot be copied")
    cfg["sync_permissions"] = body.sync_permissions
    c = Connector(org_id=ctx.user.org_id, workspace_id=ws.id, kind=body.kind, name=body.name, config=cfg, secret=seal(secret),
                  acl=api._acl(ctx, body.visibility, body.department), interval_minutes=body.interval_minutes, created_by=ctx.user.id)
    db.add(c)
    db.commit()
    audit(db, ctx, "connector.create", body.name, request, connector_id=c.id, kind=body.kind)
    return _out(c)


@router.patch("/{cid}")
def change(cid: int, body: ConnectorPatch, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    c = _get(db, ctx, cid)
    if body.config is not None:
        cfg, secret = _split(c.kind, body.config, c.config, _secret(c))
        c.config, c.secret = cfg, seal(secret)
    if body.sync_permissions is not None:
        if body.sync_permissions and c.kind not in PERMISSIONS:
            raise HTTPException(422, "This source does not say who can read each item, so its permissions cannot be copied")
        c.config = {**c.config, "sync_permissions": body.sync_permissions}
    if body.name is not None:
        c.name = body.name
    if body.interval_minutes is not None:
        c.interval_minutes = body.interval_minutes
        c.next_sync = now() + timedelta(minutes=body.interval_minutes) if body.interval_minutes else None
    c.created_by = ctx.user.id  # the sync runs as the admin who last saved it
    db.commit()
    audit(db, ctx, "connector.update", c.name, request, connector_id=c.id)
    return _out(c)


def _held(c: Connector) -> bool:
    return bool(c.locked_until) and (c.locked_until if c.locked_until.tzinfo else c.locked_until.replace(tzinfo=timezone.utc)) > now()  # SQLite hands times back without a zone


@router.post("/{cid}/sync")
def sync_now(cid: int, request: Request, allow_mass_delete: bool = False, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    c = _get(db, ctx, cid)
    if c.status == "syncing" and _held(c):
        raise HTTPException(409, "A sync is already running")
    c.next_sync, c.status, c.stats = now(), "queued", {**(c.stats or {}), "allow_mass_delete": allow_mass_delete}  # queued until a process takes it
    db.commit()
    audit(db, ctx, "connector.sync_requested", c.name, request, connector_id=c.id, allow_mass_delete=allow_mass_delete)
    _wake.set()
    return _out(c)


@router.delete("/{cid}")
def remove(cid: int, request: Request, delete_documents: bool = True, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    c = _get(db, ctx, cid)
    if c.status == "syncing" and _held(c):  # the running sync would go on tagging documents with a connector that is gone
        raise HTTPException(409, "A sync is running; delete the connector when it has finished")
    docs = db.query(Document).filter(Document.connector_id == c.id, Document.org_id == c.org_id).all()
    for d in docs:
        if delete_documents:
            ingest.purge_document(db, d)
        else:  # keep them as ordinary documents
            d.connector_id, d.external_id, d.external_rev = None, "", ""
    name = c.name
    db.delete(c)
    db.commit()
    audit(db, ctx, "connector.delete", name, request, connector_id=cid, documents_deleted=len(docs) if delete_documents else 0)
    return {"status": "deleted", "documents_deleted": len(docs) if delete_documents else 0}


# ------------------------------------------------------------------ OAuth sign-in to a cloud source
TX = "connector_tx"


def _callback_url() -> str:
    if not settings.public_url:
        raise HTTPException(409, "Set PUBLIC_URL (the address people open) before connecting a cloud source")
    return settings.public_url.rstrip("/") + "/api/v1/connectors/oauth/callback"


@router.post("/{cid}/oauth/start")
def oauth_start(cid: int, response: Response, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """-> {"url"}: where to send the browser. A POST, so that no link on another site can start a sign-in in an admin's
    browser and bind the connector to whatever account that browser holds at the service."""
    c = _get(db, ctx, cid)
    if not KINDS[c.kind]["oauth"]:
        raise HTTPException(422, "This kind of connector does not sign in through a browser")
    o, verifier, nonce = OAUTH[c.kind], secrets.token_urlsafe(48), secrets.token_urlsafe(16)
    state = jwt.encode({"cid": c.id, "uid": ctx.user.id, "n": nonce, "exp": int(time.time()) + 600, "aud": "connector-oauth"}, settings.secret, algorithm="HS256")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": c.config.get("client_id", ""), "redirect_uri": _callback_url(), "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256", **({"scope": o["scope"]} if o["scope"] else {}), **o["extra"]}
    response.set_cookie(TX, seal({"n": nonce, "v": verifier}), max_age=600, httponly=True, samesite="lax", path="/api/v1/connectors/oauth",
                        secure=settings.public_url.startswith("https://"))
    return {"url": o["auth"].format(tenant=c.config.get("tenant") or "common") + "?" + urlencode(q)}


@router.get("/oauth/callback")
def oauth_callback(request: Request, code: str = "", state: str = "", error: str = "", ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    back = settings.public_url.rstrip("/") + "/connectors"

    def done(msg: str = ""):
        resp = RedirectResponse(back + ("?" + urlencode({"error": msg}) if msg else "?connected=1"), 302)
        resp.delete_cookie(TX, path="/api/v1/connectors/oauth")
        return resp

    try:
        claims, tx = jwt.decode(state, settings.secret, algorithms=["HS256"], audience="connector-oauth"), unseal(request.cookies.get(TX, ""))
    except Exception:
        return done("sign_in_expired")
    # the browser that started the sign-in, the same admin, and a connector of their organization
    if not tx or not secrets.compare_digest(str(tx.get("n", "")), str(claims.get("n", ""))) or claims.get("uid") != ctx.user.id:
        return done("sign_in_expired")
    c = db.query(Connector).filter_by(id=claims.get("cid"), org_id=ctx.user.org_id).first()
    if not c or error or not code:
        return done("refused" if error else "sign_in_expired")
    secret, o = _secret(c), OAUTH[c.kind]
    try:
        with _client() as http:
            tok = _call(http, "POST", o["token"].format(tenant=c.config.get("tenant") or "common"), data={
                "grant_type": "authorization_code", "code": code, "redirect_uri": _callback_url(), "client_id": c.config.get("client_id", ""),
                "code_verifier": tx["v"], **({"client_secret": secret["client_secret"]} if secret.get("client_secret") else {})}).json()
    except Exception as e:
        log.warning("connector %s: code exchange failed: %s", c.id, e)
        return done("exchange_failed")
    if not tok.get("refresh_token"):
        return done("no_refresh_token")
    c.secret, c.error = seal({**secret, "refresh_token": tok["refresh_token"]}), ""
    db.commit()
    audit(db, ctx, "connector.connected", c.name, request, connector_id=c.id)
    return done()
