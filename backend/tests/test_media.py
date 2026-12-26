"""Audio and video: decoding with a length cap, transcript passages cited by time, and the player's byte ranges."""
import io
import math
import struct
import wave

import pytest

from app import parsing

SPEECH = [(0.0, 20.0, "Welcome to the quarterly review of the Harbour Lane warehouse."), (20.0, 44.0, "Stock accuracy was ninety seven percent."),
          (50.0, 80.0, "The forklift lease for bay seven ends on the third of March."), (95.0, 110.0, "Next quarter we move the cold store to bay nine.")]


def tone(seconds: float, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i * 0.2))) for i in range(int(seconds * rate))))
    return buf.getvalue()


def test_decoding_stops_at_the_length_cap():
    pytest.importorskip("av")
    audio = parsing.decode_audio(tone(2), 60)
    assert abs(len(audio) - 32000) < 400 and abs(float(audio.max())) <= 1  # resampled to 16 kHz
    with pytest.raises(ValueError, match="longer than"):
        parsing.decode_audio(tone(70), 60)
    for bad in (b"not a recording at all" * 50, tone(2)[:60]):
        with pytest.raises(ValueError):
            parsing.decode_audio(bad, 60)


def test_a_playlist_cannot_point_the_decoder_at_another_file(tmp_path, monkeypatch):
    """An upload named .mp3 that is really a playlist would have another file on the server decoded into its transcript."""
    pytest.importorskip("av")
    (tmp_path / "victim.wav").write_bytes(tone(1))
    monkeypatch.chdir(tmp_path)
    for playlist in (b"ffconcat version 1.0\nfile victim.wav\n", b"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\nvictim.wav\n#EXT-X-ENDLIST\n"):
        with pytest.raises(ValueError, match="could not be read"):
            parsing.decode_audio(playlist, 60)


def test_a_frame_that_would_unpack_past_the_cap_is_refused_before_it_is_resampled(monkeypatch):
    """A second of sound declared at 1 Hz is 16,000 samples once resampled: a small file of them is gigabytes."""
    av = pytest.importorskip("av")

    class Never:
        def __init__(self, **kw): pass
        def resample(self, frame): raise AssertionError("resampled a frame that runs past the cap")

    monkeypatch.setattr(av, "AudioResampler", Never)
    with pytest.raises(ValueError, match="longer than"):
        parsing.decode_audio(tone(5, rate=1), 0)  # every frame here is past a cap of nothing: none may reach the resampler


def test_passages_carry_the_time_they_start_at(monkeypatch):
    monkeypatch.setattr(parsing, "transcribe", lambda data: (SPEECH, {"duration_s": 110, "language": "en"}))
    out = parsing.parse(b"x", "mp3")
    assert [e.section for e in out.elements] == ["at 0:00:00", "at 0:00:50", "at 0:01:35"] and out.media["duration_s"] == 110
    assert "ninety seven" in out.elements[0].text and "forklift" in out.elements[1].text
    assert parsing.stamp(3725.9) == "1:02:05"
    monkeypatch.setattr(parsing, "transcribe", lambda data: ([], {"duration_s": 5, "language": "en"}))
    with pytest.raises(ValueError, match="No speech"):
        parsing.parse(b"x", "mp3")


def test_a_recording_is_answered_from_and_played_by_time(admin, people, outsider, monkeypatch):
    hr, viewer = people
    monkeypatch.setattr(parsing, "SUPPORTED", parsing.SUPPORTED | {"wav"})
    monkeypatch.setattr(parsing, "transcribe", lambda data: (SPEECH, {"duration_s": 110, "language": "en"}))
    data = tone(1)
    doc = admin.upload("warehouse_review.wav", data, visibility="org").json()["document_id"]
    d = admin.get(f"/documents/{doc}").json()
    assert d["status"] == "ready" and d["meta"]["duration_s"] == 110 and d["meta"]["language"] == "en" and d["meta"]["parser"].startswith("whisper")
    got = viewer.ask("When does the forklift lease for bay seven end?")
    cited = next(s for s in got["sources"] if s["doc_id"] == doc and "forklift" in s["text"])
    assert cited["section"] == "at 0:00:50"

    def ranged(rng):
        return viewer.c.get(f"/api/v1/documents/{doc}/media", headers={**viewer.h, "Range": rng})

    whole = viewer.get(f"/documents/{doc}/media")
    assert whole.status_code == 200 and whole.headers["content-type"] == "audio/wav" and whole.content == data and whole.headers["accept-ranges"] == "bytes"
    part = ranged("bytes=100-199")
    assert part.status_code == 206 and part.content == data[100:200] and part.headers["content-range"] == f"bytes 100-199/{len(data)}"
    assert ranged("bytes=-50").content == data[-50:]
    assert ranged(f"bytes={len(data) + 5}-").status_code == 416
    assert ranged("bytes=" + "9" * 5000 + "-").status_code == 200  # not a range this server reads: the whole file, not an error
    played = [a for a in admin.get("/admin/audit", params={"action": "document.download"}).json() if a["detail"].get("doc_id") == doc]
    assert len(played) == 1  # one play, however many seeks
    assert outsider.get(f"/documents/{doc}/media").status_code == 404

    private = admin.upload("board_call.wav", data, visibility="private").json()["document_id"]
    assert admin.c.get(f"/api/v1/documents/{private}/media", headers={**admin.h, "Range": "bytes=1-"}).content == data[1:]
    assert [a for a in admin.get("/admin/audit", params={"action": "document.download"}).json() if a["detail"].get("doc_id") == private]  # skipping the first byte does not skip the audit
    assert viewer.get(f"/documents/{private}/media").status_code == 404  # the recording follows the document's permissions
    note = admin.upload("not_audio.md", b"A plain note about bay seven.").json()["document_id"]
    assert admin.get(f"/documents/{note}/media").status_code == 404
    for i in (doc, private, note):
        assert admin.delete(f"/documents/{i}").status_code == 200
