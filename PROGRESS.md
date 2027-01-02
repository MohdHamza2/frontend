# Progress

State on 2027-01-02; the newest work is Phase H below, then Phase G, Phase F and Phase E. Phase A is branch `feat/production-readiness` (pull request 3), on top of `RAG-PDF` at `a0c3a23`; phase B is branch `feat/advanced-rag`, on top of phase A. Everything below was run on one Windows 11 laptop (20 logical cores, 32 GB RAM, Docker Desktop with 15 GB) and, for the CI jobs, on GitHub's Ubuntu runners. Nothing has run on a server of its own, with a certificate from a public authority, or under load for longer than a few minutes.

## Phase H: answers that are kept

Branch `feat/grid-and-watches`, on top of `RAG-PDF` at `862d106`, 2027-01-02. The short survey behind it is the fourth
section of `docs/opportunities.md`; the rules both features follow are in `ARCHITECTURE.md`, "Answers that are kept".

**Built**

- **Document grid** (`grids.py`, page `/grid`, `RagClient.grid`): the same questions asked of up to 25 documents, a cell
  per document and question, answered from that document alone. A cell carries the answer, the page and passage it was
  taken from and the claim check's verdict; a document that does not say leaves a blank. CSV export, with cells that
  begin like a formula defused.
- **Standing questions** (`watches.py`, page `/watches`, `RagClient.watch`): a question asked again every 1 to 720
  hours as its owner. A check searches and stops when it finds the passages it found last time; otherwise the model
  answers, and a change is recorded only when the cited passages, the figures in the answer or the presence of an answer
  differ. `watch.changed` goes to the organization's webhooks with ids and counts.
- **A fair indexing queue** (`ingest.claim`): the organization with the fewest jobs in progress is served first, then
  the oldest job.
- **One answer without a conversation** (`agent.answer_once`): retrieval, the model, the claim check and a trace, with no
  chat session left behind. Both features are built on it.
- **The restore check no longer puts its session token on a command line** (`deploy/test/restore_check.sh`): it goes to
  curl on standard input. Syntax checked and the header form tried against the local stack; the whole check was not re-run.

**Checked with the real model** (dev app, `qwen3:8b`, two leases of three sentences each; one run, not a benchmark)

| What | Result |
|---|---|
| Grid, 2 documents by 3 questions | 6 cells in 12 s. Rent and notice period right for both leases, each marked supported; "Who is the landlord's insurer?" left blank for both |
| Standing question, first answer | "90 days' written notice", 2 s |
| An unrelated document added, then the lease changed to 120 days | One change recorded: before "90 days", after "120 days", figures changed |
| Asked again with nothing new | No second change |

**Findings of the independent review of this branch** (a second reviewer read the new code without running it; all fixed
before the first push, each with a test in `tests/test_grid_watch.py`)

| Finding | Severity | Fix |
|---|---|---|
| A standing question's stored answer, sources and history stayed readable after its owner lost access to the document, and through an API key that sees less than the session that made it | High | Every read checks the documents the answer was read from against the caller's permissions today and withholds the answer, its sources and the changes that quote it |
| On SQLite a deleted grid's or question's id was given to the next one, so background work for the old one could land in the new one, another person's included | High | Ids are never reused (`sqlite_autoincrement`) |
| A check could store an answer read from a document deleted while the model was writing it | High | The row is taken and the documents looked up again before anything is stored; such an answer is dropped |
| Deletion cleared only answers that cited the deleted document, not ones that had read it | High | Every document given to the model is recorded with the answer and with each change; deletion matches on that. The knowledge graph is off for standing questions, since its facts come from documents outside that list |
| "Check now" waited behind a model call: some forty requests could hold every request thread | High | The once-a-minute limit is one conditional update, and a request never waits: it is refused while another check runs |
| On SQLite a check held the database's write lock while the model answered | High | Committed before the model is asked |
| On PostgreSQL a deletion could miss cells a grid was writing at that moment, and two deletions could undo each other | Medium | Deletion locks the grids and questions of the workspace before reading them |
| The one-grid-at-a-time limit and the cap of 20 questions were count-then-insert | Medium | Both serialized; a person's place for a grid is held until its thread has stopped asking |
| A first check that failed made the next one look like a change | Low | No stored answer yet is a beginning, not a change |
| The webhook carried the owner's question; audit entries carried it too | Low | Ids and counts only |

Three further mistakes were mine. Two were caught by the tests: an empty cell was "defused" into a quote mark in the CSV,
and the first test file imported the fixtures a second time, which emptied the PostgreSQL test database mid-run. The
third was caught by CI: one test undid every patch, the stand-in model included, so it passed on this machine by asking
the real model and failed in CI, which has none. The new tests now also pass with the model's address unreachable.

**Tests**, all after the review fixes: 286 passed and 6 skipped on SQLite; 291 passed and 1 skipped on PostgreSQL with a
Qdrant server and Redis. Browser, on the dev app with the real model: the new grid and standing-question test, the
accessibility check and the keyboard check over every page including the two new ones, 6 of 6. The other browser
tests were not re-run locally; CI runs all of them against the Docker stack.

**Not done**

- Nothing here was run in the Docker image or behind the proxy.
- No measurement of grid quality beyond the six cells above: cell answers use the same retrieval, prompt rules and claim
  check as chat, whose benchmarks are below, restricted to one document.
- Whether a recorded change is one a person would call a change was not measured on real edits; the rule is
  deterministic (cited passages, figures, presence of an answer).
- A grid and an evaluation run still execute in the API replica that started them.
- With one job thread the indexing queue is oldest first, as before.

## Phase G: answers that hold up, operations that recover

Branch `feat/trust-and-resilience`, on top of `RAG-PDF` at `636dc67`, 2027-01-02. The survey of sixteen further
opportunities and what was done with each is the last section of `docs/opportunities.md`.

**Built**

- **The language model is allowed to be down** (`providers.LLMDown`, `rag.extractive`). A plain question is answered by
  quoting the best passages with their citations under a notice; research, comparison and agent modes say they cannot run.
  Calls to a model that just failed are refused at once for 30 seconds, per model.
- **A health report that died is noticed** (`health._reap`): a heartbeat every 20 seconds, failed after 90 seconds of
  silence or an hour of running. Before, a restart blocked new reports for 45 minutes.
- **A backup is proved by restoring it** (`deploy/test/restore_check.sh`), into a throwaway stack beside the live one.
- **Two readers for contradictions** (`trust.confirm`): the entailment model proposes, and a pair is reported only when
  the language model agrees; at most 40 questions a workspace an hour. The same-subject test now runs before the
  entailment model, so a report on 5,115 documents got through 14,364 similar pairs where it had read 204.
- **A clock on every line of a transcript**: a supported claim from a recording is cited at the line that says it.
- **Brief "speakers" folded into their neighbour** (`parsing.fold`, `SPEAKER_MIN_SECONDS`, 5 s).
- **A reliability cut with a stated guarantee** (`trust.risk_cut`, Learn-then-Test): an evaluation run proposes the
  confidence from which at most 5%, 10% or 20% of answers are wrong; a workspace can set one and answers below it are marked.
- **An answer says when its source could not be checked** (`rag.source_freshness`): cited connector documents carry the
  time of the last sync that worked and a warning when it failed or is overdue.

**Measured** (details and caveats in `backend/benchmarks/`)

| What | Data | Result |
|---|---|---|
| Two readers (`RESULTS_CONTRADICTION.md`) | Public: VitaminC, 300 pairs a label | Contradictions found 25 to 33 of 300; false alarms 2 to 3 of 600 |
| | Public: WikiContradict, 129 pairs | Fewer: 14 to 4 found |
| | Public, new: CONFLICTS, 120 questions, 56 with a conflict | Questions flagged rightly 1 to 3, wrongly 2 to 0. Pairwise reading finds little here |
| | The local stack, 5,115 documents | The entailment model alone: 9 reported, all false. With the language model's agreement required: none |
| Research mode's conflict finder, measured for the first time | CONFLICTS, same 120 questions | Finds 29 of 56 conflicts and flags 38 of 64 questions that have none |
| Citation time (`RESULTS_AUDIO.md`) | Public: LibriSpeech, 100 utterances in one recording | Off by a median 18.7 s before, 0.8 s now; found by search 82/100 both ways |
| Speakers (`RESULTS_SPEAKERS.md`) | Public: VoxConverse test shard, held out, 3 recordings | Speakers found for 22 real: 59 before, 39 now; diarization error 15.9% to 15.5% |
| Reliability cut (`RESULTS_CLAIMS.md`) | Public: RAGTruth, fitted on train, checked on test | Cut for "at most 5% wrong" passed 62% of test claims with 2.4% wrong; the 10% and 15% cuts also held |
| Restore check | The local stack's own backup | 5,115 documents, 22,628 passages, 382 accounts back and answering 34 s after the restore began |

Two of these corrected earlier figures. The speaker error reported in phase F (5.3%) was from the shard the threshold
was chosen on; on held-out recordings it is 15.9%. And "no false contradictions on the stack" held only while a report
read 204 pairs: reading all 14,364, the entailment model alone reported nine, all false. Requiring the language
model's agreement removed them and cost recall on passages (WikiContradict 14 to 4). Recall on pages written separately
about one question is about one conflict in nineteen.

**Not adopted, with the reason**

- A token-level hallucination detector (LettuceDetect): no ONNX export exists, so it needs PyTorch in the image, and its
  published scores are on RAGTruth, which it was trained on. Not measured here.
- Letting the language model decide only the pairs the entailment model is unsure of: best on the public sets (50 of
  VitaminC's 300), but it leaves the entailment model's own false alarms in, and the real corpus had nine.
- Live search in connected systems at answer time: connectors hold one administrator's token, so results could not be
  limited to what the asking user may see at the source. The freshness warning is what was built instead.

### Findings in phase G

An independent review of the branch (static; it ran nothing) reported twelve findings. All but two were fixed, each with a test unless noted.

| Severity | Finding | Fix |
|---|---|---|
| High | `restore_check.sh` set its clean-up trap before checking that the throwaway project was empty, so a project that already existed (or `CHECK_PROJECT` pointed at the live one) would have been removed with its volumes | The trap that removes the project is set only after the check (not tested by a script; read and run once on the real backup) |
| High | `min_confidence` could be sent with a request. A non-admin could switch the workspace's cut off, and `NaN` could not be stored with the trace, which would have left that answer uncounted against the quota (not reproduced on PostgreSQL) | Admin-only per request, like the model and the quarantine switch; no per-request number may be NaN or infinite |
| Medium | One slow call (the agent's own deadline, the second reader's) or one workspace's own model failing paused the model for every tenant | The pause is per model, and a caller's own shorter deadline no longer counts as the model being down |
| Medium | The throwaway restore stack started a worker, which would sync restored connectors against their real sources and deliver webhooks. The first run on 2 January started one. The stack it restored holds test data only: no webhooks, and connectors only from browser tests with made-up tokens | No worker in the throwaway stack |
| Medium | The second reader's model calls were not limited | 40 a workspace an hour, however many reports are started |
| Medium | A heartbeat could write over a report that finished between its read and its write | One guarded statement |
| Low | A reply from the model that was valid JSON but not an object failed the report | Read as "not confirmed" |
| Low | The copy of the env file was readable by other users and survived Ctrl-C; the password was a command-line argument | `umask 077`, a signal trap, the password on standard input. The session token is still an argument to curl |
| Low | Any written page holding something shaped like a time mark got a "listen from there" link; mark digits could satisfy the word check's number test; an unbounded hour field | Only recordings are cited by time; the word check reads the text without marks; at most three digits |
| Low | An answer judged with no expected text (the judge returns 0.5) counted as right when deriving a reliability cut | Only answers with an expected text are marked |
| Low | The reason a query step was skipped, which could name the model's host, reached the search explorer | A fixed sentence; the detail goes to the log |
| Low | A heartbeat proves the process is alive, not that the report is progressing | It stops after an hour, and the report is then reaped. Not fixed: a report hung for less than an hour still blocks a new one |

Not fixed: two reports started in the same instant for one workspace can both run (present before this branch).

### Found by running the branch in the Docker stack (2 January 2027)

The stack (PostgreSQL, Qdrant server, Redis, 5,115 documents) was rebuilt from the branch and the new behaviour was
exercised on it. Two faults showed that no test had, both older than this branch:

| What happened | Cause | Fix |
|---|---|---|
| The job of a killed worker was never taken over: `worker_failover.sh` failed after 8 minutes, and 11 minutes after the kill the job was still held | The dead worker's database session stayed open on the server with a transaction that had locked the job row, so the other worker's claim skipped that row. Nothing told PostgreSQL the client was gone; the kernel's default is to ask after two hours. Ending that session by hand let the other worker take the job 6 seconds later | Every connection now sets TCP keepalive on the server side (30 s idle, 3 probes 10 s apart) and `tcp_user_timeout` (60 s), so a vanished client's session and locks go after about a minute. The drill now cuts the worker off the network before killing it, which is what a power loss looks like. With keepalive alone it passed locally in 157 s and then failed in CI on Linux (over 8 minutes): keepalive does not run while the server has unacknowledged data on the way to the client, and the kernel retries that for about a quarter of an hour. That is what `tcp_user_timeout` bounds. With both, the drill passed in CI on Linux and three times locally (160 to 168 s). The drill also removes the container it cut off: left behind, Docker restarted it with no network |
| A health report's thread ended with `StaleDataError` | Deleting a document removes its workspace's reports, including one being worked out | The report ends quietly; tested |

Verified on the rebuilt stack:

- **Model outage**: with the model server stopped, a question was answered in 6 s by quoted passages with citations
  (`degraded: model_unavailable`, citation correctness 1.0, trace saved); the second call was refused by the breaker
  without a second count in `llm_unreachable_total`; with the server back, written answers returned after the 30 s pause.
- **Interrupted report**: a report was started and the API container restarted under it. 75 s later the report was
  marked failed with "Interrupted when the server restarted" and a new one started at once.
- **Time marks**: a recording indexed before the branch was re-indexed in 49 s; a question about a line marked 0:01:05,
  in the passage that starts at 0:00:47, got a claim marked supported and cited at 65 s.
- **Restore check**, with the fixed script (no worker): the stack's newest backup restored and answering in 50 s,
  5,115 documents, 22,628 passages, 383 accounts; throwaway project and env copy removed; live stack untouched.
- **Smoke test** passes; **browser tests** 19 passed, 1 skipped (the sign-on provider test needs `PUBLIC_URL`).

- **Contradictions**: the first report on the rebuilt stack listed nine contradictions from the entailment model alone,
  all of them separate studies (see `RESULTS_CONTRADICTION.md`). After the rule was changed to require the language
  model's agreement, a report read 3,817 pairs, found 133 likely, asked about 40 and reported none. Its one remaining
  finding is from the older figure test and is also wrong: two trials' registration numbers.

Not verified on the stack: the reliability cut on a real evaluation run, the freshness warning with a real connector,
and speaker folding on a recording with several speakers.

## Phase F: answers that show their evidence

Branch `feat/trust-engine`, on top of `RAG-PDF` at `394a00d`, 2026-12-30. The survey of twelve further opportunities and
what was done with each is the last section of `docs/opportunities.md`.

**Built**

- **Claim check** (`trust.py`, `rag.verify`): every claim of an answer is read against its cited passages by an entailment
  model. The answer shows a verdict per claim, a calibrated support figure, the passage that decided it, a better source
  when the cited one does not support it, and a contradiction when a source says otherwise. The confidence figure is now
  the calibrated probability from the weakest claim. The Evaluation Studio reports `claim_support`.
- **Conflicts between cited sources** are returned with the answer, and the knowledge health report now also finds
  documents that contradict each other in words, not only in figures.
- **Speakers** in a recording are told apart and each transcript line is labelled.
- **Video pictures**: slides and scene changes are read like any picture and cited by time; a silent video is indexed from
  its pictures.
- **MCP endpoint** (`/api/v1/mcp`): `search` and `ask` for any MCP client, under an API key's permissions and quotas.

No database migration. New settings: `NLI_MODEL`, `NLI_SUPPORT`, `HEALTH_CONTRADICTION`, `SPEAKERS`, `SPEAKER_THRESHOLD`,
`VIDEO_FRAMES`.

**Measured** (all on public data that is independent of this project)

| What | Data | Result |
|---|---|---|
| Claim check (`RESULTS_CLAIMS.md`) | RAGTruth, 2,455 test sentences, 195 hallucinated | AUROC 0.791 against 0.708 for the word check; 0.884 against 0.783 on question answering. At the used threshold: 63% of wrong claims flagged, one flag in five correct |
| Calibration | The same, constants fitted on the train split | Expected calibration error 0.365 before, 0.023 after; per answer 0.046 |
| Contradictions (`RESULTS_CONTRADICTION.md`) | VitaminC, 900 pairs | At the settings used since 2 January: 25 of 300 found (the sentence test: 0), 2 false alarms on 600 hard negatives. First version: 75 and 20 |
| Contradictions | WikiContradict, 129 pairs | 14 found at the settings used now (first version 35; sentence test 2; the language model 18 of 60 earlier), 0 false alarms on 129 unrelated pairs |
| Speakers (`RESULTS_SPEAKERS.md`) | VoxConverse, 3 recordings, 33 minutes | Diarization error 5.3% on the shard the threshold was chosen on (15.9% on a held-out shard, measured in phase G); the speaker count is exact in 1 of 3 |

Decided by measurement: two smaller entailment models were worse than the word check and were not used; the rule "a figure
must appear in the source" lowered precision and was removed from the model path; a second speaker model had an error rate
of 20% and was not used.

**Verification**

- Backend: 258 passed, 4 skipped on SQLite; 261 passed, 1 skipped on PostgreSQL with a Qdrant server and Redis.
- Browser: 20 of 20 on the dev app with the model on, including the claim panel on a real answer.
- Type check clean; lint 0 errors; `bandit` clean; `pip-audit` of the audio requirements clean.
- By hand on the dev app: a 3-minute cut of a VoxConverse recording (4 speakers; 5 found) came out labelled by speaker; a
  narrated slide video gave 3 pictures and an answer cited to the slide at 0:00:16 with support 0.99; the official `mcp`
  client 2.4.1 completed handshake, tool list, `search`, `ask` and was refused a closed workspace.

**Found by running real files**: the first scene test compared the average brightness of whole frames and saw one slide
where a video had three with the same background. It now measures the share of the picture that changed, with a test.

### Findings in phase F

An independent read-only review found no critical or high issue. Fixed, each with a test unless noted:

| Severity | Finding | Fix |
|---|---|---|
| Medium | The MCP endpoint was outside the admission control that protects search and chat | Added to `BUSY_ROUTES` |
| Medium | Up to 100 candidate frames of one video were held in memory | Capped by bytes (96 MB) as well as by number |
| Medium | A speaker model that could not be fetched was asked for on every recording, inside the transcription lock | A failure is remembered for ten minutes; connect timeout 10 s; download capped at 64 MB |
| Low | A damaged video returned its frames without the limit applied | The limit applies to what was read |
| Low | FFmpeg could try decoders outside the list while probing a file | Decoders are listed for both opens; all nine formats still decode |
| Low | A wrong argument type to an MCP tool gave HTTP 500 | Argument error -32602 |
| Low | The entailment model held the models' lock for a whole answer; two first requests could load it twice | Lock per batch; one loader; a failed load waits ten minutes (no test for the load path) |
| Low | A citation-stripping pattern could backtrack on long runs of spaces | Linear pattern |

Checked and found sound: the MCP endpoint's authentication and workspace isolation; evidence quotes come only from
passages the caller could already read; the health scan stays inside one organization and workspace.

### Found by rebuilding the Docker stack (2 January 2027, branch `fix/pyav-19`)

Phase F had not been run in the Docker image. Running it there on 5,115 documents found four problems, and CI on the fix branch found a fifth. All five are fixed:

| Problem | Cause | Fix and check |
|---|---|---|
| Every audio and video upload failed | The image build pulled PyAV 19, which removed an argument the decoder passed; local tests ran on PyAV 18 | The argument is passed only where it exists. Media tests pass on 18 and 19.2; a real recording and a slide video were indexed in the image |
| Search 3 to 5 times slower while a health report ran (0.65 s to 2.4 to 5 s) | The entailment model shared one lock with the search models | Its own lock. Measured again during a report: search 0.7 to 1.2 s |
| A health report compared 88 of 5,000 passages | The model read pairs as it went and used the whole time budget | The exact test runs over everything first; the model gets the time left, most similar pairs first. Now 5,000 of 5,000, plus 229 pairs read |
| The contradictions it reported on this corpus were wrong (separate studies on one topic) | The public sets only pair texts about the same thing | A same-subject condition and a score threshold of 0.98. Recall on the public sets fell from about 26% to about 10%; precision on VitaminC rose from 79% to 93%; a report on the stack now reports none from the model |
| The claim check and contradiction tests failed in CI on the fix branch | CI installed tokenizers 1.0.1, which removed the padding and truncation methods the entailment code called; the local environment and the image had 0.23.3 | The tokenizer is built from its JSON settings and compiled where the new version needs it. Same token counts and model scores on 0.23.3 and 1.0.1; all six CI jobs pass |

Verified in the image after the fixes: the claim check (model downloaded in 39 s), speaker labels on a real recording, three
pictures from a slide video with an answer cited to 0:00:16, and the official MCP client.

A sixth problem showed in CI on 2 January 2027 (branch `fix/webhook-delete-deadlock`): on PostgreSQL, removing a webhook while
the delivery loop recorded a result for it could deadlock, because the two took the endpoint row and the delivery row in
opposite orders. PostgreSQL ends one of the two, so either the removal answered 500 or that result went unrecorded. It dates
from the webhooks work, not from Phase F. The removal now takes the endpoint row first. A PostgreSQL test holds the rows the
way the loop does: it deadlocks without the change and passes with it.

**Limits and what was not done**

- A flag on a claim is right about one time in five on the public set, and a third of wrong claims are not flagged. The
  calibration comes from another kind of text; it has not been checked on a deployment's own answers.
- Contradiction recall is about one in ten at the settings used now. A clean health report is still not proof there are none.
- Speaker counts run high; three English broadcast recordings are a small sample; nobody is named.
- Not run: a recording longer than three minutes with speakers; non-English audio.
- (Fixed in phase G.) A health report interrupted by a restart stayed marked as running for 45 minutes and blocked a new one for that time.
- Not built from the survey: risk-controlled abstention, federated search over other MCP servers, a screening classifier
  for injected text, ColBERT reranking, contextual retrieval, query-time graph summaries, a feedback-trained adapter.

## Phase E: the platform reports on itself

Branch `feat/knowledge-intelligence`, on top of `RAG-PDF` at `c2dc9b0`, 2026-12-26. The market scan and the evaluated list of
16 opportunities are in `docs/opportunities.md`; the eight marked "Built" there are below, plus recordings.

**Built**

- **Governance** (`/governance`, admins): card numbers, bank accounts, national IDs and credentials are counted at indexing (values
  are never stored). Documents are ranked by what was found and how many people can read them; one person's reach can be looked
  up; a permission change shows who would gain and lose access before it is made.
- **Document history**: a replaced version stays in the index, hidden, so a question can be asked "as of" a date (chat and
  search). The document page shows what changed between versions, with the figures that moved. A replaced version only ever loses readers.
- **Knowledge health** (`/knowledge-health`, admins): refused questions grouped by meaning, passages in different documents that state the
  same thing with different figures (optionally read by the model), documents past a date they state, answers that quoted a
  passage the current version no longer has, duplicate files. Kept per workspace; sent as counts to a `knowledge.report` webhook on a schedule.
- **Self-tuning retrieval** (Evaluation studio): 12 retrieval settings are run over an evaluation set; the best on half the
  questions is recommended only if it holds up on the other half. Nothing is applied automatically. An evaluation set can be
  made from the answers people marked as good.
- **Audio and video** (optional package): recordings are transcribed into 45-second passages cited by time; the document page
  plays from a citation's time.

**Measured** (tables in `backend/benchmarks/`)

| What | Data | Result |
|---|---|---|
| Sensitive-data detector (`RESULTS_PII.md`) | Public: Nemotron-PII, 1,500 held-out documents | Email, phone, SSN 100% found; cards 95%; API keys 77%; passwords 74%; precision 94–100% on what it reports |
| Answers as of a date (`RESULTS_TEMPORAL.md`) | Synthetic, 60 questions over three eras | Right version 60/60 with a date; 0/20 for past eras without one; no other era's text in the results |
| Disagreements, sentence test (`RESULTS_HEALTH.md`) | Synthetic notes / public WikiContradict | 20/20 with 0 false alarms / 2 of 129 |
| Disagreements, language model | Public: WikiContradict sample | 18 of 60 found, 0 false alarms on 60 unrelated pairs |
| Self-tuning (`RESULTS_TUNING.md`) | Public: NFCorpus, 323 questions | No change recommended: the settings that won on the tuning half scored 0.020 lower than the default on the held-out half, and the tuner kept the default. One other setting was 0.018 better on the held-out half but was not the one picked |
| Transcription (`RESULTS_AUDIO.md`) | Public: LibriSpeech test-clean | Word error rate 2.66% on 100 utterances; a 16.5-minute recording transcribed at 7 times real time; the cited time is a median 19 s before what was asked about (passages are 45 s) |

**Security review of this branch** (independent reviewer, static; all fixed with regression tests in `tests/test_review_fixes.py` and `tests/test_connectors.py`)

| Severity | Finding | Fix |
|---|---|---|
| High | A connector sync that widened a file's sharing also opened its older versions, which could still hold what was removed | Older versions, and a version about to be replaced, only lose readers on sync |
| High | Text built for it made the sensitive-data patterns take quadratic time and could stall indexing for everyone | Every repeat in the patterns is bounded; passages are capped; a document's scan has a time budget; a one-row table is cut |
| High | Comparing two large unrelated versions cost up to 25 million string comparisons per request | Sentences are paired only inside small rewritten stretches, with a cheap pre-check |
| Medium | Permissions could be changed on a replaced version, opening it up again | Refused with 409 |
| Medium | An admin API key could read the governance and health reports past its own permissions | Signed-in admins only |
| Medium | The health comparison could run for hours and held up housekeeping | Time budget, a cap per passage, its own thread |
| Medium | Runs started together could all pass the limit of two and the quota check | The check and the insert are one locked step |
| Low | Health reports kept sentences of deleted documents; a delete could leave an unreadable older version behind; deep scans were not limited; a dead report read as "running" for ever; scan findings were visible to every reader of a document; a far-future date gave a 500 | Each fixed |

Not changed: a planted document can still make the model report a contradiction that is not one (findings are leads, and say so),
and the report quotes document sentences to admins as text.

**Security review of the audio and video code** (a second independent pass, static; the first finding was then reproduced here)

| Severity | Finding | Fix |
|---|---|---|
| Critical | An upload named `.mp3` that was really a playlist had the decoder open the file it named: another recording on the same disk could be transcribed into the uploader's document. Reproduced with PyAV 18.1.1 | The decoder accepts only containers that hold their own sound; playlist formats are refused. All nine supported formats still decode |
| High | The length cap was checked after resampling, so one frame declared at 1 Hz could unpack to gigabytes | Checked before each frame is resampled |
| Medium | A legitimate three-hour recording needed well over 1 GB, several at once | Default cap is 60 minutes, one decoded recording at a time per process, one copy at a time |
| Medium | Asking for the recording from its second byte skipped the audit entry | The first request for a recording is audited, whatever part it asks for, once per ten minutes per person |
| Medium | Each range request read and decrypted the whole file with no limit on how many at once | Four at a time per person |
| Low | A range with thousands of digits gave a 500; the model revision is not pinned | Answered as an ordinary request; pinning is documented in `DEPLOYMENT.md` |

Tests: `tests/test_media.py` (the playlist, cap and audit tests fail on the code before the fixes).

**Tests on the final code** (this machine, 26 December 2026): backend suite 241 passed and 4 skipped on SQLite, 244 passed and 1 skipped on PostgreSQL with a Qdrant server and Redis; 20 of 20 browser tests on the dev app; type check and lint clean; static scan and the audio dependency audit clean. The browser suite now needs `RATE_LIMIT_PER_MIN` above the default 300, because every test signs in as the same admin: CI sets 2000 for its test stack.

**Not done or not verified in this phase**

- Speakers in a recording are not told apart. Transcription inside the Docker image was run once, on 30 December 2026, on the local stack built with `WITH_AUDIO=1` (PostgreSQL, Qdrant server, Redis, behind the proxy): a 108-second recording was ready 61 s after upload, including the one-time model download, in three passages cited by time; a search for words from the second passage cited "at 0:00:47"; the player sought to the cited time in a browser; a playlist named `.mp3` was refused. Not run: a long recording, or two workers transcribing at once.
- "As of" is when the platform received a version, not when a rule took effect. Facts are not tracked individually (no bi-temporal fact graph).
- Contradictions that need reasoning are mostly missed (`RESULTS_HEALTH.md`); a clean report is not proof there are none.
- The sensitive-data scan is pattern-based: no names, addresses, or account numbers without an IBAN.
- Tuning covers three settings (search mode, reranking, refusal threshold) and judges retrieval only, not generated answers.
- Not built from the opportunity list: claim-level verification with an NLI model, a feedback-trained reranker, model-based PII,
  a live federated connector, a bi-temporal fact graph.

## Phase D: pilot verification and restricted workspaces

Branches `feat/pilot-verification` and `feat/workspace-access`, on top of `RAG-PDF` at `c853ab8`, 2026-12-26.

**Verified on the merged code** (local, one laptop, unless a line says otherwise):

- Backup drill passes, now including "a second backup or restore is refused while one is running".
- The stack's real backup (76 MB) restored into an empty stack: healthy after 34 s, 5,113 documents, 22,621 chunks and 314 accounts present, search and sign-in work.
- Monitoring containers recreated: targets up, 10 alert rules, dashboard, traces.
- Load for 10 minutes with a replica crashing (0 errors of 1,200) and with a replica left down (9% refused), 5 minutes at 20 searches a second (0 errors of 6,000), a worker killed while indexing (another finishes the job). Figures in `DEPLOYMENT.md`.
- Real internet: a signed webhook delivered to a public HTTPS receiver; bad certificates and redirects refused. Google's and Microsoft's sign-on metadata and every cloud connector's first request still pass without an account.
- Keyboard: automated checks on 14 pages (skip link, titles, focus order and visibility, answer announced).
- Tests on the final code: backend 218 passed and 4 skipped on SQLite, 222 passed and 1 skipped on PostgreSQL with a Qdrant server and Redis (one SDK test was added afterwards and passes with the files it touches); 19 browser tests; static scan and `npm audit` clean. CI results are on the pull request.

**Fixed**

- A request that was in flight when a person changed their password came back 401 and the page signed them out. The client now checks whether the session is still good and repeats the request once.
- Two restores (or a backup and a restore) could run at once and collide; found by doing it by accident. Both scripts now take a lock.
- Finished indexing jobs were never pruned; superseded ones older than 30 days now are.
- `deploy/backup.sh` exited with an error after a good backup whenever pruning skipped an unfinished folder, so cron would have reported a failure. Found by making the drill check the exit status.
- Webhook deliveries and connector syncs had no metrics; both have counters, an alert and a runbook entry.

**Built**

- Restricted workspaces: an admin gives a workspace a list of people, departments or groups; nobody else in the organization can open it or anything in it (`ARCHITECTURE.md`, security model). Until now every member of an organization could open every workspace.
- Organization export: `GET /api/v1/admin/export` returns one ZIP with the original files and JSON for workspaces, documents with their permissions, accounts (no password hashes or keys), conversations and evaluation sets. Admin only, audited; an API key exports only what its owner may read.
- `deploy/test/live_account_check.py` and the section "Checks that need your accounts" in `DEPLOYMENT.md`: what to register at Entra ID, Google, Okta and the drive services, and one command that reports afterwards what the real accounts proved.
- Slack and email receiver examples in `deploy/monitoring/alertmanager.yml`, both validated with `amtool`.

**Measured and not adopted**

- An open prompt-injection classifier (ProtectAI DeBERTa v3 base v2) beside the rule-based detector: much better on attacks typed at chatbots (1.00 against 0.45 on Lakera's set, 0.41 against 0.06 on deepset's), but it flags 41% of ordinary sentences that talk about instructions, costs 159 ms per passage, and the answering model already followed 0 of 30 attacks. Table and reasoning in `backend/benchmarks/RESULTS_INJECTION.md`.

**After the merge: the account list is paged.** Rebuilding the pilot stack (375 accounts) showed the Administration page drawing every account at once, about 1,500 controls, and the keyboard test ran out of time there. `GET /admin/users` now takes `q` (name or email), `limit` and `offset` like the document list (no `limit` still returns everything), and the page shows 50 accounts with a find box and "Show more". A new account is shown by filtering to it. Tested by `test_account_list_is_filtered_and_paged` and the browser suite on the dev app (22 accounts); the page has not been opened against several hundred accounts since the change.

### Findings in phase D

An independent read-only review of both branches (static, nothing run): 0 critical, 0 high, 2 medium, 5 low. All but one are fixed with a regression test in `tests/test_workspace_access.py`.

| Severity | Finding | Outcome |
|---|---|---|
| Medium | Comparing two documents by id did not check their workspace: the file name of a readable document in a closed workspace ended up in a trace the caller could read | Fixed: both documents must be in the workspace the caller opened |
| Medium | An API key with the `admin` scope read traces of workspaces closed to its owner | Fixed for traces and feedback counts. Such a key can still manage accounts, connectors and the audit log, so it is an admin credential in effect; documented |
| Low | A directory renaming or removing a group left the old name on workspace member lists, where a later group of that name would inherit it | Fixed: lists follow like document permissions; a list is never left empty |
| Low | With no workspace named, a request fell through to the first workspace open to the caller, so an upload could land somewhere wider than intended | Fixed: no name means the organization's first workspace, or a refusal |
| Low | Organization-wide totals (documents, storage) on the dashboard let a member infer the size of closed workspaces | Accepted: the quota is the organization's and members need to see it |
| Low | The backup lock was in `/tmp` and survived Ctrl-C under `sh` | Fixed: lock in the project folder, removed on signals, refused when the project name cannot be read |
| Low | The client's retry after a 401 also repeated a failed sign-in | Fixed: requests under `/auth/` are not repeated |

## Phase C: remaining advanced capabilities

Branches stacked on `RAG-PDF` at `e32a8a9`, one pull request each. State on 2026-12-24.

| Item | Status | Evidence |
|---|---|---|
| Image search | Done, off by default | Pictures in image files and PDF pages are embedded with CLIP into a second collection under the same permission filter; a question returns matching pictures beside the sources, and a picture can be used as the query. `tests/test_visual.py` (deletion, permissions, department changes, tenant isolation). Benchmarks on Flickr30k and InfoVQA in `benchmarks/RESULTS_VISUAL.md` |
| Connectors | Done against stand-ins, a real website and a real database; not against real cloud accounts | Website, PostgreSQL, Google Drive, OneDrive, SharePoint, Dropbox, Notion, Confluence. Incremental sync, deletion at the source, permission copy for the drives, encrypted credentials, OAuth sign-in. `tests/test_connectors.py` (13 tests), `deploy/test/connector_oauth_check.py` against Keycloak, `deploy/test/connector_probe.py` against the real services' addresses |
| Docling in Docker | Done | `WITH_DOCLING=1` builds a 3.7 GB backend image. Scored inside the container: 99.5% of table cells on the embedded-font benchmark, borderless tables 100% (`benchmarks/RESULTS_TABLES.md`) |
| Identity | Done against stand-ins and Keycloak; no hosted provider signed in to | Sign-on providers per organization (OpenID Connect or SAML 2.0, up to 10, secrets encrypted), found from the email address on the sign-in page. Groups from a provider's claim or from the directory give a role and a department and can be the readers of a document. SCIM 2.0 creates, updates, deactivates and removes accounts and groups; deactivation ends sessions and API keys. `tests/test_identity.py` (9 tests), `deploy/test/identity_check.py` against Keycloak 26 (SAML and OpenID Connect), `deploy/test/oidc_discovery_check.py` against Google's and Microsoft's published metadata, `e2e/identity.spec.ts` in the browser, `scim2-tester` 0.6.6: 0 errors and 0 deviations |
| Graph and research | Done; measured on synthetic sets only | The graph follows an entity across the ways its name is written (a short form is joined to a full name only when exactly one fits): 15 of 20 two-step chains joined on the name-variant benchmark against 3 of 20 with literal names, recall@5 0.688 against 0.537 (`benchmarks/RESULTS_MULTIHOP.md`). Research mode lists values on which two sources disagree, each checked against both passages: 20 of 20 found with no wrong report on an easy synthetic set. The agent refuses a repeated identical call and stops after `AGENT_BUDGET_SECONDS` (120). `tests/test_units.py`, `tests/test_api.py` |
| Prompt injection | Detector rewritten and gated; weak on the public set | 30 of 30 own attack cases flagged and 0 of 32 ordinary sentences, held by a unit test; **tuned on those cases**. On the public `deepset/prompt-injections` set it flags 6% with no false positives. `qwen3:8b` followed 0 of 30 attacks placed in its sources (`benchmarks/RESULTS_INJECTION.md`) |
| Webhooks and alert delivery | Done against a local receiver | Signed events for indexed, failed and deleted documents and finished syncs, written in the same transaction as the change, delivered with retries by every replica, to public addresses only. Admin page on *Integrations*, `verify_webhook` in the Python SDK. `tests/test_webhooks.py` (signature, tenant isolation, retries and giving up, private-address refusal, no redirect following). Alertmanager delivery to a webhook receiver verified by `deploy/test/alert_delivery.sh` |
| Accessibility | Machine-checkable part done | `e2e/a11y.spec.ts` runs axe (WCAG 2.1 A and AA) on the sign-in page and all 14 pages as an admin: no violations after three fixes (grey text below 4.5:1 on every page, progress bars without a name, scrollable code blocks not reachable by keyboard). Pages are scanned as they load: an open answer, a document's detail page and dialogs are not. Keyboard order and screen-reader sense were not reviewed by a person |

### Findings in phase C
- **Webhooks, graph and research review** (independent, after the first commit): no critical, 1 high, 2 medium, 9 low. All fixed with tests unless noted.
  - *High*: an endpoint that kept sending interim answers could hold the delivery loop of every process for ever, and across restarts. One request now has a 20 s deadline and a delivery cannot be claimed without end (`tests/test_webhooks.py`).
  - *Medium*: the check on a reported disagreement accepted a value whose words were merely somewhere in the passage, and the result was handed to the report as already checked. The value must now stand word for word, a proposal that reads like an instruction is dropped, and the report gets it as material (`tests/test_api.py`).
  - *Medium*: one organization's backlog or dead endpoint stood in front of everyone's deliveries. Per-endpoint share per pass, a cap on waiting deliveries, automatic switch-off, one endpoint per address.
  - *Low, fixed*: a late request overwriting a newer result; `https://:password@host` accepted as an address; `verify_webhook` raising the wrong error on odd input; quoted disagreements surviving the deletion of their document; graph facts not narrowed to readable documents when a caller names documents (not reachable through the API today); the text of any exception sent to the endpoint on a failed sync; resolver errors telling internal names apart; a surname shared by thousands making name resolution quadratic; graph facts not passed through the injection check.
  - *Not changed*: host names with non-ASCII labels are passed to TLS as they are (expected to fail closed; the URL import does the same).
- **Automated review comments on the pull requests**, all four valid and fixed: `document.indexed` was queued one commit after the document became ready (now the same commit); no `document.failed` when a job ran out of attempts through worker crashes; a SCIM group rename left documents readable by the old name, and a removed group's name stayed on documents where a later group of that name would have inherited them (`tests/test_identity.py`); the agent's time budget did not bound a model call already in flight (each call now gets what is left).
- **Browser tests and the sign-in limit**: with five specs the admin signed in more than ten times a minute and the suite failed at random. The specs now share `e2e/session.ts`, which waits out that refusal and no other.
- **Delivery loop**: removing a webhook while one of its deliveries was on its way raised in the loop and held up the deliveries behind it until the next pass. The loop now holds no database transaction during the outgoing request and treats a removed endpoint as done (`tests/test_webhooks.py`).
- **Overload test**: `test_load_above_the_limit...` failed in CI and locally depending on how long the tests before it took, because the count of organizations is cached for 60 s. It now pins the count it is about.
- **Proxy and API keep-alive**: a sign-in through the dev proxy failed once with a connection reset, the known race of a proxy reusing a connection the server has just closed after its 5 s idle time. The API now keeps idle connections 75 s and the proxy 30 s. The race was seen once and not reproduced on demand, so the fix is by construction, not by a before-and-after measurement.

- **The backend image had no fonts.** A PDF that names Helvetica, Times or Courier without embedding it was drawn in a fallback face. Page previews looked different from a desktop reader, and Docling read tables separated by horizontal rules as running text (0.26 of their cells; 1.0 with `fonts-liberation`). The font package is now in the standard image too.
- **Image search does not help with text-heavy pictures.** On 120 infographics OCR text finds the right one for 75% of questions and image search adds 3 points. On photographs it reaches recall@5 of 0.83. It is therefore off by default and described as a feature for pictures without text.
- **Connector review** (independent, before the first commit): no critical, 2 high, 7 medium, 7 low; all fixed with tests except the two noted below.
  - High: with permission copy on, a file whose readers the source did not report became readable by the whole organization. Now admins only; a domain share reaches that domain's accounts instead of everyone.
  - High: a file named `x/Handbook.pdf` at the source was stored as `Handbook.pdf` and replaced the document of that name uploaded here. Names from a source are no longer treated as paths.
  - Medium: a page that answered 503 was treated as deleted, together with everything reachable only through it; the sign-in start was a GET another site could trigger; a stored password followed a changed host; the allow-list matched a host on any port; an unshare did not reach an older version whose replacement failed; a query could return unbounded rows; one slow source could hold the sync loop for hours.
  - Left as documented limits: one enormous database cell is still read whole, and the allow-list is shared by all organizations of a deployment.
- **Identity review** (independent, before the first commit): no critical, 2 high, 5 medium, 6 low. Fixed with tests in `tests/test_identity.py` unless noted.
  - High: two patterns in the SCIM filter and address checks took cubic and quadratic time on crafted input and held the whole process while they ran. The filter pattern is rewritten, lengths are checked first.
  - High: a provider an admin added was fetched with no total deadline, no size limit and no address check, from a sign-in link anyone can open. It could hold every worker, or make the server call internal services. Such providers now go through the guarded fetch of the URL import, and one slow provider holds one worker.
  - Medium: leaving the last group did not take away what it gave when the provider then sends no groups claim; the directory could move a password account that never used single sign-on to another address and so hand it to that address's holder; an account an admin had switched off, or the directory had removed, came back with its old API keys, role and password; lists were built whole and one request could carry unlimited operations; a changed group mapping reached people only at their next sign-in, never for API keys.
  - Low, fixed: a start link could replace the session of a person signed in to another organization; ids with digits the database cannot take answered 500; group names differing only in case were two groups with the same rights; a long issuer could cut the person out of the stored identity; the organization endpoint returned the provisioning token's hash; any parser or verifier error in a SAML answer is now a refusal.
  - Left as documented limits: the provider lookup on the sign-in page tells whether an address has an account in an organization with a provider (rate-limited per address of the caller); provider ids are sequential; an address is unique across the deployment, so one organization can take an address before another does; a group name on a document is free text, so it is only as trustworthy as the directory that hands out group names (a group removed or renamed through SCIM is now taken off or renamed on its documents; a group that only ever came from a sign-in claim is not tracked); SAML identities are the address itself.
- **A similarity score does not say "no match".** The scores of true matches and of unrelated questions overlap; the default threshold keeps 82% of matches and shows a picture for 6% of unrelated questions. Pictures are shown to the person and never passed to the model.

## Phase A: production readiness

| Item | Status | Evidence |
|---|---|---|
| 1. Automated CI | Done | `.github/workflows/ci.yml`: backend tests on SQLite and on PostgreSQL + Qdrant + Redis, migrations up and down, frontend type check, lint and build, dependency, static and secret scans, the compose stack with smoke and browser tests, restart and worker failover. All six jobs pass on GitHub's Ubuntu machines (second run, commit `d7cb6d8`): backend 117 s on SQLite and 188 s on PostgreSQL, migrations, frontend, scans, and the compose stack with browser tests, restart and worker failover in 341 s. The first run failed on two lint errors and on scripts that were not executable; both fixed |
| 2. Three missing regression tests | Done | Download deadline, withheld SQL tool output, cleared agent tool output: `backend/tests/test_review2.py` |
| 3. Load, concurrency, stress, failure recovery | Done, short runs on one machine | Open-loop load test, overload, five injected failures. Figures in `DEPLOYMENT.md`, *Capacity*. Four defects found and fixed (below) |
| 4. Clean Linux host | Done, two ways | On GitHub's Ubuntu machines the CI job deploys the compose stack from nothing, runs the smoke and browser tests, restarts it and kills a worker. Locally `deploy/test/linux_host_check.sh` passes on commit `3c0e58c`: an Alpine host with its own Docker 27.5 engine and no images or volumes builds and is healthy in 154 s, migrations are at head, a cited answer is returned, a killed API process is back in 10 s, and after a reboot of the host everything comes back by itself with the earlier document still there, then a killed worker's job is finished by the other |
| 5. TLS, reverse proxy, headers, trusted proxies | Done against a local certificate authority | `deploy/test/tls_check.sh` and `proxy_check.sh` pass. Not done: issuance by Let's Encrypt for a real host name |
| 6. Distributed jobs and rate limits | Done | Leased job queue in the database, separate worker containers, limits shared through Redis. Celery was considered and not used (reason in `ARCHITECTURE.md`, *Decisions*) |
| 7. Observability | Done | Metrics, traces, JSON logs, eight alerts with runbooks, one dashboard. One alert was fired by a real outage. Alertmanager has no receiver configured: it notifies nobody until one is added |
| 8. Backups, restore, revocation | Done | `deploy/test/backup_drill.sh` passes. Scheduling is a documented cron line, not something this repository runs |
| 9. Fix what was found | Done | See *Findings on this branch* |

## Phase B: advanced capabilities

Each item was first measured or audited against what already existed; things were added only where a measurement showed a gap.

| Item | Outcome | Evidence |
|---|---|---|
| PDF tables | Added: cells of ruled tables are read, tables are stitched across page breaks and named after their caption. Answers with the expected value went from 0.764 to 1.000 on the table benchmark | `backend/benchmarks/RESULTS_TABLES.md` |
| Docling | Added as an optional engine (`PDF_TABLES=docling`) for tables without lines: 1.000 extraction against 0.805, at about 3.7 s a page against 30 ms. Not the default, not in the Docker image | same file |
| SPLADE | Measured, not adopted: +0.007 nDCG@10 over BM25 when fused with the dense model, at a thousandth of the indexing speed | `RESULTS_SPARSE.md` |
| Knowledge graph, multi-hop | Benchmarked for the first time. As shipped it changed nothing (its chunks were cut by the reranker). Fixed, and a second step added: 0 of 40 two-document answers without the graph, 40 of 40 with it | `RESULTS_MULTIHOP.md` |
| Evaluation | Ragas not added. Added instead: a model-free "expected answer present" metric, a check that the judging model separates supported from contradicted answers, and two regression gates that run with the tests | `RESULTS_JUDGE.md`, `tests/test_api.py::test_retrieval_quality_has_not_regressed`, `tests/test_units.py::test_pdf_table_benchmark_has_not_regressed` |
| Single sign-on | Added: OpenID Connect with PKCE. Verified against Keycloak 26 in Docker. Independently reviewed; findings below | `backend/app/sso.py`, `deploy/test/sso_check.py`, 25 tests |
| Python SDK | Added: one file over the existing HTTP API | `sdk/python/rag_client.py`, `tests/test_sdk.py` |
| Chunking, hybrid fusion, reranking, query rewriting, agents, citations, abstention, multi-tenant permissions | Audited, already present and benchmarked on earlier branches; unchanged | `RESULTS.md`, `RESULTS_SCIFACT.md` |
| Visual retrieval (image embeddings) | Not done. Images are still found through captions and OCR text only | |
| Third-party connectors | Not done | |

### Findings in phase B

| Finding | How it was found | Fix |
|---|---|---|
| The knowledge graph had no effect on answers: every chunk it added was removed by the relevance cut | Multi-hop benchmark, first run | Up to three graph-linked chunks are kept and hold their places in the result |
| The citation check failed 22% of correct table answers | Table benchmark | It now counts the section heading shown to the model with each source |
| A table without a heading was named "Table on page 1" and lost to look-alike tables (right table first for 72% of questions) | Table benchmark | Named after its caption or the page title |
| Single sign-on could open an account of the same address in another organization, which anyone may have created there | Independent review | Bound to the first organization |
| Any person a public identity provider vouches for got an account | Independent review | Accounts are created only for email domains the operator names; new accounts have no department |
| The provider could be configured or discovered over plain HTTP | Independent review | HTTPS required except on localhost |
| Accounts were matched by email only, so a reassigned address took over the account | Independent review | Tied to the provider's issuer and subject at first sign-in |
| `OIDC_AUTO_PROVISION=false` was not passed into the containers and was silently ignored | Independent review | Passed through |
| A link could put arbitrary text on the sign-in page as a single sign-on error | Independent review | Fixed codes; the page shows its own wording |
| Provider outages, malformed answers and non-ASCII parameters ended in a 500 and left the one-time cookie | Independent review | Handled; the cookie is always cleared; a failed provider is not asked again for 15 s |
| The container's access log recorded sign-in codes in query strings | Independent review | uvicorn's access log is off; the app's own request log records paths only |
| Smaller: multi-audience tokens, addresses with non-ASCII look-alike characters, the one-time cookie's Secure flag | Independent review | Fixed, with tests |

Not changed after the review: behind a proxy chain whose hop count is misconfigured all single sign-on attempts share one rate-limit bucket (set `TRUSTED_PROXY_HOPS` as `DEPLOYMENT.md` describes).

The judging model (`qwen3:8b`) scores a supported answer 1.0 and a contradicted one 0.0 in all 20 cases, but gives 0.8 to an answer in which one of two claims is unsupported: it under-penalises additions, so faithfulness figures are upper bounds.

## Verification performed on the phase B branch

| Check | Result |
|---|---|
| Backend tests, SQLite + embedded Qdrant + Redis | 169 passed (101 s) |
| Backend tests, PostgreSQL 16 + Qdrant 1.21 server + Redis | 169 passed (111 s) |
| Migrations on PostgreSQL | Upgrade from empty (6 steps), `alembic check` finds no drift, downgrade to the baseline, upgrade again; head `e20d5f7a9c43` |
| Migration on a populated database | The running compose stack (313 users, about 5,100 documents) upgraded in place at restart |
| Frontend | Type check, lint (0 errors) and production build |
| Static and dependency scans | `bandit` 0 findings at medium or above over the backend and the SDK; `pip-audit` clean apart from the known Pillow advisory |
| Docker stack rebuilt with this branch | `deploy/test/smoke.sh` passed, 9 browser tests passed, no error lines in the API and worker logs |
| Single sign-on against Keycloak 26 | `deploy/test/sso_check.py` passed after the review fixes |
| Benchmarks | Tables, multi-hop, sparse comparison and judge check, each run on this branch; files named in the phase B table |

Not re-run on this branch: the Linux host check, TLS, proxy, backup and load checks of phase A (the code they exercise is unchanged apart from the container's start command). CI on GitHub passed all six jobs on commit `e5f08f0` of this branch, including the compose stack deployed from nothing on Ubuntu.

## Verification performed on the phase A branch

| Check | Result |
|---|---|
| Backend tests, SQLite + embedded Qdrant + Redis | 129 passed (85 s) |
| Backend tests, PostgreSQL 16 + Qdrant 1.21 server + Redis | 129 passed (92 s) |
| Migrations on PostgreSQL | Upgrade from empty (5 steps), `alembic check` finds no drift, downgrade to the baseline, upgrade again; head `e19c4e6d8b32` |
| Frontend | Type check, lint (0 errors) and production build on Next.js 16.5.3; `npm audit` 0 vulnerabilities |
| Static and dependency scans | `bandit` 0 findings at medium or above; `pip-audit` reports only Pillow CVE-2026-137940, which has no fixed release |
| Browser tests (Playwright, Edge) against the Docker stack | 9 passed, with the new security headers and CSP |
| Smoke test (`deploy/test/smoke.sh`) | Passes: sign-in, upload, indexing by a worker, cited answer, `/metrics` not reachable from outside including through path tricks |
| Worker failover | A worker killed while indexing a 6,000-paragraph file; the other worker finished the job on attempt 2 |
| Two API replicas | A burst of 330 requests from one user at a limit of 300 per minute: 306 accepted, 24 refused, split 166/164 between the replicas |
| Network split | From the proxy and the web UI containers, `db`, `redis` and `qdrant` do not resolve |
| Monitoring | Both scrape targets up, 8 rules loaded, dashboard queries return data, an upload and its indexing job appear as one trace in Jaeger. Stopping the vector store raised `DependencyDown` in Alertmanager after 159 s; it cleared after restart |
| TLS (`tls_check.sh`) | Certificate obtained over ACME from a local test authority, HTTP redirects to HTTPS, HSTS and CSP sent, TLS 1.1 refused, TLS 1.3 works, cookie `Secure` and `HttpOnly` |
| Proxy chain (`proxy_check.sh`) | Behind one proxy and behind two, the API records each client's own address and ignores a forged `X-Forwarded-For` |
| Backup drill (`backup_drill.sh`) | Three backups with the oldest pruned, an unfinished backup and a foreign folder left alone, a truncated backup refused before anything was replaced, document and index back after restore, old sessions refused, API keys kept with `KEEP_API_KEYS=1` and revoked without, both workers back. Restore took 27 s on a 1 MB backup |
| Load and failure injection | `DEPLOYMENT.md`, *Capacity* |
| Stalled request bodies | 24 unauthenticated requests with a body that never arrives: 6 searches sent meanwhile all returned 200 in 1.3 s; the API answers a stalled request with 408 after 10 s |

## Findings on this branch

**Found by load testing** (before and after figures in `DEPLOYMENT.md`)

| Finding | Fix |
|---|---|
| The embedding and reranking models used one thread per core: 5 times the CPU for no gain, and no benefit from more workers | `MODEL_THREADS`, default 4 |
| The database pool (15) was smaller than the request threads (40): HTTP 500 after a 30 s wait under load | Pool sized to the threads |
| Nothing bounded work in progress: above capacity every request took up to a minute | At most 8 searches and answers per API process; the excess gets 503 with `Retry-After` after at most 3 s |
| With the vector store or the database stopped, requests hung or returned 500 | 503 at once; the vector store is not asked again for 5 s after a failed call |
| Against a Qdrant server all vector queries of a process ran one after another | No lock against a server |
| With Redis stopped, requests waited 4 to 8 s | No client retries, 0.5 s timeouts. One request per replica still waits about 4 s when Redis disappears, for name resolution |

**Found by the backup drill**: after a restore, a session that had been revoked after the backup was taken could be valid again, because the restored version counter could land on its number. The restore now jumps to a value no session ever carried.

**Found by an independent review of the branch** (a separate reviewer reading the diff): no critical finding.

| Severity | Finding | What was done |
|---|---|---|
| High | An unauthenticated caller sending a request body one byte at a time could hold every place of the new limit on work in progress | The body is read first with a 10 s deadline (408), after the size check. Test, and checked on the running stack |
| Medium | With several organizations, one could hold every place | An organization gets at most half of a process's places when there is more than one. Test |
| Medium | If revoking sessions or keys failed during a restore, the stack started anyway | The restore stops with the stack down and says what to do |
| Low | Callers could choose trace ids and have `baggage` forwarded to the model provider | The proxy removes `traceparent`, `tracestate`, `baggage` |
| Low | The load-balancer example trusted all private addresses | Labelled as test-only; the guide says to list the balancer's address only |
| Low | The Linux check's engine listened without TLS on the Docker network | Default TLS listener |
| Low | CI: checkout token left in the workspace mounted into a third-party image; Pillow exception | Checkouts keep no token, the scanner is pinned by digest and mounted read-only; uploaded images reach only the decoders of accepted formats |
| Low | Backup files readable by other users of the host | Written with owner-only permissions |
| Low | Grafana comment claimed a forced password change | Corrected; the guide says to set `GRAFANA_PASSWORD` |
| Low | The request metric's method label was caller-chosen | Fixed set |
| Low | CSP allows inline scripts | Documented as a limit: Next.js emits inline scripts, a nonce-based policy is not built |
| Note | A hung job renewed its lease forever | Past two hours its lease is left to expire. Test |
| Note | Leases use each worker's clock; Redis has no password | Documented in `DEPLOYMENT.md`, *Limits*; the stores are on their own network |

The reviewer checked and found clean: exposure of `/metrics` and the monitoring services, Redis key handling, bypasses of the limit by path variants, SQL in the new code, the session-version jump, the proxy's handling of `X-Forwarded-For`, CI permissions. It could not verify by reading alone: the slow-body scenario (then checked on the running stack), the encoded-path route to `/metrics` (now in the smoke test), what the Pillow advisory affects.

**Found by the first CI run**: two lint errors under the upgraded lint rules, shell scripts committed without the executable bit, and a CI step whose failure was hidden by a pipe. Fixed.

**Found by an automated review of the pull request** (Codex): a place in the limit on work in progress was released when the response body finished streaming, so a response whose headers could not be sent kept its place until a restart. Reproduced with a test that failed, then fixed: the place is held around the whole send and released however it ends.

**Found by the Linux host check**: one run, made while another program on the machine was downloading from the model hub, ended with an indexing job failed for good. Every start asked the hub about model files it already had, and the library reports a failed fetch as an error type the job runner does not retry. Models are now loaded from the local cache without any network call when they are there (checked: all three models load in 1.7 s with the hub unreachable), and a fetch that fails is retried. The same run exposed two faults in the check itself (the stand-in model server had no restart policy; notes were kept in a folder the reboot clears), fixed.

## Security findings of the earlier branches (merged in pull request 2)

**The seven findings of the review** (commit `aa9c9e3`)

1. URL imports kept `visibility: org` whatever was asked. The chosen department or private setting is now applied.
2. URL fetching could be redirected to internal addresses (SSRF, DNS rebinding). The host is resolved once, every address must be public, the connection goes to that address, and each redirect is checked the same way.
3. Search Explorer did not use the daily query quota. It does now.
4. The agent's SQL and table tools ignored the documents selected for a question. They are limited to them.
5. A conversation could be continued from another workspace. A session is bound to its workspace.
6. Any editor could re-index any document. Re-indexing, deleting, changing permissions, building a graph and uploading a new version need the uploader or an admin.
7. Related paths were re-checked: traces, feedback, conversations, evaluation rows and explorer stages are scoped to what the caller may read.

**First wider audit** (commit `b8d645d`): sign-up closes after the first organization; signing out and changing a password end sessions on the server; per-question evaluation rows are private to whoever ran them; limits on hostile files (unpacked size, image pixels, sheet size); a job that keeps failing is given up; deleting a document also removes its quotes from conversations and deleting a workspace its conversations and traces; quarantined text cannot come back through a parent passage; document text cannot close the prompt markup; the SQL tool has a function allowlist, a value size limit and a 5 second deadline; errors show a reference instead of internals.

**Second, independent review of the whole branch** (commit `35e8498`). It found no way to read another organization's or another user's restricted content. It did find:

| Severity | Finding | Fix |
|---|---|---|
| High | Anonymous callers could make the API buffer large bodies, fill the rate limiter with keys, and make every `/health` call reach the model provider | Bodies are refused by size before authentication (in the API and in the proxy), uploads without a credential are refused before the file is read, sign-in is also limited per address, `/health` asks the model provider at most every 15 s |
| Medium | One account could occupy every worker thread (slow URL downloads, many answer streams) | 30 s total per download, two downloads and four answer streams per user |
| Medium | Re-indexing a huge file with semantic chunking held the lock every query needs | Embedding in 2,000-sentence windows, lock per batch, OCR capped at 300 runs per document, pictures inside slides size-checked |
| Medium | Evaluation runs did not use the query quota | Every question is recorded as a query and a run needs room for all of them; graph builds are rate limited; runs cut off by a restart are marked failed |
| Medium | API keys survived a password change or reset | Both revoke the user's keys |
| Low | Evaluation datasets could be changed, deleted, read and run by any editor | They belong to their author or an admin |
| Low | A heading or file name written as an instruction reached the model as metadata | Such headings are dropped, such file names refused, such SQL output withheld |
| Low | NAT64, 6to4 and Teredo addresses passed the URL check | Refused |
| Low | Sign-out with a junk `Authorization` header left the cookie session alive; tokens without an id could not be revoked | Both closed |
| Low | Indexing errors showed exception text to the uploader | Only "bad file" messages are shown |
| Low | `restore.sh` deleted live data before checking the backup; an older dump into a newer schema left extra tables | Checks first; restores into an empty database |

Reported and left as documented limits: a same-named upload tells an editor that a file of that name exists in their workspace even if they cannot read it; a long answer stream or evaluation run keeps running after its user is deactivated; first-run takeover if the stack is exposed before anyone signs up (use `BOOTSTRAP_ADMIN_EMAIL`). (A restore bringing revoked keys back was on this list; it is fixed on this branch.)

## Benchmarks

Full tables: `backend/benchmarks/RESULTS.md` (bundled corpus) and `backend/benchmarks/RESULTS_SCIFACT.md`.

**Bundled corpus** (12 documents in 9 formats, 28 chunks, 32 questions of which 6 unanswerable), final code:

| Configuration | Recall@5 | MRR | nDCG@5 | Refuses correctly (retrieval only) | p50 |
|---|---|---|---|---|---|
| Dense only | 1.000 | 0.962 | 0.928 | 0.812 | 12 ms |
| Sparse (BM25) only | 1.000 | 0.971 | 0.952 | 0.844 | 6 ms |
| Hybrid RRF | 1.000 | 0.942 | 0.921 | 0.812 | 8 ms |
| Hybrid + rerank | 1.000 | 1.000 | 0.973 | 0.812 | 945 ms |
| Default (adds dynamic top-K) | 1.000 | 1.000 | 0.997 | 0.906 | 999 ms |

End to end with `qwen3:8b` (the same model judges, so read the judged figures with that in mind): citation correctness 1.000, faithfulness 0.985, correctness 0.942, all 6 unanswerable questions refused, no answerable question refused.

Table retrieval, the weak spot of the previous round: a table is now also offered to the reranker as its best-matching rows. Table recall@5 went from 0.750 to 1.000 and the default configuration's MRR from 0.962 to 1.000 (before/after on fresh instances). The corpus is tiny, so this shows the defect is gone, not how the system ranks in general.

**SciFact (BEIR)**: 5,183 scientific abstracts, 18,069 chunks, 300 questions, PostgreSQL + Qdrant server:

| Configuration | Recall@1 | Recall@5 | MRR | nDCG@5 | p50 |
|---|---|---|---|---|---|
| Dense only | 0.581 | 0.777 | 0.679 | 0.701 | 353 ms |
| Sparse (BM25) only | 0.526 | 0.716 | 0.616 | 0.641 | 369 ms |
| Hybrid RRF | 0.582 | 0.772 | 0.680 | 0.700 | 329 ms |
| Hybrid + rerank (default reranker) | 0.537 | 0.791 | 0.654 | 0.689 | 1188 ms |
| Hybrid + rerank (`jina-reranker-v1-turbo-en`) | 0.582 | 0.779 | 0.686 | 0.705 | 1325 ms |
| Default (rerank + dynamic top-K) | 0.537 | 0.768 | 0.647 | 0.677 | 1391 ms |

What this says: on this dataset hybrid search is as good as dense alone, and neither reranker clearly beats hybrid search without reranking while costing about a second per question. The second reranker was tried because of that and was not adopted: it is no better than no reranking here, and the refusal threshold is calibrated on the current model's scores. Reranking stays on by default because it helps on tables and keyword questions and drives refusals; for a corpus like SciFact it should be switched off per workspace.

**NFCorpus (BEIR)**, the second independent benchmark: 3,633 abstracts, 13,275 chunks, 323 questions, SQLite + embedded Qdrant, 2026-12-24 (`benchmarks/RESULTS_NFCORPUS.md`). Document-level, the way BEIR counts:

| Configuration | nDCG@10 | Recall@10 | p50 |
|---|---|---|---|
| Dense only | 0.352 | 0.169 | 201 ms |
| Sparse (BM25) only | 0.313 | 0.150 | 211 ms |
| Hybrid RRF | 0.360 | 0.176 | 403 ms |
| Hybrid + rerank | 0.363 | 0.173 | 764 ms |

What this says: hybrid search beats either part alone here, which SciFact did not show. Reranking adds 0.003 for about 360 ms, again not worth its latency on this kind of text (no significance test was run). The BEIR paper reports 0.325 for BM25 on this dataset; the BM25 here works on chunks with its own tokenizer, so the two are close and not identical. The default's dynamic top-K wrongly refuses 6.8% of these questions: it is a setting to switch off for a corpus where every question has an answer. Recall is low by construction (a median of 16 relevant documents per question). Latencies were taken on a busy laptop.

**Latency at 5,183 documents** (after the fixes): paged document list 0.16 s (the full list is 0.6 s and 3 MB, which is what the page used to load), name search 12 ms, dashboard 0.1 to 0.2 s, hybrid search 0.4 to 0.5 s, default reranked search 1.1 to 1.4 s. A search makes 4 database round trips instead of about 13.

Throughput under concurrent load, indexing throughput by number of workers and behaviour under injected failures are in `DEPLOYMENT.md`, section *Capacity*. The single-request latencies above were measured before the model thread count was fixed on this branch; a default reranked search is now about 0.5 s instead of 1.1 to 1.4 s.

## Known limitations

**Not built**

- Ragas. The metric families are implemented directly, and the judge is checked by `benchmarks/judge_check.py`.
- SPLADE. Measured and left out (`RESULTS_SPARSE.md`); sparse retrieval is BM25.
- A page-image retrieval model for charts (image search uses CLIP, which cannot read a page).
- Object storage. Files are on a Docker volume shared by the API and the workers, which ties them to one host.
- A nonce-based Content-Security-Policy, continuous database archiving. The backup script calls a copy command of yours (`BACKUP_COPY_CMD`) but ships none. Alerts reach Alertmanager and a webhook receiver in the test; a channel that reaches a person (Slack, email, a pager) needs your own receiver address.

**Built, with known limits**

- Capacity is set by CPU: about 3 default (reranked) searches per second on the test laptop, about 40 per second without reranking. More API replicas help only while cores are free.
- Model calls run one at a time inside a process.
- Evaluation runs execute in the API replica that started them; a replica that restarts fails its unfinished runs.
- Quotas are soft under concurrency: simultaneous requests at the limit can exceed it by a few.
- Indexing workers are shared by all organizations. The queue takes the organization with the fewest jobs in progress first, so a backlog of one does not hold up another's file; with a single job thread (`INGEST_WORKERS=1` and one worker) nothing is in progress when the next job is chosen, and the order is oldest first as before.
- With several organizations, two of them together can still hold every place for searches and answers of a replica.
- The document list checks permissions in Python, so it reads every row of the workspace; fine at 5,000 documents, needs moving into SQL well before 100,000.
- Analytics aggregates in Python and will need SQL roll-ups past roughly 100,000 traces.
- The knowledge graph is benchmarked on a synthetic corpus only. Entity names are matched after normalising (case, punctuation, titles, legal suffixes, "Surname, Given" order), and a short form is joined to a full name only when exactly one fits, so two people who share a surname stay apart and are not joined; there is no learned entity linking. Extraction is capped at 80 chunks per document, and with it on, up to three linked chunks reach the model even when they look unrelated, so abstention relies more on the model.
- PDF tables without drawn lines are read as page text unless Docling is switched on. With Docling, a borderless table in a PDF that does not embed its fonts depends on the fonts of the machine (0.29 of cells in the container, 1.0 with fonts embedded). Tables inside scanned pages are OCR text.
- Single sign-on has not signed a person in at a hosted provider: Entra ID, Google and Okta need a tenant and an app registration. Checked instead: Keycloak 26 end to end, and Google's and Microsoft's published metadata and keys. No directory has provisioned over SCIM; the check is the `scim2-tester` suite. SAML accepts a signed response from the identity provider's pinned certificate only: no encrypted assertions, no single logout, no metadata refresh when the provider rotates its certificate. SCIM filters understand `attr eq "value"` only, there is no bulk endpoint, and `userName` must be an email address. Without SCIM, an account is not removed when a person leaves the provider: their next sign-in fails, an open session lasts until it expires or an admin deactivates the user.
- Citation verification is lexical: it catches wrong numbers and unrelated citations, not subtle paraphrase errors.
- Chunk text and table files are not encrypted at rest even when file encryption is on. Use disk encryption.
- Pillow 13.0.0 has an open advisory (CVE-2026-137940) with no fixed release.

**Not verified**

- A certificate from a public authority for a real host name.
- A long-lived server of your own (the Linux checks ran on GitHub's short-lived Ubuntu machines and on a clean engine on this laptop), and more than one host.
- Load for longer than 10 minutes, or from real users.
- A restore of more than 76 MB.
- Use by a person with a keyboard only or a screen reader (the checks are automated).
- A restricted workspace's effect on connectors: a connector syncs into the workspace it was created in, and only admins manage connectors.
- Vision captions beyond one image.

## Deployment readiness

Ready for a controlled production pilot on one Docker host: the stack starts from documented steps, scales its API and workers on that host, sheds overload instead of collapsing, survives the loss of a replica, a worker, Redis, the vector store or the database with the behaviour listed in `DEPLOYMENT.md`, and is monitored, backed up and restorable with scripts that are themselves tested. Before going beyond a pilot: run it on the real host with its real name so the certificate path is exercised, add an alert receiver and an off-host backup copy, and load-test for hours with the expected mix of questions on that hardware.

Setup, configuration, scaling, backup, monitoring and measured capacity: `DEPLOYMENT.md`. Design and security model: `ARCHITECTURE.md`. Alerts: `docs/runbooks.md`.
