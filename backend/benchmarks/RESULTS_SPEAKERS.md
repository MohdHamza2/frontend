# Telling speakers apart in a recording

`python benchmarks/speakers_eval.py --max-minutes 20 --embedding <file> --threshold <t>`, run 30 December 2026 on this
machine. The data is VoxConverse (public, CC-BY-4.0, huggingface.co/datasets/diarizers-community/voxconverse): debates and
news clips from YouTube with every speaker turn marked by people. One shard of the development set was used: 3 recordings,
33.1 minutes, 24 speakers in all.

Diarization error rate (DER) is missed speech plus false alarm plus speech given to the wrong speaker, over the reference
speech, in 10 ms frames, overlapping speech included, with the usual 0.25 s collar around each boundary.

| Speaker model | Threshold | DER | Missed | False alarm | Wrong speaker | Speaker count exact | within one | Time / audio length |
|---|---|---|---|---|---|---|---|---|
| **WeSpeaker ResNet34 (used)** | **0.5 (used)** | **5.3%** | 0.4% | 0.8% | 4.1% | 1 of 3 | 1 of 3 | 0.22 |
| WeSpeaker ResNet34 | 0.7 | 6.1% | 0.4% | 0.8% | 5.0% | 1 of 3 | 3 of 3 | 0.18 |
| WeSpeaker ResNet34 | 0.9 | 6.5% | 0.4% | 0.8% | 5.4% | 1 of 3 | 2 of 3 | 0.16 |
| NeMo TitaNet small | 0.5 | 20.1% | 0.4% | 0.8% | 18.9% | 1 of 3 | 1 of 3 | 0.09 |

Segmentation is pyannote-segmentation-3.0 in every row. The times were taken while another benchmark ran.

Reading it:

- Most speech goes to the right speaker, but the number of speakers is over-counted: short stretches of one voice are
  split off as extra speakers. A three-minute cut of one recording with 4 speakers came out as 5 in the application. A
  higher `SPEAKER_THRESHOLD` counts better and attributes slightly worse; three recordings cannot separate 5.3% from 6.1%.
- Three recordings are a small sample, all English, all broadcast quality. Meetings with poor microphones and other
  languages were not measured.
- The threshold was chosen from this table, so the row is not a held-out result.
- Speakers are numbered within one recording ("Speaker 2"). Nobody is named, and the same person in two recordings is not
  matched.
