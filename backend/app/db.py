"""SQLAlchemy models. SQLite by default, PostgreSQL via DATABASE_URL."""
import uuid
from datetime import datetime, timezone

import threading
from contextlib import contextmanager

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import settings


def now() -> datetime:
    return datetime.now(timezone.utc)


def uid() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    def dict(self, *skip: str) -> dict:
        return {c.name: getattr(self, c.name) for c in self.__table__.columns if c.name not in skip}


def pk():
    return mapped_column(Integer, primary_key=True)


def ts():
    return mapped_column(DateTime(timezone=True), default=now)


def org_fk():
    return mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"), index=True)


class Org(Base):
    __tablename__ = "orgs"
    id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(String(200))
    quotas: Mapped[dict] = mapped_column(JSON, default=lambda: {"max_docs": 500, "max_storage_mb": 2048, "daily_queries": 2000})
    retention_days: Mapped[int] = mapped_column(Integer, default=0)  # 0 = keep forever
    identity: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # group_roles, group_departments, scim_token (a hash); see app/identity.py
    created: Mapped[datetime] = ts()


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    pw_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20), default="viewer")  # admin | editor | viewer
    department: Mapped[str] = mapped_column(String(100), default="general")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # bumped on password change: older sessions stop working
    groups: Mapped[list | None] = mapped_column(JSON, nullable=True)  # names, from the sign-on provider's claim or from SCIM
    external_id: Mapped[str] = mapped_column(String(200), default="", server_default="")  # the directory's id for the person (SCIM externalId)
    deprovisioned: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # removed by the directory: hidden from it, kept here for the audit trail
    sso_subject: Mapped[str] = mapped_column(String(400), default="", server_default="")  # "issuer subject" of the identity this account signs in with (app/sso.py)
    created: Mapped[datetime] = ts()


class IdentityProvider(Base):
    """A sign-on provider of one organization: OpenID Connect or SAML 2.0 (app/sso.py, app/identity.py)."""
    __tablename__ = "identity_providers"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    kind: Mapped[str] = mapped_column(String(10))  # oidc | saml
    label: Mapped[str] = mapped_column(String(100))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    secret: Mapped[str] = mapped_column(Text, default="")  # the OIDC client secret, encrypted like connector credentials
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created: Mapped[datetime] = ts()


class Webhook(Base):
    """An address of the organization's own that is told about events (app/webhooks.py)."""
    __tablename__ = "webhooks"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    url: Mapped[str] = mapped_column(String(1000))
    events: Mapped[list] = mapped_column(JSON, default=list)
    description: Mapped[str] = mapped_column(String(200), default="", server_default="")
    secret: Mapped[str] = mapped_column(Text)  # the signing secret, encrypted like connector credentials: it must be read back to sign
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_delivery: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created: Mapped[datetime] = ts()


class WebhookDelivery(Base):
    """One event for one endpoint: the outbox row, and afterwards the record of how the delivery went."""
    __tablename__ = "webhook_deliveries"
    __table_args__ = (Index("ix_webhook_deliveries_due", "status", "next_try"), {"sqlite_autoincrement": True})
    id: Mapped[int] = pk()
    webhook_id: Mapped[int] = mapped_column(ForeignKey("webhooks.id", ondelete="CASCADE"), index=True)
    org_id: Mapped[int] = org_fk()
    event: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | delivered | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_try: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    response_code: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created: Mapped[datetime] = ts()


class Group(Base):
    """A group pushed by SCIM. Membership is the group's name in User.groups."""
    __tablename__ = "groups"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_groups_org_name"), {"sqlite_autoincrement": True})  # a directory keeps the id: never reused
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    name: Mapped[str] = mapped_column(String(200))
    external_id: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created: Mapped[datetime] = ts()


class RevokedToken(Base):
    """Signed-out sessions. Rows are only needed until the token would have expired anyway."""
    __tablename__ = "revoked_tokens"
    jti: Mapped[str] = mapped_column(String(32), primary_key=True)
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    name: Mapped[str] = mapped_column(String(200))
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    # who may open it, as the principals documents use (user:7, dept:finance, group:legal); empty = everyone in the organization
    members: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    created: Mapped[datetime] = ts()


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(400))
    ext: Mapped[str] = mapped_column(String(12))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|processing|ready|failed|superseded
    error: Mapped[str] = mapped_column(Text, default="")
    pages: Mapped[int] = mapped_column(Integer, default=0)
    n_chunks: Mapped[int] = mapped_column(Integer, default=0)
    acl: Mapped[list] = mapped_column(JSON, default=lambda: ["org"])  # principals allowed to read
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    path: Mapped[str] = mapped_column(String(600), default="")
    uploaded_by: Mapped[int] = mapped_column(Integer, default=0)
    # set for a document a connector brought in: which one, the item's id at the source, and the revision that was fetched
    connector_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    external_id: Mapped[str] = mapped_column(String(600), default="", server_default="")
    external_rev: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created: Mapped[datetime] = ts()
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class Connector(Base):
    """A source outside the platform that a workspace is kept in step with (app/connectors.py)."""
    __tablename__ = "connectors"
    __table_args__ = {"sqlite_autoincrement": True}  # an id is never given out twice: documents still tagged with a deleted connector cannot fall to a new one
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(200))
    config: Mapped[dict] = mapped_column(JSON, default=dict)  # nothing secret
    secret: Mapped[str] = mapped_column(Text, default="")  # passwords and tokens, encrypted
    acl: Mapped[list] = mapped_column(JSON, default=lambda: ["org"])  # who reads its documents when the source says nothing
    interval_minutes: Mapped[int] = mapped_column(Integer, default=0)  # 0 = only when asked
    status: Mapped[str] = mapped_column(String(20), default="idle")  # idle | syncing | error
    error: Mapped[str] = mapped_column(Text, default="")
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    last_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # the claim of the process syncing it
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[datetime] = ts()


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer)
    page: Mapped[int] = mapped_column(Integer, default=0)
    section: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(12), default="text")  # text|table|code|image|parent
    text: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    suspicious: Mapped[bool] = mapped_column(Boolean, default=False)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    doc_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="ingest")  # ingest | graph
    # indexed: workers look for open jobs every second or two, and finished jobs are kept, so the table is mostly history
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)  # queued|running|done|failed
    stage: Mapped[str] = mapped_column(String(200), default="Queued")
    progress: Mapped[float] = mapped_column(Float, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    locked_by: Mapped[str] = mapped_column(String(80), default="", server_default="")  # the worker running it
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # its lease, renewed while it works
    traceparent: Mapped[str] = mapped_column(String(64), default="", server_default="")  # trace of the request that queued it
    created: Mapped[datetime] = ts()
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[int] = org_fk()
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    workspace_id: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200), default="New chat")
    mode: Mapped[str] = mapped_column(String(20), default="chat")
    created: Mapped[datetime] = ts()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = pk()
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(12))
    content: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created: Mapped[datetime] = ts()


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    user_id: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(12))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scopes: Mapped[list] = mapped_column(JSON, default=lambda: ["read", "query"])
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    last_used: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created: Mapped[datetime] = ts()


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer, default=0)
    action: Mapped[str] = mapped_column(String(60), index=True)
    target: Mapped[str] = mapped_column(String(300), default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")
    created: Mapped[datetime] = ts()


class Trace(Base):
    """One row per chat / search / research / compare / eval request: the observability backbone."""
    __tablename__ = "traces"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer, default=0)
    workspace_id: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    query: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    spans: Mapped[list] = mapped_column(JSON, default=list)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="ok")
    error: Mapped[str] = mapped_column(Text, default="")
    abstained: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence: Mapped[float] = mapped_column(Float, default=0)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class Feedback(Base):
    __tablename__ = "feedback"
    id: Mapped[int] = pk()
    trace_id: Mapped[str] = mapped_column(String(32), index=True)
    org_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    rating: Mapped[int] = mapped_column(Integer)  # +1 / -1
    comment: Mapped[str] = mapped_column(Text, default="")
    created: Mapped[datetime] = ts()


class HealthReport(Base):
    """A knowledge health report of one workspace (app/health.py). The last 20 per workspace are kept."""
    __tablename__ = "health_reports"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="running")  # running|done|failed
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created: Mapped[datetime] = ts()


class Grid(Base):
    """The same questions asked of each of a set of documents (app/grids.py). Private to the person who made it."""
    __tablename__ = "grids"
    __table_args__ = {"sqlite_autoincrement": True}  # an id is never given out twice: a grid deleted while it is filled in must not be mistaken for the next one
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    columns: Mapped[list] = mapped_column(JSON, default=list)  # the questions
    doc_ids: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(12), default="running")  # running|done|failed
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # {"cells": {doc id: [cell per question]}, "beat": when it last said it was alive}
    error: Mapped[str] = mapped_column(Text, default="")
    created: Mapped[datetime] = ts()


class Watch(Base):
    """A standing question (app/watches.py): asked again on a schedule, as its owner, and a change is kept when the
    passages it rests on are no longer the same."""
    __tablename__ = "watches"
    __table_args__ = {"sqlite_autoincrement": True}  # as for grids: a check in progress writes to its own id
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    via: Mapped[str] = mapped_column(String(20), default="session")  # how its owner was signed in when it was made (an API key never sees as an admin)
    question: Mapped[str] = mapped_column(Text)
    every_hours: Mapped[int] = mapped_column(Integer, default=24)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    last_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # changes after this are new to the owner
    fingerprint: Mapped[str] = mapped_column(String(64), default="")  # of the passages the last answer rested on
    answer: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # {"sources": [...], "confidence": .., "abstained": .., "changes": [newest first]}
    error: Mapped[str] = mapped_column(Text, default="")
    created: Mapped[datetime] = ts()


class EvalDataset(Base):
    __tablename__ = "eval_datasets"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    workspace_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # author; 0 = created before ownership existed (admins only)
    name: Mapped[str] = mapped_column(String(200))
    items: Mapped[list] = mapped_column(JSON, default=list)  # [{question, expected, gold:[{filename,page?}|{contains}], qtype}]
    created: Mapped[datetime] = ts()


class EvalRun(Base):
    __tablename__ = "eval_runs"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = org_fk()
    dataset_id: Mapped[int] = mapped_column(ForeignKey("eval_datasets.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # who started it: per-question results are theirs
    name: Mapped[str] = mapped_column(String(200))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    results: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str] = mapped_column(Text, default="")
    worker: Mapped[str] = mapped_column(String(80), default="", server_default="")  # the process running it
    updated: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=now, onupdate=now, nullable=True)  # heartbeat: saved per question
    created: Mapped[datetime] = ts()


class Triple(Base):
    """GraphRAG edge: (subj) -[rel]-> (obj), extracted from one chunk."""
    __tablename__ = "triples"
    id: Mapped[int] = pk()
    org_id: Mapped[int] = mapped_column(Integer)
    workspace_id: Mapped[int] = mapped_column(Integer, index=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    chunk_id: Mapped[str] = mapped_column(String(36))
    subj: Mapped[str] = mapped_column(String(200))
    rel: Mapped[str] = mapped_column(String(200))
    obj: Mapped[str] = mapped_column(String(200))


Index("ix_doc_ws_name", Document.workspace_id, Document.filename)

_sqlite = settings.db_url.startswith("sqlite")
# A request holds its connection until it ends, so the pool must cover the request threads: with the library default of 15,
# 40 busy threads waited 30 s for a connection and failed with 500 (measured under load).
# A worker whose host loses power or network says no goodbye. Without keepalive the server keeps its session, and the row
# locks of its open transaction, for the kernel's two hours, and the job it was indexing cannot be taken over (seen on the
# Docker stack: 11 minutes and counting). With these the server drops the session about a minute after the client went.
# Keepalive covers a server that is waiting to hear from the client; tcp_user_timeout covers one that was sending to it,
# where the kernel would otherwise retry for about a quarter of an hour (seen in CI: the takeover took over 8 minutes).
_KEEPALIVE = "-c tcp_keepalives_idle=30 -c tcp_keepalives_interval=10 -c tcp_keepalives_count=3 -c tcp_user_timeout=60000"
engine = create_engine(settings.db_url, pool_pre_ping=True, **({"connect_args": {"check_same_thread": False}} if _sqlite else
                                                                {"pool_size": settings.db_pool_size, "max_overflow": settings.db_max_overflow,
                                                                 "connect_args": {"options": _KEEPALIVE}}))
if _sqlite:
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _):  # WAL lets the ingest threads write while requests read; FKs make cascades real
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=15000")

SessionLocal = sessionmaker(engine, expire_on_commit=False)


BASELINE = "e15b7970f052"


def init_db():
    """Bring the schema to the newest migration. A database made before migrations ran at startup (tables but no
    alembic_version) is stamped at the baseline first, so upgrading never tries to recreate existing tables."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect
    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    with engine.connect() as lock:
        if not _sqlite:  # replicas and workers starting together: one migrates, the others wait and then find nothing to do
            lock.execute(text("SELECT pg_advisory_lock(741100)"))
        try:
            tables = set(inspect(engine).get_table_names())
            if "orgs" in tables and "alembic_version" not in tables:
                command.stamp(cfg, BASELINE)
            command.upgrade(cfg, "head")
        finally:
            if not _sqlite:
                lock.execute(text("SELECT pg_advisory_unlock(741100)"))


@contextmanager
def only_one(key: int):
    """Yields True in one process at a time (a PostgreSQL advisory lock), for periodic work that must not run twice at once.
    Always True on SQLite, which has a single process."""
    if _sqlite:
        yield True
        return
    with engine.connect() as c:
        got = c.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key})
        try:
            yield got
        finally:
            if got:
                c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})


_gate = threading.Lock()


@contextmanager
def serialized(db, key: int):
    """A check followed by an insert that two requests must not interleave (a limit on runs in progress): one at a time
    in this process, and across processes on PostgreSQL, where the lock lasts until the caller's commit."""
    with _gate:
        if not _sqlite:
            db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
        yield


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
