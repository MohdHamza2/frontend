# Where LexiScan can be different

Written 26 December 2026 from a scan of product documentation, open-source projects and recent papers. "Not found" means absent
from the pages that were read, not proven absent from the product. Items marked [U] rest on a search snippet, not a page that
was opened. Dify, Perplexity Enterprise and Elastic were not researched.

## What the products do today

| Area | What was found | Source |
|---|---|---|
| Answers as of a date | Nothing in the Onyx or RAGFlow READMEs | github.com/onyx-dot-app/onyx, github.com/infiniflow/ragflow |
| Stale or contradictory content | Purview suggests retention for content untouched for 3+ years; no contradiction detection found anywhere | learn.microsoft.com/en-us/purview/dspm-for-ai |
| Sensitive data and access | Glean Protect gives one-time CSV reports; continuous scanning is a paid add-on; no per-user simulation described. Purview assesses the top 100 SharePoint sites weekly | docs.glean.com/administration/protect/overview |
| Self-tuning retrieval | Nothing found in the product pages read | |
| Audio and video | Glean indexes Zoom transcript files; NotebookLM Enterprise takes audio files and YouTube; time-stamped citations not stated | docs.glean.com (Zoom transcripts), docs.cloud.google.com (NotebookLM Enterprise) |
| Claim verification | Vectara exposes a factual-consistency score; Hebbia reviewers still check citations by hand [U] | huggingface.co/vectara/hallucination_evaluation_model |
| Federated search | Azure queries SharePoint live with the user's token (preview, text only, 25 results); Glean argues federated results are slow and poorly ranked | learn.microsoft.com/azure/search, glean.com/blog/federated-indexed-enterprise-ai |

## Opportunities, evaluated

Value and risk are judgements; feasibility is for one machine with a small local model.

| # | Opportunity | Value | Feasibility | Cost | Main risk | Edge over products read | Status |
|---|---|---|---|---|---|---|---|
| 1 | Answers as of a date, from versions kept in the index | High | Easy: a payload flag and a document filter | Index grows with kept versions | "As of" is when the system learned of a version, not when a rule took effect | None of them documents it | Built |
| 2 | What changed between versions, with the figures that moved | High | Easy: sentence diff, no model | None | Formatting noise in the diff | Not found | Built |
| 3 | Exposure map: sensitive findings ranked by how many people can read them | High | Easy: pattern scan with check digits | Milliseconds per chunk | A pattern scan is not compliance; names and addresses are out of scope | Continuous and built in, where Glean charges extra | Built |
| 4 | View-as-user and permission-change preview | High | Easy: reuses the permission check | None | Must stay admin-only and audited | No per-user simulation found | Built |
| 5 | Knowledge-gap report from refused questions | High | Easy: cluster refused questions | One embedding per question | Shows admins other people's questions | Not found | Built |
| 6 | Corpus contradiction scan with a review queue | Medium | Batch job; model step optional | Minutes per scan with the model | False positives; best published automated AUROC is 75% (arxiv.org/abs/2509.23233) | Not found | Built (sentence test; model step optional) |
| 7 | Answers invalidated by a later change | High | Easy: compare quoted passages with the current version | None | Only conversations, not API answers | Not found | Built |
| 8 | Documents past a date they state | Medium | Easy: date patterns | None | Alert fatigue | Purview's is age-based only | Built |
| 9 | Regression-gated auto-tuning over the evaluation studio | High | Overnight grid on a set of questions | Minutes to hours | Overfitting a small set (syftr: arxiv.org/abs/2505.20266; AutoRAG: github.com/Marker-Inc-Korea/AutoRAG) | Not found in products | Planned this round |
| 10 | Meeting and audio ingestion with time-stamped citations | High | faster-whisper small transcribes 13 min in 51 s on a desktop CPU (github.com/SYSTRAN/faster-whisper) | A 250 MB model | Speaker separation costs much more | Time-stamped links not stated by the products | Planned this round |
| 11 | Calibrated confidence and measured abstention | Medium | A fit on a labelled set | None at answer time | Drift between corpora | Vectara scores consistency; none publishes calibration | Built in phase F (fitted on RAGTruth) |
| 12 | Sentence-level verification with a small NLI model (HHEM-2.1-Open, 0.1B, CPU) | Medium | 1–2 s per answer | 600 MB RAM | Adds latency to every answer | Vectara only | Built in phase F with ModernBERT-base-nli; the small DeBERTa models were worse than the word check |
| 13 | Feedback-trained reranker | Medium | Small gradient-boosted model | Needs months of feedback | Feedback leaking across permissions | AutoRAG does it; products do not say | Not started |
| 14 | Model-based PII (GLiNER, about 81 F1 on its vendor's benchmark) | Medium | 200 MB ONNX model on CPU | Slower indexing | Not compliance-grade either | Would add names and addresses | Not started |
| 15 | Live federated connector fused with the index | Medium | Moderate; needs a real source account | Latency and rate limits | Partial, unranked results | Azure has a preview | Not started; needs accounts |
| 16 | Bi-temporal fact graph (Graphiti-style invalidation instead of deletion) | Medium | Hard with a small model: wants reliable structured output | Model call per fact | Extraction quality | Zep/Graphiti do it for agent memory, not documents | Not started |

The first eight share one idea: the platform already knows every version, every permission and every refused question, so it can
report on the knowledge base itself, not only answer from it. That is where the products read are thinnest.

## Second survey, 30 December 2026

Twelve further opportunities from a search of current papers, open-source projects and products, with what was done.

| # | Opportunity | Evidence read | Status |
|---|---|---|---|
| 1 | Claim-level verification with the deciding passage shown | Vectara and Contextual AI ship it; RAGTruth to measure it | Built: `RESULTS_CLAIMS.md` |
| 2 | Calibrated confidence | arXiv 2405.01563, 2506.20978; drift caveat in 2603.16817 | Built (two constants fitted on held-out data); risk-controlled (conformal) abstention not built |
| 3 | Conflicts between cited sources shown with the answer | MADAM-RAG, arXiv 2504.13079 | Built, and the health report now reads for contradictions in words: `RESULTS_CONTRADICTION.md` |
| 4 | Speaker separation with speaker-attributed transcripts | sherpa-onnx with pyannote-segmentation-3.0 | Built: `RESULTS_SPEAKERS.md` |
| 5 | A classifier that screens retrieved text for injected instructions | `protectai/deberta-v3-base-prompt-injection-v2` | Not adopted: the classifier measured in phase D flagged 41% of ordinary sentences (`RESULTS_INJECTION.md`); not measured again |
| 6 | Query-time graph summaries (LazyGraphRAG) | Microsoft's description | Not built |
| 7 | Personalised PageRank over the entity graph (HippoRAG 2) | Its paper and repository | Not built |
| 8 | An MCP server, so any agent can use the knowledge base under its permissions | Glean and Onyx offer one | Built (`/api/v1/mcp`). The other half, calling other MCP servers for federated search, is not built |
| 9 | Late-interaction reranking (ColBERT) | fastembed ships a model | Not built; reranking has not paid for its latency on the public sets so far |
| 10 | Contextual retrieval or late chunking | Anthropic's and Jina's write-ups | Not built |
| 11 | An embedding adapter trained on feedback | Published adapter recipes | Not built; needs months of feedback |
| 12 | Key frames of a video read as pictures | PyAV decodes key frames only | Built; scene test fixed after a real slide video showed one frame for three slides |

## Third survey, 2 January 2027

Sixteen candidates from a further search (papers, model cards, dataset cards and repositories), with what was done. "Not
checked" means the claim rests on a page that was not opened or a licence that was not read.

| # | Opportunity | Evidence read | Status |
|---|---|---|---|
| 1 | Citations at the line of a recording, not the passage | Own measurement: citations were a median 19 s early | Built: a time mark on every line; median 0.8 s (`RESULTS_AUDIO.md`) |
| 2 | A threshold with a statistical guarantee (Learn-then-Test, as in MAPIE's risk control) | Angelopoulos et al. 2021; MAPIE documentation | Built as `trust.risk_cut` (own small implementation, no new dependency); held on RAGTruth's test split (`RESULTS_CLAIMS.md`) |
| 3 | Token-level hallucination detection (LettuceDetect, ModernBERT) | Model cards; Hugging Face search for an ONNX export (none) | Not adopted: needs PyTorch in the image, and its published F1 is on RAGTruth, which it is trained on |
| 4 | A second reader for borderline contradictions, and harder public data | CONFLICTS (Cattan et al. 2025, Apache-2.0, licence read) | Built and measured (`RESULTS_CONTRADICTION.md`). Used as a reader that must agree, after the real corpus showed the entailment model alone reporting false contradictions: precision up everywhere, recall up on sentence pairs and down on passages |
| 5 | A lease or heartbeat on long background reports | The 45-minute block seen when rebuilding the stack | Built (`health._reap`) |
| 6 | Repairing the speaker count by reassigning small clusters | Own measurement on VoxConverse | Built (`parsing.fold`): 59 to 39 speakers found for 22 real on a held-out shard (`RESULTS_SPEAKERS.md`) |
| 7 | Answer-time freshness of cited connector documents | Own gap: an answer cited a synced copy with no sign of its age. Not looked for in the products | Built in its cheap form: the last sync that worked, and a warning when it failed or is overdue. A live probe of the source per citation is not built |
| 8 | Answering without the language model | Own gap: a stopped model meant no answers. Not looked for in the products | Built: extractive answer with citations (`rag.extractive`) |
| 9 | Live search in connected systems under the asking user's own token | Connector code: one administrator's token per connector; Notion and Confluence listings carry no permissions | Not built: it needs per-user account linking, which is the real work |
| 10 | Other entailment models (FactCG-DeBERTa, HHEM-2.1-Open) | Model cards | Not measured this round; HHEM's licence terms not checked |
| 11 | Contradiction-aware retrieval (SparseCL and similar) | Paper abstracts only | Not built; would replace "most similar pairs first" in the health report |
| 12 | A "sufficient context" gate before answering | Paper abstract only | Not built; the abstention threshold and the claim check cover part of it |
| 13 | Streaming diarization (Sortformer) | Model card | Not built; no ONNX path checked |
| 14 | An MCP client, to search other MCP servers | The platform's own MCP server exists | Not built; same permission problem as 9 |
| 15 | A retrieval filter for poisoned passages (TrustRAG-style) | Paper abstract only | Not built; the injection benchmark showed the answering model already ignores planted instructions on the sets tried |
| 16 | Larger guard models (Granite Guardian 8B, Bespoke-MiniCheck 7B) | Model cards | Ruled out: too large to run beside the answering model on a CPU host |

## Fourth survey, 2 January 2027 (evening)

A short round: two searches on what enterprise retrieval products shipped in 2026, one on grids over documents, one on
questions that are re-asked. Search summaries were read, not the pages behind them, except where a row says otherwise.

| # | Opportunity | Evidence read | Status |
|---|---|---|---|
| 1 | The same questions asked of many documents, a cell per document and question | Search summary of Harvey's review-tables documentation: a row per document, a column per question, each cell with its answer, citations and a verification status. Hebbia's Matrix was searched for and not found | Built (`grids.py`): each cell carries the claim check's verdict and the page |
| 2 | A question asked again on a schedule, reporting only a change of evidence | Search summary: a third-party script does this for public assistants; nothing found that a knowledge platform ships it, which a single search does not establish | Built (`watches.py`) |
| 3 | A fair order for the indexing queue across organizations | Own limitation, listed since phase A | Built (`ingest.claim`): least busy organization first |
| 4 | Agent memory kept as separate networks of facts, experiences and beliefs (Hindsight) | Search summary of a vendor article; its accuracy figure is the vendor's | Not built: conversations keep their history, and nothing here measures what a long-term memory would add |
| 5 | An agent with search, find, open and summarize tools over existing search (Microsoft's AgenticRAG paper) | Search summary of the abstract | Not built: the agent mode has retrieval, table and calculator tools; no benchmark here separates the two designs |
| 6 | Several files grouped into one row of a grid (an agreement with its amendments) | Search summary of Harvey's documentation | Not built: a row is one document |
| 7 | Locking a checked cell so it does not change | Search summary of Harvey's platform page | Not needed: a grid is a snapshot and is never re-run in place |
| 8 | Permission check of the document list in SQL | Own limitation | Not built: the check intersects two JSON lists, which SQLite and PostgreSQL express differently |
| 9 | Evaluation runs moved to the worker queue | Own limitation | Not built: jobs are tied to a document; a run still fails when its replica restarts |
| 10 | Object storage for files, to leave one host | Own limitation | Not built |

What this round adds is two ways of keeping answers rather than reading them once, with the rules that makes necessary
(`ARCHITECTURE.md`, "Answers that are kept").

What the third round added: a cut on confidence with a guarantee that was checked on held-out data, a warning when the source
behind a citation could not be checked, citations at the line of a recording, and cited answers while the language model
is down. Whether other products do these was not researched this round.

