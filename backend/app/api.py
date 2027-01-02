"""HTTP API (mounted at /api/v1). The original frontend contract (auth/login form, documents/list,
documents/upload-doc, documents/task/{id}, chat/ask NDJSON, chat/sessions) is kept and extended."""
import hashlib
import ipaddress
import json
import re
import socket
import threading
import time
from datetime import timedelta
from pathlib import PurePath
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from . import agent, evals, graph, ingest, parsing, providers, rag, telemetry, temporal, vectorstore
from .config import DEFAULT_RETRIEVAL, settings
from .db import (ApiKey, AuditLog, ChatSession, Chunk, Document, EvalDataset, EvalRun, Feedback, Job, Message, Org, Trace, User, Workspace,
                 SessionLocal, get_db, now, serialized)
from .security import (DUMMY_HASH, ROLE_SCOPES, Ctx, audit, check_query_quota, check_upload_quota, client_ip, current, hash_pw, hold, looks_like_injection, make_token, new_api_key,
                       rate_limit, require, revoke, session_claims, verify_pw)

r = APIRouter()
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NDJSON = "application/x-ndjson"


_orgs = {"n": 0, "at": -1e9}


def org_place(ctx: Ctx):
    """With several organizations, one of them may hold at most half of this process's places for searches and answers
    (settings.max_busy_requests), so its users cannot leave the others with 503s. A single organization may use them all."""
    if time.monotonic() - _orgs["at"] > 60:
        with SessionLocal() as db:
            _orgs.update(n=db.query(Org).count(), at=time.monotonic())
    if _orgs["n"] < 2:
        return lambda: None
    return hold(f"busy:{ctx.user.org_id}", max(1, settings.max_busy_requests // 2), local=True, who="your organization")


def ndjson(gen, ctx: Ctx):
    release = hold(f"stream:{ctx.user.id}", 4)  # refused with 429 here, before the response starts
    try:
        release_org = org_place(ctx)
    except HTTPException:
        release()
        raise

    def lines():
        try:
            for e in gen:
                yield json.dumps(e, default=str) + "\n"
        finally:
            release()
            release_org()

    return StreamingResponse(lines(), media_type=NDJSON, headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


def get_ws(db: Session, ctx: Ctx, ws_id: int | None) -> Workspace:
    q = db.query(Workspace).filter_by(org_id=ctx.user.org_id)
    # No id means the organization's first workspace, never "the first one open to you": an upload that silently lands
    # in another workspace would be readable by people the sender did not mean.
    ws = q.filter_by(id=ws_id).first() if ws_id else q.order_by(Workspace.id).first()
    if not rag.ws_open(ctx, ws):  # same answer for "missing" and "not a member": no existence oracle
        raise HTTPException(404, "Workspace not found" if ws_id else "The default workspace is not open to you: pass workspace_id")
    return ws


def open_ws_ids(db: Session, ctx: Ctx) -> set[int]:
    """The workspaces this caller may open: what anything fetched by its own id is checked against."""
    return {w.id for w in db.query(Workspace).filter_by(org_id=ctx.user.org_id) if rag.ws_open(ctx, w)}


def get_doc(db: Session, ctx: Ctx, doc_id: int) -> Document:
    doc = db.get(Document, doc_id)
    if not doc or not rag.can_read(ctx, doc) or not rag.ws_open(ctx, db.get(Workspace, doc.workspace_id)):  # same answer for "missing" and "forbidden": no existence oracle
        raise HTTPException(404, "Document not found")
    return doc


_ip = client_ip


def _session_cookie(resp: Response, user: User) -> str:
    token = make_token(user)
    resp.set_cookie("access_token", token, httponly=True, samesite="lax", secure=settings.cookie_secure, max_age=settings.jwt_ttl_minutes * 60, path="/")
    return token


def _check_password(pw: str):
    if len(pw) < 8:
        raise HTTPException(422, "Password must be at least 8 characters")


# ------------------------------------------------------------------ auth
class RegisterIn(BaseModel):
    org_name: str = Field(min_length=2, max_length=200)
    email: str
    name: str = ""
    password: str


def create_org(db: Session, org_name: str, email: str, name: str, password: str) -> User:
    org = Org(name=org_name)
    db.add(org)
    db.flush()
    user = User(org_id=org.id, email=email.lower(), name=name or email.split("@")[0], pw_hash=hash_pw(password), role="admin")
    db.add_all([user, Workspace(org_id=org.id, name="Default")])
    db.commit()
    return user


def _registration_open(db: Session) -> bool:
    return settings.allow_registration or not db.query(Org.id).first()  # first run: someone has to create the first organization


@r.get("/auth/config")
def auth_config(db: Session = Depends(get_db)):
    return {"registration_open": _registration_open(db)}


@r.post("/auth/register")
def register(body: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)):
    rate_limit(f"reg:{_ip(request)}", 10)
    if not _registration_open(db):
        raise HTTPException(403, "Sign-up is closed on this server. Ask an administrator for an account.")
    if len(body.email) > 254 or not EMAIL.match(body.email):
        raise HTTPException(422, "Enter a valid email address")
    _check_password(body.password)
    if db.query(User).filter_by(email=body.email.lower()).first():
        raise HTTPException(409, "An account with this email already exists")
    user = create_org(db, body.org_name, body.email, body.name, body.password)
    audit(db, None, "org.create", user.email, request, org_id=user.org_id)
    return {"access_token": _session_cookie(response, user), "token_type": "bearer"}


@r.post("/auth/login")
def login(request: Request, response: Response, username: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    username = username.lower().strip()
    if len(username) > 320:  # also keeps the limiter's keys small
        raise HTTPException(401, "Invalid email or password")
    rate_limit(f"login-ip:{_ip(request)}", 60)  # every account together: one address cannot spray passwords or flood the limiter with keys
    rate_limit(f"login:{_ip(request)}:{username}", 10)  # brute-force guard, keyed on the same normalised email the lookup uses
    user = db.query(User).filter_by(email=username).first()
    if not verify_pw(password, user.pw_hash if user else DUMMY_HASH) or not user or not user.active:
        if user:
            audit(db, None, "auth.login_failed", user.email, request, org_id=user.org_id)
        raise HTTPException(401, "Invalid email or password")
    audit(db, None, "auth.login", user.email, request, org_id=user.org_id)
    return {"access_token": _session_cookie(response, user), "token_type": "bearer"}


@r.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    for claims in (session_claims(request), session_claims(request, cookie_only=True)):  # a junk Authorization header must not shield the cookie
        if claims:
            revoke(db, claims)  # the token is dead on the server, not just forgotten by this browser
    response.delete_cookie("access_token", path="/")
    return {"ok": True}


def _set_password(db: Session, user: User, password: str):
    """A new password ends everything issued under the old one: sessions (token_version) and API keys."""
    _check_password(password)
    user.pw_hash, user.token_version = hash_pw(password), user.token_version + 1
    db.query(ApiKey).filter_by(user_id=user.id, revoked=False).update({"revoked": True})


class PasswordIn(BaseModel):
    current_password: str
    new_password: str


@r.post("/auth/password")
def change_password(body: PasswordIn, request: Request, response: Response, ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    if ctx.via != "session":
        raise HTTPException(403, "Passwords can only be changed from a signed-in session")
    rate_limit(f"pw:{ctx.user.id}", 5)
    if not verify_pw(body.current_password, ctx.user.pw_hash):
        raise HTTPException(403, "The current password is wrong")
    _set_password(db, ctx.user, body.new_password)
    db.commit()
    audit(db, ctx, "auth.password_change", ctx.user.email, request)
    return {"access_token": _session_cookie(response, ctx.user), "token_type": "bearer"}


@r.get("/auth/me")
def me(ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    u, org = ctx.user, db.get(Org, ctx.user.org_id)
    return {"id": u.id, "username": u.name or u.email, "email": u.email, "role": u.role, "department": u.department,
            "org": {"id": org.id, "name": org.name}, "scopes": sorted(ctx.scopes)}


# ------------------------------------------------------------------ workspaces
class WorkspaceIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    settings: dict | None = None
    members: list[str] | None = Field(None, max_length=200)  # user:<email>, dept:<name>, group:<name>; [] opens it to the organization


def _members(db: Session, ctx: Ctx, given: list[str]) -> list[str]:
    out = []
    for m in given:
        kind, _, name = m.strip().partition(":")
        name = name.strip().lower()
        if kind not in ("user", "dept", "group") or not name or len(name) > 200:
            raise HTTPException(422, f"'{m[:80]}' is not user:<email>, dept:<name> or group:<name>")
        if kind == "user":
            u = db.query(User).filter(User.org_id == ctx.user.org_id, func.lower(User.email) == name).first()
            if not u:
                raise HTTPException(422, f"No account with the address {name[:120]} in this organization")
            name = str(u.id)
        out.append(f"{kind}:{name}")
    return list(dict.fromkeys(out))


def _clean_settings(s: dict) -> dict:
    out = {}
    for k, v in s.items():
        if k not in DEFAULT_RETRIEVAL:
            raise HTTPException(422, f"Unknown setting: {k}")
        want = type(DEFAULT_RETRIEVAL[k])
        if want is float and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if type(v) is not want:
            raise HTTPException(422, f"Setting {k} must be {want.__name__}")
        out[k] = v
    if out.get("mode", "hybrid") not in ("hybrid", "dense", "sparse") or out.get("chunk_strategy", "auto") not in ("auto", "recursive", "fixed", "semantic", "section", "page"):
        raise HTTPException(422, "Invalid mode or chunk_strategy")
    if not 0 <= out.get("min_confidence", 0) <= 1:
        raise HTTPException(422, "min_confidence must be between 0 and 1")
    if not 100 <= out.get("chunk_size", 800) <= 8000:
        raise HTTPException(422, "chunk_size must be between 100 and 8000")
    return out


@r.get("/workspaces")
def workspaces(ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    counts = dict(db.query(Document.workspace_id, func.count(Document.id)).filter(Document.org_id == ctx.user.org_id, Document.status != "superseded").group_by(Document.workspace_id))
    names = {f"user:{u.id}": f"user:{u.email}" for u in db.query(User).filter_by(org_id=ctx.user.org_id)} if "admin" in ctx.scopes else {}
    return [{**w.dict("members"), "settings": {**DEFAULT_RETRIEVAL, **(w.settings or {})}, "documents": counts.get(w.id, 0), "restricted": bool(w.members),
             **({"members": [names.get(m, m) for m in w.members or []]} if "admin" in ctx.scopes else {})}  # who else is on the list is for admins
            for w in db.query(Workspace).filter_by(org_id=ctx.user.org_id).order_by(Workspace.id) if rag.ws_open(ctx, w)]


@r.post("/workspaces")
def create_workspace(body: WorkspaceIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    if not body.name:
        raise HTTPException(422, "name is required")
    ws = Workspace(org_id=ctx.user.org_id, name=body.name, settings=_clean_settings(body.settings or {}), members=_members(db, ctx, body.members or []))
    db.add(ws)
    db.commit()
    audit(db, ctx, "workspace.create", ws.name, request, members=ws.members)
    return ws.dict()


@r.patch("/workspaces/{ws_id}")
def update_workspace(ws_id: int, body: WorkspaceIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    ws = get_ws(db, ctx, ws_id)
    if body.name:
        ws.name = body.name
    if body.settings is not None:
        ws.settings = {**(ws.settings or {}), **_clean_settings(body.settings)}
    if body.members is not None:
        ws.members = _members(db, ctx, body.members)
    db.commit()
    audit(db, ctx, "workspace.update", ws.name, request, settings=body.settings, **({"members": ws.members} if body.members is not None else {}))
    return {**ws.dict(), "settings": {**DEFAULT_RETRIEVAL, **ws.settings}}


@r.delete("/workspaces/{ws_id}")
def delete_workspace(ws_id: int, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    ws = get_ws(db, ctx, ws_id)
    if db.query(Workspace).filter_by(org_id=ctx.user.org_id).count() <= 1:
        raise HTTPException(409, "An organization needs at least one workspace")
    ingest.purge_workspace(db, ws)
    audit(db, ctx, "workspace.delete", ws.name, request)
    return {"ok": True}


# ------------------------------------------------------------------ documents
def _acl(ctx: Ctx, visibility: str, department: str, owner: int | None = None, group: str = "") -> list[str]:
    me_ = f"user:{owner or ctx.user.id}"  # the uploader keeps access even when an admin changes the visibility
    if visibility == "private":
        return [me_]
    if visibility == "department":
        dept = (department or ctx.user.department or "").strip().lower()
        if not dept:  # "dept:" would match every user who has no department
            raise HTTPException(422, "Choose a department for department-only documents")
        return [f"dept:{dept}", me_]
    if visibility == "group":  # a group from the sign-on provider or from SCIM; the name may also arrive in the department field (one input in the UI)
        name = (group or department or "").strip().lower()
        if not name or len(name) > 200:
            raise HTTPException(422, "Name the group for group-only documents")
        return [f"group:{name}", me_]
    if visibility == "org":
        return ["org"]
    raise HTTPException(422, "visibility must be org, department, group or private")


def _create_document(db: Session, ctx: Ctx, ws: Workspace, filename: str, data: bytes, acl: list[str], chunking: dict, request: Request) -> dict:
    filename = re.sub(r"[\x00-\x1f]", "", PurePath(filename.replace("\\", "/")).name)[:200] or "upload"
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in parsing.SUPPORTED:
        raise HTTPException(415, f"Unsupported file type .{ext}. Supported: {', '.join(sorted(parsing.SUPPORTED))}")
    if not data:
        raise HTTPException(422, "The file is empty")
    if looks_like_injection(filename):  # the name is shown to the model next to every passage of the document
        raise HTTPException(422, "That file name is not allowed, rename the file")
    if ext in parsing.MAGIC and not data.startswith(parsing.MAGIC[ext]):
        raise HTTPException(415, f"File content does not match its .{ext} extension")
    check_upload_quota(db, db.get(Org, ctx.user.org_id), len(data))
    # A same-named upload becomes the new version and retires the old one, so it needs the same right as deleting it.
    _owner_or_admin(ctx, db.query(Document).filter(Document.workspace_id == ws.id, Document.filename == filename, Document.status != "superseded").all(),
                    "upload a new version of")
    sha = hashlib.sha256(data).hexdigest()
    same = db.query(Document).filter(Document.workspace_id == ws.id, Document.sha256 == sha, Document.filename == filename,
                                     Document.status.in_(["ready", "queued", "processing"])).first()
    if same:  # idempotent upload: identical bytes under the same name are not indexed twice
        job = db.query(Job).filter_by(doc_id=same.id).order_by(Job.created.desc()).first()
        return {"status": "exists", "document_id": same.id, "task_id": job.id if job and job.status != "done" else None,
                "message": f"{filename} is already in this workspace (identical content)"}
    version = (db.query(func.max(Document.version)).filter_by(workspace_id=ws.id, filename=filename).scalar() or 0) + 1
    doc = Document(org_id=ctx.user.org_id, workspace_id=ws.id, filename=filename, ext=ext, sha256=sha, size=len(data), version=version, acl=acl,
                   meta={"chunking": chunking} if chunking else {}, uploaded_by=ctx.user.id)
    db.add(doc)
    db.flush()
    ingest.store_file(doc, data)
    job = Job(doc_id=doc.id, traceparent=telemetry.traceparent())
    db.add(job)
    db.commit()
    ingest.enqueue(job.id)
    audit(db, ctx, "document.upload", filename, request, doc_id=doc.id, version=version, size=len(data))
    return {"status": "processing", "task_id": job.id, "document_id": doc.id, "message": f"Processing {filename}" + (f" (version {version})" if version > 1 else "")}


@r.post("/documents/upload-doc")
async def upload(request: Request, file: UploadFile = File(...), workspace_id: int | None = Form(None), visibility: str = Form("org"), department: str = Form(""), group: str = Form(""),
                 chunk_strategy: str | None = Form(None), chunk_size: int | None = Form(None), chunk_overlap: int | None = Form(None),
                 ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB")
    chunking = _clean_settings({k: v for k, v in {"chunk_strategy": chunk_strategy, "chunk_size": chunk_size, "chunk_overlap": chunk_overlap}.items() if v is not None})
    return _create_document(db, ctx, get_ws(db, ctx, workspace_id), file.filename or "upload", data, _acl(ctx, visibility, department, group=group), chunking, request)


class UrlIn(BaseModel):
    url: str = Field(max_length=2000)
    workspace_id: int | None = None
    visibility: str = "org"
    department: str = ""
    group: str = ""


# NAT64, 6to4 and Teredo addresses are "global" but carry an IPv4 address the gateway forwards to, private ones included
_TUNNELS = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")]


def _public_addr(url: str) -> str:
    """SSRF guard for the URL connector: http(s) only, and every address the host resolves to must be public.
    Returns the address to connect to, so the fetch cannot be re-resolved to somewhere else (DNS rebinding)."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(422, "Only http(s) URLs are supported")
    try:
        addrs = {a[4][0].split("%")[0] for a in socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except (socket.gaierror, UnicodeError, ValueError):
        raise HTTPException(422, "Could not resolve that host")
    # is_global is False for private, loopback, link-local, CGNAT (100.64/10), reserved, multicast and IPv4-mapped addresses
    ips = [ipaddress.ip_address(a) for a in addrs]
    if not ips or not all(ip.is_global and not any(ip in n for n in _TUNNELS) for ip in ips):
        raise HTTPException(422, "That URL points to a private or internal address")
    return sorted(addrs, key=lambda a: ":" in a)[0]  # prefer IPv4


def fetch_public(url: str, limit: int, form: dict | None = None) -> tuple[bytes, str, str]:
    """GET a public URL (or POST a form to it) -> (body, content-type, final URL). The connection goes to the address that passed the guard;
    the hostname is only sent as Host header and TLS server name. Redirects are followed by hand so each hop is checked."""
    deadline = time.monotonic() + 30  # the timeout below is per read: a server dripping bytes would otherwise hold a worker for hours
    try:
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as http:
            for _ in range(4):
                u = httpx.URL(url)
                pinned = u.copy_with(host=_public_addr(url))
                with http.stream("GET" if form is None else "POST", pinned, data=form, extensions={"sni_hostname": u.host},
                                 headers={"Host": u.netloc.decode(), "User-Agent": "rag-platform-importer"}) as resp:
                    if form is None and resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):  # a form is not sent on to wherever a redirect says
                        url = str(u.join(resp.headers["location"]))
                        continue
                    if resp.status_code != 200:
                        raise HTTPException(422, f"The URL returned HTTP {resp.status_code}")
                    data = b""
                    for part in resp.iter_bytes():
                        data += part
                        if len(data) > limit:
                            raise HTTPException(413, "Page is too large")
                        if time.monotonic() > deadline:
                            raise HTTPException(422, "The URL took too long to download")
                    return data, resp.headers.get("content-type", ""), url
        raise HTTPException(422, "Too many redirects")
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise HTTPException(422, f"Could not fetch the URL: {type(e).__name__}")


@r.post("/documents/import-url")
def import_url(body: UrlIn, request: Request, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    ws, acl = get_ws(db, ctx, body.workspace_id), _acl(ctx, body.visibility, body.department, group=body.group)  # validate before any network call
    release = hold(f"fetch:{ctx.user.id}", 2)
    try:
        data, ctype, final = fetch_public(body.url, settings.max_upload_mb * 1024 * 1024)
    finally:
        release()
    u = urlparse(final)
    ext = "pdf" if "pdf" in ctype else "html"
    name = re.sub(r"[^\w.\-]+", "_", (u.hostname + u.path).strip("/"))[:150]
    return _create_document(db, ctx, ws, name if name.endswith("." + ext) else f"{name}.{ext}", data, acl, {}, request)


@r.get("/documents/task/{task_id}")
def task_status(task_id: str, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    job = db.get(Job, task_id)
    if not job:
        raise HTTPException(404, "Task not found")
    doc = get_doc(db, ctx, job.doc_id)
    status = {"done": "SUCCESS", "failed": "FAILURE"}.get(job.status, "PROGRESS")
    done = f"Extracted {(doc.meta.get('graph') or {}).get('triples', 0)} relations from {doc.filename}" if job.kind == "graph" \
        else f"Indexed {doc.filename}: {doc.n_chunks} chunks"
    return {"status": status, "error": job.error, "result": {"message": done} if status == "SUCCESS" else None,
            "details": {"status": job.stage, "progress": round(job.progress, 3), "attempts": job.attempts}, "document_id": doc.id}


def _doc_out(d: Document, job: Job | None = None) -> dict:
    out = d.dict("path", "sha256")
    out["meta"] = {k: v for k, v in out["meta"].items() if not k.startswith("sensitive")}  # what was found in it is for the governance report, not for every reader
    if job:
        out["job"] = {"id": job.id, "kind": job.kind, "status": job.status, "stage": job.stage, "progress": round(job.progress, 3), "error": job.error, "attempts": job.attempts}
    return out


def _like(q: str) -> str:
    """A contains-pattern for ILIKE, with backslash as the escape: what the user typed is matched literally."""
    return "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@r.get("/documents")
def documents(workspace_id: int | None = None, q: str = "", limit: int = 0, offset: int = 0, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    """Readable documents of a workspace, newest first. `q` filters by name; `limit` pages the result (0 = everything)."""
    ws = get_ws(db, ctx, workspace_id)
    qs = db.query(Document).filter(Document.workspace_id == ws.id, Document.status != "superseded")
    if q.strip():
        qs = qs.filter(Document.filename.ilike(_like(q), escape="\\"))
    # shortcut: the ACL is checked in Python, so every row of the workspace is read; move it into SQL past ~50k documents
    docs = [d for d in qs.order_by(Document.created.desc(), Document.id.desc()) if rag.can_read(ctx, d)]
    if limit > 0:
        docs = docs[max(offset, 0):max(offset, 0) + min(limit, 1000)]
    jobs = {}
    for j in db.query(Job).filter(Job.doc_id.in_([d.id for d in docs])).order_by(Job.created):
        jobs[j.doc_id] = j
    return [_doc_out(d, jobs.get(d.id)) for d in docs]


@r.get("/documents/list")
def documents_legacy(ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    return {"documents": [d.filename for d in rag.readable_docs(db, ctx, get_ws(db, ctx, None).id)]}


@r.get("/documents/{doc_id}")
def document(doc_id: int, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    d = get_doc(db, ctx, doc_id)
    job = db.query(Job).filter_by(doc_id=d.id).order_by(Job.created.desc()).first()
    versions = db.query(Document).filter_by(workspace_id=d.workspace_id, filename=d.filename).order_by(Document.version.desc()).all()
    return {**_doc_out(d, job), "indexed_vectors": vectorstore.count(d.org_id, d.id),
            "versions": [{"id": v.id, "version": v.version, "status": v.status, "created": v.created, "size": v.size} for v in versions if rag.can_read(ctx, v)]}


@r.get("/documents/{doc_id}/chunks")
def chunks(doc_id: int, page: int | None = None, kind: str | None = None, offset: int = 0, limit: int = 50,
           ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    d = get_doc(db, ctx, doc_id)
    q = db.query(Chunk).filter(Chunk.doc_id == d.id, Chunk.kind != "parent")
    if page is not None:
        q = q.filter_by(page=page)
    if kind:
        q = q.filter_by(kind=kind)
    return {"total": q.count(), "chunks": [c.dict() for c in q.order_by(Chunk.idx).offset(max(offset, 0)).limit(max(1, min(limit, 200)))]}


@r.get("/documents/{doc_id}/pages/{page}")
def page_image(doc_id: int, page: int, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    d = get_doc(db, ctx, doc_id)
    data = ingest.load_file(d)
    if d.ext == "pdf" and 1 <= page <= max(d.pages, 1):
        return Response(parsing.render_pdf_page(data, page), media_type="image/png", headers={"Cache-Control": "private, max-age=300"})
    if d.ext in parsing.IMAGE_EXT and page == 1:
        return Response(data, media_type=f"image/{'jpeg' if d.ext in ('jpg', 'jpeg') else d.ext}", headers={"Cache-Control": "private, max-age=300"})
    raise HTTPException(404, "No page image for this document type")


@r.get("/documents/{doc_id}/file")
def download(doc_id: int, request: Request, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    d = get_doc(db, ctx, doc_id)
    audit(db, ctx, "document.download", d.filename, request, doc_id=d.id)
    safe = re.sub(r'[^\w.\- ]', "_", d.filename)
    return Response(ingest.load_file(d), media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{safe}"', "X-Content-Type-Options": "nosniff"})


@r.get("/documents/{doc_id}/media")
def media(doc_id: int, request: Request, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    """A recording, for the player on its page. Answers byte ranges, which a browser needs to jump to the time a citation names."""
    d = get_doc(db, ctx, doc_id)
    if d.ext not in parsing.MEDIA_TYPES:
        raise HTTPException(404, "Not a recording")
    try:  # once per play, not once per seek, and whichever part is asked for first
        rate_limit(f"play:{ctx.user.id}:{d.id}", 1, 600)
        audit(db, ctx, "document.download", d.filename, request, doc_id=d.id)
    except HTTPException:
        pass
    release = hold(f"media:{ctx.user.id}", 4)  # every request, however small its range, reads and decrypts the whole file
    try:
        data = ingest.load_file(d)
    finally:
        release()
    head = {"Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    m = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", request.headers.get("range", ""))
    if not m or not (m.group(1) or m.group(2)):
        return Response(data, media_type=parsing.MEDIA_TYPES[d.ext], headers=head)
    a, b = (int(m.group(1)), int(m.group(2) or len(data) - 1)) if m.group(1) else (max(0, len(data) - int(m.group(2))), len(data) - 1)
    b = min(b, len(data) - 1)
    if a > b:
        raise HTTPException(416, "Range not satisfiable", headers={"Content-Range": f"bytes */{len(data)}"})
    return Response(data[a:b + 1], 206, media_type=parsing.MEDIA_TYPES[d.ext], headers={**head, "Content-Range": f"bytes {a}-{b}/{len(data)}"})


class ReindexIn(BaseModel):
    chunk_strategy: str | None = None
    chunk_size: int | None = None
    chunk_overlap: int | None = None
    parent_child: bool | None = None


def _owner_or_admin(ctx: Ctx, docs: list[Document], what: str):
    """Editors may change only what they uploaded. Uses the credential's scopes, so an admin's write-only API key is not an admin."""
    if "admin" not in ctx.scopes and any(d.uploaded_by != ctx.user.id for d in docs):
        raise HTTPException(403, f"Only the uploader or an admin can {what} this document")


def _start_job(db: Session, doc: Document, kind: str) -> Job:
    if db.query(Job).filter(Job.doc_id == doc.id, Job.status.in_(["queued", "running"])).first():
        raise HTTPException(409, "A job is already running for this document")
    job = Job(doc_id=doc.id, kind=kind, traceparent=telemetry.traceparent())
    db.add(job)
    db.commit()
    ingest.enqueue(job.id)
    return job


@r.post("/documents/{doc_id}/reindex")
def reindex(doc_id: int, body: ReindexIn, request: Request, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    d = get_doc(db, ctx, doc_id)
    _owner_or_admin(ctx, [d], "re-index")
    if d.status == "superseded":
        raise HTTPException(409, "This version was superseded by a newer upload")
    d.meta = {**d.meta, "chunking": {**(d.meta.get("chunking") or {}), **_clean_settings(body.model_dump(exclude_none=True))}}
    job = _start_job(db, d, "ingest")
    audit(db, ctx, "document.reindex", d.filename, request, doc_id=d.id, chunking=d.meta["chunking"])
    return {"task_id": job.id}


@r.post("/documents/{doc_id}/graph")
def build_graph(doc_id: int, request: Request, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    d = get_doc(db, ctx, doc_id)
    _owner_or_admin(ctx, [d], "build a graph for")
    check_query_quota(db, db.get(Org, ctx.user.org_id))
    rate_limit(f"graph:{ctx.user.org_id}", settings.graph_builds_per_hour, 3600)  # one LLM call per chunk, and it does not use up the query quota
    if d.status != "ready":
        raise HTTPException(409, "Document is not indexed yet")
    job = _start_job(db, d, "graph")
    audit(db, ctx, "document.graph", d.filename, request, doc_id=d.id)
    return {"task_id": job.id}


class AclIn(BaseModel):
    visibility: str
    department: str = ""
    group: str = ""


@r.patch("/documents/{doc_id}")
def set_permissions(doc_id: int, body: AclIn, request: Request, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    d = get_doc(db, ctx, doc_id)
    _owner_or_admin(ctx, [d], "change permissions on")
    if d.status == "superseded":  # an older version follows the current one, and only ever towards fewer readers (temporal.follow_acl)
        raise HTTPException(409, "This version has been replaced. Change the permissions of the current version.")
    d.acl = _acl(ctx, body.visibility, body.department, d.uploaded_by, body.group)
    temporal.follow_acl(db, d)  # older versions kept for "as of" answers never outlive a restriction
    db.commit()
    vectorstore.set_acl(d.id, d.acl)
    audit(db, ctx, "document.permissions", d.filename, request, doc_id=d.id, acl=d.acl)
    return _doc_out(d)


@r.delete("/documents/{ref}")
def delete_document(ref: str, request: Request, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    if ref.isdigit():
        d = get_doc(db, ctx, int(ref))
        docs = db.query(Document).filter_by(workspace_id=d.workspace_id, filename=d.filename).all()  # every version
    else:  # legacy: delete by filename in the default workspace
        docs = db.query(Document).filter_by(workspace_id=get_ws(db, ctx, None).id, filename=ref).all()
    hidden = [d for d in docs if not rag.can_read(ctx, d)]
    docs = [d for d in docs if rag.can_read(ctx, d)]
    if not docs:
        raise HTTPException(404, "Document not found")
    _owner_or_admin(ctx, docs, "delete")
    if hidden:  # older versions stay answerable for "as of" questions: a delete that left one behind would not be a delete
        raise HTTPException(403, "This file has earlier versions you cannot open, so you cannot delete all of it. A signed-in admin can.")
    name = docs[0].filename
    for d in docs:
        ingest.purge_document(db, d)
    audit(db, ctx, "document.delete", name, request, versions=len(docs))
    return {"ok": True, "message": f"Deleted {name}"}


# ------------------------------------------------------------------ chat / search / compare
class AskIn(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None
    workspace_id: int | None = None
    mode: str = "chat"  # chat | research | agent
    doc_ids: list[int] | None = None
    config: dict | None = None
    as_of: str | None = None  # a date or time: answer from the document versions that stood then


def _overrides(ctx: Ctx, ws: Workspace, cfg: dict | None) -> dict:
    """Per-request retrieval settings. The quarantine switch and the model are workspace policy: only an admin may deviate."""
    cfg, base = cfg or {}, rag.ws_config(ws)
    for k in ("exclude_suspicious", "llm_model", "min_confidence"):
        if k in cfg and cfg[k] != base[k] and "admin" not in ctx.scopes:
            raise HTTPException(403, f"Only an admin can change {k} for a request")
    return cfg


def _as_of(when: str | None, mode: str = "chat") -> dict:
    if not when:
        return {}
    if not temporal.parse_when(when):
        raise HTTPException(422, "as_of must be a date (2026-03-01) or an ISO time")
    if mode == "agent":
        raise HTTPException(422, "Questions about an earlier date work in chat and research mode: the agent's table tools hold current data only")
    return {"as_of": when}


def _readable_ids(db, ctx, ws, doc_ids):
    if not doc_ids:
        return None
    ok = {d.id for d in rag.readable_docs(db, ctx, ws.id)}
    return [i for i in doc_ids if i in ok] or [-1]


@r.post("/chat/ask")
def ask(body: AskIn, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    ws = get_ws(db, ctx, body.workspace_id)
    check_query_quota(db, db.get(Org, ctx.user.org_id))
    if body.mode not in ("chat", "research", "agent"):
        raise HTTPException(422, "mode must be chat, research or agent")
    return ndjson(agent.answer_stream(ctx, ws.id, body.query.strip(), body.session_id, body.mode, {**_overrides(ctx, ws, body.config), **_as_of(body.as_of, body.mode)}, _readable_ids(db, ctx, ws, body.doc_ids)), ctx)


@r.get("/chat/sessions")
def sessions(ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    return [{"id": s.id, "title": s.title, "mode": s.mode, "updated_at": s.updated_at, "workspace_id": s.workspace_id}
            for s in db.query(ChatSession).filter(ChatSession.user_id == ctx.user.id, ChatSession.org_id == ctx.user.org_id, ChatSession.workspace_id.in_(open_ws_ids(db, ctx)))
            .order_by(ChatSession.updated_at.desc()).limit(100)]


def _own_session(db, ctx, sid) -> ChatSession:
    s = db.get(ChatSession, sid)
    # a conversation quotes its workspace's documents: it closes with the workspace for somebody taken off the list
    if not s or s.user_id != ctx.user.id or not rag.ws_open(ctx, db.get(Workspace, s.workspace_id)):
        raise HTTPException(404, "Session not found")
    return s


@r.get("/chat/sessions/{sid}")
def session(sid: str, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    s = _own_session(db, ctx, sid)
    return {"session_id": s.id, "title": s.title, "mode": s.mode, "workspace_id": s.workspace_id,
            "messages": [{"role": m.role, "content": m.content, "meta": m.meta} for m in db.query(Message).filter_by(session_id=s.id).order_by(Message.id)]}


@r.get("/chat/export/{sid}")
def export_session(sid: str, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    """Conversation as a Word report (kept from the original backend), with the sources each answer cited."""
    import io

    from docx import Document as Docx
    s = _own_session(db, ctx, sid)
    doc = Docx()
    doc.add_heading(f"Report: {s.title or 'Conversation'}", 0)
    doc.add_paragraph(f"Generated by {ctx.user.email} on {now():%Y-%m-%d %H:%M} UTC")
    for m in db.query(Message).filter_by(session_id=s.id).order_by(Message.id):
        doc.add_paragraph().add_run("Question" if m.role == "user" else "Answer").bold = True
        doc.add_paragraph(m.content)
        for src in (m.meta or {}).get("sources") or []:
            page = f", p. {src['page']}" if src.get("page") else ""
            doc.add_paragraph(f"[{src.get('n')}] {src.get('filename')}{page}", style="List Bullet")
    buf = io.BytesIO()
    doc.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="report_{s.id[:8]}.docx"'})


@r.delete("/chat/sessions/{sid}")
def delete_session(sid: str, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    s = _own_session(db, ctx, sid)
    db.query(Message).filter_by(session_id=s.id).delete()
    db.delete(s)
    db.commit()
    return {"ok": True}


class FeedbackIn(BaseModel):
    trace_id: str
    rating: int = Field(ge=-1, le=1)
    comment: str = Field("", max_length=2000)


@r.post("/chat/feedback")
def feedback(body: FeedbackIn, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    t = _trace_scope(db, ctx).filter(Trace.id == body.trace_id).first()  # only answers the caller can see
    if not t:
        raise HTTPException(404, "Trace not found")
    fb = db.query(Feedback).filter_by(trace_id=t.id, user_id=ctx.user.id).first() or Feedback(trace_id=t.id, org_id=t.org_id, user_id=ctx.user.id, rating=0)
    fb.rating, fb.comment = body.rating, body.comment
    db.add(fb)
    db.commit()
    return {"ok": True}


class ExploreIn(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    workspace_id: int | None = None
    doc_ids: list[int] | None = None
    config: dict | None = None
    as_of: str | None = None


@r.post("/search/explore")
def explore(body: ExploreIn, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    ws, tr = get_ws(db, ctx, body.workspace_id), rag.Tracer()
    check_query_quota(db, db.get(Org, ctx.user.org_id))
    cfg = rag.ws_config(ws, {**_overrides(ctx, ws, body.config), **_as_of(body.as_of)})
    release = org_place(ctx)
    try:
        out = rag.retrieve(db, ctx, ws, body.query, cfg, tr, _readable_ids(db, ctx, ws, body.doc_ids), explore=True)
    finally:
        release()
    trim = lambda xs: [{k: v for k, v in x.items() if k not in ("context", "parent_id")} for x in xs]  # noqa: E731
    trace_id = tr.save(db, ctx, "search", ws.id, body.query, cfg=cfg, abstained=not out["results"])
    return {"query": out["query"], "class": out["class"], "queries": out["queries"], "facts": out["facts"], "config": cfg, "spans": tr.spans, "trace_id": trace_id,
            "stages": {k: trim(v) for k, v in out["stages"].items()}, "final": trim(out["results"]), "images": out["images"]}


@r.post("/search/image")
def search_by_image(file: UploadFile = File(...), workspace_id: int | None = Form(None), ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    """Pictures in the knowledge base that look like the uploaded one."""
    if not settings.visual_search:
        raise HTTPException(404, "Image search is not switched on (VISUAL_SEARCH)")
    ws = get_ws(db, ctx, workspace_id)
    check_query_quota(db, db.get(Org, ctx.user.org_id))
    data = file.file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, "The image is too large")
    try:
        parsing._check_image(data)
    except ValueError as e:
        raise HTTPException(422, str(e))
    tr, release = rag.Tracer(), org_place(ctx)
    try:
        with tr.span("visual"):
            images = rag.similar_images(db, ctx, ws, data)
    finally:
        release()
    return {"images": images, "trace_id": tr.save(db, ctx, "search", ws.id, f"[image] {file.filename or ''}"[:200], abstained=not images)}


class CompareIn(BaseModel):
    doc_a: int
    doc_b: int
    question: str = Field("", max_length=2000)
    workspace_id: int | None = None


@r.post("/compare")
def compare(body: CompareIn, ctx: Ctx = Depends(require("query")), db: Session = Depends(get_db)):
    ws = get_ws(db, ctx, body.workspace_id)
    check_query_quota(db, db.get(Org, ctx.user.org_id))
    return ndjson(agent.compare_stream(ctx, ws.id, body.doc_a, body.doc_b, body.question), ctx)


@r.get("/graph")
def graph_view(workspace_id: int | None = None, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    ws = get_ws(db, ctx, workspace_id)
    return graph.graph_view(db, ws.id, {d.id for d in rag.readable_docs(db, ctx, ws.id)})


# ------------------------------------------------------------------ evaluation
class DatasetIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    workspace_id: int | None = None
    items: list[dict] = []


def _clean_items(items: list[dict]) -> list[dict]:
    if len(items) > 500:
        raise HTTPException(422, "A dataset can hold at most 500 questions")
    out = []
    for it in items:
        if not isinstance(it.get("question"), str) or not it["question"].strip():
            raise HTTPException(422, "Every item needs a question")
        gold = it.get("gold") or []
        if not isinstance(gold, list) or not all(isinstance(g, dict) and ("filename" in g or "contains" in g) for g in gold):
            raise HTTPException(422, 'gold must be a list of {"filename", "page"?} or {"contains"} objects')
        out.append({"question": it["question"].strip(), "expected": str(it.get("expected") or ""), "qtype": str(it.get("qtype") or "standard"), "gold": gold})
    return out


def _own(db, ctx, model, oid):
    o = db.get(model, oid)
    if not o or o.org_id != ctx.user.org_id:
        raise HTTPException(404, "Not found")
    ds = o if isinstance(o, EvalDataset) else db.get(EvalDataset, o.dataset_id) if isinstance(o, EvalRun) else None
    if ds is not None and not rag.ws_open(ctx, db.get(Workspace, ds.workspace_id)):  # an evaluation belongs to its workspace
        raise HTTPException(404, "Not found")
    return o


def _mine(ctx: Ctx, o) -> bool:
    return o.user_id == ctx.user.id or "admin" in ctx.scopes


def _own_eval(db, ctx, model, oid):
    """Questions, expected answers and per-question results can quote restricted documents: they belong to their author."""
    o = _own(db, ctx, model, oid)
    if not _mine(ctx, o):
        raise HTTPException(403, "Only its author or an admin can do that")
    return o


@r.get("/evals/datasets")
def datasets(ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    return [{"id": d.id, "name": d.name, "workspace_id": d.workspace_id, "n": len(d.items), "created": d.created, "mine": _mine(ctx, d),
             "types": sorted({i.get("qtype", "standard") for i in d.items})} for d in db.query(EvalDataset).filter(EvalDataset.org_id == ctx.user.org_id, EvalDataset.workspace_id.in_(open_ws_ids(db, ctx))).order_by(EvalDataset.id.desc())]


@r.post("/evals/datasets")
def create_dataset(body: DatasetIn, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    d = EvalDataset(org_id=ctx.user.org_id, user_id=ctx.user.id, workspace_id=get_ws(db, ctx, body.workspace_id).id, name=body.name, items=_clean_items(body.items))
    db.add(d)
    db.commit()
    return d.dict()


@r.get("/evals/datasets/{did}")
def dataset(did: int, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    d = _own(db, ctx, EvalDataset, did)
    return d.dict() if _mine(ctx, d) else {**d.dict("items"), "items": [], "items_hidden": True}


@r.put("/evals/datasets/{did}")
def update_dataset(did: int, body: DatasetIn, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    d = _own_eval(db, ctx, EvalDataset, did)
    d.name, d.items = body.name, _clean_items(body.items)
    db.commit()
    return d.dict()


@r.delete("/evals/datasets/{did}")
def delete_dataset(did: int, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    d = _own_eval(db, ctx, EvalDataset, did)
    db.query(EvalRun).filter_by(dataset_id=d.id).delete()
    db.delete(d)
    db.commit()
    return {"ok": True}


def queue_run(db: Session, ctx: Ctx, d: EvalDataset, name: str, config: dict, queries: int) -> EvalRun:
    """The quota and the limit of two runs at a time are checked and the run recorded as one step: requests sent together
    cannot all pass the check before any of them counts."""
    with serialized(db, 741200 + ctx.user.org_id % 1000):
        check_query_quota(db, db.get(Org, ctx.user.org_id), queries)
        if db.query(EvalRun).filter(EvalRun.org_id == ctx.user.org_id, EvalRun.status.in_(["queued", "running"])).count() >= 2:
            raise HTTPException(409, "Two evaluation runs are already in progress. Wait for one to finish.")
        run = EvalRun(org_id=ctx.user.org_id, dataset_id=d.id, user_id=ctx.user.id, name=name, config=config)
        db.add(run)
        db.commit()
    return run


class RunIn(BaseModel):
    dataset_id: int
    name: str = Field(min_length=1, max_length=200)
    config: dict = {}


@r.post("/evals/runs")
def start_run(body: RunIn, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    d = _own_eval(db, ctx, EvalDataset, body.dataset_id)
    if not d.items:
        raise HTTPException(422, "The dataset has no questions")
    cfg = {k: v for k, v in _overrides(ctx, get_ws(db, ctx, d.workspace_id), body.config).items() if k in DEFAULT_RETRIEVAL or k in ("generate", "judge")}
    run = queue_run(db, ctx, d, body.name, cfg, len(d.items))  # every question is a query and is recorded as one
    threading.Thread(target=evals.run_eval, args=(run.id, ctx.user.id, set(ctx.scopes), ctx.via), daemon=True, name=f"eval-{run.id}").start()
    return run.dict("results")


@r.get("/evals/runs")
def runs(dataset_id: int | None = None, tune: bool = False, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    mine = db.query(EvalDataset.id).filter(EvalDataset.org_id == ctx.user.org_id, EvalDataset.workspace_id.in_(open_ws_ids(db, ctx)))
    q = db.query(EvalRun).filter(EvalRun.org_id == ctx.user.org_id, EvalRun.dataset_id.in_(mine))
    if dataset_id:
        q = q.filter_by(dataset_id=dataset_id)
    # a tuning run (app/tuning.py) is an evaluation run with other contents: listed apart, with its table of configurations
    return [x.dict() if tune else x.dict("results") for x in q.order_by(EvalRun.id.desc()).limit(200) if bool(x.config.get("tune")) == tune][:100]


@r.get("/evals/runs/{rid}")
def run_detail(rid: int, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    run = _own(db, ctx, EvalRun, rid)
    # Per-question rows hold answers and file names retrieved with the starter's permissions; everyone else gets the aggregate metrics.
    mine = run.user_id == ctx.user.id or "admin" in ctx.scopes
    return {**run.dict("results"), "results": run.results if mine else [], "results_hidden": not mine}


@r.delete("/evals/runs/{rid}")
def delete_run(rid: int, ctx: Ctx = Depends(require("write")), db: Session = Depends(get_db)):
    db.delete(_own_eval(db, ctx, EvalRun, rid))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ observability
def _trace_scope(db: Session, ctx: Ctx):
    q = db.query(Trace).filter(Trace.org_id == ctx.user.org_id)
    if ctx.principals is None:  # a signed-in admin
        return q
    # everyone else, an admin's API key included, stays out of workspaces closed to them; non-admins see their own activity only
    q = q.filter(Trace.workspace_id.in_(open_ws_ids(db, ctx) | {0}))
    return q if "admin" in ctx.scopes else q.filter(Trace.user_id == ctx.user.id)


def _pct(xs: list, p: float):
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * p))] if xs else 0


@r.get("/analytics/summary")
def analytics(days: int = 14, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    days = max(1, min(days, 90))
    # shortcut: aggregates in Python over one window; move to SQL GROUP BY / a rollup table past ~100k traces
    rows = _trace_scope(db, ctx).filter(Trace.created >= now() - timedelta(days=days), Trace.kind != "eval").all()
    by_day: dict[str, dict] = {}
    for t in rows:
        d = by_day.setdefault(t.created.strftime("%Y-%m-%d"), {"requests": 0, "tokens": 0, "cost": 0.0, "errors": 0, "lat": []})
        d["requests"] += 1
        d["tokens"] += t.tokens_in + t.tokens_out
        d["cost"] += t.cost
        d["errors"] += t.status == "error"
        d["lat"].append(t.latency_ms)
    fb = db.query(Feedback.rating, func.count(Feedback.id)).filter(Feedback.trace_id.in_(_trace_scope(db, ctx).with_entities(Trace.id))).group_by(Feedback.rating).all()
    answered = [t for t in rows if t.kind in ("chat", "research", "agent", "compare") and t.status == "ok"]
    ok = [t for t in answered if not t.abstained]
    stage: dict[str, list] = {}
    for t in rows:
        for s in t.spans:
            stage.setdefault(s["name"], []).append(s["ms"])
    lat, cost = [t.latency_ms for t in rows], sum(t.cost for t in rows)
    return {"days": days, "requests": len(rows), "errors": sum(t.status == "error" for t in rows), "tokens_in": sum(t.tokens_in for t in rows),
            "tokens_out": sum(t.tokens_out for t in rows), "cost": round(cost, 6), "cost_per_successful_answer": round(cost / len(ok), 6) if ok else 0,
            "latency_p50": _pct(lat, 0.5), "latency_p95": _pct(lat, 0.95), "abstain_rate": round(1 - len(ok) / len(answered), 3) if answered else 0,
            "avg_confidence": round(sum(t.confidence for t in ok) / len(ok), 3) if ok else 0,
            "by_kind": {k: sum(t.kind == k for t in rows) for k in sorted({t.kind for t in rows})},
            "feedback": {"up": sum(n for r_, n in fb if r_ > 0), "down": sum(n for r_, n in fb if r_ < 0)},
            "stages": [{"name": k, "calls": len(v), "avg_ms": round(sum(v) / len(v)), "p95_ms": _pct(v, 0.95)} for k, v in sorted(stage.items(), key=lambda x: -sum(x[1]))],
            "series": [{"day": k, "requests": v["requests"], "tokens": v["tokens"], "cost": round(v["cost"], 6), "errors": v["errors"],
                        "p50": _pct(v["lat"], 0.5)} for k, v in sorted(by_day.items())]}


@r.get("/traces")
def traces(q: str = "", kind: str = "", status: str = "", limit: int = 50, offset: int = 0, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    qs = _trace_scope(db, ctx)
    if q:
        like = f"%{q}%"
        qs = qs.filter(or_(Trace.query.ilike(like), Trace.answer.ilike(like), Trace.error.ilike(like)))
    if kind:
        qs = qs.filter(Trace.kind == kind)
    if status:
        qs = qs.filter(Trace.status == status)
    return {"total": qs.count(), "traces": [t.dict("spans", "config", "answer") for t in qs.order_by(Trace.created.desc()).offset(max(offset, 0)).limit(max(1, min(limit, 200)))]}


@r.get("/traces/{tid}")
def trace(tid: str, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    t = _trace_scope(db, ctx).filter(Trace.id == tid).first()
    if not t:
        raise HTTPException(404, "Trace not found")
    fb = db.query(Feedback).filter_by(trace_id=t.id).all()
    return {**t.dict(), "feedback": [{"rating": f.rating, "comment": f.comment} for f in fb]}


@r.get("/dashboard")
def dashboard(workspace_id: int | None = None, ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    ws, org = get_ws(db, ctx, workspace_id), db.get(Org, ctx.user.org_id)
    docs = [d for d in db.query(Document).filter(Document.workspace_id == ws.id, Document.status != "superseded") if rag.can_read(ctx, d)]
    used = db.query(func.count(Document.id), func.coalesce(func.sum(Document.size), 0)).filter(Document.org_id == org.id, Document.status != "superseded").one()
    today = db.query(func.count(Trace.id)).filter(Trace.org_id == org.id, Trace.created >= now() - timedelta(days=1)).scalar()  # as the quota counts it
    return {"workspace": ws.name, "documents": len(docs), "by_status": {s: sum(d.status == s for d in docs) for s in ("ready", "processing", "queued", "failed")},
            "chunks": sum(d.n_chunks for d in docs if d.status == "ready"), "pages": sum(d.pages for d in docs),
            "by_type": {e: sum(d.ext == e for d in docs) for e in sorted({d.ext for d in docs})},
            "sessions": db.query(ChatSession).filter_by(user_id=ctx.user.id).count(),
            "quota": {"docs": [used[0], org.quotas.get("max_docs")], "storage_mb": [round(used[1] / 1e6, 2), org.quotas.get("max_storage_mb")],
                      "queries_today": [today, org.quotas.get("daily_queries")]},
            "recent_documents": [_doc_out(d) for d in sorted(docs, key=lambda d: d.created, reverse=True)[:5]],
            "recent_queries": [t.dict("spans", "config", "answer") for t in _trace_scope(db, ctx).filter(Trace.kind != "eval").order_by(Trace.created.desc()).limit(6)]}


@r.get("/settings/models")
def model_settings(ctx: Ctx = Depends(require("read"))):
    return {"llm": {"endpoint": urlparse(settings.llm_base_url).netloc, "model": settings.llm_model, **providers.health()},
            "embedding": settings.embed_model, "sparse": settings.sparse_model, "reranker": settings.rerank_model,
            "vision": settings.vision_model or None, "vector_store": "Qdrant server" if settings.qdrant_url else "embedded Qdrant (on disk)",
            "database": settings.db_url.split(":")[0], "encryption_at_rest": bool(settings.storage_encryption_key),
            "defaults": DEFAULT_RETRIEVAL, "supported_types": sorted(parsing.SUPPORTED)}


# ------------------------------------------------------------------ admin
class UserIn(BaseModel):
    email: str
    name: str = ""
    password: str
    role: str = "viewer"
    department: str = "general"


class UserPatch(BaseModel):
    role: str | None = None
    department: str | None = None
    active: bool | None = None
    name: str | None = None
    password: str | None = None  # admin reset; ends that user's sessions


def _user_out(u: User) -> dict:
    return u.dict("pw_hash")


@r.get("/admin/users")
def users(q: str = "", limit: int = 0, offset: int = 0, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """Accounts of the organization, oldest first. `q` filters by email or name; `limit` pages the result (0 = everything)."""
    qs = db.query(User).filter_by(org_id=ctx.user.org_id)
    if q.strip():
        qs = qs.filter(or_(User.email.ilike(_like(q), escape="\\"), User.name.ilike(_like(q), escape="\\")))
    qs = qs.order_by(User.id)
    if limit > 0:
        qs = qs.offset(max(offset, 0)).limit(min(limit, 1000))
    return [_user_out(u) for u in qs]


@r.post("/admin/users")
def create_user(body: UserIn, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    if len(body.email) > 254 or not EMAIL.match(body.email) or body.role not in ROLE_SCOPES:
        raise HTTPException(422, "Invalid email or role")
    _check_password(body.password)
    if db.query(User).filter_by(email=body.email.lower()).first():
        raise HTTPException(409, "An account with this email already exists")
    u = User(org_id=ctx.user.org_id, email=body.email.lower(), name=body.name or body.email.split("@")[0], pw_hash=hash_pw(body.password),
             role=body.role, department=body.department.strip().lower() or "general")
    db.add(u)
    db.commit()
    audit(db, ctx, "user.create", u.email, request, role=u.role, department=u.department)
    return _user_out(u)


@r.patch("/admin/users/{uid}")
def update_user(uid: int, body: UserPatch, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if not u or u.org_id != ctx.user.org_id:
        raise HTTPException(404, "User not found")
    if body.role is not None and body.role not in ROLE_SCOPES:
        raise HTTPException(422, "Invalid role")
    demoting = (body.role not in (None, "admin") or body.active is False) and u.role == "admin"
    if demoting and db.query(User).filter_by(org_id=u.org_id, role="admin", active=True).count() <= 1:
        raise HTTPException(409, "The organization must keep at least one active admin")
    changes = body.model_dump(exclude_none=True)
    if "password" in changes:
        _set_password(db, u, changes.pop("password"))
        changes["password_reset"] = True
    for k, v in changes.items():
        if k != "password_reset":
            setattr(u, k, v.strip().lower() if k == "department" else v)
    db.commit()
    if body.active is False:  # switched off: nothing issued to the person works again, also not after the account is switched back on
        from . import identity
        identity.deprovision(db, u, request, "admin")
    audit(db, ctx, "user.update", u.email, request, **changes)
    return _user_out(u)


@r.get("/admin/audit")
def audit_log(limit: int = 100, action: str = "", ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    q = db.query(AuditLog).filter_by(org_id=ctx.user.org_id)
    if action:
        q = q.filter(AuditLog.action.like(f"{action}%"))
    names = {u.id: u.email for u in db.query(User).filter_by(org_id=ctx.user.org_id)}
    return [{**a.dict(), "user": names.get(a.user_id, "-")} for a in q.order_by(AuditLog.id.desc()).limit(max(1, min(limit, 500)))]


@r.get("/admin/export")
def export_org(request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    """Everything the organization put in, as one ZIP: the original files, and JSON for workspaces, documents with their
    permissions, accounts (no passwords or keys), conversations and evaluation sets. For moving out or keeping a copy.
    An API key exports what its owner may read; a signed-in admin exports all of it."""
    import tempfile
    import zipfile
    org = ctx.user.org_id
    spaces = [w for w in db.query(Workspace).filter_by(org_id=org).order_by(Workspace.id) if rag.ws_open(ctx, w)]
    open_ids = {w.id for w in spaces}
    # shortcut: built in one request into a temporary file; move to a background job past a few GB of originals
    tmp = tempfile.TemporaryFile()
    dump = lambda rows: json.dumps(rows, default=str, indent=1, ensure_ascii=False)  # noqa: E731
    missing = []
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        docs = [d for d in db.query(Document).filter(Document.org_id == org, Document.workspace_id.in_(open_ids), Document.status != "superseded").order_by(Document.id) if rag.can_read(ctx, d)]
        rows = []
        for d in docs:
            name = f"files/{d.workspace_id}/{d.id}-" + re.sub(r"[^\w.\- ]", "_", d.filename)
            try:
                z.writestr(name, ingest.load_file(d))
            except Exception:  # a file lost from storage must not cost the rest of the export; the manifest says so
                missing.append(d.id)
                name = None
            rows.append({**d.dict("path"), "file": name})
        sessions = db.query(ChatSession).filter(ChatSession.org_id == org, ChatSession.workspace_id.in_(open_ids)).order_by(ChatSession.created).all()
        if ctx.principals is not None:  # a key is not its admin: other people's conversations stay out
            sessions = [x for x in sessions if x.user_id == ctx.user.id]
        z.writestr("documents.json", dump(rows))
        z.writestr("workspaces.json", dump([w.dict() for w in spaces]))
        z.writestr("accounts.json", dump([_user_out(u) for u in db.query(User).filter_by(org_id=org).order_by(User.id)]))
        z.writestr("conversations.json", dump([{**x.dict(), "messages": [m.dict("session_id") for m in db.query(Message).filter_by(session_id=x.id).order_by(Message.id)]} for x in sessions]))
        z.writestr("evaluation_sets.json", dump([x.dict() for x in db.query(EvalDataset).filter(EvalDataset.org_id == org, EvalDataset.workspace_id.in_(open_ids)).order_by(EvalDataset.id)]))
        z.writestr("manifest.json", dump({"organization": db.get(Org, org).name, "exported": now(), "by": ctx.user.email, "documents": len(rows), "files_missing": missing,
                                          "conversations": len(sessions), "not_included": "search index (rebuilt by re-indexing), password hashes, API keys, sign-on and connector secrets, audit log (GET /admin/audit)"}))
    audit(db, ctx, "org.export", "", request, documents=len(rows), conversations=len(sessions), bytes=tmp.tell())
    tmp.seek(0)

    def body():
        with tmp:
            while chunk := tmp.read(1 << 20):
                yield chunk
    return StreamingResponse(body(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="export-{now():%Y%m%d-%H%M}.zip"', "X-Content-Type-Options": "nosniff"})


class OrgPatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=200)
    retention_days: int | None = Field(None, ge=0, le=3650)
    quotas: dict[str, int] | None = None


@r.get("/admin/org")
def org(ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    return {**{k: v for k, v in db.get(Org, ctx.user.org_id).dict().items() if k != "identity"}, "quotas_editable": not settings.allow_registration}


@r.patch("/admin/org")
def update_org(body: OrgPatch, request: Request, ctx: Ctx = Depends(require("admin")), db: Session = Depends(get_db)):
    o = db.get(Org, ctx.user.org_id)
    if body.name:
        o.name = body.name
    if body.retention_days is not None:
        o.retention_days = body.retention_days
    if body.quotas and body.quotas != {k: o.quotas.get(k) for k in body.quotas}:
        if settings.allow_registration:  # anyone can sign up and become an org admin there: limits are then the operator's to set
            raise HTTPException(403, "Quotas are set by the platform operator while open sign-up is enabled")
        if set(body.quotas) - {"max_docs", "max_storage_mb", "daily_queries"} or any(v < 0 for v in body.quotas.values()):
            raise HTTPException(422, "Invalid quota")
        o.quotas = {**o.quotas, **body.quotas}
    db.commit()
    audit(db, ctx, "org.update", o.name, request, **body.model_dump(exclude_none=True))
    return {**o.dict(), "quotas_editable": not settings.allow_registration}


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = ["read", "query"]


@r.get("/apikeys")
def api_keys(ctx: Ctx = Depends(require("read")), db: Session = Depends(get_db)):
    q = db.query(ApiKey).filter_by(org_id=ctx.user.org_id, revoked=False)
    if "admin" not in ctx.scopes:
        q = q.filter_by(user_id=ctx.user.id)
    return [k.dict("key_hash") for k in q.order_by(ApiKey.id.desc())]


@r.post("/apikeys")
def create_api_key(body: KeyIn, request: Request, ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    if ctx.via != "session":
        raise HTTPException(403, "API keys can only be created from a signed-in session")
    scopes = set(body.scopes)
    if not scopes or scopes - ctx.scopes:  # a key can never carry more than its creator holds
        raise HTTPException(403, f"You can only grant: {', '.join(sorted(ctx.scopes))}")
    raw, prefix, digest = new_api_key()
    k = ApiKey(org_id=ctx.user.org_id, user_id=ctx.user.id, name=body.name, prefix=prefix, key_hash=digest, scopes=sorted(scopes))
    db.add(k)
    db.commit()
    audit(db, ctx, "apikey.create", body.name, request, scopes=sorted(scopes))
    return {**k.dict("key_hash"), "key": raw}  # shown once; only the SHA-256 is stored


@r.delete("/apikeys/{kid}")
def revoke_api_key(kid: int, request: Request, ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    if ctx.via != "session":
        raise HTTPException(403, "API keys can only be revoked from a signed-in session")
    k = db.get(ApiKey, kid)
    if not k or k.org_id != ctx.user.org_id or (k.user_id != ctx.user.id and "admin" not in ctx.scopes):
        raise HTTPException(404, "Key not found")
    k.revoked = True
    db.commit()
    audit(db, ctx, "apikey.revoke", k.name, request)
    return {"ok": True}
