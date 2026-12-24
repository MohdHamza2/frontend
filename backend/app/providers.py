"""Provider abstraction: LLM + vision (any OpenAI-compatible endpoint), dense/sparse embeddings, reranker.

Swap models with env vars only; nothing else in the app imports a model SDK.
"""
import base64
import json
import math
import re
import threading
from functools import lru_cache

import httpx

from . import telemetry
from .config import settings

_lock = threading.Lock()  # fastembed sessions are not re-entrant under concurrent ingest + query


def _threads() -> dict:
    return {"threads": settings.model_threads} if settings.model_threads > 0 else {}


def _load(cls, name: str):
    """A local model, from the cache without touching the network when it is there: starting must not depend on the
    model hub answering. Found when a job failed for good during a hub hiccup: every start asked the hub about files it
    already had, and fastembed reports a failed fetch as ValueError, which the job runner takes for a broken file and
    does not retry. A fetch that fails is therefore raised as RuntimeError."""
    try:
        return cls(name, local_files_only=True, **_threads())
    except Exception:
        try:
            return cls(name, **_threads())  # first use: download into the cache
        except ValueError as e:
            raise RuntimeError(f"could not fetch the model {name}: {e}") from e


@lru_cache
def _dense():
    from fastembed import TextEmbedding
    return _load(TextEmbedding, settings.embed_model)


@lru_cache
def _sparse():
    from fastembed import SparseTextEmbedding
    return _load(SparseTextEmbedding, settings.sparse_model)


@lru_cache
def _reranker():
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    return _load(TextCrossEncoder, settings.rerank_model)


def _headers():
    return {"Authorization": f"Bearer {settings.llm_api_key}"}


def embed_dense(texts: list[str], query: bool = False) -> list[list[float]]:
    if settings.embed_base_url:
        r = httpx.post(f"{settings.embed_base_url}/embeddings", json={"model": settings.embed_model, "input": texts}, headers=_headers(), timeout=120)
        r.raise_for_status()
        return [d["embedding"] for d in r.json()["data"]]
    out = []
    for i in range(0, len(texts), 64):
        with _lock:  # taken per batch, so indexing a huge document cannot keep queries waiting
            m, part = _dense(), texts[i:i + 64]
            out += [v.tolist() for v in (m.query_embed(part) if query else m.embed(part, batch_size=32))]
    return out


@lru_cache
def dense_dim() -> int:
    return len(embed_dense(["dim probe"])[0])


@lru_cache
def _clip_text():
    from fastembed import TextEmbedding
    return _load(TextEmbedding, settings.clip_text_model)


@lru_cache
def _clip_vision():
    from fastembed import ImageEmbedding
    return _load(ImageEmbedding, settings.clip_vision_model)


def embed_images(images: list[bytes]) -> list[list[float]]:
    """Pictures into the space embed_image_query puts questions in. Callers pass bytes parsing has already size-checked."""
    import io
    from PIL import Image
    out = []
    for i in range(0, len(images), 16):
        pils = [Image.open(io.BytesIO(b)).convert("RGB") for b in images[i:i + 16]]
        with _lock:
            out += [v.tolist() for v in _clip_vision().embed(pils)]
    return out


def embed_image_query(text: str) -> list[float]:
    with _lock:
        return next(iter(_clip_text().embed([text]))).tolist()


def embed_sparse(texts: list[str], query: bool = False) -> list[tuple[list[int], list[float]]]:
    with _lock:
        m = _sparse()
        return [(e.indices.tolist(), e.values.tolist()) for e in (m.query_embed(texts) if query else m.embed(texts, batch_size=64))]


def rerank(query: str, docs: list[str]) -> list[float]:
    """Cross-encoder relevance as a 0..1 probability (sigmoid of the logit)."""
    if not docs:
        return []
    with _lock:
        return [1 / (1 + math.exp(-max(-30, min(30, s)))) for s in _reranker().rerank(query, docs)]


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _payload(messages, model, as_json, max_tokens, temperature, stream):
    p = {"model": model or settings.llm_model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens, "stream": stream}
    if settings.llm_reasoning_effort:
        p["reasoning_effort"] = settings.llm_reasoning_effort
    if as_json:
        p["response_format"] = {"type": "json_object"}
    if stream:
        p["stream_options"] = {"include_usage": True}
    return p


_THINK = re.compile(r"<think>.*?</think>", re.S)


def chat(messages: list[dict], model: str = "", as_json: bool = False, max_tokens: int = 1024, temperature: float = 0.1, usage: dict | None = None,
         timeout: float | None = None) -> str:
    """Blocking completion. Adds token counts into `usage` ({'in','out'}) when given."""
    with telemetry.timed(telemetry.LLM, "chat"):
        r = httpx.post(f"{settings.llm_base_url}/chat/completions", json=_payload(messages, model, as_json, max_tokens, temperature, False),
                       headers=_headers(), timeout=timeout or settings.llm_timeout)
        r.raise_for_status()
        data = r.json()
    text = _THINK.sub("", data["choices"][0]["message"].get("content") or "").strip()
    _count(usage, data.get("usage"), messages, text)
    return text


def chat_stream(messages: list[dict], model: str = "", max_tokens: int = 1024, temperature: float = 0.1, usage: dict | None = None):
    """Yields content deltas."""
    out, reported = [], None
    with telemetry.timed(telemetry.LLM, "stream"):
        with httpx.stream("POST", f"{settings.llm_base_url}/chat/completions", json=_payload(messages, model, False, max_tokens, temperature, True),
                          headers=_headers(), timeout=settings.llm_timeout) as r:
            if r.status_code >= 400:
                r.read()
                raise RuntimeError(f"LLM provider error {r.status_code}: {r.text[:300]}")
            for line in r.iter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                ev = json.loads(line[5:])
                reported = ev.get("usage") or reported
                delta = (ev.get("choices") or [{}])[0].get("delta", {}).get("content")
                if delta:
                    out.append(delta)
                    yield delta
    _count(usage, reported, messages, "".join(out))


def _count(usage, reported, messages, text):
    if usage is None:
        return
    reported = reported or {}
    n_in, n_out = reported.get("prompt_tokens") or est_tokens(json.dumps(messages)), reported.get("completion_tokens") or est_tokens(text)
    usage["in"], usage["out"] = usage.get("in", 0) + n_in, usage.get("out", 0) + n_out
    telemetry.TOKENS.labels("in").inc(n_in)
    telemetry.TOKENS.labels("out").inc(n_out)


def chat_json(messages: list[dict], model: str = "", max_tokens: int = 800, usage: dict | None = None, timeout: float | None = None) -> dict:
    """JSON-mode completion; returns {} when the model emits something unparseable."""
    text = chat(messages, model, as_json=True, max_tokens=max_tokens, temperature=0, usage=usage, timeout=timeout)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        try:
            return json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            return {}


def cost(usage: dict) -> float:
    return (usage.get("in", 0) * settings.llm_price_in + usage.get("out", 0) * settings.llm_price_out) / 1e6


def describe_image(png: bytes, hint: str = "") -> str:
    """Vision-language caption for a figure/chart/screenshot. Empty string when no VISION_MODEL is configured."""
    if not settings.vision_model:
        return ""
    msg = [{"role": "user", "content": [
        {"type": "text", "text": "Describe this document image for search indexing: what it shows, any chart axes, trends, numbers, labels and visible text. Be factual and concise. " + hint},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}]}]
    return chat(msg, model=settings.vision_model, max_tokens=400)


def health() -> dict:
    try:
        r = httpx.get(f"{settings.llm_base_url}/models", headers=_headers(), timeout=5)
        r.raise_for_status()
        return {"ok": True, "models": sorted(m["id"] for m in r.json().get("data", []))}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200], "models": []}
