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

## A held-out shard, and folding brief speakers in (2 January 2027)

Two things were measured with `python benchmarks/speakers_eval.py --shard <file> --max-minutes 40 --fold 0,3,5,10,20,30`:
the same settings on a shard of the VoxConverse **test** split that nothing had been tuned on, and a repair for the
over-count. The repair (`parsing.fold`, `SPEAKER_MIN_SECONDS`): a speaker heard for less than so many seconds in the whole
recording is almost always a short stretch of another voice, so its turns go to the speaker of the nearest turn in time.

| Shard | Fold speakers under | DER | Wrong speaker | Speakers found / real, per recording |
|---|---|---|---|---|
| Development (5 recordings, 46 min, 35 speakers) | off (before) | 5.4% | 4.1% | 11/8, 1/1, 23/15, 1/1, 16/10 |
| | 3 s | 5.3% | 4.1% | 9/8, 1/1, 19/15, 1/1, 15/10 |
| | **5 s (used)** | **5.0%** | **3.8%** | **8/8, 1/1, 19/15, 1/1, 13/10** |
| | 10 s | 6.9% | 5.7% | 4/8, 1/1, 16/15, 1/1, 10/10 |
| | 20 s | 8.5% | 7.1% | 2/8, 1/1, 11/15, 1/1, 8/10 |
| **Test, held out** (3 recordings, 41 min, 22 speakers) | off (before) | 15.9% | 14.6% | 21/7, 18/6, 20/9 |
| | **5 s (used)** | **15.5%** | **14.3%** | **15/7, 10/6, 14/9** |
| | 10 s | 15.3% | 14.0% | 12/7, 8/6, 10/9 |
| | 20 s | 15.7% | 14.5% | 9/7, 7/6, 6/9 |

Reading it:

- **The 5.3% above was optimistic.** On recordings nothing was tuned on, 16% of speech is given to the wrong speaker or
  missed, three times the development figure, and the count was nearly three times too high (59 found for 22). Eight
  recordings in all is still a small sample; treat 5% to 16% as the range, not either end as the figure.
- **Folding at 5 seconds was chosen on the development shard** (lowest error there; 10 seconds merges real speakers in
  one recording, 8 down to 4) **and then checked on the test shard**: the count falls from 59 to 39 for 22 real speakers
  and the error does not rise (15.9% to 15.5%). It removes about half of the excess, not all of it.
- The count is still too high. The rest are not brief fragments but a voice split into two lasting clusters, which
  folding by duration cannot fix; a higher `SPEAKER_THRESHOLD` or a better speaker model would be the next thing to try.
- Someone who really speaks for under 5 seconds in a whole recording is now attributed to a neighbour. `SPEAKER_MIN_SECONDS=0`
  restores the old behaviour.
