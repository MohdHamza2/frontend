# Progress

State on 2026-12-22. Branch `fix/security-review`, on top of the merged baseline `RAG-PDF` (`1248ee3`). Everything below was run on one Windows 11 laptop (20 logical cores, 32 GB RAM, Docker Desktop); nothing has run on a Linux host, behind real TLS, or under sustained load.

## Phase status

| Phase | Status | What that means |
|---|---|---|
| 1. Security review findings | Done | The seven findings are fixed, each with a regression test. Two further review passes by a separate reviewer found more; those are fixed too (list below) |
| 2. Security and production hardening | Done, with the limits listed below | Authorization and quota on every route were re-read by the second reviewer (55 routes); deletion, retries, idempotency and concurrent ingestion are tested |
| 3. Database and infrastructure | Done on one machine | PostgreSQL, a Qdrant server, the compose stack, health checks, restart persistence, backup and restore were run. Redis and Celery are not built |
| 4. RAG quality | Measured | Table retrieval fixed and measured. A real dataset (SciFact) was benchmarked. A second reranker was tried and not adopted. No retrieval feature was added without a measurement |
| 5. Agentic and enterprise | Verified, not extended | Agent, research, compare and graph paths are tested for permissions and prompt injection. No new connectors, SDK or SSO |
| 6. Performance, testing, UX | Done, with the limits listed below | 108 backend tests, 9 browser tests, document list paging, fewer database round trips per search, faster indexing |

## Verification actually performed

| Check | Result |
|---|---|
| Backend tests, SQLite + embedded Qdrant | 108 passed (151 s). Real parsing, embeddings, reranker and vector store; only the language model is stubbed |
| Backend tests, PostgreSQL 16 + Qdrant 1.21 server | 108 passed (179 s) |
| Do the new tests test anything | With the fixes removed, 15 of the 16 tests of the last review fail (the 16th is an address Python already rejects). A similar check on the first audit's tests also showed them failing without their fixes |
| Frontend | `tsc --noEmit`, `eslint` and `next build` clean (15 routes) |
| Browser tests (Playwright, Edge) against the Docker stack | 9 passed: sign-in, redirect, upload, cited answer, refusal, search stages, user creation, viewer boundaries, password change, clean-up |
| Docker stack from empty volumes | Ordered start (database and vector store healthy before the API, API before the UI), first sign-up, second organization refused, 12 sample files indexed on PostgreSQL. Done before the last review's fixes |
| Docker stack rebuilt in place with the final code | Healthy, migration `e17a4c2b9f10` applied, data intact, 9 browser tests pass |
| Failure and recovery | Stopping `qdrant` or `db` turns `/health` to 503 and back to 200 after start, without restarting the API. Data survives `up --build` and a full restart |
| Backup and restore (final scripts) | Backup, change the live data, a cut-off backup is refused before anything is touched, real restore brings back all 12 documents and 28 chunks, and the table question is answered with its citation |
| Proxy | A caller-supplied `X-Forwarded-For` is not recorded. A 3 MB body is refused with 413 both with and without a `Content-Length` |
| Existing local database | Migrated in place at startup (7 users, 72 documents kept) |
| Large and concurrent input | A 2,500-paragraph document (1,411 chunks) is indexed and searchable; 8 concurrent uploads all index and identical ones collapse; a failing job is retried, then reported, and recovers on re-index |
| 5,183 documents (SciFact) | Indexed on PostgreSQL + Qdrant server with four workers; latency figures below |
| Image captions (`VISION_MODEL=gemma3:27b`) | One image: correct caption in 98 s including model load. Verified to work, too slow on this machine to use at volume |

## Security findings and what was done

**The seven findings of the review** (commit `aa9c9e3`)

1. URL imports kept `visibility: org` whatever was asked. The chosen department or private setting is now applied.
2. URL fetching could be redirected to internal addresses (SSRF, DNS rebinding). The host is resolved once, every address must be public, the connection goes to that address, and each redirect is checked the same way.
3. Search Explorer did not use the daily query quota. It does now.
4. The agent's SQL and table tools ignored the documents selected for a question. They are limited to them.
5. A conversation could be continued from another workspace. A session is bound to its workspace.
6. Any editor could re-index any document. Re-indexing, deleting, changing permissions, building a graph and uploading a new version need the uploader or an admin.
7. Related paths were re-checked: traces, feedback, conversations, evaluation rows and explorer stages are scoped to what the caller may read.

**First wider audit** (commit `b8d645d`): sign-up closes after the first organization; signing out and changing a password end sessions on the server; per-question evaluation rows are private to whoever ran them; limits on hostile files (unpacked size, image pixels, sheet size); a job that keeps failing is given up; deleting a document also removes its quotes from conversations and deleting a workspace its conversations and traces; quarantined text cannot come back through a parent passage; document text cannot close the prompt markup; the SQL tool has a function allowlist, a value size limit and a 5 second deadline; errors show a reference instead of internals.

**Second, independent review of the whole branch** (commit `35e8498`). It found no way to read another organization's or another user's restricted content. It did find:

| Severity | Finding | Fix |
|---|---|---|
| High | Anonymous callers could make the API buffer large bodies, fill the rate limiter with keys, and make every `/health` call reach the model provider | Bodies are refused by size before authentication (in the API and in the proxy), uploads without a credential are refused before the file is read, sign-in is also limited per address, `/health` asks the model provider at most every 15 s |
| Medium | One account could occupy every worker thread (slow URL downloads, many answer streams) | 30 s total per download, two downloads and four answer streams per user |
| Medium | Re-indexing a huge file with semantic chunking held the lock every query needs | Embedding in 2,000-sentence windows, lock per batch, OCR capped at 300 runs per document, pictures inside slides size-checked |
| Medium | Evaluation runs did not use the query quota | Every question is recorded as a query and a run needs room for all of them; graph builds are rate limited; runs cut off by a restart are marked failed |
| Medium | API keys survived a password change or reset | Both revoke the user's keys |
| Low | Evaluation datasets could be changed, deleted, read and run by any editor | They belong to their author or an admin |
| Low | A heading or file name written as an instruction reached the model as metadata | Such headings are dropped, such file names refused, such SQL output withheld |
| Low | NAT64, 6to4 and Teredo addresses passed the URL check | Refused |
| Low | Sign-out with a junk `Authorization` header left the cookie session alive; tokens without an id could not be revoked | Both closed |
| Low | Indexing errors showed exception text to the uploader | Only "bad file" messages are shown |
| Low | `restore.sh` deleted live data before checking the backup; an older dump into a newer schema left extra tables | Checks first; restores into an empty database |

Reported and left as documented limits: a same-named upload tells an editor that a file of that name exists in their workspace even if they cannot read it; a long answer stream or evaluation run keeps running after its user is deactivated; first-run takeover if the stack is exposed before anyone signs up (use `BOOTSTRAP_ADMIN_EMAIL`); a restore brings revoked keys back.

Not covered by an automated test: the 30 s download deadline, withholding of SQL output, and blanking of agent tool output on document deletion (small changes, read but not exercised).

## Benchmarks

Full tables: `backend/benchmarks/RESULTS.md` (bundled corpus) and `backend/benchmarks/RESULTS_SCIFACT.md`.

**Bundled corpus** (12 documents in 9 formats, 28 chunks, 32 questions of which 6 unanswerable), final code:

| Configuration | Recall@5 | MRR | nDCG@5 | Refuses correctly (retrieval only) | p50 |
|---|---|---|---|---|---|
| Dense only | 1.000 | 0.962 | 0.928 | 0.812 | 12 ms |
| Sparse (BM25) only | 1.000 | 0.971 | 0.952 | 0.844 | 6 ms |
| Hybrid RRF | 1.000 | 0.942 | 0.921 | 0.812 | 8 ms |
| Hybrid + rerank | 1.000 | 1.000 | 0.973 | 0.812 | 945 ms |
| Default (adds dynamic top-K) | 1.000 | 1.000 | 0.997 | 0.906 | 999 ms |

End to end with `qwen3:8b` (the same model judges, so read the judged figures with that in mind): citation correctness 1.000, faithfulness 0.985, correctness 0.942, all 6 unanswerable questions refused, no answerable question refused.

Table retrieval, the weak spot of the previous round: a table is now also offered to the reranker as its best-matching rows. Table recall@5 went from 0.750 to 1.000 and the default configuration's MRR from 0.962 to 1.000 (before/after on fresh instances). The corpus is tiny, so this shows the defect is gone, not how the system ranks in general.

**SciFact (BEIR)**: 5,183 scientific abstracts, 18,069 chunks, 300 questions, PostgreSQL + Qdrant server:

| Configuration | Recall@1 | Recall@5 | MRR | nDCG@5 | p50 |
|---|---|---|---|---|---|
| Dense only | 0.581 | 0.777 | 0.679 | 0.701 | 353 ms |
| Sparse (BM25) only | 0.526 | 0.716 | 0.616 | 0.641 | 369 ms |
| Hybrid RRF | 0.582 | 0.772 | 0.680 | 0.700 | 329 ms |
| Hybrid + rerank (default reranker) | 0.537 | 0.791 | 0.654 | 0.689 | 1188 ms |
| Hybrid + rerank (`jina-reranker-v1-turbo-en`) | 0.582 | 0.779 | 0.686 | 0.705 | 1325 ms |
| Default (rerank + dynamic top-K) | 0.537 | 0.768 | 0.647 | 0.677 | 1391 ms |

What this says: on this dataset hybrid search is as good as dense alone, and neither reranker clearly beats hybrid search without reranking while costing about a second per question. The second reranker was tried because of that and was not adopted: it is no better than no reranking here, and the refusal threshold is calibrated on the current model's scores. Reranking stays on by default because it helps on tables and keyword questions and drives refusals; for a corpus like SciFact it should be switched off per workspace.

**Latency at 5,183 documents** (after the fixes): paged document list 0.16 s (the full list is 0.6 s and 3 MB, which is what the page used to load), name search 12 ms, dashboard 0.1 to 0.2 s, hybrid search 0.4 to 0.5 s, default reranked search 1.1 to 1.4 s. A search makes 4 database round trips instead of about 13.

**Indexing throughput**: 1.9 documents per second for SciFact with four workers while other jobs were using the CPU, so the real figure is higher. Single-threaded on PostgreSQL a small document takes about 0.53 s (0.63 s before progress commits were throttled).

Concurrent-query throughput was not measured.

## Known limitations

**Not built**

- Docling parsing. PDF tables are extracted as text lines, not cells (DOCX, PPTX, XLSX, CSV, HTML and Markdown tables are structured).
- Ragas. The metric families are implemented directly.
- OpenTelemetry export. Spans are stored per request and shown in the UI.
- Celery, Redis, object storage. Indexing runs in a thread pool inside the API process; files are on local disk. Rate limits and concurrency slots are per process, so one API replica only.
- SSO, third-party connectors, an SDK, workspace-level membership (every member of an organization sees every workspace; document permissions do the fine-grained control).
- SPLADE. Sparse retrieval is BM25.

**Built, with known limits**

- Quotas are soft under concurrency: simultaneous requests at the limit can exceed it by a few.
- Indexing workers are shared by all organizations: one organization uploading many large files delays the others.
- The document list checks permissions in Python, so it reads every row of the workspace; fine at 5,000 documents, needs moving into SQL well before 100,000.
- Analytics aggregates in Python and will need SQL roll-ups past roughly 100,000 traces.
- GraphRAG works and is permission-tested, but is not benchmarked. Extraction is capped at 80 chunks per document.
- Citation verification is lexical: it catches wrong numbers and unrelated citations, not subtle paraphrase errors.
- Chunk text and table files are not encrypted at rest even when file encryption is on. Use disk encryption.
- Answers stay in conversation history until the conversation is deleted or the retention period passes.

**Not verified**

- TLS certificate issuance, a Linux host, more than one machine, sustained load, a load balancer in front of the proxy.
- Per-address limits with distinct real addresses (Docker Desktop shows every client as its gateway).
- Vision captions beyond one image.

## Deployment readiness

Ready for a controlled pilot on one machine with a known group of users: the compose stack runs PostgreSQL, a Qdrant server and a proxy, starts from documented steps, survives restarts, and can be backed up and restored. Before wider use: put it on a Linux host with a real host name so TLS can be checked, set `BOOTSTRAP_ADMIN_EMAIL` for the first start, load-test with the expected number of concurrent users, and decide whether the per-process limits (one API replica) are acceptable.

Setup, configuration, backup and monitoring: `DEPLOYMENT.md`. Design and security model: `ARCHITECTURE.md`.
