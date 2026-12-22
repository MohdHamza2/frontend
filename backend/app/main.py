"""FastAPI entrypoint:  uvicorn app.main:app --port 8000   (run from backend/)"""
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from . import evals, ingest, providers, security, telemetry, vectorstore
from .api import create_org, r as api_router
from .config import settings
from .db import SessionLocal, User, init_db


log = logging.getLogger("api")


def _warm():
    try:  # load the ONNX models once so the first user request is not the slow one
        providers.embed_dense(["warm"])
        providers.embed_sparse(["warm"])
        providers.rerank("warm", ["warm"])
        vectorstore.client()
        log.info("models and vector store ready")
    except Exception:
        log.exception("model warm-up failed")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if settings.bootstrap_admin_email and settings.bootstrap_admin_password:
        with SessionLocal() as db:
            if not db.query(User).first():
                create_org(db, "My Organization", settings.bootstrap_admin_email, "Admin", settings.bootstrap_admin_password)
                log.info("bootstrap admin created")
    threading.Thread(target=_warm, daemon=True, name="warmup").start()
    if settings.workers_inline:
        log.info("%s job(s) waiting at startup", ingest.resume_pending())
    evals.fail_interrupted()
    ingest.start_housekeeping()
    yield
    if settings.workers_inline:  # a clean stop: the jobs in progress go back to the queue with their attempt
        ingest.release_mine(graceful=True)


app = FastAPI(title="LexiScan Knowledge Platform API", version="1.0.0", lifespan=lifespan,
              description="Enterprise RAG: ingestion, hybrid retrieval, grounded generation, evaluation and observability.")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def body_limit(request: Request, call_next):
    """FastAPI reads the whole body before authentication runs, so its size is refused here, from the header.
    (A body sent without Content-Length is capped by the proxy, see deploy/Caddyfile.)"""
    upload = request.url.path.endswith("/documents/upload-doc")
    size = request.headers.get("content-length", "0")
    if not size.isdigit() or int(size) > ((settings.max_upload_mb + 1) * 2**20 if upload else 2 * 2**20):
        return JSONResponse({"detail": "Request body is too large"}, 413)
    if upload and not (request.headers.get("authorization") or request.headers.get("x-api-key") or request.cookies.get("access_token")):
        return JSONResponse({"detail": "Not authenticated"}, 401)  # before the file is spooled to disk
    return await call_next(request)


@app.middleware("http")
async def access_log(request: Request, call_next):
    rid, t = request.headers.get("x-request-id") or uuid.uuid4().hex[:12], time.perf_counter()

    def measured(status: int):
        route = getattr(request.scope.get("route"), "path", "unmatched")  # the template, not the URL: a bounded label
        telemetry.HTTP.labels(request.method, route, str(status)).observe(time.perf_counter() - t)

    try:
        response = await call_next(request)
    except Exception:
        measured(500)
        raise
    measured(response.status_code)
    response.headers.update({"X-Request-ID": rid, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})
    if request.url.path != "/health":
        log.info("request", extra={"extra": {"rid": rid, "method": request.method, "path": request.url.path, "status": response.status_code,
                                             "ms": round((time.perf_counter() - t) * 1000)}})
    return response


app.include_router(api_router, prefix="/api/v1")
telemetry.setup_tracing("rag-api", app)


@app.get("/metrics", include_in_schema=False)
def metrics():
    """Prometheus scrape target. The bundled proxy does not route this path, so it is reachable only inside the network."""
    return Response(telemetry.generate_latest(), media_type=telemetry.CONTENT_TYPE_LATEST)


_llm = {"at": -1e9, "ok": False}


def dependencies() -> dict:
    if time.monotonic() - _llm["at"] > 15:  # public and unthrottled: do not call the model provider on every hit
        _llm.update(at=time.monotonic(), ok=providers.health()["ok"])
    out = {"database": False, "vector_store": False, "llm": _llm["ok"]}
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        out["database"] = True
    except Exception:
        pass
    try:
        with vectorstore._lock:
            vectorstore.client().get_collection(vectorstore.COLLECTION)
        out["vector_store"] = True
    except Exception:
        pass
    if settings.redis_url:  # reported, not required: without it rate limits fall back to per-process counters
        try:
            out["redis"] = bool(security.shared() and security.shared().ping())
        except Exception as e:
            security._redis_failed(e)
            out["redis"] = False
    return out


telemetry.deps = dependencies


@app.get("/health")
def health(response: Response):
    """Liveness + dependency checks. `status` is "ok" (HTTP 200) only when the database and vector store respond; otherwise 503."""
    out = dependencies()
    ok = out["database"] and out["vector_store"]
    response.status_code = 200 if ok else 503  # so load balancers and uptime checks need not parse the body
    return {"status": "ok" if ok else "degraded", **out}
