# Finding texts that contradict each other, with an entailment model

`python benchmarks/contradiction_eval.py --n 300`, run 30 December 2026 on this machine with the default model
(`onnx-community/ModernBERT-base-nli-ONNX`, full precision, 4 threads). Both sets are public and independent of this
project; no threshold was tuned on them before this run. The thresholds now used are set in the last section, after a real corpus showed what these two sets could not. The threshold first used (0.9) was chosen from this table, so the
figures at 0.9 are not a held-out result.

## VitaminC (sentence pairs from real Wikipedia revisions)

`tals/vitaminc`, test split, real revisions only: 300 pairs labelled as contradicting, 300 as agreeing and 300 where the
evidence does not settle the claim. The agreeing pairs share most of their words with the contradicting ones, so they are
hard negatives.

| Method | Contradictions found | False alarms, agreeing pairs | False alarms, unsettled pairs | Precision |
|---|---|---|---|---|
| Sentence test (no model, `health.disagreements`) | 0 / 300 | 0 / 300 | 1 / 300 | n/a |
| Entailment model, score >= 0.5 | 151 / 300 (50%) | 17 / 300 | 42 / 300 | 72% |
| Entailment model, score >= 0.8 | 102 / 300 (34%) | 5 / 300 | 24 / 300 | 78% |
| Entailment model, score >= 0.9 (used at first) | 75 / 300 (25%) | 3 / 300 | 17 / 300 | 79% |
| Entailment model, score >= 0.95 | 55 / 300 (18%) | 1 / 300 | 7 / 300 | 87% |
| Entailment model, score >= 0.98 | 35 / 300 (12%) | 0 / 300 | 3 / 300 | 92% |

AUROC of the raw model score, evidence read against claim: 0.796 (either direction 0.799, both directions 0.784). Reading
both directions does not help, so one is read.

## WikiContradict (passage pairs people marked as contradicting)

`ibm-research/Wikipedia_contradict_benchmark`: 129 distinct pairs. It has no agreeing pairs; the control is the same
passages paired across different articles, which is an easy control.

| Method | Explicit | Needs reasoning | All | False alarms on unrelated pairs |
|---|---|---|---|---|
| Sentence test (no model), from RESULTS_HEALTH.md | 2 / 79 | 0 / 50 | 2 / 129 (2%) | 0 / 129 |
| Language model `qwen3:8b`, from RESULTS_HEALTH.md | 14 / 36 | 4 / 24 | 18 / 60 (30%) | 0 / 60 |
| Entailment model, score >= 0.5 | 46 / 79 | 16 / 50 | 62 / 129 (48%) | 5 / 129 |
| Entailment model, score >= 0.8 | 32 / 79 | 9 / 50 | 41 / 129 (32%) | 0 / 129 |
| Entailment model, score >= 0.9 (used at first) | 28 / 79 | 7 / 50 | 35 / 129 (27%) | 0 / 129 |
| Entailment model, score >= 0.98 | 19 / 79 | 3 / 50 | 22 / 129 (17%) | 0 / 129 |

## How to read it

- **At the threshold first used (0.9) the entailment model finds about a quarter to a third of real contradictions** where the sentence test found 2%, and
  about as many as the language model did, with no model call to pay for. A passage pair took 0.39 s here while another
  benchmark was running on the same machine; it is at most eight short readings of the model.
- **Most real contradictions are still missed**, above all those that need reasoning (7 of 50). A report that lists no
  disagreement does not show there is none.
- **About one finding in five is a false alarm on hard cases** (VitaminC at 0.9), mostly pairs where one text says more
  than the other without contradicting it. Findings are a list for a person to check.
- Not measured: documents other than Wikipedia text, languages other than English, tables, and the full-report path on a
  large corpus (how many passage pairs fit in the report's time budget).

## What a real corpus showed, and the settings used now (2 January 2027)

Both sets above pair texts that are about the same thing. A knowledge base is not like that. On the test stack (5,115
documents, almost all abstracts of separate medical studies) the first version reported 13 to 19 contradictions a run, and
the ones read were all of one kind: study A did one thing, study B another. An entailment model assumes its two texts
describe the same situation, so it calls that a contradiction. There is no reason to think this corpus holds any real one.

Two conditions were added and measured on the saved readings (`python benchmarks/contradiction_gate.py 300`, same pairs as above, plus
the 19 distinct pairs the stack's reports had flagged):

| Score at least | Same-subject share at least | VitaminC found / 300 | VitaminC false alarms / 600 | Precision | WikiContradict found / 129 | Flagged pairs of the stack kept / 19 |
|---|---|---|---|---|---|---|
| 0.9 | none (first version) | 75 | 20 | 79% | 35 | 14 |
| 0.9 | 0.5 | 56 | 10 | 85% | 20 | 0 |
| 0.95 | 0.5 | 43 | 4 | 91% | 16 | 0 |
| **0.98 (used)** | **0.5 (used)** | **25** | **2** | **93%** | **14** | **0** |
| 0.99 | 0.5 | 11 | 2 | 85% | 9 | 0 |

"Same-subject share" is the share of the shorter text's content words that the other text contains (`NLI_SAME_SUBJECT`).
(The 19 pairs were re-read from the 400 characters a report stores, which is why 14 and not 19 are flagged with no condition.)

With the same-subject condition alone, a fresh report on the stack read the 229 most similar pairs and still reported 6,
all again different studies on one topic, with scores from 0.906 to 0.976. That is why the score threshold went to 0.98.
With both, a report on the stack read 204 pairs and reported none.

Reading it:

- **The default now favours being right over finding much**: about one real contradiction in ten is found (8% on VitaminC,
  11% on WikiContradict), at 93% precision on VitaminC. `HEALTH_CONTRADICTION=0.9` finds twice as many and, on a corpus of
  separate documents about related things, is mostly wrong.
- **The 0.98 threshold was chosen after seeing the stack's false alarms**, so "none on the stack" is not an independent
  result. 248 pairs of one corpus are also a small sample.
- The health report now runs its exact sentence test over every passage first and gives the model the time that is left,
  most similar pairs first. Reading as it went, the model had used the whole budget on 88 of 5,000 passages.
