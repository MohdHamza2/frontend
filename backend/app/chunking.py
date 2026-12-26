"""Chunking strategies. Sizes are in characters.

auto      recursive splitting inside page + section boundaries (default)
recursive recursive splitting, boundaries ignored
fixed     fixed-size sliding window over the whole text
semantic  sentence groups split where adjacent-sentence embedding similarity drops
section   one group per section heading
page      one group per page
Tables are kept whole (split by rows with the header repeated) and code is split on definitions in every
strategy except `fixed`. With parent_child, small child chunks are indexed and point at a larger parent.
"""
import re
from dataclasses import dataclass

from .parsing import Element

SEPARATORS = ["\n\n", "\n", ". ", "; ", ", ", " "]


@dataclass
class Piece:
    text: str
    page: int = 0
    section: str = ""
    kind: str = "text"
    parent: int | None = None  # index into the parents list
    image: bytes | None = None  # the picture this piece describes, for the image index


def split_recursive(text: str, size: int, overlap: int, seps=SEPARATORS) -> list[str]:
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    for i, sep in enumerate(seps):
        if sep in text:
            parts, rest = text.split(sep), seps[i + 1:]
            break
    else:
        return [text[i:i + size] for i in range(0, len(text), max(1, size - overlap))]
    out, cur = [], ""
    for p in parts:
        cand = cur + sep + p if cur else p
        if len(cand) <= size:
            cur = cand
            continue
        if cur:
            out.append(cur)
        if len(p) > size:
            sub = split_recursive(p, size, overlap, rest)
            out.extend(sub[:-1])
            cur = sub[-1] if sub else ""
        else:
            tail = cur[-overlap:] if overlap and cur else ""
            tail = tail[tail.find(" ") + 1:] if " " in tail else ""  # start the overlap on a word boundary
            cur = (tail + sep + p) if tail and len(tail) + len(sep) + len(p) <= size else p
    if cur:
        out.append(cur)
    return [o.strip() for o in out if o.strip()]


def _hard(pieces: list[str], size: int) -> list[str]:
    """A table with one enormous row has nowhere good to split. It is cut anyway: no passage may be unbounded."""
    cap = max(4 * size, 8000)
    return [p[i:i + cap] for p in pieces for i in range(0, len(p), cap)]


def split_table(md: str, size: int) -> list[str]:
    lines = md.split("\n")
    if len(md) <= size or len(lines) < 4:
        return _hard([md], size)
    head, body, out, cur = lines[:2], lines[2:], [], []
    for row in body:
        if cur and sum(map(len, cur)) + len(row) + len(head[0]) + len(head[1]) > size:
            out.append("\n".join(head + cur))
            cur = []
        cur.append(row)
    if cur:
        out.append("\n".join(head + cur))
    return _hard(out, size)


_DEF = re.compile(r"^(?=(?:async\s+def|def|class|function|export\s|public\s|private\s|func\s|fn\s|impl\s)\b)", re.M)


def split_code(code: str, size: int) -> list[str]:
    blocks, out, cur = [b for b in _DEF.split(code) if b.strip()], [], ""
    for b in blocks:
        if len(cur) + len(b) <= size:
            cur += b
        else:
            if cur.strip():
                out.append(cur)
            if len(b) > size:
                parts = split_recursive(b, size, 0, ["\n\n", "\n", " "])
                out.extend(parts[:-1])
                cur = parts[-1] if parts else ""
            else:
                cur = b
    if cur.strip():
        out.append(cur)
    return [o.strip("\n") for o in out]


def split_semantic(text: str, size: int) -> list[str]:
    from . import providers
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n{2,}", text) if s.strip()]
    if len(sents) < 3:
        return split_recursive(text, size, 0)
    out = []
    for w in range(0, len(sents), 2000):  # windows bound the memory one document can take; a window edge is a forced break
        part = sents[w:w + 2000]
        vecs = providers.embed_dense(part)
        sims = [sum(a * b for a, b in zip(vecs[i], vecs[i + 1])) for i in range(len(part) - 1)]  # bge vectors are unit-norm
        cut = sorted(sims)[max(0, int(len(sims) * 0.25) - 1)] if sims else 0  # break at the 25% weakest transitions
        cur = part[0]
        for s, sim in zip(part[1:], sims):
            if sim <= cut or len(cur) + len(s) + 1 > size:
                out.append(cur)
                cur = s
            else:
                cur += " " + s
        out.append(cur)
    return [p for o in out for p in split_recursive(o, size, 0)]


def _groups(elements: list[Element], strategy: str) -> list[list[Element]]:
    """Group consecutive prose elements that may share a chunk; tables/code/images always stand alone."""
    def key(e: Element):
        if strategy == "page":
            return (e.page,)
        if strategy == "section":
            return (e.section,)
        if strategy in ("recursive", "semantic"):
            return ()
        return (e.page, e.section)

    groups: list[list[Element]] = []
    for e in elements:
        if e.kind == "text" and groups and groups[-1][0].kind == "text" and key(groups[-1][0]) == key(e):
            groups[-1].append(e)
        else:
            groups.append([e])
    return groups


def chunk(elements: list[Element], strategy: str = "auto", size: int = 800, overlap: int = 120, parent_child: bool = True) -> tuple[list[Piece], list[Piece]]:
    """Returns (parents, children). Children are what gets embedded; parents is empty without parent_child."""
    size, overlap = max(100, size), max(0, min(overlap, size // 2))
    if strategy == "fixed":
        text, step = "\n".join(e.text for e in elements), max(1, size - overlap)
        return [], [Piece(text[i:i + size], elements[0].page if elements else 0) for i in range(0, len(text), step) if text[i:i + size].strip()]

    def split(e_kind: str, text: str, n: int, ov: int) -> list[str]:
        if e_kind == "table":
            return split_table(text, n)
        if e_kind == "code":
            return split_code(text, n)
        if strategy == "semantic" and e_kind == "text":
            return split_semantic(text, n)
        return split_recursive(text, n, ov)

    parents, children = [], []
    for g in _groups(elements, strategy):
        first, text = g[0], "\n\n".join(e.text for e in g)
        if not parent_child or first.kind != "text":
            made = [Piece(t, first.page, first.section, first.kind) for t in split(first.kind, text, size if first.kind == "text" else size * 2, overlap)]
            if made and first.image:
                made[0].image = first.image
            children += made
            continue
        for ptext in split_recursive(text, size * 3, 0):
            kids = split(first.kind, ptext, size, overlap)
            if len(kids) <= 1:
                children.append(Piece(ptext, first.page, first.section))
                continue
            parents.append(Piece(ptext, first.page, first.section, "parent"))
            children += [Piece(k, first.page, first.section, "text", len(parents) - 1) for k in kids]
    # A heading whose body is a table/code block ends up alone; it matches queries on its words but carries no answer.
    kept = [c for c in children if not (c.kind == "text" and c.parent is None and c.section and c.text.strip().lstrip("# ").strip() == c.section.strip())]
    return parents, kept or children
