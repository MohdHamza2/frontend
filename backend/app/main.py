"""FastAPI entrypoint:  uvicorn app.main:app --port 8000   (run from backend/)"""
import asyncio
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi.exceptions import RequestValidationError
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from qdrant_client.http.exceptions import ResponseHandlingException
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout

from . import connectors, governance, grids, health, identity, mcp, scim, temporal, tuning, evals, ingest, providers, security, sso, telemetry, vectorstore, watches, webhooks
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


BODY_SECONDS = 10  # for at most 2 MB
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
BUSY_ROUTES = {"/api/v1/search/explore", "/api/v1/chat/ask", "/api/v1/compare", "/api/v1/mcp"}
_busy = 0  # touched only on the event loop


@app.middleware("http")
async def admission(request: Request, call_next):
    """Bounds the searches and answers in flight. Without it, load above capacity queued in the thread pool until every
    request took a minute and other routes starved; now the excess is told to come back (503, Retry-After) within seconds.
    Runs before authentication, so a waiting request holds no thread and no database connection.
    Registered before body_limit, which therefore runs first: an oversized body is refused before it is read here."""
    global _busy
    if request.method != "POST" or request.url.path not in BUSY_ROUTES:
        return await call_next(request)
    try:  # the body first: a caller sending one byte every few seconds would otherwise hold a place without ever being authenticated
        await asyncio.wait_for(request.body(), BODY_SECONDS)
    except asyncio.TimeoutError:
        return JSONResponse({"detail": "The request body did not arrive in time"}, 408)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.busy_wait_seconds
    while _busy >= settings.max_busy_requests:
        if loop.time() >= deadline:
            telemetry.BUSY.inc()
            return JSONResponse({"detail": "The service is busy. Try again in a few seconds."}, 503, headers={"Retry-After": "2"})
        await asyncio.sleep(0.05)
    _busy += 1

    def done():
        global _busy
        _busy -= 1

    try:
        response = await call_next(request)
    except BaseException:
        done()
        raise

    return _Held(response, done)


class _Held:
    """The response of an admitted request. An answer is streamed after the handler returns, so the place is held until
    sending ends, and given back however it ends: finished, failed before the first byte, or cancelled."""

    def __init__(self, response, done):
        self.response, self.done = response, done

    async def __call__(self, scope, receive, send):
        try:
            await self.response(scope, receive, send)
        finally:
            self.done()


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
        method = request.method if request.method in METHODS else "OTHER"  # the caller chooses it: keep the label set fixed
        telemetry.HTTP.labels(method, route, str(status)).observe(time.perf_counter() - t)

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


@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeout)
@app.exception_handler(ResponseHandlingException)
@app.exception_handler(vectorstore.Unavailable)
def dependency_down(request: Request, exc: Exception):
    """The database or the vector store is not answering: that is 503 with a hint to retry, not an internal error."""
    if isinstance(exc, ResponseHandlingException):
        vectorstore.mark_down()
    log.error("dependency unavailable: %s", type(exc).__name__, extra={"extra": {"path": request.url.path, "error": str(exc)[:300]}})
    return JSONResponse({"detail": "Part of the service is not answering. Try again in a few seconds."}, 503, headers={"Retry-After": "5"})


app.include_router(api_router, prefix="/api/v1")
app.include_router(sso.router, prefix="/api/v1")
app.include_router(connectors.router, prefix="/api/v1")
app.include_router(identity.router, prefix="/api/v1")
app.include_router(governance.router, prefix="/api/v1")
app.include_router(temporal.router, prefix="/api/v1")
app.include_router(health.router, prefix="/api/v1")
app.include_router(tuning.router, prefix="/api/v1")
app.include_router(scim.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")
app.include_router(mcp.router, prefix="/api/v1")
app.include_router(grids.router, prefix="/api/v1")
app.include_router(watches.router, prefix="/api/v1")
app.add_exception_handler(scim.ScimError, scim.on_error)
app.add_exception_handler(RequestValidationError, scim.on_invalid)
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
    except vectorstore.Unavailable:
        pass
    except Exception:
        vectorstore.mark_down()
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
