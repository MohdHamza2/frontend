# Deployment

This describes the compose stack in this repository: what it runs, how to operate it, and what was actually verified. It runs on one Docker host; the API and the workers can be scaled within that host. Running it across several hosts is not covered (see *Verified, and not*).

## What runs

| Service | Image | Role | Data |
|---|---|---|---|
| `proxy` | `caddy:2-alpine` | The only published port. TLS, security headers, request-size limits. Sends `/api/v1/*` and `/health` to the API replicas and everything else to the web UI. Overwrites `X-Forwarded-For` | `caddy-data` (certificates) |
| `frontend` | built from `Dockerfile` | Next.js web UI | none |
| `backend` | built from `backend/Dockerfile` | API. Any number of replicas | `backend-data` (shared with the workers) |
| `worker` | same image as `backend` | Indexing and graph jobs, taken from the `jobs` table. Any number of replicas | `backend-data`: stored files, table files, model cache |
| `db` | `postgres:16-alpine` | Users, documents, chunks, jobs, conversations, traces, audit log | `db-data` |
| `qdrant` | `qdrant/qdrant:v1.21.0` | Dense and sparse vectors | `qdrant-data` |
| `redis` | `redis:7-alpine` | Rate limits and per-user slots shared by the API replicas. Holds nothing that must survive a restart | none |

Start order: `db`, `qdrant` and `redis` must be healthy before `backend` and `worker` start; those apply database migrations (under a lock, so replicas starting together do it once) and then report healthy; `frontend` waits for `backend`.

The language model is not in the stack. The API calls an OpenAI-compatible endpoint (`LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`); the default is Ollama on the Docker host.

Two networks: the proxy and the web UI are on the default one with the API; `db`, `qdrant`, `redis` and the monitoring services are on `data`, which only the API and the workers also join. A compromised proxy or UI container cannot open a connection to the stores.

With `--profile monitoring` four more services run, all bound to 127.0.0.1: `prometheus`, `alertmanager`, `grafana`, `jaeger` (see *Monitoring*).

## Configuration

Put these in an env file that is not committed and pass it with `docker compose --env-file <file>`.

| Variable | Required | Notes |
|---|---|---|
| `JWT_SECRET` | yes | Long random string. Changing it signs everyone out |
| `POSTGRES_PASSWORD` | yes | Letters and digits only (it is placed in a URL). Fixed when the database volume is first created |
| `STORAGE_ENCRYPTION_KEY` | recommended | Encrypts stored originals. Losing it makes them unreadable; changing it later does not re-encrypt existing files |
| `BOOTSTRAP_ADMIN_EMAIL`, `BOOTSTRAP_ADMIN_PASSWORD` | first start | Creates the admin at startup so sign-up is never open (see *First start*) |
| `SITE_ADDRESS`, `HTTP_PORT`, `HTTPS_PORT`, `COOKIE_SECURE` | for TLS | See *TLS* |
| `FRONTEND_PORT` | no | Published HTTP port when TLS is not used, default 3000 |
| `BACKEND_REPLICAS`, `WORKER_REPLICAS` | no | Default 1 each. Kept across restarts, backups and restores, unlike `--scale` |
| `MODEL_THREADS` | no | CPU threads one embedding or reranking call uses, default 4. Keep (API replicas + workers) x this at or below the number of cores |
| `INGEST_WORKERS` | no | Job threads per worker container, default 2 |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | no | Answer model endpoint |
| `ALLOW_REGISTRATION` | no | Leave `false` unless strangers should be able to create organizations |
| `TRUSTED_PROXY_HOPS` | no | 1 for this stack. See *Behind a load balancer* |
| `RATE_LIMIT_PER_MIN` | no | Requests per user per minute, default 300 |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | no | Where traces are sent, e.g. `http://jaeger:4318` with the monitoring profile. Empty: no traces are exported |
| `GRAFANA_PASSWORD` | with monitoring | Grafana admin password. Set it; the default is `admin` |

Chunk text, table files and the vector index are not encrypted by the application; use an encrypted disk for the Docker volumes if that is required.

## First start

```bash
docker compose --env-file prod.env up --build -d --wait
docker compose --env-file prod.env ps        # every service "healthy" or "running"
BASE=http://localhost:3000 EMAIL=<admin> PASSWORD=<password> deploy/test/smoke.sh
```

Set `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` in the env file for the first start: the admin account is created at startup and sign-up is closed from the beginning. The two variables can be removed afterwards (change the password under *Settings*). Without them the first person to open the site creates the organization and is its admin.

The first start downloads about 250 MB of retrieval models from the Hugging Face hub into `backend-data`; later starts load them from there and need no internet access for it. `smoke.sh` signs in, uploads a file, waits for a worker to index it, asks a question and checks the cited answer; it needs only `sh` and `curl`.

After editing `deploy/Caddyfile`, run `docker compose --env-file prod.env restart proxy`; the proxy does not pick up the file on its own. If you replace Caddy with another proxy, give it the same request-size limits and security headers: the API only checks sizes that are declared in a `Content-Length` header.

## TLS

```
SITE_ADDRESS=rag.example.com
HTTP_PORT=80
HTTPS_PORT=443
COOKIE_SECURE=true
```

With a host name in `SITE_ADDRESS`, Caddy obtains a certificate over ACME (Let's Encrypt by default), renews it, redirects HTTP to HTTPS and sends HSTS. Ports 80 and 443 must be reachable from the internet for the challenge. `COOKIE_SECURE=true` marks the session cookie `Secure`.

`deploy/test/tls_check.sh` verifies this path without a public host name: it starts the stack with a local ACME test authority (Pebble), lets the proxy obtain a certificate for `rag.test` over HTTP-01, and checks the certificate chain, the redirect, HSTS and the other headers, that TLS 1.1 is refused and TLS 1.3 works, and that the cookie is `Secure` and `HttpOnly`. What it cannot show is issuance by Let's Encrypt itself for your host name and your firewall.

The proxy sends: `Strict-Transport-Security`, `Content-Security-Policy` (scripts, styles, images, fonts and connections from this origin only; inline scripts and styles are allowed because Next.js emits them), `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, and no `Server` header. Because inline scripts are allowed, the policy does not stop a script injected into a page; it does stop framing, loading code from other sites and sending data to them. The proxy also removes `traceparent`, `tracestate` and `baggage` from incoming requests, so callers cannot choose trace ids or have their baggage forwarded to the model provider.

### Behind a load balancer

The API takes the client address (used for sign-in limits and the audit log) from `X-Forwarded-For`, trusting as many hops as it is told. With only this stack's proxy: `TRUSTED_PROXY_HOPS=1`, and Caddy overwrites the header, so a caller cannot forge it. With a load balancer in front: mount a Caddyfile that names the balancer under `trusted_proxies` and imports the shipped one, and set `TRUSTED_PROXY_HOPS=2`. `deploy/test/Caddyfile.behind-lb` shows the shape, but it trusts every private address because the test's balancer gets a random one; list only your balancer's own address, since anything else in a trusted range that can reach the proxy could forge client addresses. Too high a value lets callers fake their address; too low makes every caller share one bucket. `deploy/test/proxy_check.sh` checks both arrangements with clients on distinct addresses.

## Single sign-on

Any OpenID Connect provider (Keycloak, Entra ID, Okta, Google Workspace, Auth0). Register a web application there with the redirect address `https://<your host>/api/v1/auth/sso/callback`, then set in the environment file:

```
PUBLIC_URL=https://rag.example.com          # the address people open
OIDC_ISSUER=https://idp.example.com/realms/acme
OIDC_CLIENT_ID=rag
OIDC_CLIENT_SECRET=...                      # leave empty for a public client; PKCE is used either way
OIDC_ALLOWED_DOMAINS=acme.com               # who may sign in and get an account; see below
OIDC_DEFAULT_ROLE=viewer                    # or editor; admins are made by an admin under Admin > Users
```

The sign-in page then shows a single sign-on button next to the password form. Create the organization and its first admin first (bootstrap admin or sign-up): single sign-on serves one organization, the first one, and never creates admins.

- **Who gets in.** `OIDC_ALLOWED_DOMAINS` lists the email domains that may sign in; people from them get a viewer account at their first sign-in, with no department, so they see only what the whole organization may read. Left empty, nobody new is admitted: only accounts an admin has already created can sign in. This is the default because a public provider (Google, Microsoft personal accounts) vouches for anybody's address. `*` admits any address and is only right for a provider that holds your own people and nobody else. `OIDC_AUTO_PROVISION=false` never creates accounts.
- **Whose account.** People are matched by the email address the provider has verified, so only connect a provider whose email addresses you trust: it can sign in as any member, admins included. At its first single sign-on an account is tied to the provider's subject id; if the address later passes to another person there, that person is refused until an admin sorts it out.
- **Transport.** The provider must be reached over HTTPS (a provider on `localhost` is the only exception), and `PUBLIC_URL` should be the HTTPS address.
- Password sign-in keeps working for accounts that have a password. Removing someone at the provider stops new sign-ins; to end a session that is already open, deactivate the user under Admin > Users.

`deploy/test/sso_check.py` runs the whole flow against Keycloak in Docker.

## Identity: providers per organization, SAML, groups and SCIM

Set `PUBLIC_URL`; everything here is then done by an organization's admin on the **Identity** page, without a restart. The environment's provider above keeps working beside it.

**A sign-on provider.** Add it with its kind, and register at the provider the addresses the list then shows.

| | OpenID Connect | SAML 2.0 |
|---|---|---|
| You enter | Issuer, client ID, client secret (optional with PKCE) | The provider's entity ID, its sign-in address (HTTP-Redirect), its signing certificate (PEM) |
| You register there | Redirect URI `https://<host>/api/v1/auth/sso/callback` | Reply (ACS) URL and entity ID as shown; or import the metadata address |
| Provider must | Publish a discovery document whose issuer is the one you entered | Sign the assertion or the response with RSA or ECDSA and SHA-256 or stronger; send the address as NameID (or name the attribute) |

- **Entra ID**: issuer `https://login.microsoftonline.com/<tenant id>/v2.0` (the shared `/common` issuer is refused: its discovery document names a placeholder). Entra sends the address as `preferred_username` and no `email_verified` claim, so set the email claim to `preferred_username` and switch off "Require a verified email address". For groups add the groups claim to the app registration and set the groups claim to `groups`; Entra sends group object IDs, so map those IDs (or configure it to send names). A person in more than about 200 groups gets no groups claim; their groups and role are then left as they are. Use SCIM for such tenants.
- **Google**: issuer `https://accounts.google.com`. Google has no groups claim; use SCIM or set roles by hand.
- **Okta**: issuer `https://<org>.okta.com` (or a custom authorization server's issuer). Add a groups claim named `groups` to the ID token.
- **Who gets in** works as for the environment's provider: the email domains you list may sign in, and new accounts are created only for them.
- **Finding the provider.** A person types their address on the sign-in page and chooses "Use my company login"; the page offers the providers of the organization their account is in. Someone who has no account yet starts from the provider's start link shown in the list (`…/api/v1/auth/sso/login?provider=<id>`), or from the provider's own app launcher.
- **Trust.** Whoever runs a provider can sign in as any person of the organization whose address it states, and with a group mapping can make them an admin.
- **Where the provider may be.** A provider added on the Identity page is fetched like any foreign address: HTTPS, a public address, at most 1 MB and 30 seconds. A provider on the private network or on `localhost` is configured by the operator through the environment (`OIDC_ISSUER`); `SSO_LOCAL_PROVIDERS=1` lifts the rule for development.
- **One organization per browser.** A sign-in that would replace the session of another organization is refused; the person signs out first.

**Groups.** Under "What groups give", list a group with a role and optionally a department. Saving the list applies it at once to everyone who has groups, also to people who only use an API key; taking the last row away takes back what the rows gave. With a groups claim configured, a sign-in without that claim means the person is in no group (Entra ID leaves the claim out then), unless the provider marks that there were too many to list. From then on the directory decides: a person gets the highest role of their groups and viewer when none is listed. Use one source of groups per organization, the provider's claim or SCIM; the last one to report wins. A document can be restricted to a group ("One group" when uploading or under its permissions); the name is matched without regard to case.

**SCIM 2.0.** Create a token on the Identity page and give the directory the tenant URL `https://<host>/api/v1/scim/v2` and the token as a bearer token (Entra ID: "Secret token"; Okta: "HTTP Header" authentication). The token is shown once; creating a new one ends the old.

- The directory must send the person's email address as `userName` (the default in Entra ID and Okta) and say whether they are `active`.
- Removing or deactivating a person in the directory ends their sessions and API keys here at once, as does an admin switching the account off. Their documents and audit trail stay. A person the directory sends again later gets the same account as a viewer without department and without password.
- The directory can rename accounts it created and accounts that have signed in through a provider. An account with a password of its own that has not yet signed in through a provider keeps its address.
- Limits: 50,000 accounts and 2,000 groups per organization, 100 operations per PATCH, 1,000 members per request, 200 results per page. Group names are unique without regard to case.
- Accounts created by SCIM have no password; people sign in through the provider.
- Supported: Users and Groups; create, read, replace, PATCH, delete, `/Users/.search` and `/Groups/.search`; filters of the form `attribute eq "value"`; paging; `attributes` and `excludedAttributes`. Not supported: bulk, sorting, ETags, password sync, other filter operators.
- An organization's last active admin cannot be deactivated or demoted by the directory.

Checks: `deploy/test/identity_check.py` (SAML and an organization's own OpenID Connect provider against Keycloak in Docker), `deploy/test/oidc_discovery_check.py` (the published metadata of Google and of an Entra ID tenant, read with the app's rules; pass an Okta organization's issuer to include it), and the SCIM protocol checks of `scim2-tester` in `tests/test_identity.py`.

## PDF tables without ruling lines

The default table reader only finds tables drawn with lines. For reports whose tables are aligned with whitespace, install Docling next to the application (`pip install -r backend/requirements-docling.txt`, about 1.6 GB with CPU-only PyTorch) and set `PDF_TABLES=docling`. Expect seconds per page instead of milliseconds on CPU, so re-index only the documents that need it. In Docker, build the backend image with Docling in it and switch it on in the environment file:

```
WITH_DOCLING=1        # read at build time: docker compose --env-file <file> build api worker
PDF_TABLES=docling
```

The image grows from 1.5 GB to 3.7 GB, and the models (about 500 MB) are downloaded to the `/data` volume the first time a PDF is indexed, so the workers need outbound HTTPS once. Measured inside that image: 99.5% of table cells read on the benchmark with embedded fonts, borderless tables included, at about 10 s a page on four shared CPUs (`backend/benchmarks/RESULTS_TABLES.md`). PDFs that use a built-in font without embedding it are the weak case: which substitute font the machine has changes what the layout model sees.

## Audio and video

Off unless the transcription package is installed: `pip install -r backend/requirements-audio.txt`, or in Docker:

```
WITH_AUDIO=1          # read at build time: docker compose --env-file <file> build backend worker
TRANSCRIBE_MODEL=small
```

With it, mp3, wav, m4a, ogg, flac, mp4, webm, mov and mkv files are accepted. A recording is transcribed on the worker's CPU into
45-second passages, each cited by the time it starts at; the document page plays the recording from a citation's time. The model
(about 250 MB for `small`) is downloaded to `DATA_DIR/models/whisper` on first use, so workers need outbound HTTPS once. Decoded
audio is held in memory (about 6 MB a minute at its peak, one recording at a time per process), which is why recordings over
`TRANSCRIBE_MAX_MINUTES` (60) are refused. The model is fetched at whatever revision the Hub serves that day: to pin it, download
it once, copy `DATA_DIR/models/whisper` to the hosts and set `HF_HUB_OFFLINE=1`. The image grows from 1.5 GB to 1.85 GB.

Speakers are told apart when `SPEAKERS` is on (the default with the audio package): each transcript line starts with
"Speaker N:". Two models (32 MB) are fetched from the sherpa-onnx releases on GitHub to `DATA_DIR/models/speakers` on first
use and checked against a fixed SHA-256; copy that folder to hosts without outbound HTTPS. It adds about a fifth of the
recording's length to indexing. The speaker count runs high (`SPEAKER_THRESHOLD`, default 0.5; higher merges more), and
speakers are numbered per recording, never named: `backend/benchmarks/RESULTS_SPEAKERS.md`.

For video, up to `VIDEO_FRAMES` (24) pictures are taken where the picture changes (slides, cuts), read by OCR and the
vision model like any picture, and cited by their time. A video without sound is indexed from its pictures alone. `0` turns
it off. Measured accuracy and speed: `backend/benchmarks/RESULTS_AUDIO.md`.

## Claim checking

Every answer's claims are read against the cited passages by an entailment model (`NLI_MODEL`, by default
`onnx-community/ModernBERT-base-nli-ONNX` pinned to a revision). Plan for:

- **Disk and network**: 600 MB, downloaded from the Hugging Face Hub to `HF_HOME` (`/data/models/hf` in the image) on the
  first answer. The download runs in the background; until it finishes answers get the earlier word check. For hosts
  without outbound HTTPS, copy that folder and set `HF_HUB_OFFLINE=1`.
- **Memory**: 0.6 GB in each API process, and in each worker that runs knowledge health reports.
- **Time**: about 1 s added after the last word of an answer (0.7 to 1.7 s on 4 threads); a health report reads up to its
  time budget.
- **Smaller**: `NLI_MODEL=onnx-community/ModernBERT-base-nli-ONNX:onnx/model_int8.onnx` is 150 MB and about three times
  faster, and less accurate. `NLI_MODEL=` (empty) turns the model off.

A claim under `NLI_SUPPORT` (0.85) is shown as "Not confirmed". On public data one such flag in five is a real error and
two real errors in three are flagged, so it is a prompt to check, not a verdict: `backend/benchmarks/RESULTS_CLAIMS.md`.
For contradictions in words, the entailment model proposes pairs (score from `HEALTH_CONFIRM_FLOOR`, 0.5, with
`NLI_SAME_SUBJECT`, 0.5, of their words in common) and the language model has to agree before one is reported. That finds
about one real contradiction in ten and is rarely wrong. The entailment model alone, however high its score, reported
separate studies on one topic as contradictions on a corpus of 5,000 documents.
A report on a large workspace uses its whole time budget (`HEALTH_BUDGET_S`, 300 s):
`backend/benchmarks/RESULTS_CONTRADICTION.md`.
The language model is asked about the surest pairs first, at most `HEALTH_CONFIRM_PAIRS` (40) per workspace and hour;
the report says how many pairs looked likely and how many were asked. `HEALTH_CONFIRM_FLOOR=0` switches the second
reader off, for example when the language model is billed per call; the entailment model then reports alone from
`HEALTH_CONTRADICTION` (0.98), with the false alarms described above.

**When the language model is down.** Plain questions are still answered, by quoting the best passages with their
citations under a notice; research, comparison and agent modes report that they cannot run. Calls to the model pause for
30 seconds after a failure. Watch `llm_unreachable_total` on `/metrics`; nothing needs restarting when the model returns.

**A reliability cut.** After an evaluation run with expected answers, the Evaluation Studio shows the confidence from
which at most 5%, 10% or 20% of that run's answers are wrong (90% certainty), or says the run cannot support one: it needs
a few dozen marked answers. Enter a cut as "Reliability cut" under Settings to have answers below it marked. It holds for
questions like those in the run; derive it again when the documents or the questions change.

## MCP endpoint for agents

`POST /api/v1/mcp` speaks the Model Context Protocol (Streamable HTTP, JSON responses, no server-sent stream). Give the
client the URL and an API key with the `query` scope in the `X-API-Key` header; the Integrations page shows the snippet.
Two tools: `search` (passages with file, page or time) and `ask` (a cited answer with its claim check). Both take an
optional `workspace_id`. A key sees what its owner may open and counts against the same daily quota. Each `ask` is saved
as a chat session of the key's owner. Browser sessions are refused, so a page cannot drive it with a signed-in person's
cookie.

## Document history

When a file is uploaded again under the same name, the version it replaces stays in the index, hidden from ordinary searches, so
a question can be asked "as the documents stood on" a date (`as_of` on `/chat/ask` and `/search/explore`, a date field in chat).
`HISTORY_VERSIONS` (default 3) is how many replaced versions of a file stay searchable; the index grows by that much for files
that change. `0` restores the old behaviour. "As of" means when this system received a version, not when a rule took effect.
A replaced version can only lose readers: restricting the current version restricts the older ones, and opening it up does not
open them. Deleting a file deletes every version.

## Reports for admins

Three reports read across every workspace and document, so they are for signed-in admins only (an admin API key gets 403):

- **Governance** (`/governance`): card numbers, bank accounts, national IDs and credentials found at indexing, ranked by how many
  people can read the document; what one person can open; who would gain or lose access before a permission change is made.
  Pattern-based: it does not find names or addresses, and it is not a compliance scan. Values are never stored, only counts and pages.
  Documents indexed before this version are scanned with the button on that page.
- **Knowledge health** (`/knowledge-health`): questions nobody could answer, documents that state the same thing with different figures,
  documents past a date they state, and answers whose source has since changed. A workspace gets one on a schedule
  (`HEALTH_REPORT_HOURS`, default weekly) when the organization has a webhook on `knowledge.report`; the webhook carries counts,
  never text. Every finding is a lead for a person; see `backend/benchmarks/RESULTS_HEALTH.md` for how much it misses.
- **Document grid** (`/grid`): up to 25 documents and 8 questions, one model call per cell, each counted as a query. A
  person fills in one grid at a time; it runs in the API replica that received it, so a replica that restarts leaves the
  grid marked interrupted with the cells it had. Grids are private to their maker; the last 30 per person are kept.
- **Standing questions** (`/watches`): up to 20 per person, checked hourly at the most. A check is a search; the model
  is asked only when the search finds different passages. Checks run in the housekeeping of every process (API
  replicas and workers), one process per check. `watch.changed` goes to the organization's webhooks with ids and
  counts only.
- **Tune retrieval** (Evaluation studio): tries 12 retrieval settings on an evaluation set of at least 20 questions and recommends a
  change only if it holds up on the half of the questions it was not chosen on. It applies nothing. It runs one query per question
  per setting, all counted against the daily quota.

## Image search

Off by default. `VISUAL_SEARCH=true` makes the workers store an embedding of each picture (image files, and pictures inside PDF pages) next to the text index. A question then also returns the pictures that show what it describes, the answer lists them under *Related images*, and the Search page accepts a picture to find similar ones.

- Two CLIP models (about 600 MB together) are downloaded to `/data` on first use. Indexing costs about 50 ms a picture on CPU, a question about 16 ms more.
- It applies to documents indexed after it is switched on; re-index older ones from the document page. Switching it off stops new pictures being indexed and hides the results; deleting a document or changing its permissions still reaches the pictures already stored.
- Pictures follow their document's permissions, in the same filter as text.
- A picture is shown when its score passes `VISUAL_MIN_SCORE` (default 0.28). On the benchmark that keeps 82% of true matches and shows a picture for 6% of unrelated questions; lower it to see more, raise it to see fewer (`backend/benchmarks/RESULTS_VISUAL.md`).
- Pictures are shown to the person, not given to the language model: the answer's text still comes from text sources only.

## Connectors

Admins add connectors on the Connectors page; a connector fills one workspace and is synced on demand or every N minutes.

| Source | What to enter | Signs in with |
|---|---|---|
| Website | Start address, page limit (up to 500). Follows links on the same host, reads `robots.txt` and `sitemap.xml` | nothing |
| PostgreSQL | Host, port, database, a read-only user, and named `SELECT` queries; each becomes a table document (up to 50,000 rows) | password |
| Google Drive | OAuth client ID and secret from Google Cloud, optional folder ID | Connect button |
| OneDrive, SharePoint | Application (client) ID and secret from Entra ID, tenant, optional drive, site and folder IDs | Connect button |
| Dropbox | App key and secret, optional folder path | Connect button |
| Notion | An integration secret; the pages shared with that integration | token |
| Confluence | Address ending in `.atlassian.net`, account email, API token, optional space | token |

- **Redirect address** to register with Google, Microsoft and Dropbox: `https://<your host>/api/v1/connectors/oauth/callback`. `PUBLIC_URL` must be set. Scopes asked for: Drive read-only; `Files.Read.All` or `Sites.Read.All` with `offline_access`; Dropbox's app permissions `files.metadata.read` and `files.content.read`.
- **Internal services.** A database or a self-hosted Confluence inside your network must be listed in `CONNECTOR_ALLOWED_HOSTS` as `host:port`. The list applies to every organization of the deployment, so on a shared deployment list only what every organization's admins may reach.
- **Database role.** Queries run in a read-only transaction with a 60-second limit, but functions the role may call still run with its rights. Give the connector a role that can only `SELECT` the tables it needs.
- **Credentials** are encrypted with `SECRETS_KEY` (or a key derived from `JWT_SECRET` when that is empty). Set `SECRETS_KEY` so that rotating the session secret does not make them unreadable; after losing it, enter the credentials again on the Connectors page. They are in the database backup, encrypted; restoring into a deployment with another key needs them entered again.
- **Deleting.** What disappears at the source disappears here at the next sync. A sync that cannot reach the source, or cannot read part of it, removes nothing. Losing more than half of a connector's documents at once needs the *Sync and delete* button.
- **Copy who can read each file** (the drives only) matches readers to accounts here by email. People without an account here get nothing; a file whose readers the source does not report (some shared drives) is readable by admins only.

Checked without an account: `deploy/test/connector_probe.py` sends each connector's first request to the real service with a made-up token and expects "not authorised", which shows the addresses and request shapes exist. `deploy/test/connector_oauth_check.py` runs the sign-in against Keycloak in Docker. A sync against a real Google, Microsoft, Dropbox, Notion or Confluence account has not been run.

## Webhooks

Admins add endpoints under *Integrations* (or `POST /api/v1/admin/webhooks`). Nothing needs configuring on the server. What an operator should know:

- The endpoint must be HTTPS at a public address. Deliveries leave from the API and worker containers, so those need outbound access to it; an endpoint inside your own network is refused by design.
- The signing secret is encrypted with the same key as connector credentials (`SECRET_KEY`). After a key change the old endpoints cannot be signed for: remove and add them again.
- An endpoint is switched off by itself after 20 deliveries in a row were given up, and stops collecting events while 1000 are waiting for it. Both show as its last error; an admin switches it back on in the UI.
- Every attempt writes a `webhook_delivery` log line with the endpoint id, delivery id, outcome, attempt and status code. Failures show on the endpoint in the UI with the last error.
- Deliveries are at least once. A receiver should verify the signature (`verify_webhook` in `sdk/python/rag_client.py`), reject old timestamps and act once per delivery id.
- A restore from backup brings back deliveries that were pending at backup time, so receivers can see events from before the restore again.

## Keep-alive between proxy and API

The API container keeps an idle connection for 75 s (`--timeout-keep-alive` in `backend/Dockerfile`) and Caddy drops its idle connections to the API after 30 s (`deploy/Caddyfile`). Keep that order if you change either or put another proxy in front of the API: a proxy that holds connections longer than the server will now and then send a request down one the server has just closed, and a POST fails with a 502 because it cannot be replayed.

## Scaling on one host

```
BACKEND_REPLICAS=2
WORKER_REPLICAS=3
```

- **API replicas** share rate limits and per-user slots through Redis. The proxy finds replicas by DNS every 5 seconds, sends each request to the replica with the fewest open connections, and retries on another replica when one does not answer.
- **Workers** take jobs from the `jobs` table. A job whose worker dies is taken over by another when its lease (120 s) runs out; a worker stopped cleanly hands its jobs back at once.
- **Model calls run one at a time inside a process**, so capacity for reranked search and for indexing grows with the number of containers, as long as CPU cores are free. One reranked search costs about half a second of one container's time.
- **Overload**: each API replica works on at most 8 searches and answers at a time (`MAX_BUSY_REQUESTS`). A further request waits up to 3 seconds and is then refused with 503 and `Retry-After`, instead of queueing without limit. When there is more than one organization, one organization can hold at most half of a replica's places (its users then get 429), so it cannot leave the others with 503s. A request body that does not arrive within 10 seconds is answered with 408 and never takes a place. When the database or the vector store is down the API also answers 503 at once.
- **If Redis is down**, each replica counts limits on its own until Redis answers again; nobody is refused because of it.

Measured figures are in *Capacity* below.

## Backup and restore

```bash
ENV_FILE=prod.env deploy/backup.sh                       # into backups/<date>-<time>
ENV_FILE=prod.env deploy/restore.sh backups/20261223-023000
ENV_FILE=prod.env EMAIL=... PASSWORD=... deploy/test/restore_check.sh backups/20261223-023000   # proves a backup restores, without touching the live stack
```

`restore_check.sh` restores the backup into a throwaway stack under another project name and port (`ragrestore`, 3191),
signs in with an account from the backup, compares counts, finds a document by a passage taken from the restored database,
opens its stored file, and removes the throwaway stack and its volumes (`KEEP=1` keeps it). Run it after the nightly
backup: a backup that has never been restored is a hope, not a backup.

A backup is three files that belong together, plus a marker: `db.dump` (PostgreSQL, custom format), `qdrant.tgz` (vector index), `files.tgz` (stored originals and table files) and `complete`, written last. The proxy, UI, API, workers and vector store are stopped for the copy so the three parts agree; on a small data set that is about half a minute. Store the env file with the backup: a restore needs the same `JWT_SECRET`, `POSTGRES_PASSWORD` and `STORAGE_ENCRYPTION_KEY`.

**Schedule** it from cron on the host; `BACKUP_KEEP` prunes all but the newest N finished backups in the same folder (only folders this script named and marked `complete` are ever removed):

```
30 2 * * *  cd /srv/rag && ENV_FILE=prod.env BACKUP_KEEP=14 deploy/backup.sh >> /var/log/rag-backup.log 2>&1
```

Only one backup or restore runs at a time per stack: both scripts take a lock (a directory `.rag-stack-<project>.lock` in the project folder) before they stop anything, and a second one started meanwhile exits at once without touching the services. If a host crash leaves the lock behind, the message names the directory to remove.

Copy the folder off the host afterwards; a backup on the same disk does not survive losing the disk. Set `BACKUP_COPY_CMD` to a command or script of yours (it is called with the backup folder as its last argument, for example a two-line script around `rclone copy` or `aws s3 sync`); if it fails, the backup run fails and says so. Nothing in this repository alerts when a nightly backup is missing: watch the cron log or add that to your own monitoring.

**Restore** checks that the three files are present and readable before it replaces anything, and restores the database into an empty one. A backup does not know what was revoked after it was taken, so by default a restore:

- ends every session (everyone signs in again), including sessions that were issued or revoked after the backup;
- revokes every API key (issue new ones). `KEEP_API_KEYS=1` keeps them, for a move to a new host where nothing was revoked since.

If either revocation fails, the script stops with the stack down and says what to do, instead of starting a stack in which old access still works.

What a restore cannot undo, because it puts the older state back: a password changed after the backup has its older value again; a user who was deactivated, deleted or demoted is back with the older role; document permissions that were tightened are loose again; documents and conversations deleted after the backup exist again. Review *Administration* and the affected documents afterwards.

Backup files are written readable by their owner only. The database dump contains password and key hashes, and whoever has both a backup and `JWT_SECRET` can sign a session for any user in it: keep the two apart from people who should not have that.

**Recovery objectives**, from `deploy/test/backup_drill.sh` (it takes three backups, loses a document, restores twice, and checks all of the above):

- Recovery point: the time of the last backup. Everything after it is lost; there is no continuous archiving.
- Recovery time: 29 s from starting `restore.sh` to a healthy stack, measured on a data set of a few documents (a 1 MB backup). It grows with data size; measure it on your own data before relying on it.

If only the vector index is lost, it can be rebuilt without a backup: start with an empty `qdrant-data` volume and use *Re-index* on each document; the text and files are in PostgreSQL and `backend-data`.

Deleting a document removes its file, chunks, vectors, table files and its quoted passages in conversations immediately, but backups taken earlier still contain it until they are rotated out.

## Monitoring

```bash
docker compose --env-file prod.env --profile monitoring up -d
```

| Service | Address (localhost only) | Use |
|---|---|---|
| Grafana | `127.0.0.1:3200` | Dashboard *Knowledge platform overview*: traffic, errors, latency by stage, model provider, job queue, dependencies |
| Prometheus | `127.0.0.1:9390` | Metrics and alert rules (`deploy/monitoring/alerts.yml`) |
| Alertmanager | `127.0.0.1:9393` | Receives alerts. **It notifies nobody until you add a receiver** in `deploy/monitoring/alertmanager.yml`. `sh deploy/test/alert_delivery.sh` shows the last hop working: it starts Alertmanager with the shipped routing plus a webhook receiver, posts an alert and waits for it to arrive |
| Jaeger | `127.0.0.1:16686` | Traces, when `OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318` |

These have no authentication of their own beyond Grafana's password, which is why they listen on localhost only: reach them through an SSH tunnel or put your own authenticated proxy in front. Jaeger here keeps traces in memory; it is for looking at recent requests, not an archive.

- **Metrics**: `/metrics` on each API replica and port 9100 on each worker, inside the compose network only; the proxy does not route them.
- **Alerts** (eight, each with a section in `docs/runbooks.md`): API down, error rate, dependency down, model provider failing, job queue stuck, jobs failing, search slow, shared limits unavailable.
- **Health**: `GET /health` returns 200 when the database and the vector store answer and 503 otherwise, with each part marked. `llm` and `redis` are reported but do not change the status code, because search works without the model and limits fall back without Redis.
- **Logs**: one JSON object per line on stdout (`docker compose logs backend worker`) with the process, request id (`X-Request-ID` in the response) and trace id.
- **Per-question traces** (what was retrieved, cited, how long each stage took, tokens, errors) are stored in the database and shown under *Traces* and *Analytics*. A failed request shows the user a short reference; an admin finds the full error under that reference.
- **Jobs** that fail are retried up to `INGEST_MAX_ATTEMPTS` times, then marked failed with the reason on the document.

## Capacity

Measured on one laptop (20 logical cores, 32 GB; Docker Desktop with 15 GB), everything on the same machine including the load generator and the model server, 5,113 documents (17,500 chunks) indexed, PostgreSQL + Qdrant server + Redis, `MODEL_THREADS=4`. The load generator is open loop (`backend/benchmarks/loadtest.py`): requests are sent on schedule whether or not earlier ones have returned, and latency counts from when a request was due, so queueing shows up in the figures. Each step ran 30 to 40 seconds: these are short runs on a shared machine, good for the shape and the order of magnitude, not a sizing guarantee.

**Search without reranking** (hybrid dense + BM25), 2 API replicas:

| Offered per second | Served per second | p50 | p95 | p99 | Refused (503) |
|---|---|---|---|---|---|
| 20 | 20.0 | 80 ms | 108 ms | 133 ms | 0 |
| 40 | 40.0 | 62 ms | 107 ms | 133 ms | 0 |
| 80 | 75.8 | 204 ms | 1.9 s | 3.0 s | 2% |
| 120 | 62 | 2.0 s | 8.4 s | 12.9 s | overloaded: the load generator itself could not keep up |

**Search with the default configuration** (hybrid + cross-encoder reranking of 30 candidates):

| API replicas | Offered per second | Served per second | p50 | p95 | Refused (503) |
|---|---|---|---|---|---|
| 2 | 2 | 2.0 | 527 ms | 642 ms | 0 |
| 2 | 3 | 3.0 | 618 ms | 865 ms | 0 |
| 2 | 4 | 3.5 | 3.0 s | 6.2 s | 1 of 160 |
| 2 | 8 | 3.5 | 5.1 s | 8.7 s | 48% |
| 4 | 3 | 3.0 | 647 ms | 757 ms | 0 |
| 4 | 4 | 3.9 | 1.9 s | 2.8 s | 0 |
| 4 | 8 | 4.3 | 7.8 s | 11.6 s | 35% |

Reading: reranking is what a search costs. Without it two replicas serve 40 searches a second at about 100 ms; with it they serve 3 a second, and doubling the replicas added only about 20% on this machine because the CPU was already the limit. Past capacity the excess is refused with 503 while the accepted requests slow down to several seconds; nothing fails with 500 and latency does not grow without bound.

**Sustained runs and failures** (2026-12-26, same laptop and data, 2 API replicas and 2 workers):

| Run | Sent | Answered | p50 | p95 | p99 | Refused or failed |
|---|---|---|---|---|---|---|
| 5 minutes at 20 a second, no reranking | 6,000 | 6,000 | 64 ms | 114 ms | 176 ms | 0 |
| 10 minutes at 2 a second, reranked; one replica's process killed at 200 s and restarted by Docker | 1,200 | 1,200 | 563 ms | 764 ms | 950 ms | 0 (slowest 2.2 s) |
| 10 minutes at 2 a second, reranked; one replica stopped at 200 s and left down | 1,200 | 1,089 | 4.2 s | 8.5 s | 11.0 s | 107 refused with 503, 4 failed with 502 |

Reading: a crashed replica is back and healthy within 45 seconds (`restart: unless-stopped`) and nobody notices at this load. A replica that stays down halves the capacity for reranked search, and one replica serves about 1.8 a second, so plan replicas for the load you need to carry with one of them missing. The four 502s are requests that were inside the stopped replica. Memory at rest after the runs: about 0.5 GB per API replica, 0.15 to 0.4 GB per worker. Ten minutes is the longest run so far.

**Answers** (retrieval, reranking and generation by `qwen3:8b` on the same machine's GPU), one question every 5 seconds for a minute: 12 of 12 answered, p50 2.8 s, slowest 13.8 s (the first, which loaded the model). Answer throughput is set by the model server, not by this stack, and was not pushed further.

**Indexing** (SciFact abstracts, 3.5 chunks each; queue filled first, then workers started):

| Worker containers | Documents per second | CPU per worker |
|---|---|---|
| 1 | 8.6 | about 4 cores |
| 3 | 20.1 | about 4 cores |
| 5 | 17.6 (a 68-second run that includes the workers' start-up) | about 3.5 cores |

No job failed in any run (3,700 documents). Memory: 400 to 520 MB per API or worker container, 130 MB PostgreSQL, 155 MB Qdrant, 4 MB Redis.

**What the tuning in this stack changed**, same test before and after (2,413 documents): before, each model call used one thread per core, the database pool was smaller than the request threads, and nothing bounded the work in progress. Search without reranking at 40 per second went from 53% answered with p95 61 s and HTTP 500s to 100% answered with p95 103 ms; default search at 1 per second from p50 11.6 s to p50 0.5 s; indexing with three workers from 3.0 to 20.1 documents per second.

**Failures injected under a steady 8 searches per second** (2 replicas, 20-second windows):

| Failure | Effect on requests |
|---|---|
| One of two API replicas killed | None failed. One request took 3.3 s (retried on the other replica) |
| Redis stopped | None failed. The slowest 1% waited about 4 s once, then limits were counted per replica |
| Vector store stopped | 158 of 160 refused with 503 within milliseconds; normal again within seconds of its restart, without restarting the API |
| Database stopped | 157 of 160 refused with 503, one timed out; normal again after its restart (4 more 503s in the first seconds) |
| A worker killed while indexing | Its job was finished by the other worker on the second attempt (`deploy/test/worker_failover.sh`) |

## Checks that need your accounts

Everything below was built and tested against local stand-ins (Keycloak, a fake drive, the services' real addresses with a made-up token). Proving it against the real services needs accounts only you can create. None of them needs a public address: Google, Microsoft, Okta and Dropbox all accept `http://localhost` as a redirect address, so the running stack on `http://localhost:3100` is enough. Set `PUBLIC_URL=http://localhost:3100` in the env file and restart first.

| To prove | You create | You enter it | Then |
|---|---|---|---|
| Sign-in with Entra ID | An app registration (Web), redirect `http://localhost:3100/api/v1/auth/sso/callback`, a client secret, optional `groups` claim | Identity page, Add provider: issuer `https://login.microsoftonline.com/<tenant id>/v2.0`, client ID, secret | Sign out, use the provider's button on the sign-in page |
| Sign-in with Google | An OAuth client (Web application) in Google Cloud with the same redirect form | Identity page: issuer `https://accounts.google.com` | Same |
| Sign-in with Okta | An OIDC web app integration (a free developer organization is enough), a `groups` claim | Identity page: issuer `https://<org>.okta.com` | Same |
| SCIM from a directory | Provisioning on the Entra ID or Okta app: tenant URL and bearer token from the Identity page. The directory must reach the stack, so this one needs a public address or a tunnel | the directory's own console | Assign one person, then unassign them |
| Google Drive, OneDrive, SharePoint, Dropbox | An OAuth app at each, redirect `http://localhost:3100/api/v1/connectors/oauth/callback`, the scopes listed under Connectors | Connectors page, then the Connect button | Sync; change a file's sharing at the source; sync again |
| Notion, Confluence | An integration secret; an API token | Connectors page | Sync |
| Alerts reaching a person | A Slack incoming webhook or an SMTP account | `deploy/monitoring/alertmanager.yml` receiver | `deploy/test/alert_delivery.sh` |
| A public certificate | A domain whose DNS points at the host, ports 80 and 443 open | `SITE_ADDRESS=` in the env file (see TLS) | `deploy/test/tls_check.sh` against it |

The Identity page shows the exact redirect address to register for each provider once it is saved. Secrets are typed into the pages by you; they are stored encrypted and never shown again.

Afterwards one command reports what the real accounts proved, from the deployment's own audit log and connector records (it changes nothing):

```bash
RAG_API_KEY=<an admin key from the Integrations page> backend/.venv/Scripts/python deploy/test/live_account_check.py --base http://localhost:3100 --expect entra google okta gdrive
```

## Limits

- Organization quotas (documents, storage, questions per day) are soft under concurrency: simultaneous requests at the limit can exceed it by a few.
- Request bodies are limited to 2 MB (the upload route: `MAX_UPLOAD_MB`, default 50). The proxy enforces the same for bodies sent without a length; raise `MAX_UPLOAD_BODY` (default `60MB`) together with `MAX_UPLOAD_MB`.
- One account can have four answers streaming and two URL imports running at a time; further ones get HTTP 429.
- Sign-in is limited to 10 attempts a minute per address and account and 60 per address.
- OCR stops after 300 pages or images of one document; the rest of a larger scan is indexed without text and the document shows a warning.
- Finished jobs are kept in the `jobs` table as history; nothing prunes them.
- A job that runs for more than two hours (`JOB_MAX_SECONDS`) is treated as hung: its lease is left to run out and another worker starts it again.
- Job leases are compared with each worker's own clock. On one host that is one clock; across hosts the clocks would have to agree to well within the lease (120 s).
- An answer's claim check reads at most 40 claims; the rest of a longer answer gets the word check only.
- Speakers are numbered within one recording and the count runs high; a video gives at most `VIDEO_FRAMES` pictures.
- The MCP endpoint answers one message a request (no batches) and does not stream; an `ask` holds the request until the answer is complete.
- Redis has no password; it is reachable only from the API and worker containers and holds only counters.

## Verified, and not

Each line names the script that checks it; all were run on Docker Desktop for Windows on one laptop, and the first and third lines also run in CI on GitHub's Ubuntu machines (results in `PROGRESS.md`).

| What | How |
|---|---|
| Build and start from empty volumes, health checks, migrations, cited answer | `deploy/test/smoke.sh`, `deploy/test/linux_host_check.sh` |
| A clean Linux Docker engine, a crashed API container, a host reboot | `deploy/test/linux_host_check.sh` |
| A worker cut off the network and killed while indexing (what a power loss looks like to the database) | `deploy/test/worker_failover.sh`: another worker finished the job 157 s after the kill. It depends on the TCP settings the application asks for on its PostgreSQL connections (keepalive: 30 s idle, 3 probes 10 s apart; `tcp_user_timeout` 60 s); a connection pooler in between must pass the `options` start-up parameter or set the same on its own server connections |
| TLS by ACME, redirect, headers, protocol versions, cookie flags | `deploy/test/tls_check.sh` |
| Client address behind one proxy and behind two | `deploy/test/proxy_check.sh` |
| Backup, pruning, damaged backup refused, restore, sessions and keys revoked, a second run refused while one is running | `deploy/test/backup_drill.sh` |
| That a given backup of the live stack restores and answers, without touching the live stack | `deploy/test/restore_check.sh` (2 January 2027: the stack's 86 MB backup, 5,115 documents, 22,628 passages, 382 accounts; answering 34 s after the restore began) |
| Restore of a real data set | The stack's own backup (76 MB: 5,113 documents, 22,621 chunks, 314 accounts) restored into an empty stack under another project name: healthy 34 s after the restore began, row counts equal, sign-in and search over the restored index work, `smoke.sh` passes on it |
| Keyboard use: skip link, a title per page, every control on 14 pages reachable with Tab and visibly focused, an answer announced to screen readers | `e2e/keyboard.spec.ts` (automated; no person has used it with a screen reader) |
| An MCP client end to end | The official `mcp` Python client 2.4.1 against the dev API: handshake, tool list, `search`, `ask`, a closed workspace refused. By hand, not in CI; `tests/test_mcp.py` covers the protocol and permissions |
| A real recording with several speakers, and a narrated slide video | Uploaded to the dev app by hand: speaker labels in the transcript, three slides read, an answer cited to the slide's time. Not run in the Docker image |
| Webhook delivery over the real internet, and refusal of wrong-host, expired and self-signed certificates and of redirects | `tests/test_webhooks.py` with `INTERNET_CHECKS=1` |
| Monitoring containers recreated from the current files: both scrape targets up, 10 rules loaded, Grafana dashboard and data sources, traces in Jaeger | by hand, 2026-12-26 |
| Load, overload and failures under load | `backend/benchmarks/loadtest.py` (figures above) |
| Single sign-on against Keycloak 26: sign-in, repeat sign-in, unverified email refused | `deploy/test/sso_check.py` |
| SAML 2.0 and an organization's own OpenID Connect provider against Keycloak 26: group roles, a copied answer and an altered answer refused | `deploy/test/identity_check.py` |
| Discovery documents and signing keys of Google and of a Microsoft Entra ID tenant accepted by the app's rules | `deploy/test/oidc_discovery_check.py` |
| SCIM 2.0 protocol behaviour (third-party `scim2-tester`: no errors, no deviations) | `tests/test_identity.py` |
| Connector sign-in (authorization code, PKCE, refresh token) against Keycloak 26 | `deploy/test/connector_oauth_check.py` |
| The cloud connectors' addresses and request shapes, against the real services without an account | `deploy/test/connector_probe.py` |
| Alerting | A stopped vector store raised `DependencyDown` in Alertmanager after 159 s and cleared after restart. Delivery to a receiver: an alert posted to Alertmanager (shipped routing plus a webhook receiver) arrived after 9 s (`deploy/test/alert_delivery.sh`). No pager, chat or mail receiver was configured or tried |

Not verified: certificate issuance by a public authority for a real host name; a long-lived server of your own (the stack was deployed on GitHub's Ubuntu machines by CI and on a clean Linux engine on a laptop); more than one host; load for longer than a few minutes or from real users; delivery of alerts to a person; a restore of a large data set.
