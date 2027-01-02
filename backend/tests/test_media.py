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
    assert out.elements[0].text.startswith("[0:00:00] Welcome") and "[0:00:20] Stock accuracy" in out.elements[0].text  # every line says when it is said
    monkeypatch.setattr(parsing, "MARK_S", 30)
    assert "[0:00:20]" not in parsing.parse(b"x", "mp3").elements[0].text  # or only every so often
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


def test_a_speaker_heard_for_a_moment_is_folded_into_the_nearest_one():
    turns = [(0.0, 30.0, 0), (30.0, 31.5, 1), (32.0, 60.0, 2), (60.0, 61.0, 3), (61.0, 90.0, 0)]
    assert parsing.fold(turns, 0) == [(0.0, 30.0, 0), (30.0, 31.5, 1), (32.0, 60.0, 2), (60.0, 61.0, 3), (61.0, 90.0, 0)]
    assert parsing.fold(turns, 5) == [(0.0, 30.0, 0), (30.0, 31.5, 0), (32.0, 60.0, 1), (60.0, 61.0, 1), (61.0, 90.0, 0)]  # to the voice next to it, numbered again
    assert parsing.fold([(0.0, 2.0, 4), (2.0, 3.0, 7)], 5) == [(0.0, 2.0, 0), (2.0, 3.0, 0)] and parsing.fold([], 5) == []  # everyone is brief: the longest stays


def test_a_change_of_speaker_starts_a_labelled_line(monkeypatch):
    turns = [(0.0, 21.0, 0), (19.0, 45.0, 1), (50.0, 111.0, 0)]
    assert [parsing.who(a, b, turns) for a, b, _ in SPEECH] == [0, 1, 0, 0] and parsing.who(200, 210, turns) is None
    talk = [(a, b, t, parsing.who(a, b, turns)) for a, b, t in SPEECH]
    monkeypatch.setattr(parsing, "transcribe", lambda data: (talk, {"duration_s": 110, "language": "en", "speakers": 2}))
    out = parsing.parse(b"x", "mp3")
    assert out.elements[0].text == "Speaker 1: [0:00:00] Welcome to the quarterly review of the Harbour Lane warehouse. \nSpeaker 2: [0:00:20] Stock accuracy was ninety seven percent."
    assert out.elements[1].text.startswith("Speaker 1: [0:00:50] The forklift") and [e.section for e in out.elements] == ["at 0:00:00", "at 0:00:50", "at 0:01:35"]
    monkeypatch.setattr(parsing, "transcribe", lambda data: (talk, {"duration_s": 110, "language": "en", "speakers": 1}))
    assert "Speaker" not in parsing.parse(b"x", "mp3").elements[0].text  # one voice needs no label


def test_a_speaker_model_that_fails_its_fingerprint_is_not_saved(tmp_path, monkeypatch):
    import httpx
    monkeypatch.setattr(parsing.settings, "data_dir", str(tmp_path))
    class Sent:
        def __init__(self, parts): self.parts = parts
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_bytes(self): yield from self.parts
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Sent([b"not the model"]))
    with pytest.raises(RuntimeError, match="fingerprint"):
        parsing._speaker_model("embedding.onnx")
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Sent([bytes(1 << 20)] * 70))  # a server that never stops sending
    with pytest.raises(RuntimeError, match="larger than expected"):
        parsing._speaker_model("embedding.onnx")
    assert not list(tmp_path.rglob("*.onnx")) and not list(tmp_path.rglob("*.part"))


def scalable(size):
    from PIL import ImageFont
    for name in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):  # Windows, most Linux images
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass


def film(scenes, codec="mpeg4", seconds=6, pix_fmt="yuv420p", font=0) -> bytes:
    av = pytest.importorskip("av")
    from PIL import Image, ImageDraw, ImageFont
    face = scalable(font) if font else None
    buf = io.BytesIO()
    with av.open(buf, "w", format="mp4") as c:
        s = c.add_stream(codec, rate=2)
        s.width, s.height, s.pix_fmt, s.gop_size = 640, 360, pix_fmt, 2
        for text, colour in scenes:
            img = Image.new("RGB", (640, 360), colour)
            ImageDraw.Draw(img).text((40, 150), text, fill="black", font=face)
            for _ in range(seconds * 2):
                for p in s.encode(av.VideoFrame.from_image(img)):
                    c.mux(p)
        for p in s.encode():
            c.mux(p)
    return buf.getvalue()


def test_a_video_gives_one_picture_per_change_of_scene_at_its_time(monkeypatch):
    clip = film([("Budget 2031", "white"), ("Hiring plan", "yellow"), ("Risks", "cyan")])
    got = parsing.keyframes(clip, 24)
    assert [round(t / 6) for t, _ in got] == [0, 1, 2] and all(png[:4] == b"\x89PNG" for _, png in got)
    assert len(parsing.keyframes(clip, 2)) == 2 and parsing.keyframes(clip, 0) == []
    assert parsing.keyframes(b"ffconcat version 1.0\nfile /etc/passwd\n", 24) == []  # a playlist names other files: not opened
    monkeypatch.setattr(parsing, "VIDEO_CODECS", {"h264"})
    assert parsing.keyframes(clip, 24) == []  # a decoder that is not on the list is never handed the file
    monkeypatch.undo()
    monkeypatch.setattr(parsing, "transcribe", lambda data: (SPEECH, {"duration_s": 18, "language": "en"}))
    monkeypatch.setattr(parsing, "ocr", lambda png: "slide text")
    out = parsing.parse(clip, "mp4")
    pictures = [e for e in out.elements if e.kind == "image"]
    assert [e.section for e in pictures] == ["at 0:00:00", "at 0:00:06", "at 0:00:12"] and "slide text" in pictures[0].text
    assert out.media["frames"] == 3 and out.parser.endswith("+frames")
    assert not [e for e in parsing.parse(clip, "mp3").elements if e.kind == "image"]  # a sound file's pictures are not looked for
    silent = parsing.parse(clip, "mp4") if not monkeypatch.setattr(parsing, "transcribe", lambda data: (_ for _ in ()).throw(ValueError("This file has no sound track to transcribe"))) else None
    assert [e.kind for e in silent.elements] == ["image"] * 3 and "no sound track" in silent.warnings[0] and silent.media["duration_s"] == 12
    with pytest.raises(ValueError, match="no sound track"):
        parsing.parse(clip, "mp3")


def test_slides_that_share_a_background_are_told_apart_and_a_still_picture_is_one_frame():
    if not scalable(40):
        pytest.skip("needs a scalable font to draw slide-sized text")
    assert len(parsing.keyframes(film([("Budget 2031\nFreight costs rise", "white"), ("Hiring plan\nSix drivers by March", "white"), ("Risks\nThe bridge closes in May", "white")], font=40), 24)) == 3
    assert len(parsing.keyframes(film([("One slide", "white")] * 3, font=40), 24)) == 1


def test_frames_of_a_damaged_or_heavy_video_stay_within_the_limits(monkeypatch):
    clip = film([(f"Slide {i}", c) for i, c in enumerate(["white", "yellow", "cyan", "pink", "orange", "grey"])])
    damaged = clip[:len(clip) * 2 // 3] + bytes(200) + clip[len(clip) * 2 // 3 + 200:len(clip) - 4000]
    assert len(parsing.keyframes(damaged, 2)) <= 2  # what was read before the damage is thinned like any other result
    monkeypatch.setattr(parsing, "MAX_FRAME_BYTES", 1)
    assert len(parsing.keyframes(clip, 24)) == 1  # the candidates held in memory are capped, not only their number


def test_only_listed_decoders_are_reached_and_every_model_has_a_fingerprint():
    av = pytest.importorskip("av")
    clip = film([("A", "white")], codec="mjpeg", pix_fmt="yuvj420p", seconds=1)
    with av.open(io.BytesIO(clip), options=parsing._OPEN) as c:
        assert c.streams.video[0].codec_context.pix_fmt is None  # probing did not run the decoder that is not on the list
    assert parsing.keyframes(clip, 24) == []
    for name, (url, sha) in parsing.SPEAKER_MODELS.items():
        assert url.startswith("https://github.com/k2-fsa/sherpa-onnx/releases/download/") and len(sha) == 64 and int(sha, 16) >= 0, name


def test_a_recording_whose_tags_are_not_valid_text_is_still_decoded():
    pytest.importorskip("av")  # PyAV 18 raises on such a tag unless asked not to; PyAV 19 dropped that argument
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(bytes(32000))
    tag = b"INAM" + struct.pack("<I", 8) + b"\xff\xfe\xfa bad\x00"
    raw = bytearray(b.getvalue()[:36] + b"LIST" + struct.pack("<I", 4 + len(tag)) + b"INFO" + tag + b.getvalue()[36:])
    raw[4:8] = struct.pack("<I", len(raw) - 8)
    assert len(parsing.decode_audio(bytes(raw), 60)) == 16000
