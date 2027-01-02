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

## A second reader for the pairs in between, and a third data set (2 January 2027)

The 0.98 threshold leaves out pairs the entailment model scores between 0.5 and 0.98: 80 of VitaminC's 300 real
contradictions sit there, with 29 of the 600 pairs that are not contradictions. A second reader was added for them: the
language model (`trust.confirm`: "are these about the same subject, and can both be true?"). Two ways of using it were
measured: it decides only the in-between pairs, or it has to agree with every pair from 0.5 up. The first looked better
on the public sets; the second is the one used, for the reason in the last section.

`python benchmarks/contradiction_cascade.py 300 120 <flagged pairs>`, language model `qwen3:8b`, same VitaminC and
WikiContradict pairs as above. The language model was asked about 228 pairs and answered every time.

| Pairs reported | VitaminC found / 300 | VitaminC false alarms / 600 | Precision | WikiContradict found / 129 | Unrelated pairs / 129 | Stack's old false alarms / 19 |
|---|---|---|---|---|---|---|
| Entailment at least 0.98 (before) | 25 | 2 | 93% | 14 | 0 | 0 |
| + language model decides 0.9 to 0.98 | 34 | 4 | 89% | 14 | 0 | 0 |
| + language model decides 0.7 to 0.98 | 45 | 4 | 92% | 14 | 0 | 0 |
| + language model decides 0.5 to 0.98 | 50 | 5 | 91% | 14 | 0 | 0 |
| **Language model must agree with everything from 0.5 (used)** | **33** | **3** | **92%** | **4** | **0** | **0** |

The third set is CONFLICTS (Cattan et al. 2025, Apache-2.0): 458 real questions, each with the web pages a search engine
returned and an expert label saying whether those pages conflict. It is closer to a knowledge base than the other two: the
pages are about one question but were written separately. 120 questions, the first five pages of each, every pair of pages
compared; a question counts as flagged when any pair is reported. 56 of the 120 are labelled as a conflict.

| Questions flagged | Conflict (56) | No conflict or complementary (64) | Precision | Recall |
|---|---|---|---|---|
| Entailment at least 0.98 (before) | 1 | 2 | 33% | 2% |
| + language model decides 0.5 to 0.98 | 4 | 2 | 67% | 7% |
| **Language model must agree with everything from 0.5 (used)** | **3** | **0** | **100%** | **5%** |
| Research mode's conflict finder (language model reads the five pages together) | 29 | 38 | 43% | 52% |

Reading it:

- **On VitaminC, letting the second reader decide the in-between pairs doubles what is found (8% to 17%) for three more
  false alarms in 600.** On WikiContradict it adds nothing: the model turned down all the in-between pairs there.
- **On pages written separately about one question, pairwise reading finds very little**: 4 of 56 conflicts. Most of
  those conflicts are differences of opinion or of date spread over whole pages, not two sentences that cannot both be
  true. The counts are too small to rank the rows (3, 6 and 3 questions flagged).
- **Requiring the language model's agreement costs recall on passages**: it keeps 4 of WikiContradict's 14, and finds
  33 on VitaminC where the first way finds 50. On these sets alone it would not have been chosen.
- **Research mode's finder is the opposite trade**: it catches half the conflicts and is wrong more often than right,
  flagging 26 of 39 questions whose pages do not conflict. It is shown to the reader as something to check, next to the
  sources; it was left as it is.
- **A clean health report still does not mean there are no contradictions.** The floor of 0.5 was chosen from the VitaminC
  rows above, so they are not a held-out result for it. Not measured: any language model other than `qwen3:8b`.
- Before the entailment model reads a pair, the same-subject test now runs first and drops the pairs it would have
  discarded anyway. The result is identical; on the saved readings it spares 22% to 50% of the model calls on these sets
  and all of them on unrelated pairs.

## What the real corpus showed again, and the rule used now

The report reads many more pairs than it did: with the same-subject test in front, a report on the test stack (5,115
documents, abstracts of separate medical studies) got through all 14,364 similar pairs in its five minutes, where it
had read 204. With "the entailment model decides from 0.98, the language model decides below", that report listed **9
contradictions read by the entailment model alone, scores 0.980 to 0.993, and every one was two different studies**: a
breast-cancer cohort against an endometrial-cancer cohort, "no serious adverse events" in one trial against another
trial's adverse events. The 204 most similar pairs had simply not contained such a pair; 14,364 did. The language
model, asked about 40 in-between pairs in the same report, confirmed none.

So the threshold that gave "none on the stack" above was an accident of how few pairs were read, and the rule changed:
**the entailment model only proposes (from 0.5), and a pair is reported only when the language model agrees**, surest
pairs first, at most 40 questions a workspace an hour (`HEALTH_CONFIRM_PAIRS`). The same stack then: 3,817 pairs read in
the 60% of the budget kept for reading, 133 likely, 40 put to the language model, **none confirmed, none reported**.

What that rule costs and buys, from the tables above: 92% precision on VitaminC with 11% of its contradictions found
(8% before this round), 4 of 129 on WikiContradict (14 before), 3 questions flagged on CONFLICTS and all 3 right (3
flagged and 1 right before). Precision went up everywhere it could be measured; recall went up on sentence pairs and
down on passages. This round did not find a way to raise both on a corpus of separate documents.

- `HEALTH_CONFIRM_FLOOR=0` switches the second reader off; the entailment model then reports alone from
  `HEALTH_CONTRADICTION` (0.98), which on a corpus like this one reports false contradictions.
- When the language model cannot be reached, nothing is reported from this path in that report.
- Likely pairs beyond the hour's 40 are not reported; the report says how many looked likely and how many were asked.
- One run on one corpus. The stack's corpus probably holds no real contradiction, so this shows the false alarms are
  gone, not that a real one would be kept.

