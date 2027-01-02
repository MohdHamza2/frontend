# Architecture

```
Browser ── Next.js (src/) ── rewrite /api/v1/* ──▶ FastAPI (backend/app)
                                                    ├─ SQL database   (SQLAlchemy; SQLite by default)
                                                    ├─ Qdrant         (embedded on disk by default, or a server)
                                                    ├─ File store     (DATA_DIR/files, optional Fernet encryption)
                                                    ├─ Local models   (fastembed ONNX: dense, BM25 sparse, cross-encoder)
                                                    └─ Answer model   (any OpenAI-compatible endpoint; Ollama by default)

Compose stack:  Caddy ──▶ web UI, API × N ──▶ PostgreSQL, Qdrant server, Redis (limits)
                          workers × M ───────▶ the same three; they take jobs from the `jobs` table
                          optional: Prometheus, Alertmanager, Grafana, Jaeger
```

The browser only ever talks to the Next.js origin. Next proxies `/api/v1/*` to the backend, so the session cookie is same-origin and no CORS or token handling is needed in the client.

## Backend modules (`backend/app`)

| Module | Responsibility |
|---|---|
| `config.py` | Environment settings and the default retrieval configuration |
| `db.py` | SQLAlchemy models: Org, User, Workspace, Document, Chunk, Job, ChatSession, Message, ApiKey, AuditLog, Trace, Feedback, EvalDataset, EvalRun, Triple |
| `security.py` | scrypt passwords, JWT, API keys, role scopes, principals, rate limit and concurrency slots (Redis when configured, else in process), quotas, audit, injection heuristic |
| `providers.py` | The only place that talks to models: dense/sparse embeddings, reranker, chat, streaming chat, JSON chat, vision caption, cost |
| `parsing.py` | File → elements (text, table, code, image) with page and section. PDF (pypdfium2, OCR fallback), DOCX, PPTX, XLSX, CSV, HTML, Markdown, text/code, images |
| `chunking.py` | auto / recursive / fixed / semantic / section / page strategies; table- and code-aware splitting; parent-child |
| `vectorstore.py` | One multi-tenant Qdrant collection with named `dense` and `sparse` vectors; filter builder; hybrid query with RRF |
| `ingest.py` | Background jobs: claiming with leases, heartbeat, retries, takeover of a dead worker's jobs, versioning, complete deletion, retention and housekeeping loop |
| `worker.py` | Entry point of a worker process (`python -m app.worker`): runs jobs only, serves its own `/metrics` |
| `telemetry.py` | Prometheus metrics, OpenTelemetry tracing set-up, trace context carried from a request to its job |
| `rag.py` | Query classification, rewrite / expand / decompose / HyDE, retrieval, rerank, dynamic top-K, parent expansion, prompt, citation verification, confidence, tracing |
| `agent.py` | Chat, research, agent (tool loop) and compare flows as NDJSON event streams; calculator and read-only SQL tools |
| `trust.py` | Claim against passage: passage windows, entailment and contradiction scores, calibration constants per model (fitted on RAGTruth) |
| `mcp.py` | Model Context Protocol endpoint (`POST /api/v1/mcp`, JSON-RPC over HTTP): `search` and `ask` tools for an API key, through the same code paths as the search explorer and chat |
| `grids.py` | Document grid (`/api/v1/grids`): the same questions asked of each of a set of documents, a cell per document and question, answered from that document alone with its page, passage and the claim check's verdict. Private to its maker, run as its maker, exported as CSV |
| `watches.py` | Standing questions (`/api/v1/watches`): a question asked again on a schedule as its owner. A check searches first and asks the model only when the passages found differ; a change is recorded, and `watch.changed` sent, only when the cited passages, the figures or the presence of an answer differ |
| `graph.py` | Optional entity-relation extraction and graph-assisted retrieval |
| `webhooks.py` | An organization's endpoints and the outbox of deliveries to them: signing, the pinned public-address check, retries, the delivery loop, the admin routes |
| `connectors.py` | Sources outside the platform (website, PostgreSQL, Google Drive, OneDrive, SharePoint, Dropbox, Notion, Confluence): listing, incremental sync, permission copy, deletion, encrypted credentials, OAuth sign-in, the sync loop |
| `evals.py` | Retrieval metrics, answer metrics, LLM judge, evaluation runs |
| `api.py` | HTTP routes under `/api/v1` |
| `main.py` | App wiring: lifespan, middleware, `/health`, `/metrics` |

## Ingestion

Upload → validate (extension allow-list, magic bytes, size, quota) → store original → `Job` row → worker: parse → chunk → embed dense + sparse in batches → upsert to Qdrant with payload (`org_id`, `workspace_id`, `doc_id`, `acl`, `page`, `kind`, `suspicious`) → mark ready → supersede the previous version of the same filename.

- **Idempotent**: identical bytes under the same name are not indexed twice; chunk ids are deterministic (`uuid5`), so a retried job overwrites rather than duplicates.
- **Resumable**: job state is in the database. A worker claims a job by writing its own name and a lease (`JOB_LEASE_SECONDS`, default 120) on the row, and renews the lease while it works. A job whose lease ran out belonged to a worker that died, and any other worker claims it. A worker that finds its job claimed by someone else stops without writing. A clean stop hands jobs back without using up an attempt; a crash does not, so a file that kills its worker is given up after `INGEST_MAX_ATTEMPTS`.
- **Where jobs run**: in threads of the API process (`WORKERS_INLINE=true`, the default for a single process) or in separate worker processes (the compose stack). Claims use `FOR UPDATE SKIP LOCKED` on PostgreSQL, so workers never wait for each other.
- **Contextual embedding**: each chunk is embedded as `"{filename} | {section}\n{text}"` so a fragment keeps its document context. The stored text shown to users is unchanged.
- **Tables** are also loaded into a per-document SQLite file so the agent can query them exactly.
- **PDF tables** (`parsing._PdfTables`): pages with drawn lines are searched for tables with pdfplumber; a table becomes one Markdown-table chunk per page, named after its caption or the page's title, and the text above and below it stays prose. A table that continues on the next page (same columns, at the top of the page, with or without a repeated header) is stitched into one table for the SQL store while each page keeps its own chunk and citation. `PDF_TABLES=docling` swaps in Docling's layout model for tables without lines; any failure falls back to page text with a parser warning. Measurements: `backend/benchmarks/RESULTS_TABLES.md`.
- **Pictures** (optional, `VISUAL_SEARCH`): image files and the raster images inside PDF pages are reduced to 448-pixel thumbnails and embedded with CLIP ViT-B/32 into a second Qdrant collection, `images`, carrying the same payload as text chunks. A picture with no readable text still gets a chunk, marked so that it is shown but never ranked as text or handed to the model.
- **Prompt-injection defence**: chunks matching instruction-like patterns are flagged `suspicious` and excluded from retrieval by default.

## Connectors

A connector belongs to one workspace and is set up by an admin. A sync is one pass over the source's listing:

1. **Claim.** One `UPDATE` sets the connector to `syncing` with a 30-minute lease, renewed while the sync works; another process leaves it alone until the lease runs out. A sync that runs past two hours is stopped.
2. **List everything**, fetch only what is new or changed (compared by the source's revision: a checksum, an eTag, a version number, or the hash of the page). Each item becomes an ordinary document through the same path as an upload, so parsing, chunking, quotas, versioning and the injection checks all apply.
3. **Permissions.** Without permission copy every document gets the connector's own visibility. With it (the three drives), a document is readable by the accounts whose email the source names, by the accounts of a domain it is shared with, by the connector's own audience when it is open to anyone with the link, and otherwise by admins only. Every stored version of an item is updated before anything is fetched, so an unshare holds even when the new version cannot be read.
4. **Delete** what the source no longer lists, index included. Three guards: a listing that fails deletes nothing; a pass in which anything could not be read deletes nothing; and losing more than half of more than ten documents is refused until an admin runs the sync with deleting allowed.

Credentials are encrypted with a key derived from `SECRETS_KEY` and are never returned by the API; the settings a credential is bound to (a database's host, port and user, a wiki's address) cannot change without entering it again. Outbound addresses are either fixed in the code (the cloud services), public and pinned to the checked IP (websites, databases), or listed by the operator as `host:port`. The drives sign in with OAuth 2 authorization code and PKCE; the start is a POST, and the callback needs the signed state, the browser's encrypted cookie and the same admin's session.

The sync loop runs in every process that runs jobs and takes due connectors one at a time. shortcut: one long sync delays the others that process would have taken; another process picks them up, and a per-organization limit would be the next step.

## Webhooks

An admin registers up to 10 HTTPS endpoints per organization and picks events: `document.indexed`, `document.failed`, `document.deleted`, `connector.synced`, `knowledge.report`, `watch.changed`. The event is written to `webhook_deliveries` **in the same transaction as the change it reports** (an outbox), so an event exists exactly when the change was committed, and a loop in every API and worker process delivers what is due. A delivery is claimed with a conditional `UPDATE` and a two-minute lease, so several replicas do not send it twice in the normal case; a process that dies after sending and before recording does cause a repeat, which is why each delivery carries an id for the receiver to deduplicate on.

- **Signed**: `X-Rag-Signature: t=<unix time>,v1=<HMAC-SHA256(secret, "<t>.<body>")>`. The secret is shown once and stored encrypted, because it has to be read back to sign. `verify_webhook` in `sdk/python` checks it and the age.
- **Where it may go**: the address is resolved and checked like any foreign address (no private, loopback or link-local destination), the connection is pinned to the checked address, and a redirect is not followed. The response body is never stored or shown, only the status code.
- **What it carries**: which document or connector, its status and counts. Never document text.
- **Retries**: after about 1 min, 5 min, 30 min, 2 h and 6 h, then the delivery is marked failed and can be sent again by hand. Finished deliveries are pruned after 30 days. Removing or switching off an endpoint drops what was waiting for it.
- **An endpoint cannot hold the loop**: one request has 20 s in all (the HTTP client's own timeout is per read, and an endpoint that drips interim answers would never trip it). A delivery whose attempts were all claimed and never recorded is given up instead of claimed for ever. A request that outlives its two-minute lease does not overwrite what the process that took over recorded.
- **One organization cannot crowd out the others**: a pass takes at most 5 due deliveries per endpoint, oldest due first; an endpoint with 1000 deliveries waiting gets no more until they drain; an endpoint whose last 20 deliveries were all given up is switched off and says so. An address can have one endpoint per organization. Delivery is still one request at a time per process.
- **Errors shown** name the HTTP status or the kind of failure; "not public" and "does not resolve" are one message, so the list cannot be used to find out which internal names exist.

## Query path

1. Classify (chitchat, calculation, multi-part, keyword, standard).
2. Optionally rewrite with history, expand, decompose, HyDE.
3. Build the Qdrant filter: tenant, workspace, **the caller's principals against each chunk's ACL**, optional document list, suspicious flag. Permissions are enforced inside the vector query, not after it.
4. Dense + sparse prefetch fused with RRF (or one mode alone).
5. Cross-encoder rerank over `section + text`.
6. Dynamic top-K: keep results above `max(min_score, 5% of the best score)`. If nothing survives, abstain without calling the model.
7. Expand children to parent sections, deduplicate.
8. Generate with numbered sources; the system prompt marks sources as untrusted data and fixes the abstention phrase.
9. Verify (`rag.verify`, `trust.py`): the answer is split into claims. Each cited claim is read by an entailment model against the three passages of its cited sources that share most words with it; the best gives a calibrated support figure, a verdict (supported, not confirmed, contradicted) and the passage as evidence. A claim its own citation does not support is read against the other sources, and the better one is named. Cited sources from different documents are read against each other, and a contradiction is returned with the answer (`rag.cited_conflicts`). The answer's confidence is the calibrated probability from its weakest claim. While the model is loading, or with `NLI_MODEL` empty, the earlier word check (shared content words and figures) is used and says so (`method: words`).
10. With image search on, the question is also embedded with CLIP's text model and searched against `images` under the same filter; pictures above `visual_min_score` are returned beside the sources. `POST /search/image` does the same from an uploaded picture.
11. Save a `Trace` (spans, tokens, cost, latency, abstained, confidence).

**Research mode** adds one step before the report: passages from different documents are compared for values that differ on the same point (`agent.find_conflicts`), each candidate is kept only if both quoted values stand word for word in the two passages and nothing in it reads like an instruction, and what remains is shown as *Sources that disagree* and given to the report prompt as material to check, not as an order. The topic line is the model's own wording and is not verified. **Agent mode** refuses an identical repeated tool call and stops when `AGENT_BUDGET_SECONDS` is used up.

**Knowledge graph** (optional, per workspace): entity names are compared after normalising (`graph.entity_key`), and a short form is joined to a full name only when exactly one fits (`graph.resolve`, setting `graph_resolve`). entities named in the question pull in the chunks their relations were extracted from, plus those relations as facts for the prompt. With *follow a second step* the entities found that way are followed once more, skipping any that more than six of the fetched relations mention (a hub joins everything to everything), and the second step gets up to half of the added chunks. Only documents the caller may read contribute. Measurements: `backend/benchmarks/RESULTS_MULTIHOP.md`.

## Running several replicas

- **API**: stateless apart from two things that are shared through Redis when `REDIS_URL` is set: the request rate limit and the per-user slots for long-running requests. If Redis stops answering, each replica counts on its own for 15 seconds at a time and then tries Redis again: requests are never refused because Redis is down, the limit is only looser by the number of replicas meanwhile.
- **Workers**: any number; see *Resumable* above.
- **Migrations** run at API and worker start under a PostgreSQL advisory lock, so replicas starting together apply them once.
- **Housekeeping** (retention sweep, failing evaluation runs whose process died) runs in every API replica; the retention sweep takes an advisory lock so one replica does it.
- **Evaluation runs** execute in the API replica that started them and record a heartbeat. A replica that restarts fails its own unfinished runs; a run silent for 15 minutes is failed by whichever replica notices.
- **Not shared**: the embedding models. Each API and worker process loads its own copy (measured: 400 to 520 MB per container). Each model call uses `MODEL_THREADS` threads (default 4): the libraries' own default of one thread per core used five times the CPU for the same speed and left nothing for a second worker.

## Behaviour under overload and failure

Measured with an open-loop load test before any of this existed: above capacity, requests queued in the thread pool until each took a minute, and a stopped dependency made them hang. What is in place now (figures in `DEPLOYMENT.md`, *Capacity*):

- **Bounded work in progress** (`main.admission`). Each API process works on at most `MAX_BUSY_REQUESTS` (8) searches and answers at once. A further one waits up to 3 seconds without holding a thread or a database connection, then gets 503 with `Retry-After`. The limit is per process, not shared through Redis: it protects that process's CPU and threads, which is a local resource. The request body is read first, with a 10 second deadline, so an unauthenticated caller cannot hold a place by sending slowly; the place is held until the response has been sent, and released however sending ends.
- **A share per organization** (`api.org_place`). When more than one organization exists, one may hold at most half of a process's places; its users get 429 while the others are still served.
- **Dependencies fail fast** (`main.dependency_down`). A database or vector-store error becomes 503 with `Retry-After`, not 500. After one failed call to the vector store the next calls fail at once for 5 seconds (`vectorstore.mark_down`) instead of each waiting for a connection, and recovery needs no restart. Against a Qdrant server there is no process-wide lock around queries; the embedded store keeps one because it is not safe for concurrent use.
- **Connection pool sized to the threads**: the pool (10 + 30) is at least the 40 request threads, so a request never waits for a connection while holding a thread.
- **Hung jobs**: a job older than `JOB_MAX_SECONDS` (two hours) stops renewing its lease, so another worker takes it over.
- **A worker that vanishes** (power, network) leaves a database session behind, and with it the row locks of its open transaction; a lease that ran out is not enough while the job row is locked. Every PostgreSQL connection therefore asks the server for TCP keepalive and a limit on unacknowledged data (`db._KEEPALIVE`), so the session is dropped about a minute after the client went and the job can be claimed.
- **The language model is a dependency like the others** (`providers.LLMDown`). A refused connection, a timeout, a 502, 503 or 504, or a stream cut off mid-answer pauses calls to the model for 30 seconds in that process, so the next requests fail at once instead of each waiting. Retrieval goes on without the steps that need the model (rewriting, expansion, decomposition). A plain question is then answered from the passages themselves: the closest excerpt of each of the three best sources, quoted and cited, under a one-line notice (`rag.extractive`), and the answer record carries `degraded: "model_unavailable"`. Research, comparison and agent modes need the model to reason and say so instead. The trace, the quota count and the claim check are the same as for any answer. `llm_unreachable_total` counts the failures.
- **A health report that died is noticed** (`health._reap`). A running report writes a heartbeat every 20 seconds; one silent for 90 seconds is marked failed the next time anyone looks (the schedule, the page, a new request), so a restart no longer blocks new reports. Two reports still cannot run at once for one workspace.

## Observability

- **Metrics** (`/metrics` on the API, port 9100 on a worker; not routed by the proxy): request duration by route template and status, duration of each retrieval and generation stage, questions by outcome, model-provider latency, errors and tokens, job duration by final state, queue depth and age of the oldest queued job, dependency state. Labels come from fixed sets, never from user input.
- **Traces**: with `OTEL_EXPORTER_OTLP_ENDPOINT` set, each request is an OpenTelemetry trace with spans for the pipeline stages and outgoing HTTP calls. An upload stores its trace context on the job, so the indexing spans in the worker belong to the same trace.
- **Logs**: one JSON object per line with the process (`api` or `worker`), request id and trace id.
- **Alerts**: eight rules on symptoms (API down, error rate, dependency down, model provider failing, queue stuck, jobs failing, search slow, shared limits unavailable), each linked to `docs/runbooks.md`.
- The per-question traces stored in the database (*Traces* in the UI) are separate from this and remain the place to see what one question retrieved and cited.

## Security model

- **Tenancy**: every row and every vector carries `org_id`; all queries filter on it.
- **Roles**: viewer (read, query), editor (+write), admin (+admin). API keys carry a subset of their owner's scopes.
- **Workspace access**: a workspace is open to its organization unless an admin gives it a member list of the same principals documents use (`user:n`, `dept:x`, `group:x`). With a list, only those people and session admins can open it: the check sits in the one function every workspace-scoped route goes through (`api.get_ws`), and in each fetch by an object's own id (documents, job status, conversations, evaluation sets and runs, traces). Somebody taken off the list loses the conversations and evaluation sets they made there until they are put back. A closed workspace answers 404, like one that does not exist. With no workspace named, a request means the organization's first workspace and is refused if that one is closed to the caller; it never falls through to another. An API key opens a restricted workspace only if its owner is on the list, admin or not, and sees traces of open workspaces only. A key with the `admin` scope can still manage accounts, connectors and the audit log, which makes it an admin credential in effect: give integrations `read`, `query` or `write`. When a directory renames or removes a group, member lists follow like document permissions do; a list that would become empty keeps the entry `nobody` so the workspace does not open to everyone.
- **Document permissions**: each document has an ACL of principals (`org`, `dept:x`, `group:x`, `user:n`). A person's groups are read from their account on every request, so leaving a group takes effect at once. Session admins bypass the ACL; API keys never do. Missing and forbidden documents both return 404.
- **Sessions**: httpOnly SameSite=Lax cookie holding a JWT; bearer token and `X-API-Key` also accepted. API keys are stored as SHA-256 hashes. Signing out revokes the token on the server; changing or resetting a password ends that user's other sessions. A new password also revokes that user's API keys. A session token without an id (it could not be revoked) is not accepted.
- **Single sign-on** (`sso.py`, off until configured): OpenID Connect authorization-code flow with PKCE. State, nonce and the PKCE verifier travel in a signed, HttpOnly, ten-minute cookie scoped to the SSO routes, so the callback is tied to the browser that started it and no server-side state is needed. The ID token is verified against the provider's published keys (asymmetric algorithms only; issuer, audience, expiry and nonce checked). The provider and every endpoint it names must use HTTPS. Single sign-on serves the first organization only: an account of the same address in another organization is refused. People are matched by verified email and tied to the provider's `(issuer, subject)` at their first sign-in, so an address that changes hands does not carry the account. A first sign-in creates a viewer (or editor) without a department, never an admin, and only for the email domains the operator named; a deactivated account stays out. A refusal returns to the sign-in page with a fixed code, never with text. A successful sign-in issues the same session cookie as a password login, so revocation, roles and audit work unchanged.
- **Sign-on providers per organization** (`identity.py`, `sso.py`): besides the provider the operator sets in the environment (for the first organization), each organization's admins add their own, OpenID Connect or SAML 2.0, addressed by id. A provider only ever opens accounts of its own organization, an account stays with the identity (issuer and subject) it first signed in as, and the answer is checked against the provider the browser was sent to, which travels in the signed one-time cookie. The sign-in page finds a person's providers by their existing account, never by an email domain an organization claims. Client secrets are encrypted like connector credentials and never returned.
- **SAML 2.0** (`sso.verify_saml`): redirect out, POST back. The answer must carry a signature made with the certificate the admin stored (RSA or ECDSA with SHA-256 or stronger; the certificate inside the message is ignored), and everything is read from the element that signature covers, so an unsigned assertion placed beside a signed one is never read. Checked: issuer, audience (this application), recipient, validity window with 60 s of clock skew, and that it answers the request this browser started; each assertion is accepted once. Document types and entities are refused, comments are dropped before reading. Not supported: encrypted assertions, signed requests, single logout, answers the provider sends unasked.
- **Groups** (`identity.apply_groups`): a person's groups come from the provider's claim or attribute at sign-in, or from SCIM. An organization maps groups to roles and departments; once any group has a role, the directory decides roles at every sign-in and SCIM change (the highest role of the person's groups, viewer when none is mapped), and likewise for departments. The mapping is the only way a provider makes an admin. An organization's last active admin keeps the role whatever the directory says.
- **SCIM 2.0** (`scim.py`, `/api/v1/scim/v2`): Users and Groups with create, read, replace, PATCH (the forms Entra ID and Okta send), delete, search, `eq` filters, paging and attribute selection. The directory authenticates with the organization's token (`scim_<org>_<random>`; only its SHA-256 is stored; a new one replaces the old). Deactivating or deleting a person ends their sessions and revokes their API keys, and reactivation does not bring those back. A deleted person is hidden from the directory and kept for the audit trail; sending them again revives the same account. A `userName` is the person's email address.
- **Accounts**: the first sign-up creates the organization. Sign-up is then closed unless `ALLOW_REGISTRATION=true`, and while it is open organization admins cannot change their own quotas.
- **Ownership**: re-indexing, deleting, changing permissions of, building a graph for, or uploading a new version of a document needs its uploader or an admin.
- **Conversations and traces** belong to their user: other members get 404 for them, and naming someone else's conversation starts a new one. Admins can read all traces of their organization. Per-question evaluation rows are visible to whoever started the run and to admins. Evaluation datasets (their questions and expected answers) can be opened, changed, deleted and run only by their author or an admin.
- **Agent tools**: calculator is an AST whitelist; SQL opens the table file read-only, allows a single SELECT/WITH statement, uses an authorizer with a function allowlist, limits value size and aborts after 5 seconds. Tools only see documents the caller can read, narrowed further to the documents selected for the question.
- **Untrusted content**: document text, file names and section titles are escaped before they enter a prompt and cannot close the source markup. Passages that look like instructions are quarantined, including when they would come back through their parent section; only admins can switch quarantine off. Uploads are checked by magic bytes, decompressed size, image pixel count and sheet size before parsing. A section heading that reads like an instruction is not passed to the model as metadata, a file name that does is refused at upload, and SQL tool output that does is withheld. Indexing is bounded per document (unpacked size, image pixels, sheet size, 300 OCR runs, embedding in windows) so one file cannot occupy the models for hours.
- **URL import**: the host is resolved once, every address must be public, and the connection is made to that address with the original host name for TLS, so a second DNS answer cannot redirect it. Each redirect is validated the same way. NAT64, 6to4 and Teredo addresses are refused because they carry an IPv4 address. A download has 30 seconds in total and each user two at a time.
- **Client address**: taken from the socket, or from `X-Forwarded-For` only as far as `TRUSTED_PROXY_HOPS` proxies are known to overwrite it. The bundled Next.js proxy forwards that header unchanged, which is why compose puts Caddy in front.
- **Deletion**: deleting a document removes its file, chunks, vectors, table files, graph facts and the passages quoted from it in conversations. Deleting a workspace also removes its conversations, evaluation data and traces. The retention job applies the same to documents, conversations and traces past the configured age.
- **Other**: login and registration rate limits, per-user request rate limit, organization quotas (documents, storage including old versions, questions per day including searches, evaluations and graph builds), audit log, optional encryption of stored originals, security headers, request ids. Request bodies are refused by size before authentication runs. Each user has a fixed number of slots for long-running requests (answer streams, URL imports), so one account cannot occupy every worker thread.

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

## What the platform knows about itself

Five modules report on the knowledge base instead of answering from it. Each reuses what was already stored.

| Module | Reads | Produces |
|---|---|---|
| `sensitive.py`, `governance.py` | chunk text at indexing; document ACLs; workspace member lists | counts of findings per document (never values), exposure ranked by audience, a person's reach, a preview of a permission change |
| `temporal.py` | every version of a file | answers as of a date (a `superseded` flag on index points and a document-id filter), sentence-level differences between versions |
| `health.py` | refused questions in traces, chunk vectors, chat messages and their sources | a kept report per workspace: gaps, disagreements, passed dates, answers whose source changed |
| `tuning.py` | an evaluation set, thumbs-up feedback | a recommendation of retrieval settings checked on held-out questions; an evaluation set made from liked answers |
| `parsing.py` (recordings) | audio and video files | transcript passages whose section is their start time, each line labelled with its speaker; a video's key frames at scene changes, read like any picture and cited by time |

Rules these follow:

- **Old versions only lose readers.** `temporal.narrow` is applied when a version is replaced, when the current version's
  permissions change, and when a connector syncs sharing from the source. Permissions cannot be set on a replaced version.
- **Cross-workspace reports need a signed-in admin** (`security.signed_in_admin`): an admin API key is limited by its owner's
  permissions everywhere else, and would see past them here.
- **Bounded work on hostile input.** Every repeat in the sensitive-data patterns is bounded and a document's scan has a time
  budget; version comparison pairs sentences only inside small rewritten stretches; the health comparison has a time budget and
  runs off the housekeeping thread; audio decoding stops at a length cap; no chunk is unbounded.
- **Models are fetched by a pinned name and checked.** The entailment model is pinned to a revision; the speaker models are
  checked against a SHA-256 before they are saved, with a size cap on the download. A model that cannot be loaded is not
  asked for again for ten minutes, and the feature degrades (word check, no speaker labels) instead of failing the answer
  or the upload.
- **Only listed decoders touch an upload.** `parsing._OPEN` names the containers and the audio and video decoders FFmpeg may
  use; frames kept from one video are capped by number, by bytes and by time.
- **An MCP client is an API key.** The endpoint refuses browser sessions, runs under the key's scopes, workspace membership,
  document permissions, daily quota and stream limit, and is under the same admission control as chat.
- **Nothing is applied automatically.** Tuning recommends, health reports list, governance previews.
- **Two readers have to agree on a contradiction.** The entailment model proposes pairs (from `HEALTH_CONFIRM_FLOOR`,
  0.5); the language model is asked about the surest first, at most `HEALTH_CONFIRM_PAIRS` per workspace and hour, and
  only a pair it confirms is reported. Alone, the entailment model reported separate studies on one topic as
  contradictions however high its score. The passages are sent as quoted data and
  the reply is read as two booleans, so text in a document can at most change the verdict on its own pair. If the model
  cannot be reached the report carries on without it.
- **A recording's transcript carries its own clock.** Every line of speech starts with a mark such as `[0:12:41]`
  (`parsing._media`). The marks are indexed with the text, stripped before any model reads it (`trust.unmarked`), and used
  to place a supported claim at the line that says it (`trust.said_at`), so a citation opens the player at that line, not
  at the start of the passage.
- **An answer says when its source could not be checked.** For a document a connector keeps in step, each cited source
  carries the time of the last sync that worked, and a warning when the last sync failed or a scheduled one is three
  intervals overdue (`rag.source_freshness`). Nothing is fetched at answer time and the connector is not named.
- **A cut on confidence with a stated guarantee.** `trust.risk_cut` (Learn-then-Test) turns marked answers of an
  evaluation run into the lowest confidence from which at most 5%, 10% or 20% of answers are wrong, with 90% certainty,
  or reports that the run cannot support one. An administrator may set one as the workspace's `min_confidence`; answers
  below it are marked, never hidden.

## Answers that are kept

A chat answer is read once. A grid and a standing question keep answers, so four rules apply to both (`grids.py`,
`watches.py`, `ingest._forget`):

- **Whose they are.** Each belongs to the person who made it. Nobody else reads it, an admin included: every route
  answers 404 for someone else's, as for one that does not exist.
- **What they may contain.** Each answer is produced by `agent.answer_once`, the same retrieval, model call, claim check
  and trace as a chat answer, under the owner's permissions. A grid runs under the credential that started it. A
  standing question runs under its owner's permissions on the day of the check, so a person moved out of a department
  stops receiving answers from its documents, and a disabled account pauses the question.
- **What is shown later.** A grid shows only the rows of documents its owner can still read.
- **Deletion.** Deleting a document removes its row from every grid, and empties the answer, the sources and the quoted
  history of every standing question that rested on it; retention removes grids and recorded changes older than the
  organization's limit. A grid being filled in while a document is deleted cannot write the row back: each write first
  takes the grid's row, then reads which documents are left.

A grid cell costs one model call and counts as one query; a grid is capped at 25 documents and 8 questions, and a
person fills in one grid at a time. A standing question costs a search per check and a model call only when the search
finds different passages; a person keeps at most 20, checked at most hourly. Both run in the process that received the
request (grids) or in whichever process's housekeeping claims the check first (standing questions); a grid whose
process restarts is marked interrupted after 90 seconds, with the cells it had filled.

## Decisions and their limits

| Decision | Why | Limit / when to change |
|---|---|---|
| SQLite + embedded Qdrant by default | Runs with no services | One backend process only. Set `DATABASE_URL`, `QDRANT_URL` and `REDIS_URL` to scale out |
| The `jobs` table is the queue (leases, `SKIP LOCKED`) instead of Celery + a broker | A job and its document commit in one transaction; no second system that can disagree with the database; worker death is detected by lease expiry | Good to thousands of jobs a minute. A broker earns its place only with fan-out to other consumers or far higher volume |
| pypdfium2 + RapidOCR instead of Docling | Light, CPU-only, verified here | No layout model: PDF tables are extracted as text, not cells |
| Local ONNX embedding and reranking models | No API cost, private | Reranking costs about one second per query on CPU |
| Lexical citation verification | Deterministic, free, fast | Misses paraphrase; the LLM judge in evaluations covers that offline |
| Rate limits in Redis, falling back to per-process counters | Shared across replicas; an outage of Redis loosens limits instead of refusing users | The window is two fixed buckets weighted by time, so a burst across a boundary can pass a few percent over the limit (measured: 306 of 330 at a limit of 300) |
| Tables are also scored row by row in the reranker | A whole Markdown table scores near zero even when one row is the answer (measured) | Rows are picked by word overlap with the question; a paraphrased row label can still be missed |
| Caddy in front of the compose stack | Overwrites `X-Forwarded-For`, terminates TLS, one published port | One more container; replace with your own ingress if it does the same |
| Migrations run at API start, under an advisory lock | No separate deploy step to forget, safe with replicas starting together | A migration that needs minutes keeps every replica unhealthy until it ends: run such a one as its own step |
| Model endpoint configured by environment only | A UI-editable URL would be an SSRF vector | Workspaces can override the model name only |
