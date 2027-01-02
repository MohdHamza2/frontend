"""How well are recordings transcribed, and does a citation's time point at the right place?

    python benchmarks/audio_eval.py [--n 100] [--model small]        (needs requirements-audio.txt)

Public data: LibriSpeech test-clean (openslr/librispeech_asr, CC-BY-4.0), read English audiobooks; utterances are taken
in runs of ten spread evenly across the 2,620 of the split, so about ten speakers are covered. Three things are measured:

  WORD ERROR RATE  each utterance transcribed on its own, against its reference text. Lower-cased, punctuation removed;
                   no number normalisation, so "1899" against "eighteen ninety nine" counts as errors (published
                   Whisper figures use a normaliser that forgives these, so this figure is a little stricter).
  CITATION TIME    the utterances joined into one long recording with a second of silence between them, and ingested
                   the way an upload is. For each utterance: the passage that contains its words, and how far that
                   passage's cited time is from where the utterance really starts.
  TIME MARKS       the same recording with a time mark in front of every line of speech, and with one every ten seconds:
                   how far the mark that app.trust.said_at picks for an utterance is from where it really starts, and
                   whether the marks change which passage the embedding model finds for the utterance's words.
  SPEED            seconds of audio transcribed per second, on this machine.
"""
import argparse
import io
import json
import os
import re
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="ragaudio-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np  # noqa: E402

CACHE = Path(__file__).resolve().parent.parent / "data" / "bench" / "librispeech"
ROWS = "https://datasets-server.huggingface.co/rows?dataset=openslr%2Flibrispeech_asr&config=clean&split=test&offset={}&length={}"
PAGE = 10  # consecutive utterances fetched together (one speaker); pages are spread evenly over the split


def get(url: str) -> bytes:
    for wait in (0, 20, 40, 80, 160):  # the dataset viewer limits how fast it is asked
        time.sleep(wait)
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "audio-eval"}), timeout=120).read()
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
    raise RuntimeError("the dataset viewer kept answering 429")


def utterances(n: int) -> list[tuple[str, bytes]]:
    CACHE.mkdir(parents=True, exist_ok=True)
    pages = -(-n // PAGE)
    out = []
    for p in range(pages):
        off = p * (2620 // pages)
        page = CACHE / f"page_{off}.json"
        if not page.exists():
            rows = [r["row"] for r in json.loads(get(ROWS.format(off, PAGE)))["rows"]]
            for r in rows:
                (CACHE / f"{r['id']}.audio").write_bytes(get(r["audio"][0]["src"]))  # the links expire: fetched at once
            page.write_text(json.dumps([{"id": r["id"], "text": r["text"]} for r in rows]), encoding="utf-8")
        out += [(r["text"], (CACHE / f"{r['id']}.audio").read_bytes()) for r in json.loads(page.read_text(encoding="utf-8"))]
    return out[:n]


def words(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]+", " ", s.lower()).split()


def errors(ref: list[str], hyp: list[str]) -> int:
    """Word-level edit distance."""
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i]
        for j, h in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--model", default="")
    ap.add_argument("--marks-only", action="store_true", help="skip the word error rate and speed of single utterances")
    a = ap.parse_args()
    from app import parsing
    from app.config import settings
    if a.model:
        settings.transcribe_model = a.model
    data = utterances(a.n)
    parsing.transcribe(data[0][1])  # load the model outside the timing

    wrong = total = 0
    audio_s, t0, clips = 0.0, time.perf_counter(), []
    for ref, blob in data:
        if a.marks_only:
            clips.append(parsing.decode_audio(blob, 3600))
            continue
        segs, info = parsing.transcribe(blob)
        r = words(ref)
        wrong += errors(r, words(" ".join(s[2] for s in segs)))
        total += len(r)
        audio_s += info["duration_s"]
        clips.append(parsing.decode_audio(blob, 3600))
    took = time.perf_counter() - t0
    print(f"model {settings.transcribe_model}, {len(data)} utterances, {audio_s / 60:.1f} minutes of audio")
    if not a.marks_only:
        print(f"WORD ERROR RATE: {wrong}/{total} = {wrong / total:.2%}")
        print(f"SPEED: {audio_s / took:.1f} seconds of audio per second ({took:.0f} s for {audio_s:.0f} s)")

    starts, parts, at = [], [], 0.0
    for c in clips:
        starts.append(at)
        parts += [c, np.zeros(16000, dtype=np.float32)]
        at += len(c) / 16000 + 1
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes((np.concatenate(parts) * 32767).astype("<i2").tobytes())
    t0 = time.perf_counter()
    segs, meta = parsing.transcribe(buf.getvalue())
    took = time.perf_counter() - t0
    real, parsing.transcribe = parsing.transcribe, lambda blob: (segs, dict(meta))  # one transcription, laid out three ways
    from app import providers, trust
    refs = np.array(providers.embed_dense([ref for ref, _ in data]))
    print("\nTIME MARKS (seconds from the cited moment to where the utterance starts; found by search = the passage holding the utterance is the nearest to its words)")
    for label, every in (("no marks inside a passage (before)", 10 ** 9), ("a mark every 10 s", 10), ("a mark on every line (used)", 0)):
        parsing.MARK_S = every
        els = parsing.parse(buf.getvalue(), "wav").elements
        vecs = np.array(providers.embed_dense([e.text for e in els]))
        off, top = [], 0
        for n, ((ref, _), start) in enumerate(zip(data, starts)):
            r = set(words(ref))
            best = max(range(len(els)), key=lambda i: len(r & set(words(trust.unmarked(els[i].text)))))
            if len(r & set(words(trust.unmarked(els[best].text)))) / len(r) < 0.6:
                continue
            at = trust.said_at(els[best].text, ref, trust.unmarked(els[best].text))
            off.append(start - at)
            top += int(np.argmax(vecs @ refs[n])) == best
        late = sorted(abs(d) for d in off)
        print(f"  {label}: median {statistics.median(late):.1f}, 9 in 10 within {late[int(len(late) * 0.9)]:.0f}, largest {late[-1]:.0f}; found by search {top}/{len(off)}")
    parsing.transcribe, parsing.MARK_S = real, 10 ** 9
    out = parsing.parse(buf.getvalue(), "wav")
    passages = [(sum(int(x) * m for x, m in zip(e.section[3:].split(":"), (3600, 60, 1))), set(words(e.text))) for e in out.elements]
    off, found = [], 0
    for (ref, _), start in zip(data, starts):
        r = set(words(ref))
        t, overlap = max(((t, len(r & w) / len(r)) for t, w in passages), key=lambda x: x[1])
        if overlap >= 0.6:
            found += 1
            off.append(start - t)  # the passage starts at or before the utterance it contains
    inside = sum(-2 <= d <= parsing.WINDOW_S + 15 for d in off)
    print(f"\nCITATION TIME: one recording of {at / 60:.1f} minutes, {len(out.elements)} passages, ingested in {took:.0f} s")
    print(f"  utterances found in a passage: {found}/{len(data)}")
    print(f"  cited time is in the {parsing.WINDOW_S} s before the utterance starts (the passage that holds it): {inside}/{found}")
    print(f"  seconds from the cited time to the utterance: median {statistics.median(off):.0f}, largest {max(off):.0f}, smallest {min(off):.0f}")


if __name__ == "__main__":
    main()
