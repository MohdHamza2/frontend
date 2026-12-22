# Progress

Last updated 2026-12-22. Branch `feat/knowledge-platform` (local only, not pushed).

## Phase status

| # | Phase | Status |
|---|---|---|
| 1 | Audit and baseline | Done |
| 2 | Repair (backend for the existing contract) | Done |
| 3 | Ingestion and core RAG | Done |
| 4 | Hybrid retrieval and reranking | Done |
| 5 | Security and tenancy | Done, with the gaps listed below |
| 6 | Evaluation and observability | Done without Ragas and OpenTelemetry (see below) |
| 7 | Multimodal and GraphRAG | OCR and page evidence done and measured; vision captions written but never run; graph extraction run once with a real model, not benchmarked |
| 8 | Agentic workflows | Done; run live against `qwen3:8b` |
| 9 | UI and hardening | 13 pages done; container stack built and smoke-tested |

## Verification actually performed

| Check | Result |
|---|---|
| Backend tests (`pytest tests`) | **44 passed** in 72 s. Real parsing, embeddings, Qdrant and SQLite; the answer model is stubbed |
| Frontend `npm run lint` | Clean |
| Frontend `npx tsc --noEmit` and `npm run build` | Clean; 15 routes |
| Docker stack (`docker compose up --build`) | Both images build. From empty volumes: sign-up, 12 sample files indexed (including the two OCR files) into a Qdrant 1.21 server with all 6 payload indexes, cited answers, a correct refusal, SQL agent, Word export, data and login survive a backend restart, backend runs as non-root, no errors in the backend log. UI checked in the browser (sign-in, dashboard, chat) |
| Alembic baseline | `upgrade head` on an empty database, then `alembic check`: no drift from the models |
| Browser walk-through (Next dev server → proxy → backend → Ollama `qwen3:8b`) | Create organization, sign-in redirect, upload through the UI, dashboard, knowledge list, document inspector, chat with streamed cited answer, evidence card with page image, abstention, search explorer, evaluation studio (import dataset, two runs, comparison, run detail), analytics, traces, settings, integrations, admin all rendered real data; the only console errors were the expected 401s before sign-in |
| Live model runs through the API | Agent mode (listed tables, ran SQL, used the calculator: correct total), research mode (plan and cited report), document comparison (cited similarities and differences) |

A second pass exercised the remaining actions in the browser: create an API key (shown once, listed, used in the examples), add a user, save organization quotas, save and revert a retrieval setting, run the research page, run the compare page, re-index and delete a document. A viewer account was then checked through the proxy: the department-restricted file is not listed, upload and admin calls return 403, and a question about the restricted content is refused with no sources.

That pass found one defect, now fixed with a test: document comparison with no focus text reported "Confidence 0%" on a correct answer, because confidence was scaled by how well the documents matched a generic placeholder query. Comparison confidence now reflects citation support only.

A third pass, against the Docker stack, exercised the rest in the browser: URL import, knowledge-graph extraction, changing a document's permissions (stored ACL changed to the owner only), deactivating a user (their sign-in then returns 401) and revoking an API key (the key went from 200 to 401).

The Docker run found two defects, both fixed with tests: a startup race in which two first callers both tried to create the Qdrant collection (a 409 from a server), and a Qdrant server image nine minor versions behind the client. It also showed that the original backend's Word export of a conversation had no equivalent; `GET /chat/export/{id}` and an export link in the chat sidebar restore it.

## Benchmark

Fictional 12-document corpus (PDF, scanned PDF, DOCX with tables, PPTX, CSV, HTML, Markdown with code, text, PNG), 32 questions of 7 types, 6 of them unanswerable. Full output: `backend/benchmarks/RESULTS.md`.

| Configuration | Recall@5 | MRR | nDCG@5 | Abstention accuracy | p50 |
|---|---|---|---|---|---|
| Dense only | 1.000 | 0.962 | 0.928 | 0.812 | 11 ms |
| Sparse (BM25) only | 1.000 | 0.971 | 0.952 | 0.844 | 7 ms |
| Hybrid RRF | 1.000 | 0.942 | 0.921 | 0.812 | 12 ms |
| Hybrid RRF + rerank | 1.000 | 0.974 | 0.945 | 0.812 | 981 ms |
| Hybrid + rerank + dynamic-K (default) | 0.962 | 0.962 | 0.960 | 0.906 | 1058 ms |

End to end with `qwen3:8b` on the default configuration: citation correctness 0.96, faithfulness 0.97, answer relevance 1.00, correctness 0.92 (the last three judged by the same model), abstention accuracy 0.97, all 6 unanswerable questions refused, one answerable question wrongly refused (false abstain rate 0.038), about 1 s generation per answer.

How to read this:

- The corpus is small, so every configuration is near the ceiling and the differences between them are one or two questions. These numbers show the pipeline works; they do not rank the configurations for a large corpus.
- What reranking measurably buys here is the abstention gate (0.81 → 0.91 before the model is involved), at a cost of about one second per query on CPU.
- **Tables are the weak spot**: one of four table questions loses its evidence at the dynamic-K cut because the reranker scores Markdown tables low.
- The judge is the same model that wrote the answers, so the judged metrics are optimistic.

Changes made on benchmark evidence:

| Change | Before | After |
|---|---|---|
| Rerank threshold 0.02 → 0.002 | A valid question returned nothing | No false abstention at the retrieval stage |
| Section heading given to the reranker | Hybrid + rerank MRR 0.950 | 0.971 |
| Heading-only chunks dropped (35 → 28 chunks) | Dense recall@5 0.981; hybrid + rerank recall@3 0.962 | 1.000; 1.000. Default configuration unchanged |

## Known limitations

**Not built**

- Docling parsing. PDF tables are extracted as text lines, not cells (DOCX, PPTX, XLSX, CSV, HTML and Markdown tables are structured).
- Ragas. The metric families are implemented directly instead.
- OpenTelemetry export. Spans are stored per request and shown in the UI only.
- Celery, Redis, object storage. Ingestion runs in a thread pool inside the API process; files are on local disk.
- SSO, third-party connectors, workspace-level membership (every member of an organization sees every workspace; document permissions do the fine-grained control).
- SPLADE. Sparse retrieval is BM25.

**Built but not verified**

- PostgreSQL: supported by configuration, never run. The Docker stack still uses SQLite in a volume.
- A Qdrant server has only been run with the 28-chunk sample corpus, so tenant-index performance is unmeasured.
- Vision-model captions (`VISION_MODEL`): code path exists, never run.
- GraphRAG: run once with `qwen3:8b` (19 relations from the 4-chunk product specification) and otherwise tested with a stubbed model; not benchmarked. Extraction is capped at 80 chunks per document.
- Behaviour at scale: nothing larger than a few dozen chunks has been indexed. Analytics aggregates in Python and will need SQL roll-ups past roughly 100k traces.

**By design, for now**

- Rate limiting is per process.
- Citation verification is lexical: it catches wrong numbers and unrelated citations, not subtle paraphrase errors.
- Chunk text is stored unencrypted in the SQL database and the vector store even when file encryption is on.
- One backend process only with the default embedded stores.

## Deployment readiness

Ready for a single-machine internal pilot with local models. Not ready for multi-instance production until PostgreSQL has been run and the stack has been load-tested, HTTPS is in front, and a security review has been done.
