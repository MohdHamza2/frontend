# LexiScan Knowledge Platform

A self-hostable RAG platform: upload documents, ask questions, get answers with page-level citations you can click through to the source. Multi-tenant, permission-aware, and measurable. Runs entirely on one machine with local models, no paid services required.

- **Frontend**: Next.js 16, React 19, Tailwind 4 (`src/`)
- **Backend**: FastAPI, SQLAlchemy, Qdrant, fastembed (`backend/`)
- **Models**: local ONNX embeddings, BM25 and reranker; any OpenAI-compatible endpoint for answers (Ollama by default)

See `ARCHITECTURE.md` for how it works, `PROJECT_AUDIT.md` for where it started, `PROGRESS.md` for what is verified and what is not.

## Features

| Area | What it does |
|---|---|
| Documents | PDF (scanned pages are OCR'd, tables drawn with ruling lines are read as tables, across page breaks), DOCX, PPTX, XLSX, CSV, HTML, Markdown, text, source code, images. URL import. Versioning, re-indexing with different chunking, complete deletion, retention |
| Connectors | A workspace kept in step with a website, a PostgreSQL database, Google Drive, OneDrive, SharePoint, Dropbox, Notion or Confluence: only what changed is fetched, what was deleted at the source is removed, and for the drives the readers of each file can be copied |
| Pictures | Optional image search (`VISUAL_SEARCH`): photos, charts and diagrams are found by what they show, from a question in words or from another picture, and shown with the answer |
| Recordings | Optional (`requirements-audio.txt`): audio and video are transcribed locally and cited by time; the document page plays from the cited moment. Speakers are told apart ("Speaker 2: ..."), and a video's slides and scene changes are read as pictures cited by their time |
| History | A replaced version of a file stays searchable for questions "as of" a date, and the document page shows what changed between versions, with the figures that moved |
| Knowledge health | For admins: questions nobody could answer, documents that state the same thing with different figures or contradict each other in words, documents past a date they state, answers whose source has since changed; on a schedule to a webhook |
| Governance | For admins: card numbers, bank accounts, IDs and credentials found at indexing, ranked by how many people can read them; what one person can open; who gains and loses access before a permission change |
| Document grid | The same questions asked of up to 25 documents at once: a row per document, a column per question, each cell answered from that document alone with the page it came from and whether the check found it supported; a blank where the document does not say. CSV export |
| Standing questions | A question kept current: asked again on a schedule as you, with a change recorded (and `watch.changed` sent to the organization's webhooks) only when the passages the answer rests on, or its figures, differ |
| Self-tuning | Retrieval settings tried on an evaluation set and recommended only when they hold up on held-out questions; an evaluation set made from the answers people marked as good |
| Inspection | Per-page preview next to the extracted chunks, parser warnings, table list, version history |
| Retrieval | Dense + BM25 hybrid with RRF, cross-encoder reranking, dynamic top-K, query rewrite / expansion / decomposition / HyDE, parent-child chunks, optional knowledge graph with one or two steps |
| Answers | Streaming, numbered citations with evidence cards and page images, abstention when evidence is insufficient. Every claim is read against its sources by an entailment model: a verdict, a calibrated support figure and the passage that decided it, a note when another source supports it better or contradicts it, and cited sources that contradict each other shown with the answer |
| Agents | An MCP endpoint (`/api/v1/mcp`) gives any MCP client `search` and `ask` over a workspace, under an API key's permissions and quotas |
| Modes | Chat, agent (calculator and read-only SQL over uploaded tables), research reports, two-document comparison |
| Identity | Sign-on providers per organization (OpenID Connect and SAML 2.0), groups from the provider or from the directory mapped to roles and departments, provisioning and deprovisioning by SCIM 2.0, documents restricted to a group |
| Security | Organizations, roles (viewer / editor / admin), per-document permissions enforced inside the vector query, scoped API keys, audit log, quotas, rate limits, prompt-injection quarantine, optional encryption at rest |
| Quality | Search explorer (dense / sparse / fused / reranked side by side), evaluation studio with datasets and run comparison, request traces, usage and cost analytics |

## Run it locally

Requirements: Python 3.11+, Node 20.9+, and an OpenAI-compatible model endpoint. The default is [Ollama](https://ollama.com) with `qwen3:8b` (`ollama pull qwen3:8b`).

**1. Backend** (first start downloads about 250 MB of retrieval models)

```bash
cd backend
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Linux/macOS: .venv/bin/pip
.venv/Scripts/python -m uvicorn app.main:app --port 8000 --timeout-keep-alive 75
```

**2. Frontend**

```bash
npm ci
npm run dev
```

**3.** Open http://localhost:3000, choose *Create an organization*, upload a file in *Knowledge base*, then ask about it in *Chat*.
The first sign-up creates the organization and its admin. After that sign-up is closed and the admin adds people in *Administration* (set `ALLOW_REGISTRATION=true` to let anyone create further organizations).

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
| `ALLOW_REGISTRATION` | `false` | Let anyone create further organizations. While on, organization admins cannot change their own quotas |
| `TRUSTED_PROXY_HOPS` | `0` | Reverse proxies in front of the API that overwrite `X-Forwarded-For` (compose sets 1). Leave 0 for direct connections |
| `INGEST_WORKERS` | `2` | Parallel indexing jobs |
| `REDIS_URL` | off | Share rate limits between several API processes |
| `WORKERS_INLINE` | `true` | Run indexing jobs inside the API process. Set `false` and start `python -m app.worker` processes instead |
| `MODEL_THREADS` | `4` | CPU threads one embedding or reranking call uses |
| `MAX_BUSY_REQUESTS` | `8` | Searches and answers one API process works on at once; the excess gets 503 with `Retry-After` |
| `JOB_MAX_SECONDS` | `7200` | A job running longer is treated as hung and handed to another worker |
| `PDF_TABLES` | `ruled` | How tables in PDFs are read: `ruled` (tables with drawn lines, about 30 ms a page), `docling` (also tables without lines, seconds a page, needs `requirements-docling.txt` or the image built with `WITH_DOCLING=1`), `off` (page text only) |
| `NLI_MODEL` | ModernBERT-base-nli | Entailment model that checks each claim of an answer and reads documents for contradictions (600 MB on first use, 0.6 GB of memory a process, about 1 s an answer). Add `:onnx/model_int8.onnx` for the 150 MB version; empty falls back to the word check |
| `NLI_SUPPORT` | `0.85` | A claim below this calibrated support is shown as "Not confirmed" (`backend/benchmarks/RESULTS_CLAIMS.md`) |
| `VISUAL_SEARCH` | `false` | Also index pictures by what they show (CLIP, about 600 MB of models on first use, about 50 ms a picture). Changing it affects documents indexed afterwards |
| `HISTORY_VERSIONS` | `3` | Replaced versions of a file kept searchable for questions "as of" a date. `0` drops a version from the index when it is replaced |
| `TRANSCRIBE_MODEL` | `small` | Whisper model for audio and video files (`tiny`, `base`, `small`, `medium`); empty refuses them. Needs `requirements-audio.txt` (`WITH_AUDIO=1` in Docker) |
| `SPEAKERS` | `true` | Label who speaks in a recording. Needs `requirements-audio.txt`; two models (32 MB) are fetched on first use |
| `VIDEO_FRAMES` | `24` | Most pictures read from one video (slides and scene changes); `0` reads the sound track only |
| `TRANSCRIBE_MAX_MINUTES` | `60` | Longer recordings are refused (decoded audio is held in memory, about 6 MB a minute) |
| `HEALTH_REPORT_HOURS` | `168` | How often a workspace gets a scheduled knowledge health report, for organizations with a webhook on `knowledge.report` |
| `SECRETS_KEY` | derived | Encrypts connector passwords and tokens in the database. Empty = derived from the session secret; changing either means entering them again |
| `CONNECTOR_ALLOWED_HOSTS` | empty | Internal services connectors may reach, as `host:port`, comma separated (a database, a self-hosted Confluence). Everything else must be a public address |
| `GRAPH_BUILDS_PER_HOUR` | `20` | Knowledge-graph extractions one organization may start in an hour (each costs a model call per chunk) |
| `PUBLIC_URL` | empty | The address people open. Needed for single sign-on and SCIM; see `DEPLOYMENT.md` |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | empty | A sign-on provider for the first organization, set by the operator. Each organization's admins add their own on the Identity page |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | off | Send OpenTelemetry traces to this collector |

Retrieval behaviour (mode, top-K, reranking, chunking, query transforms) is set per workspace in *Models & retrieval*.

## API

Interactive reference: http://localhost:8000/docs. All routes are under `/api/v1`. Authenticate with the session cookie, `Authorization: Bearer <token>`, or `X-API-Key: rk_...` (create keys in *Integrations*).

```bash
curl -N http://localhost:8000/api/v1/chat/ask -H "X-API-Key: rk_..." -H "Content-Type: application/json" \
  -d '{"query": "What is the leave policy?"}'
```

From Python, `sdk/python/rag_client.py` wraps upload, search, ask, streaming, workspaces and the organization export in one file that depends only on `httpx` (usage at the top of the file).

`/chat/ask` and `/compare` stream newline-delimited JSON events: `session`, `status`, `plan`, `tool`, `sources`, `content`, `final`, `error`.

## Tests and benchmarks

```bash
cd backend
.venv/Scripts/python -m pytest tests     # real parsing, embeddings and vector store; only the language model is stubbed
```

The same suite runs against PostgreSQL and a Qdrant server. Both are wiped first, so the suite refuses anything that is not on localhost:

```bash
TEST_DATABASE_URL=postgresql+psycopg://user:pass@127.0.0.1:5432/ragtest TEST_QDRANT_URL=http://127.0.0.1:6333 .venv/Scripts/python -m pytest tests
```

`TEST_REDIS_URL=redis://127.0.0.1:6379/0` adds the tests of rate limits shared between processes (that Redis database is flushed).

Frontend checks, and browser tests against a running instance (an admin account is needed; everything the tests create is removed again):

```bash
npm run lint && npm run build
E2E_BASE_URL=http://localhost:3000 E2E_EMAIL=admin@example.com E2E_PASSWORD=... npm run e2e   # E2E_CHANNEL=msedge uses an installed browser
```

Retrieval benchmarks run against a fresh instance, because sign-up is closed once an organization exists:

```bash
DATA_DIR=/tmp/bench RATE_LIMIT_PER_MIN=100000 .venv/Scripts/python -m uvicorn app.main:app --port 8010 &
.venv/Scripts/python benchmarks/run_benchmark.py --api http://localhost:8010               # bundled 12-document corpus
.venv/Scripts/python benchmarks/run_benchmark.py --api http://localhost:8010 --generate    # plus answers from the configured model
.venv/Scripts/python benchmarks/make_scifact.py                                            # downloads the public BEIR SciFact set (5,183 documents)
```

Further benchmarks, each with a generator so the data is reproducible, and their results in `backend/benchmarks/RESULTS_*.md`: PDF tables (`make_tables.py`, `tables_eval.py`), two-document questions with the knowledge graph (`make_multihop.py`, `run_benchmark.py --graph`), and a check of the judging model (`judge_check.py`). `--quick` runs only the default configuration without the judge.

Load test against a running instance (open loop: requests are sent on schedule whether or not earlier ones returned):

```bash
LOAD_EMAIL=admin@example.com LOAD_PASSWORD=... .venv/Scripts/python benchmarks/loadtest.py query --base http://localhost:3000 \
    --questions benchmarks/data/scifact/questions.json --rates 5,10,20,40 --seconds 30 --raise-quota
```

Deployment checks, each a script that starts its own throwaway stack: `deploy/test/tls_check.sh`, `proxy_check.sh`, `backup_drill.sh`, `linux_host_check.sh`; and against a running stack `smoke.sh` and `worker_failover.sh`. `.github/workflows/ci.yml` runs the backend suite on SQLite and PostgreSQL, migrations up and down, the frontend checks, dependency and secret scans, and the compose stack with browser tests.

Results of the last runs are in `backend/benchmarks/RESULTS.md` and `RESULTS_SCIFACT.md`. The bundled question set can be imported in *Evaluation studio* (`backend/benchmarks/benchmark.json`).

## Database migrations

The backend applies pending Alembic migrations when it starts. A database created before migrations existed is marked as the baseline first, then upgraded. After changing a model:

```bash
cd backend
.venv/Scripts/alembic revision --autogenerate -m "..."
```

## Deployment

`docker-compose.yml` runs a Caddy entry proxy, the web UI, the API, job workers, PostgreSQL, Qdrant and Redis, with health checks and startup ordering. The API and the workers can each run as several replicas; `--profile monitoring` adds Prometheus, Alertmanager, Grafana and Jaeger:

```bash
JWT_SECRET=$(openssl rand -hex 32) POSTGRES_PASSWORD=$(openssl rand -hex 16) docker compose up --build -d
```

The app is then on http://localhost:3000 (`FRONTEND_PORT` changes the port). The first account to sign up becomes the admin of the only organization; after that sign-up is closed.

[DEPLOYMENT.md](DEPLOYMENT.md) covers TLS, secrets, scaling, backup and restore, monitoring, measured capacity and what has and has not been verified. Alerts and what to do about each: [docs/runbooks.md](docs/runbooks.md).
