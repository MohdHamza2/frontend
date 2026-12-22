"""FastAPI entrypoint:  uvicorn app.main:app --port 8000   (run from backend/)"""
import json
import logging
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from . import evals, ingest, providers, vectorstore
from .api import create_org, r as api_router
from .config import settings
from .db import SessionLocal, User, init_db


class JsonLog(logging.Formatter):
    def format(self, rec):
        d = {"ts": self.formatTime(rec), "level": rec.levelname, "logger": rec.name, "msg": rec.getMessage(), **getattr(rec, "extra", {})}
        if rec.exc_info:
            d["exc"] = self.formatException(rec.exc_info)
        return json.dumps(d)


_h = logging.StreamHandler(sys.stdout)
_h.setFormatter(JsonLog())
logging.basicConfig(level=logging.INFO, handlers=[_h], force=True)
for _n in ("httpx", "httpx2", "huggingface_hub", "fastembed"):
    logging.getLogger(_n).setLevel(logging.WARNING)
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
    log.info("resumed %s interrupted ingestion job(s)", ingest.resume_pending())
    evals.fail_interrupted()
    ingest.start_retention_loop()
    yield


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
    response = await call_next(request)
    response.headers.update({"X-Request-ID": rid, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})
    if request.url.path != "/health":
        log.info("request", extra={"extra": {"rid": rid, "method": request.method, "path": request.url.path, "status": response.status_code,
                                             "ms": round((time.perf_counter() - t) * 1000)}})
    return response


app.include_router(api_router, prefix="/api/v1")


_llm = {"at": -1e9, "ok": False}


@app.get("/health")
def health(response: Response):
    """Liveness + dependency checks. `status` is "ok" (HTTP 200) only when the database and vector store respond; otherwise 503."""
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
    ok = out["database"] and out["vector_store"]
    response.status_code = 200 if ok else 503  # so load balancers and uptime checks need not parse the body
    return {"status": "ok" if ok else "degraded", **out}
