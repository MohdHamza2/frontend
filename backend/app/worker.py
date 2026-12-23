"""Job worker:  python -m app.worker   (run from backend/)

Runs indexing and graph jobs from the database queue. Start as many as you need, on any machine that reaches the same
database, vector store and file directory; set WORKERS_INLINE=false on the API so it leaves the jobs to them.
"""
import logging
import signal
import threading

import app

from . import ingest, telemetry
from .config import settings
from .db import init_db

log = logging.getLogger("worker")


def main():
    app.PROC = "worker"
    init_db()
    telemetry.setup_tracing("rag-worker")
    telemetry.start_http_server(settings.worker_metrics_port)  # /metrics, and what the container health check asks
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("worker %s: %s job(s) waiting, %s thread(s)", ingest.WORKER, ingest.resume_pending(), settings.ingest_workers)
    ingest.start_housekeeping()
    while not stop.wait(1):  # a timed wait, so the signal handler runs on Windows too
        pass
    log.info("worker %s stopping, %s job(s) handed back", ingest.WORKER, ingest.release_mine(graceful=True))


if __name__ == "__main__":
    main()
