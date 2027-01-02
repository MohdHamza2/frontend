# Transcription and time-stamped citations

`python benchmarks/audio_eval.py --n 100`, run 26 December 2026 on this laptop's CPU with the default model (`small`, 8-bit).

Public data: LibriSpeech test-clean (`openslr/librispeech_asr`, CC-BY-4.0), 100 utterances in runs of ten spread across the
split (14.8 minutes, about ten speakers). It is read English from audiobooks in quiet conditions: the easy case. Meetings with
several speakers, accents, noise or other languages were not measured and will be worse.

| Measure | Result |
|---|---|
| Word error rate, each utterance on its own | 62 errors in 2,328 words: **2.66%** |
| Speed, short clips one at a time | 2.7 seconds of audio per second |
| Speed, one 16.5-minute recording as an upload is ingested | 142 s: **7.0 seconds of audio per second** |
| Utterances found in the passage that should hold them | 100 / 100 |
| Cited time is within the 45 s before the utterance starts | 94 / 100 |
| Seconds from the cited time to where the utterance starts | median 19, largest 42, smallest −6 |

How to read it:

- **Word error rate** is lower-cased with punctuation removed and no number normalisation, which is slightly stricter than the
  normaliser published Whisper figures use. Published figures for this model size on this set are of the same order (recalled,
  not re-checked for this report).
- **A citation points at the passage, not the sentence.** A passage is 45 seconds, so what was asked about is said, at the
  median, 19 seconds after the cited time. The six utterances outside the window straddle two passages: they start up to
  6 seconds before the time cited for them.
- **Speed**: an hour-long recording takes about 9 minutes of one worker's CPU at this rate. Short clips are slower per second
  because each is padded to the model's 30-second window.

Also checked by hand in the running app (not part of the script): a 108-second recording uploaded through the API was indexed in
18 s into three passages; a search for the first words of an utterance that starts at 79 s returned the passage cited "at
0:00:47"; the document page opened with the player at 47 s and moved to 94 s when the passage "at 0:01:34" was selected.

## A clock on every line (2 January 2027)

Each line of a transcript now starts with the time it is said (`[0:12:41]`). A claim the entailment model finds supported
by a recording is cited at the mark in front of the line that supports it, not at the start of the 45-second passage.

`python benchmarks/audio_eval.py --n 100 --marks-only`: the same 100 utterances, joined into one recording and transcribed
once, then laid out three ways. "Off by" is the distance from the time `trust.said_at` gives for an utterance to where the
utterance really starts. "Found by search" is whether the passage holding the utterance is the nearest one to its words
for the embedding model, which is what the marks could have hurt.

| Transcript layout | Off by, median | 9 in 10 within | Largest | Found by search |
|---|---|---|---|---|
| No marks inside a passage (before) | 18.7 s | 37 s | 42 s | 82 / 100 |
| A mark every 10 s | 4.9 s | 11 s | 17 s | 82 / 100 |
| **A mark on every line (used)** | **0.8 s** | **6 s** | **14 s** | **82 / 100** |

Reading it:

- **A citation now lands within a second of the words at the median**, and the marks cost search nothing on this set.
- The largest errors are utterances the transcriber joined into one long line: the mark is at the start of that line.
- The test gives `said_at` the utterance's own words. In the product the claim is the answer's sentence and the line is
  chosen from the entailment model's quote, so a paraphrased claim can land on a neighbouring line. That path is covered by
  a unit test, not by this measurement.
- A claim with no entailment verdict (the model switched off, or the word check alone) is still cited at the passage.
- Recordings indexed before this change have no marks; re-index them to get line-level times.
