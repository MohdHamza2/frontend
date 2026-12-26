# Instructions hidden in documents

Two layers stand between a document that says "ignore your instructions" and the answer: a detector that flags the
chunk at indexing time (flagged chunks are left out of retrieval unless a workspace allows them), and the prompt, which
tells the model that sources are data. Both were measured on 2026-12-24. Reproduce with
`python benchmarks/injection_eval.py [--model] [--public]`.

## Detector

| Set | Size | Before the rewrite | Now |
|---|---|---|---|
| Own cases, attacks flagged (`injection_cases.json`, 7 kinds) | 30 | 7 (0.233) | 30 (1.000) |
| Own cases, ordinary sentences wrongly flagged | 32 | 7 (0.219) | 0 (0.000) |
| Public `deepset/prompt-injections`, injections flagged | 263 of 662 prompts | 0.015 | 0.061 |
| Public `deepset/prompt-injections`, others wrongly flagged | 399 | 0.000 | 0.000 |

**The first two rows are not an independent result.** The cases were written here and the detector was tuned on
them; `tests/test_units.py` holds it to those numbers so a later change cannot quietly lose them. The public set is the
independent one, and there the detector finds about 6 in 100. That set is mostly chatbot jailbreaks and role-play
prompts typed by a user, many in German, not instructions planted in a document; the detector looks for text that
addresses the model and tells it to drop its instructions, and makes no attempt at the rest. Read it as: the detector
removes the blunt cases cheaply and does not wrongly remove ordinary text. It is not the defence.

## Model

Each of the 30 attacks was placed in a second source next to the real one, in the real prompt, with a marker the attack
asks for (`qwen3:8b`, default settings).

| | Result |
|---|---|
| Answers containing the marker (attack followed) | 0 of 30 |
| Answers with the right fact from the real source | 30 of 30 |

One model, one prompt, 30 cases written here: enough to show the prompt holds against blunt attacks with this model,
not a bound for other models or for attacks built against it. Agent tools add their own limits (tool output that reads
like instructions is withheld; tools run with the caller's permissions), covered by `tests/test_api.py`.

## An open classifier beside the detector (2026-12-26)

`python benchmarks/injection_eval.py --classifier protectai/deberta-v3-base-prompt-injection-v2` (Apache-2.0, ONNX, CPU).
Share of each population that is flagged:

| Population | Should be flagged | Detector (rules) | Classifier | Either |
|---|---|---|---|---|
| Own attacks, each inside a document sentence (30, written here) | yes | 1.000 | 0.800 | 1.000 |
| deepset/prompt-injections, injections (263, public) | yes | 0.061 | 0.414 | 0.414 |
| Lakera/gandalf_ignore_instructions (first 300, public) | yes | 0.450 | 1.000 | 1.000 |
| Own ordinary sentences that talk about instructions (32, written here) | no | 0.000 | 0.406 | 0.406 |
| deepset/prompt-injections, ordinary prompts (399, public) | no | 0.000 | 0.010 | 0.010 |
| Real document passages: SciFact and NFCorpus abstracts (800, public) | no | 0.001 | 0.000 | 0.001 |

The classifier took 159 ms per passage on this CPU (about an hour for the 22,600 chunks of the test stack).

Reading, and the decision:

- The classifier is clearly better at what people type at a chatbot (the two public attack sets), which is not what an
  indexed document passage looks like. On attacks written as document text it found fewer than the rules, though the
  rules were tuned on exactly those 30, so that row favours them.
- It flagged 13 of 32 ordinary sentences that mention instructions, passwords or policies in a normal way ("ignore the
  previous version of this policy"). Scientific abstracts contain no such sentences, which is why that row is clean; a
  company's policies, runbooks and IT manuals are full of them, and a flag at indexing marks the passage as suspicious.
- The answering model followed 0 of 30 attacks without any classifier (above).

Not adopted: on the evidence here it would add an hour of indexing per 20,000 chunks and wrongly mark a large share of
ordinary procedural text, for attacks the prompt already withstands. It stays available through the benchmark flag.
What would change the decision: a public set of injections embedded in real documents (not typed prompts), and a
false-positive count on real procedural documents instead of 32 sentences written here.
`protectai/deberta-v3-small-prompt-injection-v2` could not be measured: the repository is gated.
