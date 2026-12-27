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
