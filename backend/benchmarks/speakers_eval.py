"""Speaker separation on VoxConverse (public, CC-BY-4.0): diarization error rate of app.parsing.speakers.

DER = (missed speech + false alarm + speaker confusion) / reference speech, in 10 ms frames, overlapping speech included,
with the usual 0.25 s collar around each reference boundary left out, and the best one-to-one mapping of speakers.

    python benchmarks/speakers_eval.py --max-minutes 60 --embedding wespeaker_en_voxceleb_resnet34.onnx --threshold 0.5
Data: one shard of https://huggingface.co/datasets/diarizers-community/voxconverse in data/bench/voxconverse.
"""
import argparse
import json
import pathlib
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app import parsing  # noqa: E402
from app.config import settings  # noqa: E402

D = pathlib.Path(__file__).resolve().parents[1] / "data"


def assign(cost):
    """Best one-to-one mapping (Hungarian, rows <= columns): column of each row, minimizing total cost."""
    n, m = cost.shape
    u, v, p, way = np.zeros(n + 1), np.zeros(m + 1), np.zeros(m + 1, dtype=int), np.zeros(m + 1, dtype=int)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = np.full(m + 1, np.inf), np.zeros(m + 1, dtype=bool)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], np.inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1, j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            p[j0] = p[way[j0]]
            j0 = way[j0]
    return {p[j] - 1: j - 1 for j in range(1, m + 1) if p[j]}


def der(ref, hyp, dur, collar=0.25, step=0.01):
    n = int(dur / step) + 1
    rs, hs = sorted({s for _, _, s in ref}), sorted({s for _, _, s in hyp})
    R, H, keep = np.zeros((len(rs), n), bool), np.zeros((max(1, len(hs)), n), bool), np.ones(n, bool)
    for a, b, s in ref:
        R[rs.index(s), int(a / step):int(b / step)] = True
        for edge in (a, b):
            keep[max(0, int((edge - collar) / step)):int((edge + collar) / step) + 1] = False
    for a, b, s in hyp:
        H[hs.index(s), int(a / step):int(b / step)] = True
    R, H = R[:, keep], H[:, keep]
    overlap = R.astype(np.int32) @ H.astype(np.int32).T  # frames shared by each reference and found speaker
    k = max(overlap.shape)
    sq = np.zeros((k, k))
    sq[:overlap.shape[0], :overlap.shape[1]] = overlap
    mapping = assign(-sq)
    correct = np.zeros(R.shape[1], np.int32)
    for i, j in mapping.items():
        if i < len(rs) and j < H.shape[0]:
            correct += (R[i] & H[j])
    nr, nh = R.sum(0), H.sum(0)
    miss, fa = np.maximum(0, nr - nh).sum(), np.maximum(0, nh - nr).sum()
    conf = (np.minimum(nr, nh) - correct).sum()
    return miss * step, fa * step, conf * step, nr.sum() * step


def main():
    import pyarrow.parquet as pq
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-minutes", type=float, default=60)
    ap.add_argument("--embedding", default="embedding.onnx")
    ap.add_argument("--threshold", default="0.5")
    ap.add_argument("--shard", default="dev-00004.parquet", help="file in data/bench/voxconverse")
    ap.add_argument("--fold", default="0", help="SPEAKER_MIN_SECONDS values to compare, from one pass over the audio")
    a = ap.parse_args()
    real = parsing._speaker_model
    parsing._speaker_model = lambda name: str(D / "models" / "speakers" / a.embedding) if name == "embedding.onnx" else real(name)
    recs, total = [], 0.0
    for batch in pq.ParquetFile(D / "bench" / "voxconverse" / a.shard).iter_batches(batch_size=1):
        x = batch.to_pylist()[0]
        audio = parsing.decode_audio(x["audio"]["bytes"], 3600)
        recs.append((x["audio"]["path"], audio, list(zip(x["timestamps_start"], x["timestamps_end"], x["speakers"]))))
        total += len(audio) / 16000
        if total >= a.max_minutes * 60:
            break
    print(f"{len(recs)} recordings, {total / 60:.1f} minutes, {sum(len({s for _, _, s in r}) for _, _, r in recs)} speakers in all")
    for th in [float(t) for t in a.threshold.split(",")]:
        settings.speaker_threshold = th
        parsing._diarizer.cache_clear()
        spent, raw = 0.0, []
        for name, audio, ref in recs:
            t0 = time.perf_counter()
            raw.append(parsing.speakers(audio, 0))
            spent += time.perf_counter() - t0
        for m in [float(x) for x in a.fold.split(",")]:
            tot, counts = np.zeros(4), []
            for (name, audio, ref), turns in zip(recs, raw):
                hyp = parsing.fold(turns, m)
                tot += np.array(der(ref, hyp, len(audio) / 16000))
                counts.append((len({s for _, _, s in ref}), len({s for _, _, s in hyp})))
            print(json.dumps({"shard": a.shard, "embedding": a.embedding, "threshold": th, "min_seconds": m, "der": round(float(tot[:3].sum() / tot[3]), 4), "missed": round(float(tot[0] / tot[3]), 4),
                              "false_alarm": round(float(tot[1] / tot[3]), 4), "confusion": round(float(tot[2] / tot[3]), 4), "real_time_factor": round(spent / total, 3),
                              "speaker_count_exact": sum(r == h for r, h in counts), "speaker_count_within_1": sum(abs(r - h) <= 1 for r, h in counts),
                              "counts_true_found": counts, "recordings": len(recs)}))


if __name__ == "__main__":
    main()
