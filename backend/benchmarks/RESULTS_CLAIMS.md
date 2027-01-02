# Checking each claim of an answer against its sources

`python benchmarks/claims_eval.py --n 120 --methods lexical,modern`, run 30 December 2026 on this machine. The data is
RAGTruth (public, github.com/ParticleMedia/RAGTruth): answers that 2023 language models wrote for question answering,
summarising and data-to-text tasks, with the hallucinated spans marked by people. A sentence counts as hallucinated when a
marked span overlaps it. Nothing here was written for this project.

Each method gives every sentence of an answer a score against the answer's source. The train split (360 answers, 2,597
sentences, 275 hallucinated) is used only to fit the two calibration constants; every figure below is on the test split
(360 answers, 2,455 sentences, 195 hallucinated).

## Result

| Method | AUROC | Question answering | Summaries | Data to text | Time per sentence |
|---|---|---|---|---|---|
| Word check (what answers had before: shared content words and figures) | 0.708 | 0.783 | 0.621 | 0.635 | 0.1 ms |
| **Entailment model (`onnx-community/ModernBERT-base-nli-ONNX`, full precision), now the default** | **0.791** | **0.884** | 0.699 | 0.753 | 372 ms, with another benchmark running |

The model reads each claim against the three passages of its sources that share most words with it (three sentences each,
a table's header kept with its rows) and keeps the best.

## What a flag means

A claim is shown as "Not confirmed" when its calibrated support is below `NLI_SUPPORT` (0.85).

| Flagged below | Precision | Recall | Precision, question answering only | Recall, question answering only |
|---|---|---|---|---|
| 0.90 | 0.17 | 0.75 | 0.22 | 0.90 |
| **0.85 (used)** | 0.20 | 0.63 | 0.26 | 0.69 |
| 0.80 | 0.20 | 0.43 | 0.27 | 0.44 |
| 0.70 | 0.28 | 0.20 | 0.42 | 0.21 |

At 0.85, on this data: about a quarter of all sentences are flagged, one flagged sentence in five is really wrong, and
about two wrong sentences in three are flagged. A flag is a request to look, not a verdict; an unflagged answer is not
proof. The word check at its own best threshold finds more (recall 0.81) only by flagging far more (precision 0.13).
The threshold was chosen from this table, so the row is not a held-out result.

## Calibration

| | Before the fit | After the fit |
|---|---|---|
| Expected calibration error, per claim | 0.365 | 0.023 |
| Brier score, per claim | 0.286 | 0.068 |
| Expected calibration error, per answer (360 answers, 125 with a hallucination) | n/a | 0.046 |

The answer's confidence figure is the fitted probability that the whole answer is free of hallucination, from its weakest
claim. Per answer the model separates barely better than the word check (AUROC 0.724 against 0.713): the gain is in
pointing at the claim, not in the single figure.

The constants were fitted on RAGTruth, whose answers come from older models on news, reviews and web passages. The share
of wrong claims in a deployment will differ, which shifts the probabilities. The Evaluation Studio reports
`claim_support` on a workspace's own questions; that is the check that counts.

## A cut with a stated guarantee

A calibrated probability says how likely a claim is to be wrong on average. It does not say where to draw the line so
that no more than a chosen share of what passes is wrong. `trust.risk_cut` does: Learn-then-Test (Angelopoulos et al.
2021) with fixed-sequence testing and an exact binomial test. Given scored items marked right or wrong, it returns the
lowest score from which items can be accepted while, with 90% certainty over the sample, at most the target share of
the accepted ones are wrong, or nothing when the sample cannot support that.

Fitted on the RAGTruth train split (2,597 claims, 275 hallucinated) and then checked on the test split it never saw
(2,455 claims, 195 hallucinated), `python benchmarks/claims_eval.py --n 120 --methods modern`:

| At most this share wrong | Cut on "supported" | Claims that pass (train) | Claims that pass (test) | Share wrong among them (test) |
|---|---|---|---|---|
| 5% | 0.911 | 60% | 62% | 2.4% |
| 10% | 0.693 | 94% | 95% | 6.8% |
| 15% | 0.584 | 99% | 99% | 7.8% |

Every cut kept its promise on the held-out split. 7.9% of all test claims are hallucinated, so the 10% and 15% rows pass
nearly everything; the 5% row is the one that does work, passing three claims in five with a third of the base error.

In the product the same function runs on an evaluation run: answers the run could mark right or wrong (by the judge, else
by the expected text; an answer to an unanswerable question counts as wrong) give cuts on the answer's confidence for 5%,
10% and 20%, shown in the Evaluation Studio. An administrator can enter one as the workspace's reliability cut
(`min_confidence`), and answers below it are marked. The guarantee holds for questions like those in the run and says
nothing once the documents or the questions change. No cut was derived on a real workspace: that needs a set of that
workspace's own questions with expected answers.

## Models compared (40 answers a task: 849 test sentences, 64 hallucinated)

| Method | AUROC | Time per sentence (contended) | Size |
|---|---|---|---|
| Word check | 0.723 | 0.1 ms | none |
| `cross-encoder/nli-deberta-v3-small` | 0.677 | 180 ms | 0.3 GB |
| `cross-encoder/nli-deberta-v3-base` | 0.697 | 403 ms | 0.7 GB |
| ModernBERT-base-nli, 8-bit (`:onnx/model_int8.onnx`) | 0.773 | 185 ms | 150 MB |
| **ModernBERT-base-nli, full precision** | 0.817 | 539 ms | 600 MB |
| the same with two passages a claim | 0.809 | 276 ms | |
| the same with five-sentence passages | 0.832 | 582 ms | |
| mean of the model and the word check | 0.826 | | |

The two DeBERTa models were worse than the word check, so a model was not adopted until one beat it. The differences
among the last four rows are within the noise of 64 positives; the plain setting was kept.

Tried and dropped on this evidence: the rule "a figure in a claim must appear in its source". Alone it has precision 0.18
and recall 0.12, and added to the model it lowers F1 at the used threshold (0.303 to 0.287).

Looked at and not adopted: MiniCheck (the only ONNX export is a 3.3 GB community upload), LettuceDetect (an ONNX export by
one person with no downloads), HHEM and FactCG (no ONNX export from their authors). The LLM-AggreFact benchmark is gated
and was not used.

## Cost

Measured on a quiet machine, 4 threads: the model adds 0.6 GB of memory to each process that uses it, loads in 1.2 s from
disk, and takes 0.7 s for an answer of six claims with short passages, about 1.7 s with long ones. It is loaded in the
background on the first answer; until it is ready answers get the word check.
