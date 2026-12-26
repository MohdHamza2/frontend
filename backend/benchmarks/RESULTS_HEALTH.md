# Finding documents that disagree

`python benchmarks/health_eval.py --model 60`, run 26 December 2026 with `qwen3:8b` on this machine.

Two sets, which must not be read as one result.

## Synthetic (written for this project)

40 pairs of short policy notes: 20 state the same rule with a different value, 20 restate it in other words.

| Method | Real differences found | False alarms |
|---|---|---|
| Sentence test (no model) | 20 / 20 | 0 / 20 |

This shows the mechanism works on the case it was built for: the same sentence in two documents with a different figure.

## Public: WikiContradict

`ibm-research/Wikipedia_contradict_benchmark` (MIT): 129 distinct pairs of Wikipedia passages that people marked as
contradicting each other. Independent of this project; nothing was tuned on it. It has no agreeing pairs, so the false-alarm
column uses pairs of passages from different articles, which is an easy control.

| Method | Explicit | Needs reasoning | All | False alarms on unrelated pairs |
|---|---|---|---|---|
| Sentence test (no model) | 2 / 79 | 0 / 50 | 2 / 129 (2%) | 0 / 129 |
| Language model, checked against the text | 14 / 36 | 4 / 24 | 18 / 60 (30%) | 0 / 60 |

How to read it:

- **The sentence test finds almost nothing here**, as expected: real contradictions are rarely the same sentence with another
  number. It is useful for policy-style documents that repeat a rule, and it costs no model call.
- **The model finds under a third**, and one in six of those that need reasoning. It reported nothing between unrelated
  passages. The published best for automated detection on comparable data is an AUROC of 75% (arXiv 2509.23233), so a low
  recall is in line with the field.
- **What this means for the product**: a report that finds no disagreement does not show there is none. Findings are a list
  for a person to check; the page says so.
- Not measured: false alarms on passages that agree in different words outside the synthetic set, and any model other than
  `qwen3:8b`.
