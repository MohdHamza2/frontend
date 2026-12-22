# LexiScan Knowledge Platform

A self-hostable RAG platform: upload documents, ask questions, get answers with page-level citations you can click through to the source. Multi-tenant, permission-aware, and measurable. Runs entirely on one machine with local models, no paid services required.

- **Frontend**: Next.js 16, React 19, Tailwind 4 (`src/`)
- **Backend**: FastAPI, SQLAlchemy, Qdrant, fastembed (`backend/`)
- **Models**: local ONNX embeddings, BM25 and reranker; any OpenAI-compatible endpoint for answers (Ollama by default)

See `ARCHITECTURE.md` for how it works, `PROJECT_AUDIT.md` for where it started, `PROGRESS.md` for what is verified and what is not.

## Features

| Area | What it does |
|---|---|
| Documents | PDF (scanned pages are OCR'd), DOCX, PPTX, XLSX, CSV, HTML, Markdown, text, source code, images. URL import. Versioning, re-indexing with different chunking, complete deletion, retention |
| Inspection | Per-page preview next to the extracted chunks, parser warnings, table list, version history |
| Retrieval | Dense + BM25 hybrid with RRF, cross-encoder reranking, dynamic top-K, query rewrite / expansion / decomposition / HyDE, parent-child chunks, optional knowledge graph |
| Answers | Streaming, numbered citations with evidence cards and page images, citation verification, confidence, abstention when evidence is insufficient |
| Modes | Chat, agent (calculator and read-only SQL over uploaded tables), research reports, two-document comparison |
| Security | Organizations, roles (viewer / editor / admin), per-document permissions enforced inside the vector query, scoped API keys, audit log, quotas, rate limits, prompt-injection quarantine, optional encryption at rest |
| Quality | Search explorer (dense / sparse / fused / reranked side by side), evaluation studio with datasets and run comparison, request traces, usage and cost analytics |

## Run it locally

Requirements: Python 3.11+, Node 20.9+, and an OpenAI-compatible model endpoint. The default is [Ollama](https://ollama.com) with `qwen3:8b` (`ollama pull qwen3:8b`).

**1. Backend** (first start downloads about 250 MB of retrieval models)

```bash
cd backend
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Linux/macOS: .venv/bin/pip
.venv/Scripts/python -m uvicorn app.main:app --port 8000
```

**2. Frontend**

```bash
npm ci
npm run dev
```

**3.** Open http://localhost:3000, choose *Create an organization*, upload a file in *Knowledge base*, then ask about it in *Chat*.

Sample documents for a first try are in `backend/benchmarks/corpus/`.

If the backend is not on `http://localhost:8000`, set `BACKEND_URL` before starting Next.

## Configuration

All settings are environment variables (or `backend/.env`); `backend/.env.example` lists every one. The ones that matter most:

| Variable | Default | Purpose |
|---|---|---|
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | Ollama, `qwen3:8b` | Answer model endpoint |
| `DATABASE_URL` | SQLite in `DATA_DIR` | SQL database |
| `QDRANT_URL` | embedded | Vector store |
| `JWT_SECRET` | generated | Set explicitly when running more than one instance |
| `STORAGE_ENCRYPTION_KEY` | off | Encrypt stored originals |
| `COOKIE_SECURE` | `false` | Set `true` behind HTTPS |

Retrieval behaviour (mode, top-K, reranking, chunking, query transforms) is set per workspace in *Models & retrieval*.

## API

Interactive reference: http://localhost:8000/docs. All routes are under `/api/v1`. Authenticate with the session cookie, `Authorization: Bearer <token>`, or `X-API-Key: rk_...` (create keys in *Integrations*).

```bash
curl -N http://localhost:8000/api/v1/chat/ask -H "X-API-Key: rk_..." -H "Content-Type: application/json" \
  -d '{"query": "What is the leave policy?"}'
```

`/chat/ask` and `/compare` stream newline-delimited JSON events: `session`, `status`, `plan`, `tool`, `sources`, `content`, `final`, `error`.

## Tests and benchmark

```bash
cd backend
.venv/Scripts/python -m pytest tests                       # 44 tests; real parsing, embeddings and vector store, model calls stubbed
.venv/Scripts/python benchmarks/run_benchmark.py           # retrieval benchmark against a running backend
.venv/Scripts/python benchmarks/run_benchmark.py --generate  # plus answers from the configured model
```

```bash
npm run lint && npm run build
```

Results of the last benchmark run are in `backend/benchmarks/RESULTS.md`. The same question set can be imported in *Evaluation studio* (`backend/benchmarks/benchmark.json`).

## Database migrations

Development creates tables automatically. For a managed database:

```bash
cd backend
DATABASE_URL=... .venv/Scripts/alembic upgrade head
```

After changing a model: `alembic revision --autogenerate -m "..."`.

## Deployment

`docker-compose.yml` runs frontend, backend and a Qdrant server:

```bash
JWT_SECRET=$(openssl rand -hex 32) docker compose up --build
```

The app is then on http://localhost:3000; set `FRONTEND_PORT` to publish another port. The backend expects an OpenAI-compatible model endpoint and defaults to Ollama on the host (`LLM_BASE_URL`, `LLM_MODEL`). The first start downloads the retrieval models (about 150 MB) into the data volume.

This stack was built and smoke-tested once on Docker Desktop (results in `PROGRESS.md`); it has not been load-tested. Before production use: serve over HTTPS with `COOKIE_SECURE=true`, set `JWT_SECRET` and `STORAGE_ENCRYPTION_KEY`, back up `DATA_DIR`, and read the limitations in `PROGRESS.md`.
