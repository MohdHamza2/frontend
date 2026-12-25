# Runbooks

One entry per alert in `deploy/monitoring/alerts.yml`. Commands assume the compose stack and `ENV=--env-file prod.env`.
Every log line is JSON with `proc` (api or worker), a request id (`rid`) on request lines and a `trace_id` when tracing is on.

## ApiDown
**Means:** no API replica answers Prometheus. Users see errors from the proxy.
**First check:** `docker compose $ENV ps backend` and `docker compose $ENV logs --tail 50 backend`. A replica that cannot reach the
database or the vector store at start waits for them (`depends_on`), so look at `db` and `qdrant` next.
**Then:** `docker compose $ENV up -d backend`. If it exits at once, the log names the cause (a failed migration stops the start).

## ApiErrorRate
**Means:** more than 2% of requests end in a 5xx.
**First check:** Grafana, "Requests per second, by status" and "Slowest routes", to see whether it is one route.
`docker compose $ENV logs backend | grep '"status": 5'` gives request ids; the traceback is logged under the same `rid`.
**Then:** a 503 on every route is a dependency (see DependencyDown). A 500 on one route is a defect: keep the log lines.
A 503 only on searches and answers, with `requests_refused_busy_total` rising, is overload: the replicas are at their limit of work in progress and are turning the excess away. Check for one caller sending far more than usual (the `request` log lines carry the route; *Traces* in the UI shows who). If the load is real, add API replicas (`BACKEND_REPLICAS`) while CPU cores are free, or switch reranking off for the workspace, which makes a search about six times cheaper.

## DependencyDown
**Means:** the database or the vector store does not answer. `/health` returns 503 and the API cannot serve.
**First check:** `docker compose $ENV ps db qdrant`, then the logs of the one that is down. Disk full is the usual cause:
`docker system df` and `df -h`.
**Then:** `docker compose $ENV up -d db qdrant`. The API recovers by itself; no restart needed. If the data is damaged,
restore the last backup (`DEPLOYMENT.md`, Backup and restore).

## ModelProviderFailing
**Means:** calls to the model endpoint fail or it is unreachable. Search still works; questions get an error instead of an answer.
**First check:** from the API container, `python -c "import httpx,os;print(httpx.get(os.environ['LLM_BASE_URL']+'/models').status_code)"`.
**Then:** restart or fix the provider (Ollama: `ollama ps`, is the model loaded and does it fit in memory?). For a hosted
provider check the key and its quota. Nothing in this stack needs restarting afterwards.

## JobQueueStuck
**Means:** a document has waited more than 10 minutes. Uploads are accepted but not searchable.
**First check:** `docker compose $ENV ps worker` (is any worker healthy?) and Grafana "Jobs waiting and running".
Running at the limit with a growing queue means more work than workers; nothing running means the workers are down.
**Then:** `docker compose $ENV up -d --scale worker=N` adds workers. A job whose worker died is taken over by another
after its lease (2 minutes) without any action.

## JobsFailing
**Means:** more than five jobs failed in 30 minutes. One bad file fails alone; many at once is a dependency.
**First check:** `docker compose $ENV logs worker | grep "failed (attempt"`. The Knowledge page shows the message per document.
**Then:** "bad file" messages need nothing. Anything else: fix the cause, then re-index the failed documents from the Knowledge page.

## WebhookDeliveriesFailing
**Means:** deliveries used up their retries: an integration's endpoint is down, slow, or rejecting the signature. The platform itself is working.
**First check:** `docker compose $ENV logs backend worker | grep webhook_delivery | grep failed` gives the endpoint ids; *Integrations → Webhooks* shows each endpoint's last error.
**Then:** tell the endpoint's owner. Deliveries can be sent again from the same page once it answers; an endpoint switched off after 20 failures in a row is switched on there too.

## ConnectorSyncsFailing
**Means:** several syncs of the same kind of source failed within an hour: an expired or revoked sign-in, a provider outage, or a source that moved.
**First check:** the *Connectors* page shows each connector's error. `docker compose $ENV logs worker | grep "connector .* failed"`.
**Then:** "sign in again" errors need the connector's owner to reconnect. Documents already indexed stay searchable while syncs fail; nothing is deleted by a failed sync.

## SearchSlow
**Means:** 95% of retrieval stages take more than 5 seconds.
**First check:** Grafana "Stage latency p95": `rerank` slow means the CPU is saturated (reranking is CPU bound);
`search` slow points at the vector store (`docker stats`).
**Then:** add API replicas (`--scale backend=N`) on a host with free cores, or switch reranking off for workspaces that do
not need it (`PROGRESS.md`, Benchmarks, says when that costs nothing).

## SharedLimitsUnavailable
**Means:** Redis is down. Nothing fails: each API replica counts rate limits on its own, so the effective limit is
multiplied by the number of replicas.
**First check:** `docker compose $ENV ps redis`.
**Then:** `docker compose $ENV up -d redis`. The replicas go back to shared counters within 15 seconds.
