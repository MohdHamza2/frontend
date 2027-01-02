"""Metrics (Prometheus) and traces (OpenTelemetry).

The questions these answer for whoever is on call:
  1. Is the API serving, how fast, and which routes fail?            http_request_duration_seconds
  2. Where does a question spend its time, and how many are refused?  rag_stage_duration_seconds, rag_queries_total
  3. Is the model provider slow or failing, and what does it cost?    llm_request_duration_seconds, llm_tokens_total
  4. Is the job queue keeping up?                                    jobs, job_oldest_queued_seconds, job_duration_seconds
  5. Which dependency is down?                                       dependency_up
Label values come from small fixed sets (route templates, stage names, job kinds), never from users or documents.
Metrics are always collected. Traces are exported only when OTEL_EXPORTER_OTLP_ENDPOINT is set.
"""
import logging
import os
import time
from contextlib import contextmanager
from datetime import timezone

from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, Counter, Histogram, generate_latest, start_http_server  # noqa: F401  (used by main and worker)
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import func

log = logging.getLogger("telemetry")
_FAST, _SLOW = (.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60, 120), (.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 900, 3600)
# for a streamed answer this is the time until the response starts; the generate stage below has the rest
HTTP = Histogram("http_request_duration_seconds", "API request duration by route template", ["method", "route", "status"], buckets=_FAST)
STAGE = Histogram("rag_stage_duration_seconds", "Duration of one retrieval or generation stage", ["stage"], buckets=_FAST)
QUERIES = Counter("rag_queries_total", "Questions and searches by outcome", ["kind", "outcome"])
LLM = Histogram("llm_request_duration_seconds", "Model provider call duration", ["op", "outcome"], buckets=_SLOW)
TOKENS = Counter("llm_tokens_total", "Tokens sent to and received from the model provider", ["direction"])
LLM_DOWN = Counter("llm_unreachable_total", "Calls to the model provider that were refused, timed out or met a 502, 503 or 504")
BUSY = Counter("requests_refused_busy_total", "Searches and answers refused with 503 because the process was at its limit")
WEBHOOKS = Counter("webhook_deliveries_total", "Webhook delivery attempts by result", ["outcome"])  # delivered, retry, failed
SYNCS = Counter("connector_syncs_total", "Connector sync runs by kind of source and result", ["kind", "outcome"])
JOBS = Histogram("job_duration_seconds", "Indexing and graph job duration by final state", ["kind", "outcome"], buckets=_SLOW)
deps = None  # set by the API to its dependency check, so /metrics reports the same thing as /health


@contextmanager
def timed(hist, *labels):
    t, outcome = time.perf_counter(), "ok"
    try:
        yield
    except Exception:
        outcome = "error"
        raise
    finally:
        hist.labels(*labels, outcome).observe(time.perf_counter() - t)


class _State:
    """Read from the database when scraped, so every replica reports the same queue."""

    def describe(self):
        return []

    def collect(self):
        from .db import Job, SessionLocal, now
        try:
            with SessionLocal() as db:
                counts = dict(db.query(Job.status, func.count()).filter(Job.status.in_(["queued", "running"])).group_by(Job.status).all())
                oldest = db.query(func.min(Job.created)).filter(Job.status == "queued").scalar()
            jobs = GaugeMetricFamily("jobs", "Jobs waiting or in progress", labels=["state"])
            for state in ("queued", "running"):
                jobs.add_metric([state], counts.get(state, 0))
            yield jobs
            age = (now() - (oldest if oldest.tzinfo else oldest.replace(tzinfo=timezone.utc))).total_seconds() if oldest else 0
            yield GaugeMetricFamily("job_oldest_queued_seconds", "How long the oldest waiting job has waited", value=max(age, 0))
        except Exception:
            log.exception("could not read the job queue for metrics")
        if deps:
            up = GaugeMetricFamily("dependency_up", "1 when the dependency answers", labels=["name"])
            for name, ok in deps().items():
                up.add_metric([name], 1 if ok else 0)
            yield up


REGISTRY.register(_State())

# ---------------------------------------------------------------- traces
_tracer = None


def setup_tracing(service: str, app=None):
    """Standard OpenTelemetry environment variables apply (endpoint, headers, OTEL_TRACES_SAMPLER ...)."""
    global _tracer
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or _tracer:
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()  # calls to the model provider become child spans
    if app is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")
    _tracer = trace.get_tracer("rag")
    log.info("tracing enabled for %s", service)


def context():
    """The caller's trace context, to hang spans on later from code that runs across generator yields."""
    if _tracer:
        from opentelemetry import context as c
        return c.get_current()


def span(name: str, parent=None, **attrs):
    """A span that is not made current: safe to end from another point of a streamed response. None when tracing is off."""
    return _tracer.start_span(name, context=parent, attributes={k: v for k, v in attrs.items() if isinstance(v, (str, int, float, bool))}) if _tracer else None


def traceparent() -> str:
    """The current trace as a W3C header value, stored on a job so the worker continues the trace of the request that queued it."""
    carrier = {}
    if _tracer:
        from opentelemetry.propagate import inject
        inject(carrier)
    return carrier.get("traceparent", "")


@contextmanager
def active_span(name: str, parent: str = "", **attrs):
    """A current span for work that stays in one thread (a job): calls made inside become its children."""
    if not _tracer:
        yield
        return
    from opentelemetry.propagate import extract
    with _tracer.start_as_current_span(name, context=extract({"traceparent": parent}) if parent else None, attributes=attrs):
        yield
