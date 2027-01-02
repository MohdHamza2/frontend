"""Python client for the knowledge platform's HTTP API (v1). One file, depends only on httpx.

    from rag_client import RagClient
    rag = RagClient("https://rag.example.com", api_key="rk_...")       # a key from Integrations, with the scopes you use
    doc = rag.upload("handbook.pdf")                                    # waits until it is indexed
    hits = rag.search("parental leave", rerank=True)                    # [{filename, page, text, score, ...}]
    answer = rag.ask("How many days of parental leave are there?")
    print(answer.text, [(s["filename"], s["page"]) for s in answer.sources])
    for event in rag.ask_stream("Compare the two vendor agreements", mode="research"):
        ...                                                             # {"type": "status" | "sources" | "content" | "final" | ...}

    event = verify_webhook(secret, request_body, headers["X-Rag-Signature"])  # in your webhook receiver; raises ValueError if not from here

A request refused because the service is busy or a limit was reached (429, 503 with Retry-After) is retried up to
`retries` times after the wait the server asks for. Every other refusal raises RagError with the server's message.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import httpx

__all__ = ["RagClient", "RagError", "Answer", "verify_webhook"]


def verify_webhook(secret: str, body: bytes, signature: str, tolerance: int = 300) -> dict:
    """Check a webhook delivery and return it: {"id", "event", "created", "data"}.

    body is the request body exactly as received (bytes, before any JSON parsing), signature the X-Rag-Signature header
    ("t=<unix time>,v1=<hex>"), secret the one shown when the webhook was added. Raises ValueError when the signature
    does not match or is older than tolerance seconds. A delivery can arrive more than once: act once per "id"."""
    parts = dict(p.split("=", 1) for p in (signature or "").split(",") if "=" in p)
    try:
        sent = int(parts["t"])
    except (KeyError, ValueError):
        raise ValueError("malformed webhook signature") from None
    want = hmac.new(secret.encode(), f"{sent}.".encode() + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want.encode(), parts.get("v1", "").encode()):  # bytes: a header with other than ASCII in it is a mismatch, not a TypeError
        raise ValueError("the webhook signature does not match")
    if abs(time.time() - sent) > tolerance:
        raise ValueError("the webhook signature is too old")
    return json.loads(body)


class RagError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


@dataclass
class Answer:
    text: str
    sources: list[dict] = field(default_factory=list)  # numbered as the [n] citations in text
    session_id: str | None = None  # pass it to the next ask() to continue the conversation
    meta: dict = field(default_factory=dict)  # confidence, abstained, citation check, trace id


class RagClient:
    def __init__(self, base_url: str, api_key: str, *, timeout: float = 120, retries: int = 3, client: httpx.Client | None = None):
        self._c = client or httpx.Client(timeout=timeout)
        self._url, self._h, self._retries = base_url.rstrip("/") + "/api/v1", {"X-API-Key": api_key}, retries

    def _send(self, method: str, path: str, *, stream: bool = False, **kw) -> httpx.Response:
        for attempt in range(self._retries + 1):
            req = self._c.build_request(method, self._url + path, headers=self._h, **kw)
            r = self._c.send(req, stream=stream)
            if r.status_code < 400:
                return r
            r.read()
            wait = r.headers.get("retry-after", "")
            if r.status_code in (429, 503) and wait.isdigit() and attempt < self._retries:
                r.close()
                time.sleep(min(int(wait), 30))
                continue
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            r.close()
            raise RagError(r.status_code, detail if isinstance(detail, str) else json.dumps(detail))
        raise AssertionError("unreachable")

    # ---- documents ----
    def workspaces(self) -> list[dict]:
        """The workspaces this key can open. Calls that take no workspace_id use the organization's first one."""
        return self._send("GET", "/workspaces").json()

    def upload(self, file: str | Path, data: bytes | None = None, *, workspace_id: int | None = None, wait: bool = True, timeout: float = 900) -> dict:
        """Uploads a file (a path, or a name with its bytes) and, by default, waits until it is indexed."""
        name, data = Path(file).name, data if data is not None else Path(file).read_bytes()
        out = self._send("POST", "/documents/upload-doc", files={"file": (name, data)}, data={"workspace_id": str(workspace_id)} if workspace_id else None).json()
        return {**out, **self.wait(out["task_id"], timeout)} if wait and out.get("task_id") else out

    def wait(self, task_id: str, timeout: float = 900) -> dict:
        """Waits for an indexing job; raises RagError if it fails or does not finish in time."""
        end = time.monotonic() + timeout
        while True:
            job = self._send("GET", f"/documents/task/{task_id}").json()
            if job["status"] == "SUCCESS":
                return job
            if job["status"] == "FAILURE":
                raise RagError(422, f"indexing failed: {job.get('error')}")
            if time.monotonic() > end:
                raise RagError(504, f"indexing did not finish in {timeout:.0f} s ({job['details'].get('status')})")
            time.sleep(1)

    def documents(self, workspace_id: int | None = None) -> list[dict]:
        return self._send("GET", "/documents", params={"workspace_id": workspace_id} if workspace_id else None).json()

    def export(self, to: str | Path) -> Path:
        """Saves the organization export (a ZIP of the original files and JSON; needs the admin scope) and returns its path."""
        r = self._send("GET", "/admin/export", stream=True)
        try:
            with open(to, "wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        finally:
            r.close()
        return Path(to)

    def delete(self, document_id: int) -> None:
        self._send("DELETE", f"/documents/{document_id}")

    # ---- questions ----
    def search(self, query: str, *, doc_ids: list[int] | None = None, workspace_id: int | None = None, **config) -> list[dict]:
        """The passages retrieval would give the model, best first. Keyword arguments override the workspace's retrieval
        settings for this call, for example mode="dense", rerank=False, top_k=8."""
        body = {"query": query, "doc_ids": doc_ids, "workspace_id": workspace_id, "config": config or None}
        return self._send("POST", "/search/explore", json=body).json()["final"]

    def ask_stream(self, query: str, *, mode: str = "chat", session_id: str | None = None, doc_ids: list[int] | None = None,
                   workspace_id: int | None = None, **config) -> Iterator[dict]:
        """The answer as it is produced: one dict per event. mode is "chat", "research" or "agent"."""
        body = {"query": query, "mode": mode, "session_id": session_id, "doc_ids": doc_ids, "workspace_id": workspace_id, "config": config or None}
        r = self._send("POST", "/chat/ask", json=body, stream=True)
        try:
            for line in r.iter_lines():
                if line:
                    yield json.loads(line)
        finally:
            r.close()

    def ask(self, query: str, **kw) -> Answer:
        """The finished answer with its sources. Raises RagError if the server reports a failure in the stream."""
        a = Answer("")
        for e in self.ask_stream(query, **kw):
            if e["type"] == "content":
                a.text += e["content"]
            elif e["type"] == "sources":
                a.sources = e["sources"]
            elif e["type"] == "session":
                a.session_id = e["session_id"]
            elif e["type"] == "final":
                a.meta = {k: v for k, v in e.items() if k != "type"}
            elif e["type"] == "error":
                raise RagError(500, e.get("content", "the request failed"))
        return a

    def grid(self, doc_ids: list[int], questions: list[str], *, name: str = "", workspace_id: int | None = None, wait: bool = True, timeout: float = 3600) -> dict:
        """Asks every question of every document, each answered from that document alone. Returns the grid: `rows`, one per
        document, each with a cell per question (answer, page, quote, verdict; `abstained` when the document does not say).
        By default waits until every cell is filled; raises RagError if the grid fails or does not finish in time."""
        g = self._send("POST", "/grids", json={"name": name, "workspace_id": workspace_id, "doc_ids": doc_ids, "columns": questions}).json()
        end = time.monotonic() + timeout
        while wait and g["status"] == "running":
            if time.monotonic() > end:
                raise RagError(504, f"the grid did not finish in {timeout:.0f} s ({g['done']} of {g['total']} cells)")
            time.sleep(1)
            g = self._send("GET", f"/grids/{g['id']}").json()
        if g["status"] == "failed":
            raise RagError(502, g["error"])
        return g

    def watch(self, question: str, *, every_hours: int = 24, workspace_id: int | None = None) -> dict:
        """Keeps a question current: it is asked again every `every_hours` and a change is recorded when the passages the
        answer rests on, or its figures, differ. The organization's webhooks receive `watch.changed`."""
        return self._send("POST", "/watches", json={"question": question, "every_hours": every_hours, "workspace_id": workspace_id}).json()

    def watches(self, workspace_id: int | None = None) -> list[dict]:
        """This key's standing questions with their current answer, sources and recorded changes."""
        return self._send("GET", "/watches", params={"workspace_id": workspace_id} if workspace_id else None).json()
