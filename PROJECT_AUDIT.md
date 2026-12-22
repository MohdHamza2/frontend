# Project audit

Audit of the repository as received (branch `RAG-PDF`, HEAD `e11a657`, three commits), done before any change.

## What was there

| Area | Finding |
|---|---|
| Scope | Frontend only. Next.js 16.1.6, React 19, Tailwind 4. One 554-line client component, `src/app/page.tsx` ("LexiScan Enterprise"). |
| Backend | **Missing.** The README described FastAPI, Celery, Redis, Qdrant and a `docker-compose.yml`; none of it is in the repository or anywhere on the GitHub account. |
| API contract | The page called `:8080/api/v1`: form login returning `access_token`, `/auth/me`, `/documents/list`, `/documents/upload-doc`, `/documents/task/{id}`, `DELETE /documents/{filename}`, `/chat/sessions`, `/chat/sessions/{id}`, and `/chat/ask` streaming NDJSON (`content` / `session` / `error` events). |
| Tests | None. |
| Docs | README out of date (says Next.js 14, describes services that do not exist, refers to a `FirstRAG` folder). |
| Deployment | A frontend `Dockerfile` only. `next.config.ts` proxied `/api/v1` to `http://backend:8000`, a host name that only resolves inside a compose network that was not provided. |

## Baseline

The application could not be exercised end to end: every screen depends on the absent API. There was therefore no retrieval, ingestion or answer quality to measure. The first measured baseline is the one in `backend/benchmarks/RESULTS.md`, produced by the backend written in this work.

## Defects found in the existing code

1. **Hardcoded test accounts** (`admin/admin`, `hr/hr`, `user/user`) advertised on the login screen and in the README.
2. **Stream parsing bug**: the NDJSON reader parsed each network chunk as complete lines, so an event split across two chunks was dropped or threw.
3. **Mismatched ports**: the page called port 8080 while the proxy pointed at 8000.
4. **Documents addressed by filename** (`DELETE /documents/{filename}`): ambiguous once two workspaces or versions hold the same name.
5. **Single-file UI**: login, sidebar, upload, polling and chat in one component with no shared API layer, so nothing could be reused for further pages.
6. No error, empty or retry states beyond a chat error bubble; no workspace, permission, evaluation or admin surface.

## What was reusable

- The visual language (dark neutral palette, indigo accent, card and sidebar layout) and the dependency set. Both were kept; no UI library was added.
- The API contract. The new backend implements it unchanged (including the legacy filename delete and task-status shape) and extends it, so the original page would still work against it.

## What comparable products provide

Surveyed to decide what "complete" means (sources at the end):

| Product | Known for |
|---|---|
| RAGFlow | Deep document parsing (layout, tables, OCR), chunk inspection |
| Dify | All-in-one app builder: workflows, agents, knowledge bases |
| Onyx | Connectors and permission-aware enterprise search |
| AnythingLLM | Simple workspace-centred chat over documents |

The 2026 consensus baseline is hybrid (dense + sparse) retrieval with reranking; contextual retrieval is the best-proven upgrade; GraphRAG and agentic retrieval are worth their cost only for specific question types; evaluation and tracing are treated as required, not optional.

## Gap list that drove the plan

Everything server-side: ingestion for more than PDF, OCR, chunking, hybrid retrieval, reranking, citations, abstention, multi-tenancy, document permissions, API keys, audit, quotas, evaluation, tracing, analytics. Client-side: every page except chat and upload.

## Sources

- https://www.firecrawl.dev/blog/best-open-source-rag-frameworks
- https://www.onyx.app/insights/enterprise-rag-platforms-2026
- https://dev.to/linou518/the-state-of-rag-in-2026-graphrag-agentic-rag-and-production-ready-hybrid-search-2a13
- https://dev.to/young_gao/rag-is-not-dead-advanced-retrieval-patterns-that-actually-work-in-2026-2gbo
- https://towardsdatascience.com/why-rag-complexity-should-be-earned/
- https://ossalt.com/guides/best-open-source-rag-frameworks-2026
