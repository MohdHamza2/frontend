"""SCIM 2.0 (RFC 7643, RFC 7644): a directory creates, changes and removes this organization's accounts and groups.

The directory signs in with the organization's provisioning token (Admin > Identity). Accounts it creates have no
usable password: people sign in through the organization's sign-on provider. Deactivating or deleting a person ends
their sessions and API keys at once. Groups it pushes are kept on the accounts; what a group grants is the
organization's mapping (app/identity.py).

Supported: Users and Groups with create, read, replace, PATCH, delete and search; filters of the form
`attribute eq "value"`; paging; `attributes` and `excludedAttributes` (whole attributes, not sub-attributes).
Not supported: bulk, sorting, ETags, password change, other filter operators.

A userName is the person's email address (what Entra ID and Okta send by default); anything else is refused.
`active` is required when a person is created or replaced, so that an account is never switched on by omission.
"""
import hashlib
import re
import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse, Response
from sqlalchemy import false, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import identity, vectorstore
from .config import settings
from .db import Document, Group, Org, User, Workspace, get_db, now
from .security import audit, rate_limit

router = APIRouter(prefix="/scim/v2", tags=["scim"])
CORE = "urn:ietf:params:scim:schemas:core:2.0:"
USER, GROUP, ENTERPRISE = CORE + "User", CORE + "Group", "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"
API = "urn:ietf:params:scim:api:messages:2.0:"
MEDIA = "application/scim+json"
# the attribute cannot contain a bare space: with one, a long run of spaces could be split three ways and the match took hours
FILTER = re.compile(r'^\s*([\w.:]+(?:\[[^\]]*\])?(?:\.\w+)?)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.I)
MAX_USERS, MAX_OPERATIONS, MAX_MEMBERS = 50_000, 100, 1000  # per organization, per PATCH, per member list
NO_PASSWORD = "!"  # not a hash: no password verifies against it. Also marks an account as the directory's own
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ScimError(Exception):
    def __init__(self, status: int, detail: str, kind: str = ""):
        self.status, self.detail, self.kind = status, detail, kind


def on_error(request: Request, e: ScimError) -> JSONResponse:
    return JSONResponse({"schemas": [API + "Error"], "status": str(e.status), "detail": e.detail, **({"scimType": e.kind} if e.kind else {})}, e.status, media_type=MEDIA)


def org_of(request: Request, db: Session = Depends(get_db)) -> Org:
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    m = identity.SCIM_TOKEN.match(token)
    org = db.get(Org, int(m.group(1))) if m else None
    want = (org.identity or {}).get("scim_token") if org else None
    if not want or not secrets.compare_digest(want, hashlib.sha256(token.encode()).hexdigest()):
        raise ScimError(401, "The provisioning token is missing or not valid")
    rate_limit(f"scim:{org.id}", 1200)
    return org


def _base() -> str:
    return settings.public_url.rstrip("/") + "/api/v1/scim/v2"


def _json(body: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status, media_type=MEDIA, headers={"Location": body["meta"]["location"]} if status == 201 else None)


def _meta(kind: str, row) -> dict:
    t = row.created.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"resourceType": kind, "created": t, "lastModified": t, "location": f"{_base()}/{kind}s/{row.id}"}


def _users(db: Session, org: Org):
    return db.query(User).filter(User.org_id == org.id, User.deprovisioned.is_(None))


def _num(v) -> int | None:
    """An id from the address or the body. str.isdigit also accepts digits int() or the database cannot take."""
    return int(v) if re.fullmatch(r"[0-9]{1,9}", str(v)) else None


def _user_out(db: Session, u: User, ids: dict | None = None) -> dict:
    groups = ids if ids is not None else {g.name: g.id for g in db.query(Group).filter_by(org_id=u.org_id)} if u.groups else {}
    return {"schemas": [USER, ENTERPRISE] if u.department else [USER], "id": str(u.id), **({"externalId": u.external_id} if u.external_id else {}), "userName": u.email, **({"displayName": u.name} if u.name else {}), "emails": [{"value": u.email, "primary": True, "type": "work"}], "active": u.active,
            "groups": [{"value": str(groups[g]), "display": g, "$ref": f"{_base()}/Groups/{groups[g]}"} for g in (u.groups or []) if g in groups],
            **({ENTERPRISE: {"department": u.department}} if u.department else {}), "meta": _meta("User", u)}


def _members(db: Session, g: Group) -> list[User]:
    # shortcut: reads the organization's accounts; a membership table is the step up past a few thousand people
    return [u for u in _users(db, db.get(Org, g.org_id)).order_by(User.id) if g.name in (u.groups or [])]


def _group_out(db: Session, g: Group, members: bool = True, by: dict | None = None) -> dict:
    out = {"schemas": [GROUP], "id": str(g.id), **({"externalId": g.external_id} if g.external_id else {}), "displayName": g.name, "meta": _meta("Group", g)}
    if members:
        out["members"] = [{"value": str(u.id), "display": u.email, "type": "User", "$ref": f"{_base()}/Users/{u.id}"} for u in (by.get(g.name, []) if by is not None else _members(db, g))]
    return out


def _names(spec) -> set[str]:
    """Attribute names of a request, as top-level names: `name.givenName` -> name, `urn:...:core:2.0:User:userName` -> username."""
    out = set()
    for a in spec if isinstance(spec, list) else str(spec or "").split(","):
        a = str(a).strip().lower()
        for core in (USER.lower() + ":", GROUP.lower() + ":"):
            a = a.removeprefix(core)
        if a:
            out.add(a if a.startswith("urn:") else a.split(".")[0])
    return out


def _project(doc: dict, attributes, excluded) -> dict:
    """RFC 7644 3.9: `attributes` returns only those (with id and schemas); `excludedAttributes` leaves those out."""
    want, drop = _names(attributes), _names(excluded)
    if not want and not drop:
        return doc
    keep = lambda name, parent="": (name in want or parent in want) if want else (name not in drop and parent not in drop)  # noqa: E731
    out = {}
    for k, v in doc.items():
        if k in ("schemas", "id"):
            out[k] = v
        elif k.startswith("urn:") and isinstance(v, dict):  # an extension: its attributes are named urn:...:User:department
            inner = {a: b for a, b in v.items() if keep(f"{k.lower()}:{a.lower()}", k.lower())}
            if inner:
                out[k] = inner
        elif keep(k.lower()):
            out[k] = v
    return out


def _page(items, start: int, count: int, out=None) -> dict:
    """One page of a list, or of a query: then the page is cut in the database and only its rows are turned into documents."""
    start, count = max(1, start), max(0, min(count, 200))
    if out is None:
        total, rows = len(items), items[start - 1:start - 1 + count]
    else:
        total, rows = items.order_by(None).count(), out(items.offset(start - 1).limit(count).all() if count else [])
    return {"schemas": [API + "ListResponse"], "totalResults": total, "startIndex": start, "itemsPerPage": len(rows), "Resources": rows}


def _filter(expr: str, allowed: dict) -> tuple[str, str] | None:
    """`attribute eq "value"` -> (column, value). Anything else is refused rather than ignored: an ignored filter would return everybody."""
    if not expr:
        return None
    m = FILTER.match(expr) if len(expr) <= 500 else None
    key = m.group(1).strip().lower() if m else ""
    if key not in allowed:
        raise ScimError(400, 'Only filters of the form attribute eq "value" are supported, on ' + ", ".join(sorted(allowed)), "invalidFilter")
    return allowed[key], m.group(2).replace('\\"', '"')


def _truth(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() == "true"  # some directories send "False" as text


def _email(v) -> str:
    v = str(v or "").strip()
    if len(v) > 254 or not EMAIL.match(v) or not v.isascii():  # the length first: the pattern is quadratic on a crafted megabyte
        raise ScimError(400, "userName must be an email address", "invalidValue")
    return v.lower()


def _set_active(db: Session, u: User, active: bool, request: Request):
    if active == u.active:
        return
    if not active:
        if identity.last_admin(db, u):
            raise ScimError(409, "This is the organization's last active admin; make another person admin first")
        identity.deprovision(db, u, request, "scim")
    else:
        u.active = True


def _apply(db: Session, u: User, data: dict, request: Request):
    """Set the attributes present in data (keys lower-cased, already flattened by the caller)."""
    name = data.get("displayname") or data.get("name.formatted") or " ".join(x for x in (data.get("name.givenname"), data.get("name.familyname")) if x)
    if name:
        u.name = str(name)[:200]
    elif "displayname" in data:  # removed, or replaced by nothing
        u.name = ""
    if "username" in data:
        new = _email(data["username"])
        # An account with a password of its own that never signed in through a provider is found by its address at its first
        # sign-in there. Moved to another address, it would belong to whoever holds that address at the provider.
        if new != u.email and not u.sso_subject and u.pw_hash != NO_PASSWORD:
            raise ScimError(400, "This account was not created by the directory and has not signed in through it yet: its userName cannot be changed here", "mutability")
        u.email = new
    if "externalid" in data:
        u.external_id = str(data["externalid"] or "")[:200]
    if "department" in data:
        u.department = str(data["department"] or "").strip().lower()[:100]
    if "active" in data:
        _set_active(db, u, _truth(data["active"]), request)


def _ops(body: dict) -> list:
    ops = body.get("Operations") or []
    if not isinstance(ops, list) or len(ops) > MAX_OPERATIONS or not all(isinstance(o, dict) for o in ops):
        raise ScimError(400, f"Operations is a list of at most {MAX_OPERATIONS} changes", "invalidValue")
    return ops


def _flat(body: dict) -> dict:
    """A SCIM user document as the flat keys _apply understands."""
    low = {k.lower(): v for k, v in body.items()}
    out = {k: low[k] for k in ("username", "displayname", "externalid", "active") if k in low}
    for k, v in (low.get("name") or {}).items() if isinstance(low.get("name"), dict) else []:
        out[f"name.{k.lower()}"] = v
    ent = low.get(ENTERPRISE.lower())
    if isinstance(ent, dict) and "department" in {k.lower() for k in ent}:
        out["department"] = next(v for k, v in ent.items() if k.lower() == "department")
    return out


def _path(path: str) -> str:
    """A PATCH path as a flat key: `name.givenName`, `emails[type eq "work"].value`, `urn:...:User:department`."""
    p = path.strip().lower()
    if p.startswith(ENTERPRISE.lower() + ":"):
        return p.rsplit(":", 1)[1]
    if p.startswith(USER.lower() + ":"):
        p = p[len(USER) + 1:]
    return "username" if re.fullmatch(r'emails(\[[^\]]*\])?\.value', p) else p


def _commit(db: Session, what: str):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ScimError(409, f"{what} already exists", "uniqueness")


# ------------------------------------------------------------------ discovery
@router.get("/ServiceProviderConfig")
def service_provider_config():
    no = {"supported": False}
    return JSONResponse({"schemas": [CORE + "ServiceProviderConfig"], "documentationUri": settings.public_url.rstrip("/") + "/docs", "patch": {"supported": True},
                         "bulk": {**no, "maxOperations": 0, "maxPayloadSize": 0}, "filter": {"supported": True, "maxResults": 200}, "changePassword": no, "sort": no, "etag": no,
                         "authenticationSchemes": [{"type": "oauthbearertoken", "name": "Bearer token", "description": "The organization's provisioning token", "primary": True}],
                         "meta": {"resourceType": "ServiceProviderConfig", "location": _base() + "/ServiceProviderConfig"}}, media_type=MEDIA)


def _attr(name: str, kind: str = "string", **kw) -> dict:
    return {"name": name, "type": kind, "multiValued": False, "required": False, "caseExact": False, "mutability": "readWrite", "returned": "default", "uniqueness": "none",
            "description": name, **kw}


SCHEMAS = [
    {"id": USER, "name": "User", "description": "An account", "attributes": [
        _attr("userName", required=True, uniqueness="server", description="The person's email address; what they sign in with"),
        _attr("displayName"), _attr("active", "boolean", required=True), _attr("externalId", caseExact=True),
        _attr("emails", "complex", multiValued=True, mutability="readOnly", subAttributes=[_attr("value", mutability="readOnly"), _attr("type", mutability="readOnly"), _attr("primary", "boolean", mutability="readOnly")]),
        _attr("groups", "complex", multiValued=True, mutability="readOnly", subAttributes=[_attr("value", mutability="readOnly"), _attr("display", mutability="readOnly"),
                                                                                        _attr("$ref", "reference", mutability="readOnly", referenceTypes=["Group"])])]},
    {"id": GROUP, "name": "Group", "description": "A group of accounts", "attributes": [
        _attr("displayName", required=True, uniqueness="server"), _attr("externalId", caseExact=True),
        _attr("members", "complex", multiValued=True, subAttributes=[_attr("value", mutability="immutable"), _attr("display", mutability="readOnly"),
                                                                    _attr("type", mutability="immutable", canonicalValues=["User"]),
                                                                    _attr("$ref", "reference", mutability="immutable", referenceTypes=["User"])])]},
    {"id": ENTERPRISE, "name": "EnterpriseUser", "description": "Enterprise attributes", "attributes": [_attr("department")]},
]
for _s in SCHEMAS:
    _s.update(schemas=[CORE + "Schema"], meta={"resourceType": "Schema", "location": f"/Schemas/{_s['id']}"})
TYPES = [{"schemas": [CORE + "ResourceType"], "id": "User", "name": "User", "endpoint": "/Users", "description": "Accounts", "schema": USER,
          "schemaExtensions": [{"schema": ENTERPRISE, "required": False}], "meta": {"resourceType": "ResourceType", "location": "/ResourceTypes/User"}},
         {"schemas": [CORE + "ResourceType"], "id": "Group", "name": "Group", "endpoint": "/Groups", "description": "Groups", "schema": GROUP,
          "meta": {"resourceType": "ResourceType", "location": "/ResourceTypes/Group"}}]


def _located(doc: dict) -> dict:
    return {**doc, "meta": {**doc["meta"], "location": _base() + doc["meta"]["location"]}}


@router.get("/Schemas")
def schemas():
    return JSONResponse(_page([_located(s) for s in SCHEMAS], 1, 200), media_type=MEDIA)


@router.get("/Schemas/{sid}")
def schema(sid: str):
    found = [s for s in SCHEMAS if s["id"].lower() == sid.lower()]
    if not found:
        raise ScimError(404, "No such schema")
    return JSONResponse(_located(found[0]), media_type=MEDIA)


@router.get("/ResourceTypes")
def resource_types():
    return JSONResponse(_page([_located(t) for t in TYPES], 1, 200), media_type=MEDIA)


@router.get("/ResourceTypes/{tid}")
def resource_type(tid: str):
    found = [t for t in TYPES if t["id"].lower() == tid.lower()]
    if not found:
        raise ScimError(404, "No such resource type")
    return JSONResponse(_located(found[0]), media_type=MEDIA)


# ------------------------------------------------------------------ Users
def _user(db: Session, org: Org, uid: str) -> User:
    u = _users(db, org).filter(User.id == _num(uid)).first() if _num(uid) is not None else None
    if not u:
        raise ScimError(404, "No such user")
    return u


def _find_users(db: Session, org: Org, expr: str, attributes="", excluded=""):
    """-> (query, rows -> documents), for _page."""
    q, f = _users(db, org), _filter(expr, {"username": "email", "externalid": "external_id", "emails.value": "email", 'emails[type eq "work"].value': "email", "id": "id"})
    if f:
        col, value = f
        q = q.filter(getattr(User, col) == (_num(value) if col == "id" else value.lower() if col == "email" else value)) if col != "id" or _num(value) is not None else q.filter(false())

    def out(rows):
        ids = {g.name: g.id for g in db.query(Group).filter_by(org_id=org.id)} if any(u.groups for u in rows) else {}  # once for the page, not once per person
        return [_project(_user_out(db, u, ids), attributes, excluded) for u in rows]
    return q.order_by(User.id), out


def _find_groups(db: Session, org: Org, expr: str, attributes="", excluded=""):
    q, f = db.query(Group).filter_by(org_id=org.id), _filter(expr, {"displayname": "name", "externalid": "external_id"})
    if f:
        q = q.filter(getattr(Group, f[0]) == f[1])
    members = "members" not in _names(excluded) and (not _names(attributes) or "members" in _names(attributes))  # reading them costs a pass over the accounts

    def out(rows):
        by: dict[str, list[User]] = {}
        for u in (_users(db, org).order_by(User.id) if members and rows else []):  # one pass for the page, not one per group
            for name in u.groups or []:
                by.setdefault(name, []).append(u)
        return [_project(_group_out(db, g, members, by), attributes, excluded) for g in rows]
    return q.order_by(Group.id), out


def _search(find, db: Session, org: Org, body: dict) -> JSONResponse:
    """POST .search: the same as the list, with the question in the body."""
    b = {k.lower(): v for k, v in body.items()}
    try:
        start, count = int(b.get("startindex") or 1), int(b.get("count") if b.get("count") is not None else 100)
    except (TypeError, ValueError):
        raise ScimError(400, "startIndex and count are numbers", "invalidValue")
    q, out = find(db, org, str(b.get("filter") or ""), b.get("attributes") or "", b.get("excludedattributes") or "")
    return JSONResponse(_page(q, start, count, out), media_type=MEDIA)


@router.get("/Users")
def list_users(filter: str = "", startIndex: int = 1, count: int = 100, attributes: str = "", excludedAttributes: str = "",  # noqa: A002, N803 (the protocol's names)
               org: Org = Depends(org_of), db: Session = Depends(get_db)):
    q, out = _find_users(db, org, filter, attributes, excludedAttributes)
    return JSONResponse(_page(q, startIndex, count, out), media_type=MEDIA)


@router.post("/Users/.search")
def search_users(body: dict, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    return _search(_find_users, db, org, body)


@router.post("/Groups/.search")
def search_groups(body: dict, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    return _search(_find_groups, db, org, body)


@router.post("/.search")
def search_everything(org: Org = Depends(org_of)):
    raise ScimError(501, "Search one kind of resource: /Users/.search or /Groups/.search")  # ids are per kind, so one mixed list would be ambiguous


@router.post("/Users")
def create_user(body: dict, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    data = _flat(body)
    email = _email(data.get("username"))
    if "active" not in data:
        raise ScimError(400, "active is required: say whether the person can sign in", "invalidValue")
    u = db.query(User).filter_by(email=email).first()
    if u and (u.org_id != org.id or u.deprovisioned is None):  # addresses are unique across the whole deployment
        raise ScimError(409, "An account with this userName already exists", "uniqueness")
    if u:  # the directory removed this person earlier and now sends them again: the same account and its history,
        # but not what it could do: the address may belong to someone else by now, or the person came back to another job
        u.deprovisioned, u.active, u.role, u.department, u.pw_hash = None, True, "viewer", "", NO_PASSWORD
    else:
        if db.query(User).filter_by(org_id=org.id).count() >= MAX_USERS:
            raise ScimError(409, f"An organization can have {MAX_USERS} accounts")
        # no department: only what the whole organization may read, until the directory or an admin says more
        u = User(org_id=org.id, email=email, name=email.split("@")[0], role="viewer", department="", pw_hash=NO_PASSWORD, groups=[])
        db.add(u)
        try:
            db.flush()  # the account exists (with its id and defaults) before anything is applied to it: a directory may create a person switched off
        except IntegrityError:
            db.rollback()
            raise ScimError(409, "An account with this userName already exists", "uniqueness")
    _apply(db, u, data, request)
    _commit(db, "An account with this userName")
    audit(db, None, "scim.user_create", email, request, org_id=org.id)
    return _json(_user_out(db, u), 201)


@router.get("/Users/{uid}")
def get_user(uid: str, attributes: str = "", excludedAttributes: str = "", org: Org = Depends(org_of), db: Session = Depends(get_db)):  # noqa: N803
    return JSONResponse(_project(_user_out(db, _user(db, org, uid)), attributes, excludedAttributes), media_type=MEDIA)


@router.put("/Users/{uid}")
def replace_user(uid: str, body: dict, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    u, data = _user(db, org, uid), _flat(body)
    if not data.get("username") or "active" not in data:
        raise ScimError(400, "A replacement must carry userName and active", "invalidValue")
    _apply(db, u, {"externalid": "", "department": "", "displayname": "", **data}, request)  # what a replacement leaves out goes back to its default
    _commit(db, "An account with this userName")
    audit(db, None, "scim.user_replace", u.email, request, org_id=org.id, active=u.active)
    return _json(_user_out(db, u))


@router.patch("/Users/{uid}")
def patch_user(uid: str, body: dict, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    u, data = _user(db, org, uid), {}
    for op in _ops(body):
        kind, path, value = str(op.get("op", "")).lower(), op.get("path"), op.get("value")
        if kind not in ("add", "replace", "remove"):
            raise ScimError(400, "op must be add, replace or remove", "invalidSyntax")
        if path:
            key = _path(str(path))
            if key in ("name", ENTERPRISE.lower()) and isinstance(value, dict):
                data.update(_flat({key: value}))
            elif key == ENTERPRISE.lower():  # the whole extension removed
                data["department"] = None
            else:
                data[key] = None if kind == "remove" else value
        elif isinstance(value, dict) and kind != "remove":
            data.update(_flat(value))
            data.update({_path(k): v for k, v in value.items() if "." in k or ":" in k})  # some directories put full paths in the value object
        else:
            raise ScimError(400, "The operation needs a path or a value object", "noTarget")
    if data.get("username", "") is None or ("active" in data and data["active"] is None):
        raise ScimError(400, "userName and active cannot be removed", "mutability")
    _apply(db, u, data, request)
    _commit(db, "An account with this userName")
    audit(db, None, "scim.user_patch", u.email, request, org_id=org.id, changed=sorted(data), active=u.active)
    return _json(_user_out(db, u))


@router.delete("/Users/{uid}")
def delete_user(uid: str, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    """The account is switched off and hidden from the directory; its documents and its audit trail stay."""
    u = _user(db, org, uid)
    if identity.last_admin(db, u):
        raise ScimError(409, "This is the organization's last active admin; make another person admin first")
    identity.deprovision(db, u, request, "scim")  # also when an admin had switched the account off before: what was issued to it stays dead
    u.deprovisioned, u.groups = now(), []
    db.commit()
    audit(db, None, "scim.user_delete", u.email, request, org_id=org.id)
    return Response(status_code=204)


# ------------------------------------------------------------------ Groups
def _group(db: Session, org: Org, gid: str) -> Group:
    g = db.query(Group).filter_by(org_id=org.id, id=_num(gid)).first() if _num(gid) is not None else None
    if not g:
        raise ScimError(404, "No such group")
    return g


def _ids(value) -> set[int]:
    out, value = set(), value if isinstance(value, list) else [value]
    if len(value) > MAX_MEMBERS:
        raise ScimError(400, f"At most {MAX_MEMBERS} members in one request; send the rest in further requests", "invalidValue")
    for m in value:
        v = _num(m.get("value", "") if isinstance(m, dict) else m)
        if v is None:
            raise ScimError(400, "A member is given by the id of a user", "invalidValue")
        out.add(v)
    return out


def _set_members(db: Session, org: Org, g: Group, add: set[int] = frozenset(), remove: set[int] = frozenset(), exactly: set[int] | None = None, request: Request | None = None):
    """Change who is in the group. Each person whose membership changes gets role and department worked out again."""
    current = {u.id: u for u in _members(db, g)}
    want = exactly if exactly is not None else (set(current) | add) - remove
    known = {u.id: u for u in _users(db, org).filter(User.id.in_(want | set(current)))} if want | set(current) else {}
    if want - set(known):
        raise ScimError(400, "A member is not a user of this organization", "invalidValue")  # also for ids of other organizations: they do not exist here
    for uid in want ^ set(current):
        u = known[uid]
        identity.apply_groups(db, u, [x for x in (u.groups or []) if x != g.name] + ([g.name] if uid in want else []), request, "scim")


def _group_name(body: dict) -> str:
    name = str(next((v for k, v in body.items() if k.lower() == "displayname"), "") or "").strip()
    if not name or len(name) > 200:
        raise ScimError(400, "displayName is required", "invalidValue")
    return name


def _free(db: Session, org: Org, name: str, but: int = 0):
    """What a group gives goes by its name without regard to case, so "Finance" and "finance" cannot be two groups."""
    if db.query(Group.id).filter(Group.org_id == org.id, func.lower(Group.name) == name.lower(), Group.id != but).first():
        raise ScimError(409, "A group with this displayName already exists", "uniqueness")


@router.get("/Groups")
def list_groups(filter: str = "", startIndex: int = 1, count: int = 100, attributes: str = "", excludedAttributes: str = "",  # noqa: A002, N803
                org: Org = Depends(org_of), db: Session = Depends(get_db)):
    q, out = _find_groups(db, org, filter, attributes, excludedAttributes)
    return JSONResponse(_page(q, startIndex, count, out), media_type=MEDIA)


@router.post("/Groups")
def create_group(body: dict, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    if db.query(Group).filter_by(org_id=org.id).count() >= 2000:
        raise ScimError(409, "An organization can have 2000 groups")
    _free(db, org, _group_name(body))
    g = Group(org_id=org.id, name=_group_name(body), external_id=str(next((v for k, v in body.items() if k.lower() == "externalid"), "") or "")[:200])
    db.add(g)
    _commit(db, "A group with this displayName")
    try:
        _set_members(db, org, g, exactly=_ids(body.get("members") or []), request=request)
    except ScimError:
        db.delete(g)
        db.commit()
        raise
    audit(db, None, "scim.group_create", g.name, request, org_id=org.id)
    return _json(_group_out(db, g), 201)


@router.get("/Groups/{gid}")
def get_group(gid: str, attributes: str = "", excludedAttributes: str = "", org: Org = Depends(org_of), db: Session = Depends(get_db)):  # noqa: N803
    return JSONResponse(_project(_group_out(db, _group(db, org, gid)), attributes, excludedAttributes), media_type=MEDIA)


@router.put("/Groups/{gid}")
def replace_group(gid: str, body: dict, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    g = _group(db, org, gid)
    ids = _ids(body.get("members") or [])
    _move(db, org, g, _group_name(body), request)
    g.external_id = str(next((v for k, v in body.items() if k.lower() == "externalid"), "") or "")[:200]
    db.commit()
    _set_members(db, org, g, exactly=ids, request=request)
    audit(db, None, "scim.group_replace", g.name, request, org_id=org.id, members=len(ids))
    return _json(_group_out(db, g))


@router.patch("/Groups/{gid}")
def patch_group(gid: str, body: dict, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    g = _group(db, org, gid)
    for op in _ops(body):
        kind, path, value = str(op.get("op", "")).lower(), str(op.get("path") or ""), op.get("value")
        low = path.lower()
        one = re.fullmatch(r'members\[value eq "(\d+)"\]', low)
        if kind not in ("add", "replace", "remove"):
            raise ScimError(400, "op must be add, replace or remove", "invalidSyntax")
        if one and kind == "remove":
            _set_members(db, org, g, remove={int(one.group(1))}, request=request)
        elif low == "members":
            if kind == "add":
                _set_members(db, org, g, add=_ids(value or []), request=request)
            elif kind == "remove":  # with a value: those members; without: everybody
                _set_members(db, org, g, request=request, **({"remove": _ids(value)} if value else {"exactly": set()}))
            else:
                _set_members(db, org, g, exactly=_ids(value or []), request=request)
        elif low == "displayname" and kind == "remove":
            raise ScimError(400, "A group keeps its displayName", "mutability")
        elif low == "displayname":
            _move(db, org, g, _group_name({"displayName": value}), request)
        elif low == "externalid":
            g.external_id = "" if kind == "remove" else str(value or "")[:200]
            db.commit()
        elif not path and isinstance(value, dict) and kind != "remove":
            keys = {k.lower(): v for k, v in value.items()}
            if "displayname" in keys:
                _move(db, org, g, _group_name(value), request)
            if "externalid" in keys:
                g.external_id = str(keys["externalid"] or "")[:200]
                db.commit()
            if "members" in keys:
                _set_members(db, org, g, request=request, **({"add": _ids(keys["members"] or [])} if kind == "add" else {"exactly": _ids(keys["members"] or [])}))
        else:
            raise ScimError(400, f"Cannot {kind} {path or 'that'} on a group", "invalidPath")
    audit(db, None, "scim.group_patch", g.name, request, org_id=org.id)
    return _json(_group_out(db, g))


@router.delete("/Groups/{gid}")
def delete_group(gid: str, request: Request, org: Org = Depends(org_of), db: Session = Depends(get_db)):
    g = _group(db, org, gid)
    _set_members(db, org, g, exactly=set(), request=request)  # whatever the group granted goes with it
    name = g.name
    db.delete(g)
    db.commit()
    _regroup_documents(db, org, name, None)
    audit(db, None, "scim.group_delete", name, request, org_id=org.id)
    return Response(status_code=204)


@router.api_route("/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def nothing_here(rest: str, org: Org = Depends(org_of)):
    # in the protocol's error format, like every other answer under this address
    if rest.split("/")[0] in ("ServiceProviderConfig", "Schemas", "ResourceTypes", "Users", "Groups"):
        raise ScimError(405, "That method is not available here")
    raise ScimError(404, "No such SCIM endpoint")


async def on_invalid(request: Request, e: Exception) -> JSONResponse:
    """A body that is not the JSON object the protocol asks for (registered in main.py for every route; other routes keep FastAPI's answer)."""
    if request.url.path.startswith("/api/v1/scim/"):
        return on_error(request, ScimError(400, "The request body is not a valid SCIM document", "invalidSyntax"))
    return await request_validation_exception_handler(request, e)


def _regroup_documents(db: Session, org: Org, old: str, new: str | None):
    """Documents whose readers are the group follow its new name. A removed group's name is taken off them (the owner and
    admins still read them), so a group created later under that name does not inherit what the old one could read."""
    was, to = f"group:{old.strip().lower()}", f"group:{new.strip().lower()}" if new else None
    if was == to:
        return
    # shortcut: reads every document row of the organization to find the few that name the group; a (principal -> document) table when organizations hold millions
    for d in db.query(Document).filter(Document.org_id == org.id):
        if was in (d.acl or []):
            d.acl = list(dict.fromkeys(x if x != was else to for x in d.acl if x != was or to))
            db.commit()
            vectorstore.set_acl(d.id, d.acl)
    for w in db.query(Workspace).filter_by(org_id=org.id):
        if was in (w.members or []):
            # an emptied list would open the workspace to everybody, so a list that loses its last entry keeps one nobody matches
            w.members = list(dict.fromkeys(x if x != was else to for x in w.members if x != was or to)) or ["nobody"]
            db.commit()


def _move(db: Session, org: Org, g: Group, name: str, request: Request | None):
    """Rename a group: its members carry the new name, and what the old and new names grant is worked out again."""
    if name == g.name:
        return
    _free(db, org, name, g.id)
    old, members = g.name, _members(db, g)
    g.name = name
    _commit(db, "A group with this displayName")
    for u in members:
        identity.apply_groups(db, u, [name if x == old else x for x in (u.groups or [])], request, "scim")
    _regroup_documents(db, org, old, name)
