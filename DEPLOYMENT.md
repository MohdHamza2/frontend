# Deployment

This describes the compose stack in this repository: what it runs, how to operate it, and what was actually verified. It is sized for a controlled pilot on one machine, not for a multi-node production service.

## What runs

| Service | Image | Role | Data |
|---|---|---|---|
| `proxy` | `caddy:2-alpine` | The only published port. Sends `/api/v1/*` and `/health` to the API and everything else to the web UI. Overwrites `X-Forwarded-For` | `caddy-data` (certificates) |
| `frontend` | built from `Dockerfile` | Next.js web UI | none |
| `backend` | built from `backend/Dockerfile` | API, indexing workers, retrieval models | `backend-data`: stored files, table files, model cache |
| `db` | `postgres:16-alpine` | Users, documents, chunks, conversations, traces, audit log | `db-data` |
| `qdrant` | `qdrant/qdrant:v1.21.0` | Dense and sparse vectors | `qdrant-data` |

`backend` waits for `db` and `qdrant` to be healthy, applies database migrations, then reports healthy itself; `frontend` waits for `backend`. Redis and Celery are not part of this system: indexing jobs are rows in PostgreSQL, run by a thread pool inside the API process.

The language model is not in the stack. The API calls an OpenAI-compatible endpoint (`LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`); the default is Ollama on the Docker host.

## Configuration

Put these in an env file that is not committed and pass it with `docker compose --env-file <file>`.

| Variable | Required | Notes |
|---|---|---|
| `JWT_SECRET` | yes | Long random string. Changing it signs everyone out |
| `POSTGRES_PASSWORD` | yes | Letters and digits only (it is placed in a URL). Fixed when the database volume is first created |
| `STORAGE_ENCRYPTION_KEY` | recommended | Encrypts stored originals. Losing it makes them unreadable; changing it later does not re-encrypt existing files |
| `COOKIE_SECURE` | with TLS | `true` once the site is served over HTTPS |
| `SITE_ADDRESS` | for TLS | Public host name. Caddy then obtains and renews a certificate; publish ports 80 and 443 on `proxy` instead of `FRONTEND_PORT` |
| `FRONTEND_PORT` | no | Published HTTP port, default 3000 |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | no | Answer model endpoint |
| `ALLOW_REGISTRATION` | no | Leave `false` unless strangers should be able to create organizations |
| `TRUSTED_PROXY_HOPS` | no | 1 for this stack. With a load balancer in front of `proxy`, set it to 2 **and** list the balancer under `trusted_proxies` in `deploy/Caddyfile`, so Caddy appends to `X-Forwarded-For` instead of replacing it (not tested here). Too high a value lets callers fake their address; too low makes every caller share one rate-limit bucket |

Chunk text, table files and the vector index are not encrypted by the application; use an encrypted disk for the Docker volumes if that is required.

## First start

```bash
docker compose --env-file prod.env up --build -d
docker compose --env-file prod.env ps        # every service should be "healthy" or "running"
```

Open the site and sign up: the first account creates the organization and is its admin. Sign-up then closes; add people under *Administration*. The first start downloads about 250 MB of retrieval models into `backend-data`.

On a host that is reachable before you are, do not leave that to whoever arrives first: set `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` in the env file for the first start. The admin account is created at startup, sign-up is closed from the beginning, and the two variables can be removed afterwards (change the password under *Settings*).

After editing `deploy/Caddyfile`, run `docker compose --env-file prod.env restart proxy`; the proxy does not pick up the file on its own. If you replace Caddy with another proxy, give it the same request-size limits: the API only checks sizes that are declared in a `Content-Length` header.

## Backup and restore

```bash
ENV_FILE=prod.env deploy/backup.sh backups/2026-12-22      # stops the API for about a minute
ENV_FILE=prod.env deploy/restore.sh backups/2026-12-22     # replaces the stack's data with the backup
```

A backup is three files that belong together: `db.dump` (PostgreSQL, custom format), `qdrant.tgz` (vector index) and `files.tgz` (stored originals and table files). Store the env file with it: a restore needs the same `JWT_SECRET`, `POSTGRES_PASSWORD` and `STORAGE_ENCRYPTION_KEY`.

`restore.sh` checks that the three files are present and readable before it deletes anything, and restores the database into an empty one. A restore brings accounts, passwords and API keys back as they were at backup time, so anything revoked or deactivated since then is active again: review *Administration* and *Integrations* afterwards.

If only the vector index is lost, it can be rebuilt without a backup: start with an empty `qdrant-data` volume and use *Re-index* on each document; the text and files are in PostgreSQL and `backend-data`.

Deleting a document removes its file, chunks, vectors, table files and its quoted passages in conversations immediately, but backups taken earlier still contain it until they are rotated out.

## Monitoring

- `GET /health` returns 200 with `{"status": "ok"}` when the database and the vector store answer, and 503 with the failing part marked `false` otherwise. `llm` reports whether the model endpoint is reachable; it does not affect the status code, because search still works without it.
- Logs are one JSON object per line on stdout (`docker compose logs backend`), with a request id, method, path, status and duration. The same id is in the `X-Request-ID` response header.
- Every question, search and indexing job is stored as a trace with per-stage timings, token counts and errors (*Traces* and *Analytics* in the UI, `/api/v1/traces` for export). There is no OpenTelemetry export.
- A failed request shows the user a short reference; an admin finds the full error under that reference in *Traces*.
- Indexing jobs that fail are retried up to `INGEST_MAX_ATTEMPTS` times, then marked failed with the reason on the document. Jobs interrupted by a restart resume on the next start.

## Sizing and limits

- One `backend` container. The rate limiter and the indexing pool live in its memory, so running several replicas needs a shared limiter and a job queue first.
- Indexing is CPU-bound on the embedding model. `INGEST_WORKERS` (default 2) sets how many documents are processed in parallel; measured figures are in `PROGRESS.md`.
- Reranking costs roughly a second per question on CPU.
- Organization quotas (documents, storage, questions per day) are soft under concurrency: simultaneous requests at the limit can exceed it by a few.
- Request bodies are limited to 2 MB (the upload route: `MAX_UPLOAD_MB`, default 50). The proxy enforces the same for bodies sent without a length; raise `MAX_UPLOAD_BODY` (default `60MB`) together with `MAX_UPLOAD_MB`.
- One account can have four answers streaming and two URL imports running at a time; further ones get HTTP 429. The API has 40 worker threads, so about ten people can stream at their personal maximum at once.
- Sign-in is limited to 10 attempts a minute per address and account and 60 per address. Behind network address translation (an office gateway, Docker Desktop) everyone shares the per-address figure.
- OCR stops after 300 pages or images of one document; the rest of a larger scan is indexed without text and the document shows a warning.

## Verified, and not

Verified on Docker Desktop for Windows (details and numbers in `PROGRESS.md`): build and start from empty volumes; migrations on PostgreSQL; sign-up, indexing, cited answers and refusals through the proxy; a caller-supplied `X-Forwarded-For` is ignored; stopping and starting `qdrant` and `db` degrades and recovers `/health` without restarting the API; data survives a full restart; backup, wipe of all volumes, restore, and a correct cited answer afterwards.

Not verified: TLS issuance (needs a public host name), a Linux host, more than one machine, sustained load, and operation without Docker Desktop's network translation (there every client appears as the Docker gateway address, so per-address limits were exercised but not with distinct real addresses).
