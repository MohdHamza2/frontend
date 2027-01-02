"""Provider abstraction: LLM + vision (any OpenAI-compatible endpoint), dense/sparse embeddings, reranker.

Swap models with env vars only; nothing else in the app imports a model SDK.
"""
import base64
import json
import math
import re
import threading
import time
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


@lru_cache
def _nli(model: str):
    """(tokenizer, session, input names, label index) of an entailment model that is published with ONNX weights. `model`
    is "repo", "repo:file.onnx" or "repo@revision:file.onnx"; the cache is used without the network when it has the files."""
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer
    name, _, file = model.partition(":")
    repo, _, rev = name.partition("@")

    def get(f):
        try:
            return hf_hub_download(repo, f, revision=rev or None, local_files_only=True)
        except Exception:
            try:
                return hf_hub_download(repo, f, revision=rev or None)
            except Exception as e:
                raise RuntimeError(f"could not fetch the model {repo}: {e}") from e
    with open(get("config.json"), encoding="utf8") as f:
        labels = {v.lower(): int(k) for k, v in json.load(f)["id2label"].items()}
    with open(get("tokenizer.json"), encoding="utf8") as f:
        spec = json.load(f)
    # set in the file's own terms: tokenizers 1.0 removed no_padding() and enable_truncation()
    spec["padding"], spec["truncation"] = None, {"direction": "Right", "max_length": 512, "strategy": "OnlyFirst", "stride": 0}
    tok = Tokenizer.from_str(json.dumps(spec))
    tok = tok.compile() if hasattr(tok, "compile") else tok  # tokenizers 1.0: only the compiled tokenizer encodes
    so = ort.SessionOptions()
    if settings.model_threads > 0:
        so.intra_op_num_threads = settings.model_threads
    sess = ort.InferenceSession(get(file or "onnx/model.onnx"), so, providers=["CPUExecutionProvider"])
    return tok, sess, {i.name for i in sess.get_inputs()}, labels


_nli_loaded: set[str] = set()
_nli_failed: dict[str, float] = {}  # model -> when its load last failed
_nli_lock = threading.Lock()  # one entailment batch at a time; measured: sharing _lock made search 3 to 5 times slower during a health report
_nli_load = threading.Lock()  # one loader: two threads asking at once must not build two 600 MB sessions


def _nli_get(model: str):
    with _nli_load:
        got = _nli(model)
    _nli_loaded.add(model)
    return got


def nli_ready(model: str = "") -> bool:
    """Whether the entailment model is loaded. If not, it is loaded (and on first use downloaded) in the background, so an
    answer is never held up by a download: until then answers get the word check. A load that failed is tried again
    after ten minutes, not on every answer."""
    model = model or settings.nli_model
    if model in _nli_loaded:
        return True
    if time.monotonic() - _nli_failed.get(model, -1e9) > 600 and not _nli_load.locked():
        def load():
            try:
                _nli_get(model)
            except Exception as e:
                _nli_failed[model] = time.monotonic()
                telemetry.log.warning("entailment model %s did not load: %s", model, e)
        threading.Thread(target=load, daemon=True, name="nli-load").start()
    return False


def nli(pairs: list[tuple[str, str]], model: str = "") -> list[tuple[float, float]]:
    """(P(the premise entails the hypothesis), P(it contradicts it)) for each (premise, hypothesis). A premise longer
    than the model reads (512 tokens) is cut at the end, so callers pass passages of a few sentences."""
    if not pairs:
        return []
    import numpy as np
    tok, sess, inputs, labels = _nli_get(model or settings.nli_model)  # outside the models' lock: a first download must not stall embedding and reranking
    encs = [(list(e.ids), list(e.type_ids)) for e in tok.encode_batch([(p, h) for p, h in pairs])]  # lists: 1.0 returns arrays
    order, out = sorted(range(len(encs)), key=lambda i: len(encs[i][0])), [None] * len(encs)
    pad = tok.token_to_id("[PAD]") or 0
    for b in range(0, len(order), 16):
        idx = order[b:b + 16]
        n = max(len(encs[i][0]) for i in idx)
        feed = {"input_ids": np.array([encs[i][0] + [pad] * (n - len(encs[i][0])) for i in idx], dtype=np.int64),
                "attention_mask": np.array([[1] * len(encs[i][0]) + [0] * (n - len(encs[i][0])) for i in idx], dtype=np.int64)}
        if "token_type_ids" in inputs:
            feed["token_type_ids"] = np.array([encs[i][1] + [0] * (n - len(encs[i][0])) for i in idx], dtype=np.int64)
        with _nli_lock:  # its own lock, per batch: a health report reading thousands of pairs must not queue search's models behind it
            z = sess.run(None, feed)[0].astype(np.float64)
        z = np.exp(z - z.max(axis=1, keepdims=True))
        z /= z.sum(axis=1, keepdims=True)
        for i, row in zip(idx, z):
            out[i] = (float(row[labels["entailment"]]), float(row[labels["contradiction"]]) if "contradiction" in labels else 0.0)
    return out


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


class LLMDown(RuntimeError):
    """The language model cannot be reached: refused, timed out, or its gateway answers 502, 503 or 504."""


LLM_PAUSE = 30  # seconds. After a failed call the next callers are told at once, instead of each waiting out its own timeout
_llm_down_until: dict[str, float] = {}  # per model: a workspace's own model being down must not pause everyone else's


def _llm_guard(model: str):
    if time.monotonic() < _llm_down_until.get(model or settings.llm_model, 0.0):
        raise LLMDown("the language model was unreachable a moment ago")


def _llm_failed(why, model: str) -> LLMDown:
    if len(_llm_down_until) > 200:  # model names come from administrators; this only keeps a mistake from growing without end
        _llm_down_until.clear()
    _llm_down_until[model or settings.llm_model] = time.monotonic() + LLM_PAUSE
    telemetry.LLM_DOWN.inc()
    return LLMDown(f"{type(why).__name__}: {why}"[:200] if isinstance(why, Exception) else str(why))


def chat(messages: list[dict], model: str = "", as_json: bool = False, max_tokens: int = 1024, temperature: float = 0.1, usage: dict | None = None,
         timeout: float | None = None) -> str:
    """Blocking completion. Adds token counts into `usage` ({'in','out'}) when given."""
    _llm_guard(model)
    with telemetry.timed(telemetry.LLM, "chat"):
        try:
            r = httpx.post(f"{settings.llm_base_url}/chat/completions", json=_payload(messages, model, as_json, max_tokens, temperature, False),
                           headers=_headers(), timeout=timeout or settings.llm_timeout)
        except httpx.TimeoutException as e:
            if timeout:  # the caller's own, shorter deadline ran out: that says the call was slow, not that the model is down
                raise
            raise _llm_failed(e, model) from e
        except httpx.TransportError as e:  # refused or reset
            raise _llm_failed(e, model) from e
        if r.status_code in (502, 503, 504):
            raise _llm_failed(f"the model's gateway answered HTTP {r.status_code}", model)
        r.raise_for_status()
        data = r.json()
    text = _THINK.sub("", data["choices"][0]["message"].get("content") or "").strip()
    _count(usage, data.get("usage"), messages, text)
    return text


def chat_stream(messages: list[dict], model: str = "", max_tokens: int = 1024, temperature: float = 0.1, usage: dict | None = None):
    """Yields content deltas."""
    out, reported = [], None
    _llm_guard(model)
    with telemetry.timed(telemetry.LLM, "stream"):
        try:
            with httpx.stream("POST", f"{settings.llm_base_url}/chat/completions", json=_payload(messages, model, False, max_tokens, temperature, True),
                              headers=_headers(), timeout=settings.llm_timeout) as r:
                if r.status_code in (502, 503, 504):
                    raise _llm_failed(f"the model's gateway answered HTTP {r.status_code}", model)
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
        except httpx.TransportError as e:  # refused, reset or timed out, before the first word or in the middle
            raise _llm_failed(e, model) from e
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
