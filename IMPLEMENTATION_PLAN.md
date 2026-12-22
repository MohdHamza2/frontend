# Implementation plan

Phases follow the order: make it run, make retrieval good, make it safe, make it measurable, then add the optional engines. Status is tracked in `PROGRESS.md`.

| # | Phase | Deliverable | Check |
|---|---|---|---|
| 1 | Audit and baseline | `PROJECT_AUDIT.md`; decision to build the missing backend inside this repository | Repository read end to end |
| 2 | Repair | Backend that honours the existing API contract; proxy fixed; hardcoded accounts removed | Original contract covered by API tests |
| 3 | Ingestion and core RAG | Parsers for 9 format families, OCR, chunking strategies, background jobs, versioning, deletion, cited streaming answers | Every corpus file ingests; per-format retrieval tests |
| 4 | Hybrid retrieval and reranking | Dense + BM25 with RRF, cross-encoder rerank, dynamic top-K, query transforms, parent-child | Benchmark table across five configurations |
| 5 | Security and tenancy | Roles, document ACLs in the vector filter, API keys, audit, quotas, rate limits, SSRF guard, injection quarantine | Permission, cross-tenant and key-scope tests |
| 6 | Evaluation and observability | Metrics, datasets, runs, comparison, traces, analytics, health | Evaluation run test; benchmark script |
| 7 | Multimodal and GraphRAG | OCR for scans and images, page-image evidence, optional vision captions, optional triple extraction | Multimodal benchmark questions; graph tests |
| 8 | Agentic workflows | Research mode, document comparison, tool loop with calculator and read-only SQL | Tool tests; live run against the local model |
| 9 | UI and hardening | Thirteen pages on shared primitives, lint and build clean, migrations, container files, documentation | Production build; browser walk-through |

## Deliberately out of scope for this pass

Each is listed with the reason, and appears under limitations in `PROGRESS.md`:

- Celery, Redis, Postgres, object storage: Docker was not available to run or test them. The code is written against SQLAlchemy and the Qdrant client so the switch is configuration, but it is untested.
- Docling: heavy install, not verified on this machine. The parser module is the single place to add it.
- Ragas: the same metric families are implemented directly (retrieval metrics, citation metrics, LLM-judged faithfulness, relevance and correctness) without the dependency.
- OpenTelemetry export: spans are recorded per request in the database and shown in the UI; no OTLP exporter.
- SSO, connectors to third-party drives and chat tools, workspace-level membership.
