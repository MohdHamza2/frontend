"""Image search on two public datasets (downloaded into benchmarks/data, not committed).

    python benchmarks/visual_eval.py flickr            Flickr30k 1K test split (nlphuji/flickr_1k_test_image_text_retrieval): the image model alone,
                                                       caption -> photo and photo -> caption, and the scores that separate a match from no match
    python benchmarks/visual_eval.py infovqa [N]       ViDoRe InfoVQA (vidore/infovqa_test_subsampled): N infographics indexed through the app with
                                                       VISUAL_SEARCH on, each question scored against the text results, the picture results and both
                                                       (needs pyarrow, which the app itself does not use)

Both are independent of this project: nothing in them was written for it.
"""
import csv
import io
import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
DATA = HERE / "data"
sys.path.insert(0, str(HERE.parent))


def pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(len(xs) * p))], 3)


def flickr():
    import numpy as np
    from huggingface_hub import hf_hub_download
    from app import providers
    repo, root = "nlphuji/flickr_1k_test_image_text_retrieval", DATA / "flickr1k"
    rows = list(csv.DictReader(open(hf_hub_download(repo, "test_1k_flickr.csv", repo_type="dataset", local_dir=root), encoding="utf-8")))
    z = zipfile.ZipFile(hf_hub_download(repo, "images_flickr_1k_test.zip", repo_type="dataset", local_dir=root))
    names = {Path(n).name: n for n in z.namelist()}
    t0 = time.perf_counter()
    img = np.array(providers.embed_images([z.read(names[r["filename"]]) for r in rows]))
    ms_image = (time.perf_counter() - t0) / len(rows) * 1000
    caps = [(i, c) for i, r in enumerate(rows) for c in json.loads(r["raw"])]
    t0 = time.perf_counter()
    txt = np.array([providers.embed_image_query(c) for _, c in caps])
    ms_text = (time.perf_counter() - t0) / len(caps) * 1000
    sim, own = txt @ img.T, np.array([i for i, _ in caps])
    rank = (sim > sim[np.arange(len(caps)), own][:, None]).sum(1)  # pictures scored above the caption's own picture
    t2i = {k: round(float((rank < k).mean()), 3) for k in (1, 5, 10)}
    i2t = {}
    for k in (1, 5, 10):  # a photo's five captions: is one of them in its top k
        top = np.argsort(-sim.T, axis=1)[:, :k]
        i2t[k] = round(float(np.mean([any(own[j] == i for j in top[i]) for i in range(len(rows))])), 3)
    match = sim[np.arange(len(caps)), own]
    # questions about documents, from this project's own benchmark: nothing in 1,000 holiday photos answers them
    other = [q["question"] for q in json.loads((HERE / "benchmark.json").read_text(encoding="utf-8"))]
    none = (np.array([providers.embed_image_query(q) for q in other]) @ img.T).max(1)
    out = {"images": len(rows), "captions": len(caps), "text_to_image": t2i, "image_to_text": i2t, "ms_per_image": round(ms_image), "ms_per_query": round(ms_text),
           "score_of_matching_pair": {"p05": pct(match, .05), "p25": pct(match, .25), "p50": pct(match, .5)},
           "best_score_for_unrelated_question": {"n": len(other), "p50": pct(none, .5), "p95": pct(none, .95), "max": round(float(none.max()), 3)}}
    for th in (0.24, 0.26, 0.27, 0.28, 0.29, 0.30):
        out[f"threshold_{th}"] = {"matches_kept": round(float((match >= th).mean()), 3), "unrelated_shown": round(float((none >= th).mean()), 3)}
    return out


def infovqa(n: int):
    import pyarrow.parquet as pq
    from PIL import Image
    from huggingface_hub import hf_hub_download
    os.environ.update(DATA_DIR=tempfile.mkdtemp(prefix="rag-visual-"), VISUAL_SEARCH="1", RATE_LIMIT_PER_MIN="1000000", VISION_MODEL="",
                      BOOTSTRAP_ADMIN_EMAIL="bench@example.test", BOOTSTRAP_ADMIN_PASSWORD="bench-password-123", WORKERS_INLINE="1")
    from fastapi.testclient import TestClient
    from app.main import app
    t = pq.read_table(hf_hub_download("vidore/infovqa_test_subsampled", "data/test-00000-of-00001.parquet", repo_type="dataset", local_dir=DATA / "infovqa"),
                      columns=["query", "image", "image_filename"]).slice(0, n).to_pylist()
    with TestClient(app) as c:
        tok = c.post("/api/v1/auth/login", data={"username": "bench@example.test", "password": "bench-password-123"}).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        c.patch("/api/v1/admin/org", headers=h, json={"quotas": {"max_docs": 100000, "max_storage_mb": 100000, "daily_queries": 1000000}})
        docs, refused, t0 = {}, [], time.perf_counter()
        for row in t:
            name = Path(row["image_filename"]).name
            if name in docs:
                continue
            # the dataset's file names do not always say what the bytes are (JPEG under .png, query strings): name each by its real format
            real = f"{len(docs):04d}.{Image.open(io.BytesIO(row['image']['bytes'])).format.lower().replace('jpeg', 'jpg')}"
            r = c.post("/api/v1/documents/upload-doc", headers=h, files={"file": (real, row["image"]["bytes"])}).json()
            if "document_id" not in r:  # refused at upload (size limit, type): not a retrieval miss
                refused.append(str(r.get("detail"))[:80])
                docs[name] = None
                continue
            docs[name] = r["document_id"]
            while c.get(f"/api/v1/documents/task/{r['task_id']}", headers=h).json()["status"] == "PROGRESS":
                time.sleep(0.3)
        index_s = time.perf_counter() - t0
        hit = {"text": 0, "pictures": 0, "either": 0}
        ms = []
        t = [row for row in t if docs[Path(row["image_filename"]).name]]
        for row in t:
            want = docs[Path(row["image_filename"]).name]
            t0 = time.perf_counter()
            out = c.post("/api/v1/search/explore", headers=h, json={"query": row["query"], "config": {"top_k": 5}}).json()
            ms.append((time.perf_counter() - t0) * 1000)
            a, b = want in [x["doc_id"] for x in out["final"][:5]], want in [x["doc_id"] for x in out["images"][:5]]
            hit["text"] += a
            hit["pictures"] += b
            hit["either"] += a or b
    return {"questions": len(t), "infographics": len([d for d in docs.values() if d]), "refused_at_upload": refused, "found_in_top_5": {k: round(v / len(t), 3) for k, v in hit.items()},
            "index_seconds_per_image": round(index_s / max(1, len(docs)), 1), "search_ms_p50": pct(ms, .5)}


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "flickr"
    print(json.dumps(flickr() if mode == "flickr" else infovqa(int(sys.argv[2]) if len(sys.argv) > 2 else 150), indent=1))
