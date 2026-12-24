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
