"""Claim-level checking of an answer against its sources with an entailment model: each sentence is read against the
few source passages closest to it, and comes back supported, contradicted or unverified with the passage that decided it."""
import math
import re
from functools import lru_cache

from . import providers
from .config import settings

DEFAULT_MODEL = "onnx-community/ModernBERT-base-nli-ONNX@257f45d1807508f060b054de8bd22ce03640ddd3"
# Calibration, per model file: (a, b) of P(not supported) = sigmoid(a * logit(1 - entailment) + b), for one claim and for a whole
# answer (from its weakest claim). Fitted on the train split of RAGTruth and checked on its test split by
# benchmarks/claims_eval.py; RESULTS_CLAIMS.md has the figures. A model that is not listed is used uncalibrated.
CAL: dict[str, dict[str, tuple[float, float]]] = {
    "onnx-community/ModernBERT-base-nli-ONNX": {"claim": (0.4061, -2.4663), "answer": (1.151, 0.9858)},  # 360 + 360 responses
    "onnx-community/ModernBERT-base-nli-ONNX:onnx/model_int8.onnx": {"claim": (0.5019, -2.2901), "answer": (1.1637, 1.2677)},  # 120 + 120 responses
}

_SENT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])|\n+")
_WORD = re.compile(r"[a-z0-9]+")


def _words(t: str) -> set[str]:
    return {w for w in _WORD.findall(t.lower()) if len(w) > 2 or w.isdigit()}


@lru_cache(maxsize=256)
def passages(text: str, size: int = 3) -> list[str]:
    """Overlapping runs of `size` sentences: short enough for an entailment model to read closely. A table's rows are kept
    with its header row, without which a row says nothing."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) >= 3 and sum(ln.lstrip().startswith("|") for ln in lines) >= 0.6 * len(lines):
        head = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith("|"))
        rows = [ln for ln in lines[head + 1:] if not re.fullmatch(r"[\s|:\-]+", ln)]
        before = " ".join(lines[:head])
        return [(before + "\n" if before else "") + "\n".join([lines[head]] + rows[i:i + 6]) for i in range(0, max(1, len(rows)), 6)]
    sents = [s.strip() for s in _SENT.split(text) if s and s.strip()]
    if len(sents) <= size:
        return [" ".join(sents)] if sents else []
    step = max(1, size - 1)
    return [" ".join(sents[i:i + size]) for i in range(0, len(sents) - size + 1, step)] + ([" ".join(sents[-size:])] if (len(sents) - size) % step else [])


def closest(claim: str, texts: list[str], k: int = 3, size: int = 3) -> list[tuple[int, str]]:
    """(index of the text, passage) for the k passages sharing most of the claim's words."""
    cw = _words(claim)
    scored = []
    for n, t in enumerate(texts):
        for p in passages(t, size):
            pw = _words(p)
            scored.append((len(cw & pw) / (1 + math.log(1 + len(pw))), n, p))
    scored.sort(key=lambda x: -x[0])
    return [(n, p) for _, n, p in scored[:k]]


def check(claims: list[tuple[str, list[str]]], k: int = 3, size: int = 3, model: str = "") -> list[dict]:
    """For each (claim, texts it may rest on): the best entailment and contradiction probabilities over its closest
    passages, with the passage and text index behind each. One batch for the whole answer."""
    picks = [closest(c, texts, k, size) for c, texts in claims]
    scores = iter(providers.nli([(p, c) for (c, _), pk in zip(claims, picks) for _, p in pk], model))
    out = []
    for pk in picks:
        got = [(*next(scores), n, p) for n, p in pk]
        e = max(got, key=lambda x: x[0], default=(0.0, 0.0, None, ""))
        c = max(got, key=lambda x: x[1], default=(0.0, 0.0, None, ""))
        out.append({"entail": e[0], "contra": c[1], "source": e[2], "quote": e[3], "against": c[2], "against_quote": c[3]})
    return out


def contradiction(a: str, b: str, model: str = "", per_side: int = 4, same: float | None = None) -> dict:
    """How strongly two passages contradict each other. The sentences of each that share most words with the other are
    read against the closest part of it; the strongest contradiction comes back with the two pieces of text behind it.

    An entailment model takes for granted that both texts describe the same thing. Two studies, two sites or two years
    do not, and it calls their differences contradictions. So a reading counts only when at least `same` of the content
    words of the shorter text are in the other (settings.nli_same_subject; measured in benchmarks/RESULTS_CONTRADICTION.md)."""
    from .rag import _STOP  # rag imports this module
    same = settings.nli_same_subject if same is None else same
    claims, sides = [], []
    for x, y, side in ((a, b, "b"), (b, a, "a")):  # sentences of y, read against x
        wx = _words(x)
        ranked = sorted(((len(_words(s) & wx), s.strip()) for s in _SENT.split(y) if s and len(_words(s)) >= 4), reverse=True)[:per_side]
        claims += [(s, [x]) for n, s in ranked if n >= 3]
        sides += [side for n, _ in ranked if n >= 3]
    read = []
    for g, (sent, _), side in zip(check(claims, k=1, model=model), claims, sides):
        ws, wq = _words(sent) - _STOP, _words(g["against_quote"] or "") - _STOP
        read.append((g["contra"], len(ws & wq) / max(1, min(len(ws), len(wq))), sent, side, g["against_quote"] or ""))
    best = max((r for r in read if r[1] >= same), key=lambda r: r[0], default=None)
    if not best:
        return {"score": 0.0, "a_text": "", "b_text": "", "read": [(round(r[0], 3), round(r[1], 3)) for r in read]}
    score, shared, sent, side, quote = best
    return {"score": round(score, 3), "shared": round(shared, 3), "a_text": sent if side == "a" else quote, "b_text": sent if side == "b" else quote,
            "read": [(round(r[0], 3), round(r[1], 3)) for r in read]}


def _fit(kind: str, p: float, model: str) -> float:
    cal = CAL.get(re.sub(r"@[^:]*", "", model or settings.nli_model), {}).get(kind)
    if not cal:
        return p
    q = min(1 - 1e-6, max(1e-6, 1 - p))
    return 1 - 1 / (1 + math.exp(-max(-30.0, min(30.0, cal[0] * math.log(q / (1 - q)) + cal[1]))))


def support(entail: float, model: str = "") -> float:
    """The probability that a claim with this entailment score is supported by its source."""
    return round(_fit("claim", entail, model), 3)


def answer_support(supports: list[float], model: str = "") -> float:
    """The probability that every claim of an answer is supported, from its weakest claim."""
    return round(_fit("answer", min(supports), model), 3) if supports else 0.0
