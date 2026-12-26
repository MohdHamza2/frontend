# Self-tuning retrieval on a public benchmark

`python benchmarks/tuning_eval.py --api http://localhost:8014 --data benchmarks/data/nfcorpus`, run 26 December 2026 on a fresh
instance (PostgreSQL, a Qdrant server). NFCorpus is a public BEIR dataset: 3,633 medical abstracts, 323 test questions with
relevance judgments made by others. Nothing was tuned on it. Retrieval only, no language model. Indexing took 484 s, the tuning
run 1,250 s (3,876 retrievals), on a laptop that was also running a test suite.

The tuner picks on the 162 even-numbered questions and checks on the 161 odd-numbered ones. Score: nDCG@5 of a question's
evidence, 0 when the question was refused. Every question here has an answer, so "right refusals" is the share not refused.

| Settings | Tuning half | Held-out half | Held-out recall@5 | Held-out not refused | Median ms |
|---|---|---|---|---|---|
| hybrid, rerank on, refuse-when-thin on (current default) | 0.537 | 0.586 | 0.110 | 0.907 | 565 |
| hybrid, rerank on, refuse-when-thin off | 0.550 | 0.604 | 0.117 | 1.000 | 617 |
| hybrid, rerank off, refuse-when-thin on (picked on the tuning half) | 0.556 | 0.566 | 0.126 | 1.000 | 42 |
| hybrid, rerank off, refuse-when-thin off | 0.555 | 0.565 | 0.126 | 1.000 | 42 |
| dense, rerank on, refuse-when-thin on | 0.537 | 0.557 | 0.101 | 0.882 | 566 |
| dense, rerank on, refuse-when-thin off | 0.555 | 0.575 | 0.111 | 1.000 | 390 |
| dense, rerank off, refuse-when-thin on | 0.539 | 0.559 | 0.117 | 1.000 | 20 |
| dense, rerank off, refuse-when-thin off | 0.539 | 0.559 | 0.117 | 1.000 | 28 |
| sparse, rerank on, refuse-when-thin on | 0.543 | 0.562 | 0.106 | 0.870 | 413 |
| sparse, rerank on, refuse-when-thin off | 0.554 | 0.582 | 0.111 | 0.944 | 400 |
| sparse, rerank off, refuse-when-thin on | 0.509 | 0.527 | 0.104 | 0.944 | 26 |
| sparse, rerank off, refuse-when-thin off | 0.509 | 0.527 | 0.104 | 0.944 | 29 |

**Outcome: no change recommended.** The settings that won on the tuning half (hybrid without reranking) scored 0.020 lower than
the current default on the held-out half, so the tuner kept the default and said why.

How to read it:

- **The check did its job.** Picking by the tuning half alone would have switched to settings that are worse on unseen
  questions by this measure. The same configuration scores 0.05 apart on the two halves, which is larger than the gap between
  most configurations: with about 160 questions a half, differences of 0.02 are noise.
- **It also left a gain on the table.** "Hybrid, rerank on, refuse-when-thin off" was the best on the held-out half (+0.018) and
  refused nothing, which agrees with the earlier finding that the refusal threshold wrongly refuses some of these questions
  (`RESULTS_NFCORPUS.md`). It was 0.006 behind on the tuning half, so it was not the one put to the check. The tuner checks one
  candidate, by design: checking several against the same held-out questions would be choosing on them.
- **Speed is on the table too, and is the person's call.** Without reranking a search takes 42 ms instead of 565 ms, for 0.020
  less nDCG@5 and slightly higher recall@5 on the held-out half. The tuner recommends a faster setting only when quality is
  within 0.01; the page shows the whole table so an admin can take that trade knowingly.
- No significance test beyond the tuner's own resampling was run, and this is one dataset.
