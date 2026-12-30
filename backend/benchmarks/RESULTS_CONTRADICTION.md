# Finding texts that contradict each other, with an entailment model

`python benchmarks/contradiction_eval.py --n 300`, run 30 December 2026 on this machine with the default model
(`onnx-community/ModernBERT-base-nli-ONNX`, full precision, 4 threads). Both sets are public and independent of this
project; no threshold was tuned on them before this run. The threshold now used (0.9) was chosen from this table, so the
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
| **Entailment model, score >= 0.9 (used)** | 75 / 300 (25%) | 3 / 300 | 17 / 300 | 79% |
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
| **Entailment model, score >= 0.9 (used)** | 28 / 79 | 7 / 50 | 35 / 129 (27%) | 0 / 129 |
| Entailment model, score >= 0.98 | 19 / 79 | 3 / 50 | 22 / 129 (17%) | 0 / 129 |

## How to read it

- **The entailment model finds about a quarter to a third of real contradictions** where the sentence test found 2%, and
  about as many as the language model did, with no model call to pay for. A passage pair took 0.39 s here while another
  benchmark was running on the same machine; it is at most eight short readings of the model.
- **Most real contradictions are still missed**, above all those that need reasoning (7 of 50). A report that lists no
  disagreement does not show there is none.
- **About one finding in five is a false alarm on hard cases** (VitaminC at 0.9), mostly pairs where one text says more
  than the other without contradicting it. Findings are a list for a person to check.
- Not measured: documents other than Wikipedia text, languages other than English, tables, and the full-report path on a
  large corpus (how many passage pairs fit in the report's time budget).
