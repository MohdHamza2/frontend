# Architecture

```
Browser ── Next.js (src/) ── rewrite /api/v1/* ──▶ FastAPI (backend/app)
                                                    ├─ SQL database   (SQLAlchemy; SQLite by default)
                                                    ├─ Qdrant         (embedded on disk by default, or a server)
                                                    ├─ File store     (DATA_DIR/files, optional Fernet encryption)
                                                    ├─ Local models   (fastembed ONNX: dense, BM25 sparse, cross-encoder)
                                                    └─ Answer model   (any OpenAI-compatible endpoint; Ollama by default)
```

The browser only ever talks to the Next.js origin. Next proxies `/api/v1/*` to the backend, so the session cookie is same-origin and no CORS or token handling is needed in the client.

## Backend modules (`backend/app`)

| Module | Responsibility |
|---|---|
| `config.py` | Environment settings and the default retrieval configuration |
| `db.py` | SQLAlchemy models: Org, User, Workspace, Document, Chunk, Job, ChatSession, Message, ApiKey, AuditLog, Trace, Feedback, EvalDataset, EvalRun, Triple |
| `security.py` | scrypt passwords, JWT, API keys, role scopes, principals, rate limit, quotas, audit, injection heuristic |
| `providers.py` | The only place that talks to models: dense/sparse embeddings, reranker, chat, streaming chat, JSON chat, vision caption, cost |
| `parsing.py` | File → elements (text, table, code, image) with page and section. PDF (pypdfium2, OCR fallback), DOCX, PPTX, XLSX, CSV, HTML, Markdown, text/code, images |
| `chunking.py` | auto / recursive / fixed / semantic / section / page strategies; table- and code-aware splitting; parent-child |
| `vectorstore.py` | One multi-tenant Qdrant collection with named `dense` and `sparse` vectors; filter builder; hybrid query with RRF |
| `ingest.py` | Background jobs (thread pool, state in the database), retries, resume on restart, versioning, complete deletion, retention |
| `rag.py` | Query classification, rewrite / expand / decompose / HyDE, retrieval, rerank, dynamic top-K, parent expansion, prompt, citation verification, confidence, tracing |
| `agent.py` | Chat, research, agent (tool loop) and compare flows as NDJSON event streams; calculator and read-only SQL tools |
| `graph.py` | Optional entity-relation extraction and graph-assisted retrieval |
| `evals.py` | Retrieval metrics, answer metrics, LLM judge, evaluation runs |
| `api.py` | HTTP routes under `/api/v1` |
| `main.py` | App wiring: logging, lifespan, middleware, `/health` |

## Ingestion

Upload → validate (extension allow-list, magic bytes, size, quota) → store original → `Job` row → worker: parse → chunk → embed dense + sparse in batches → upsert to Qdrant with payload (`org_id`, `workspace_id`, `doc_id`, `acl`, `page`, `kind`, `suspicious`) → mark ready → supersede the previous version of the same filename.

- **Idempotent**: identical bytes under the same name are not indexed twice; chunk ids are deterministic (`uuid5`), so a retried job overwrites rather than duplicates.
- **Resumable**: job state is in the database; jobs left `queued` or `running` are re-enqueued at startup.
- **Contextual embedding**: each chunk is embedded as `"{filename} | {section}\n{text}"` so a fragment keeps its document context. The stored text shown to users is unchanged.
- **Tables** are also loaded into a per-document SQLite file so the agent can query them exactly.
- **Prompt-injection defence**: chunks matching instruction-like patterns are flagged `suspicious` and excluded from retrieval by default.

## Query path

1. Classify (chitchat, calculation, multi-part, keyword, standard).
2. Optionally rewrite with history, expand, decompose, HyDE.
3. Build the Qdrant filter: tenant, workspace, **the caller's principals against each chunk's ACL**, optional document list, suspicious flag. Permissions are enforced inside the vector query, not after it.
4. Dense + sparse prefetch fused with RRF (or one mode alone).
5. Cross-encoder rerank over `section + text`.
6. Dynamic top-K: keep results above `max(min_score, 5% of the best score)`. If nothing survives, abstain without calling the model.
7. Expand children to parent sections, deduplicate.
8. Generate with numbered sources; the system prompt marks sources as untrusted data and fixes the abstention phrase.
9. Verify: each cited sentence is checked lexically against its sources (content-word overlap and every number present). Unsupported and uncited claims are reported with the answer.
10. Save a `Trace` (spans, tokens, cost, latency, abstained, confidence).

## Security model

- **Tenancy**: every row and every vector carries `org_id`; all queries filter on it.
- **Roles**: viewer (read, query), editor (+write), admin (+admin). API keys carry a subset of their owner's scopes.
- **Document permissions**: each document has an ACL of principals (`org`, `dept:x`, `user:n`). Session admins bypass the ACL; API keys never do. Missing and forbidden documents both return 404.
- **Sessions**: httpOnly SameSite=Lax cookie holding a JWT; bearer token and `X-API-Key` also accepted. API keys are stored as SHA-256 hashes.
- **Agent tools**: calculator is an AST whitelist; SQL opens the table file read-only, allows a single SELECT/WITH statement, uses an authorizer and aborts long queries. Tools only see documents the caller can read.
- **Other**: login and registration rate limits, per-user request rate limit, organization quotas, URL import with an SSRF guard (public addresses only, no redirects), audit log, optional encryption of stored originals, retention job, security headers, request ids.

## Frontend (`src/`)

| Path | Purpose |
|---|---|
| `lib/api.ts` | `api()`, NDJSON `stream()`, `useLoad()` polling hook, formatters |
| `lib/app.tsx` | Signed-in user, workspaces, current workspace, `can(scope)` |
| `components/ui.tsx` | Card, Button, inputs, Table, Bars, Progress, states (Spinner, Empty, ErrorNote) |
| `components/Shell.tsx` | Sidebar navigation and workspace switcher |
| `components/Answer.tsx` | Streamed answer with clickable citations, evidence cards with page images, verification and feedback |
| `app/(app)/*` | Dashboard, knowledge, documents/[id], chat, research, compare, search, evals, analytics, traces, settings, integrations, admin |
| `app/login` | Sign in / create organization |

## Decisions and their limits

| Decision | Why | Limit / when to change |
|---|---|---|
| SQLite + embedded Qdrant by default | Runs with no services; Docker was unavailable | One backend process only. Set `DATABASE_URL` and `QDRANT_URL` to scale out |
| Thread-pool ingestion with database-persisted jobs instead of Celery + Redis | Same guarantees (retry, resume, progress) with no broker | Workers share the API process. Move to a queue when ingestion must scale separately |
| pypdfium2 + RapidOCR instead of Docling | Light, CPU-only, verified here | No layout model: PDF tables are extracted as text, not cells |
| Local ONNX embedding and reranking models | No API cost, private | Reranking costs about one second per query on CPU |
| Lexical citation verification | Deterministic, free, fast | Misses paraphrase; the LLM judge in evaluations covers that offline |
| In-memory rate limiter | No dependency | Per process; use Redis when running several replicas |
| Model endpoint configured by environment only | A UI-editable URL would be an SSRF vector | Workspaces can override the model name only |
