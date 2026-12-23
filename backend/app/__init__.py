"""Knowledge platform backend. Importing the package sets up JSON logging, for the API and the worker alike."""
import json
import logging
import sys

from opentelemetry import trace

PROC = "api"  # which entry point wrote a log line; the worker sets its own


class JsonLog(logging.Formatter):
    def format(self, rec):
        d = {"ts": self.formatTime(rec), "level": rec.levelname, "proc": PROC, "logger": rec.name, "msg": rec.getMessage(), **getattr(rec, "extra", {})}
        ctx = trace.get_current_span().get_span_context()
        if ctx.trace_id:  # joins a log line to its trace
            d["trace_id"] = format(ctx.trace_id, "032x")
        if rec.exc_info:
            d["exc"] = self.formatException(rec.exc_info)
        return json.dumps(d)


_h = logging.StreamHandler(sys.stdout)
_h.setFormatter(JsonLog())
logging.basicConfig(level=logging.INFO, handlers=[_h], force=True)
for _n in ("httpx", "httpx2", "huggingface_hub", "fastembed"):
    logging.getLogger(_n).setLevel(logging.WARNING)
