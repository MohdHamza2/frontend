"""Qdrant: one multi-tenant collection with a dense and a sparse (BM25/IDF) named vector per chunk.

Every query is filtered by org + workspace + ACL principals inside Qdrant, so permission checks happen
at retrieval time, not after it.
"""
import contextlib
import threading
import time
from functools import lru_cache

from qdrant_client import QdrantClient, models as qm

from . import providers
from .config import settings

COLLECTION = "chunks"
IMAGES = "images"  # one CLIP vector per picture, same payload and filters as the chunk it belongs to
# embedded (local) Qdrant is not thread-safe. A server is, and there the lock would run every search in the process one
# after another and let one hanging call block them all, so it is a no-op.
_lock = contextlib.nullcontext() if settings.qdrant_url else threading.Lock()
_down_until = 0.0


class Unavailable(RuntimeError):
    """The vector store did not answer a moment ago."""


def mark_down(seconds: float = 5):
    """A call to a vector store that is gone takes seconds to fail (name lookup, connect). After one failure the next calls
    fail at once for a few seconds instead of each occupying a request thread for that long."""
    global _down_until
    _down_until = time.monotonic() + seconds


_init_lock = threading.Lock()


def client() -> QdrantClient:
    if time.monotonic() < _down_until:
        raise Unavailable("The vector store is not answering")
    # lru_cache alone lets two first callers (startup warm-up and a request) both create the collection: a 409 from a server
    with _init_lock:
        return _client()


@lru_cache
def _client() -> QdrantClient:
    c = QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key or None) if settings.qdrant_url \
        else QdrantClient(path=str(settings.data / "qdrant"))
    if not c.collection_exists(COLLECTION):
        c.create_collection(
            COLLECTION,
            vectors_config={"dense": qm.VectorParams(size=providers.dense_dim(), distance=qm.Distance.COSINE)},
            sparse_vectors_config={"sparse": qm.SparseVectorParams(modifier=qm.Modifier.IDF)},
        )
        _index(c, COLLECTION)
    return c


def _index(c: QdrantClient, name: str):
    for field, schema in [("org_id", qm.KeywordIndexParams(type="keyword", is_tenant=True)), ("workspace_id", "integer"),
                          ("doc_id", "integer"), ("acl", "keyword"), ("kind", "keyword"), ("suspicious", "bool"), ("superseded", "bool")]:
        try:  # payload indexes are a no-op in embedded mode
            c.create_payload_index(name, field, field_schema=schema)
        except Exception:
            pass


_images: bool = False  # the image collection is known to exist. Only "yes" is remembered for good: another process (a worker) may create it at any time
_images_asked = 0.0


def has_images(create: bool = False) -> bool:
    """Deleting and permission changes must reach the pictures too, also after VISUAL_SEARCH was switched off again, so this
    asks the store instead of the setting."""
    global _images, _images_asked
    if _images or (not create and time.monotonic() - _images_asked < 30):  # "not there" is asked again after 30 s, not on every search
        return _images
    c = client()
    with _init_lock:
        _images, _images_asked = c.collection_exists(IMAGES), time.monotonic()
        if not _images and create:
            try:
                c.create_collection(IMAGES, vectors_config=qm.VectorParams(size=len(providers.embed_image_query("x")), distance=qm.Distance.COSINE))
            except Exception:  # another replica created it in the same moment
                if not c.collection_exists(IMAGES):
                    raise
            _index(c, IMAGES)
            _images = True
    return _images


def _collections() -> list[str]:
    return [COLLECTION, IMAGES] if has_images() else [COLLECTION]


def upsert_images(points: list[dict]):
    """points: {id, vector, payload}; the id is the chunk the picture belongs to."""
    has_images(create=True)
    with _lock:
        client().upsert(IMAGES, [qm.PointStruct(id=p["id"], vector=p["vector"], payload=p["payload"]) for p in points])


def search_images(vector: list[float], flt: qm.Filter, limit: int) -> list[dict]:
    if not has_images():
        return []
    with _lock:
        res = client().query_points(IMAGES, query=vector, query_filter=flt, limit=limit, with_payload=True)
    return [{"chunk_id": p.payload["chunk_id"], "score": float(p.score), **p.payload} for p in res.points]


def upsert(points: list[dict]):
    """points: {id, dense, sparse:(indices, values), payload}"""
    with _lock:
        client().upsert(COLLECTION, [qm.PointStruct(
            id=p["id"], payload=p["payload"],
            vector={"dense": p["dense"], "sparse": qm.SparseVector(indices=p["sparse"][0], values=p["sparse"][1])}) for p in points])


def set_acl(doc_id: int, acl: list[str]):
    """Keep the retrieval-time filter in step with the database."""
    for name in _collections():
        with _lock:
            client().set_payload(name, payload={"acl": acl}, points=qm.Filter(must=[qm.FieldCondition(key="doc_id", match=qm.MatchValue(value=doc_id))]))


def retire(doc_id: int, acl: list[str]):
    """A version that was replaced stays in the index for "as of" questions, marked so that ordinary searches skip it."""
    for name in _collections():
        with _lock:
            client().set_payload(name, payload={"superseded": True, "acl": acl}, points=qm.Filter(must=[qm.FieldCondition(key="doc_id", match=qm.MatchValue(value=doc_id))]))


def delete_doc(doc_id: int):
    for name in _collections():
        with _lock:
            client().delete(name, qm.FilterSelector(filter=qm.Filter(must=[qm.FieldCondition(key="doc_id", match=qm.MatchValue(value=doc_id))])))


def count(org_id: int, doc_id: int | None = None) -> int:
    must = [qm.FieldCondition(key="org_id", match=qm.MatchValue(value=str(org_id)))]
    if doc_id is not None:
        must.append(qm.FieldCondition(key="doc_id", match=qm.MatchValue(value=doc_id)))
    with _lock:
        return sum(client().count(name, count_filter=qm.Filter(must=must), exact=True).count for name in _collections())


def build_filter(org_id: int, workspace_id: int, principals: list[str] | None, doc_ids: list[int] | None = None,
                 kinds: list[str] | None = None, exclude_suspicious: bool = True, history: bool = False) -> qm.Filter:
    """`history` lets replaced versions through; the caller then names the documents (the versions that stood at a date)."""
    must = [qm.FieldCondition(key="org_id", match=qm.MatchValue(value=str(org_id))),
            qm.FieldCondition(key="workspace_id", match=qm.MatchValue(value=workspace_id))]
    if principals is not None:
        must.append(qm.FieldCondition(key="acl", match=qm.MatchAny(any=principals)))
    if doc_ids:
        must.append(qm.FieldCondition(key="doc_id", match=qm.MatchAny(any=doc_ids)))
    if kinds:
        must.append(qm.FieldCondition(key="kind", match=qm.MatchAny(any=kinds)))
    must_not = [qm.FieldCondition(key="suspicious", match=qm.MatchValue(value=True))] if exclude_suspicious else []
    if not history:
        must_not.append(qm.FieldCondition(key="superseded", match=qm.MatchValue(value=True)))
    return qm.Filter(must=must, must_not=must_not or None)


def neighbours(chunk_id: str, flt: qm.Filter, limit: int) -> list[dict]:
    """The passages most like a stored one, by its own vector (nothing is embedded again)."""
    with _lock:
        res = client().query_points(COLLECTION, query=chunk_id, using="dense", query_filter=flt, limit=limit, with_payload=True)
    return [{"chunk_id": p.payload["chunk_id"], "score": float(p.score), **p.payload} for p in res.points]


def search(mode: str, dense: list[float], sparse: tuple[list[int], list[float]], flt: qm.Filter, limit: int) -> list[dict]:
    """mode: dense | sparse | hybrid (reciprocal rank fusion of both). Returns [{chunk_id, score, **payload}]."""
    sv = qm.SparseVector(indices=sparse[0], values=sparse[1])
    with _lock:
        if mode == "dense":
            res = client().query_points(COLLECTION, query=dense, using="dense", query_filter=flt, limit=limit, with_payload=True)
        elif mode == "sparse":
            res = client().query_points(COLLECTION, query=sv, using="sparse", query_filter=flt, limit=limit, with_payload=True)
        else:
            res = client().query_points(
                COLLECTION,
                prefetch=[qm.Prefetch(query=dense, using="dense", filter=flt, limit=limit * 2),
                          qm.Prefetch(query=sv, using="sparse", filter=flt, limit=limit * 2)],
                query=qm.FusionQuery(fusion=qm.Fusion.RRF), limit=limit, with_payload=True)
    return [{"chunk_id": p.payload["chunk_id"], "score": float(p.score), **p.payload} for p in res.points]
