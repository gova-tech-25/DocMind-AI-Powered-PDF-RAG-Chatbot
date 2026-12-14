# Anonymous runtime configuration

The backend uses the Pydantic `Settings` model in `backend/app/config.py`. For direct development, run from `backend/` with values in `backend/.env` or the process environment. Compose expands the repository-root environment and explicitly selects the variables it sends to the backend. The supported deployment has backend and frontend services.

Set `SECRET_KEY` to a unique value of at least 32 characters. It signs anonymous CSRF tokens. Keep it outside source control. Configuration errors hide input values. Settings for retired JWT, WebSocket ticket, MongoDB and Redis features, including `ALGORITHM`, token expiry variables, `WS_*`, `MONGODB_URI`, `MONGODB_DB` and `REDIS_URL`, are ignored as extra settings. They cannot register routes or connect a service. `APP_NAME` and `RETRIEVAL_K` are also retired.

## Local profiles

The default exposes liveness, readiness and explicit anonymous session APIs. Session mutations require an exact allowed Origin and existing cookies require the existing CSRF flow. Session inactivity defaults to one hour. PDF upload, indexing, conversations, querying and generation are opt-in. Resource routes remain disabled by default while the public-release and deployment verification gates remain open.

For full retrieval-only development on a private Linux backend, enable `ANONYMOUS_PDF_ENABLED`, `ANONYMOUS_INDEX_ENABLED`, `ANONYMOUS_CONVERSATIONS_ENABLED`, and `ANONYMOUS_QUERY_ENABLED`. Configure the exact browser origin in `ANONYMOUS_SESSION_ALLOWED_ORIGINS`. Leave `ANONYMOUS_GENERATION_ENABLED=false`. Indexing and conversations each require PDFs. Querying requires both conversations and indexing. Generation requires querying and an explicitly configured trusted local provider factory. The default query mode is retrieval and requires selected indexed documents. Cloud credentials are optional.

For direct loopback HTTP, use an exact loopback Origin, explicitly enable `ANONYMOUS_SESSION_ALLOW_INSECURE_LOCAL`, and use Uvicorn with `--host 127.0.0.1 --no-proxy-headers`. The standard HTTP Compose ingress serves the transition and health endpoints. Forwarding through a container bridge does not make a request a direct loopback peer. Use the trusted HTTPS profile for browser session and resource workflows. For trusted local HTTPS, supply `DOCMIND_TLS_CERT` and `DOCMIND_TLS_KEY`, choose the exact HTTPS Origin and use both `docker-compose.yml` and `docker-compose.tls.yml`. The overlay disables the HTTP exception and trusts the exact private nginx address. Keep `DOCMIND_NGINX_IP` inside `DOCMIND_INGRESS_SUBNET`. Use a locally trusted certificate matching the hostname. Neither profile authorizes a public deployment.

The frontend remains the account-retirement transition shell. Local tools can use the enabled anonymous API directly. The frontend API base defaults to same-origin `/api/v1`. `VITE_API_URL` remains an optional build-time override for compatible clients.

## PDF extraction limits

Anonymous indexing gives one Linux worker the already-open, private PDF descriptor. The worker uses pypdf to extract selectable text and preserve original page numbers. It returns bounded JSON over an anonymous memory-backed file. The supervisor reaps the worker before releasing the document claim. Session authorization and the SQLite write fence still control whether indexing can publish READY.

| Key | Default | What it bounds |
| --- | --- | --- |
| `MAX_FILE_SIZE_MB` | 50 MiB | Input file size. The worker checks the descriptor again before parsing. Upload request limits also apply independently. |
| `PDF_PARSER_TIMEOUT_SECONDS` | 15 seconds | Wall-clock processing deadline, including worker launch. |
| `PDF_PARSER_CPU_SECONDS` | 10 seconds | Linux CPU soft limit. The hard limit is one second later. |
| `PDF_PARSER_MEMORY_MIB` | 384 MiB | Linux virtual address space per worker. |
| `PDF_PARSER_MAX_OUTPUT_BYTES` | 16 MiB | Serialized output. Linux also enforces this as the file-size limit. |
| `PDF_PARSER_MAX_PAGES` | 1,000 | Actual pages in the page tree, including blank pages. Configurable from 1 to 10,000. |
| `PDF_PARSER_MAX_PAGE_CHARACTERS` | 64,000 | Extracted Unicode code points per page after trimming leading and trailing whitespace. Configurable from 1 to 256,000. |
| `PDF_PARSER_MAX_TOTAL_CHARACTERS` | 4,000,000 | Sum of trimmed extracted characters across pages. Configurable from 1 to 4,000,000. |
| `PDF_INDEX_MAX_CHUNKS` | 4,096 | Generated search chunks per document, including chunks produced by the existing overlap. Configurable from 1 to 4,096. |

Calibration used three runs each on a four-page handbook and synthetic 80- and 300-page text PDFs in the offline Linux verification container. The largest file was 2.62 MB and yielded 2.52 million extracted characters. Its maximum observed wall time was 1.77 seconds and its average worker CPU time was 1.68 seconds. The child RSS high-water mark was about 141 MiB across the runs. The memory limit applies to virtual address space, a different measure from RSS. These samples guide starting defaults. Image complexity, compression, fonts and concurrency can change resource use.

The 300-page workload's largest page contained 8,403 characters. It produced 3,300 chunks with the unchanged splitter. The 1,000-page and 64,000-character page defaults leave room for longer manuals and unusually dense pages while bounding each document and each splitter call. The 4-million-character and 4,096-chunk defaults retain the previous ceilings. The limits apply independently, so the first exceeded limit determines the rejection. Lowering a limit affects new indexing and retries. Existing READY indexes stay eligible under the existing retrieval rules until explicitly reindexed.

Page, per-page text, total text and chunk overages return distinct sanitized `422` errors. The worker bounds page-tree flattening as it visits leaves, checks text as pypdf emits fragments and checks the final text of each page. One PDF operator or stream can still allocate internal buffers before a text callback, under the worker's existing OS limits. The backend splits one bounded page at a time and checks the retained chunk count before creating each chunk document. It completes this validation before model or vector writes.

A rejected retry makes the document ineligible and removes any vectors left by an earlier attempt under the same owner and document. If vector deletion fails, the API reports cleanup pending and the document remains ineligible. A worker crash or invalid result returns a temporary failure. A live owner can retry the document after a limit or cleanup issue is addressed. The supervisor joins cancelled work and checks the session again before any index write. The configured operation poll interval still governs detection of expiry and external terminal transitions. PDF parsing may be interrupted independently of embedding or Chroma work.

The supported parser runtime is Linux, including the Linux Compose container on Windows. Other platforms fail closed for extraction. The worker runs with an empty environment, closed unrelated descriptors, disabled core dumps and Linux no-new-privileges. It shares the application UID, filesystem and network namespace. This boundary limits parser work and keeps credentials and application state out of its input. It does not provide a separate identity or a syscall, filesystem or network sandbox. The extraction limits above are per document. Global admission and session quotas apply alongside them.

## Per-session resource quotas

| Key | Default | Charge |
| --- | ---: | --- |
| `ANONYMOUS_SESSION_MAX_DOCUMENTS` | 8 | Stored PDFs and uploads or deletions with outstanding storage obligations. |
| `ANONYMOUS_SESSION_MAX_PDF_BYTES` | 104,857,600 (100 MiB) | PDF payload bytes reserved or stored under the session. |
| `ANONYMOUS_SESSION_MAX_TEXT_CHARACTERS` | 8,000,000 | Sum of trimmed extracted characters in reserved or stored indexes. |
| `ANONYMOUS_SESSION_MAX_CHUNKS` | 8,192 | Generated chunks reserved or stored under the session. |
| `ANONYMOUS_SESSION_MAX_VECTORS` | 8,192 | Logical vectors. The index stores one vector per chunk, so the lower of these two budgets bounds indexing. |

The 300-page synthetic reference used 2,616,307 PDF bytes, 2,520,790 extracted characters and 3,300 vectors. The defaults allow two uploads at the usual 50 MiB file maximum and two indexes at the per-document chunk ceiling. They limit private sessions to eight documents and a logical 12 MiB of raw 384-dimensional float32 vector data at the vector ceiling. Actual process memory and storage can be higher.

SQLite schema v5 stores charges on owner-scoped document rows. A write transaction checks other rows and reserves the upload before the private `.part` copy. Multipart request spooling remains under the existing body and upload admission limits. Each batch item reserves independently in request order. A quota rejection can appear as an item error alongside accepted files. Single-resource requests return a sanitized `409` with a `session_*_quota` code.

Indexing reserves available text and index units before parsing and applies that budget to extraction and chunking. A replacement checks capacity without adding the previous index a second time. Its charge stays at the larger of the old index and pending reservation until old vectors are verified absent. After that check, SQLite records the actual charges before embedding or upserting. READY is still a fenced publication step.

Verified cleanup releases charges. An interrupted publication or failed cleanup keeps its charges and stays ineligible until recovery establishes what was committed or confirms removal. On restart, the existing bounded reconciliation processes interrupted rows and retains unresolved charges for deletion or retry. Upgrades preserve old files and indexes. Legacy indexes use the previous maximum extracted-text charge until reindexed or removed. Legacy drafts with unknown bytes block further uploads by that owner until reconciled. Lowered quotas apply to future operations. Operators can delete or reindex resources within the reduced budget.

The accounting measures logical PDF payload, text, chunks and vectors. It does not measure multipart spool storage, filesystem blocks, SQLite/WAL overhead, pypdf process memory or ChromaDB index files and compaction. Per-session charges use SQLite atomicity. SQLite, the filesystem and ChromaDB remain separate stores. Keep the supported single application process per storage root.

## Global admission and storage headroom

| Stage | Global default | Per-session default | Configuration |
| --- | ---: | ---: | --- |
| Upload and multipart spooling | 2 | 1 | `UPLOAD_MAX_CONCURRENT`, `UPLOAD_MAX_PER_SESSION` |
| PDF parser | 1 | 1 | `PARSER_MAX_CONCURRENT`, `PARSER_MAX_PER_SESSION` |
| Embedding | 1 | 1 | `EMBEDDING_MAX_CONCURRENT`, `EMBEDDING_MAX_PER_SESSION` |
| Indexing | 1 | 1 | `INDEX_MAX_CONCURRENT`, `INDEX_MAX_PER_SESSION` |
| Query execution, including SSE | 4 | 1 | `ANONYMOUS_QUERY_CONCURRENCY`, `QUERY_MAX_PER_SESSION` |

A live offline verification on a 12-CPU Docker engine with about 7.6 GiB of memory indexed two 24-page synthetic PDFs. The service peaked at roughly 939 MiB RSS with cached MiniLM. The two indexes held 96 chunks and increased allocated Chroma storage by about 1.29 MiB. These measurements support one default parsing and embedding lane and conservative storage headroom. They do not establish a deployment capacity guarantee.

Uploads reject immediately when capacity is full and retain the existing body deadlines. Parsing, embedding, indexing and query execution each admit up to `RESOURCE_QUEUE_LENGTH` waiters (default 4) for at most `RESOURCE_QUEUE_TIMEOUT_SECONDS` (default 0.5), with at most one queued claim per session per stage. An available slot goes to the earliest eligible waiter. A waiter whose owner already holds their share does not block a different owner. Shared CPU model calls remain serialized by the model lock. Cleanup and liveness do not acquire these execution permits. A running operation keeps its permit until its joined native work or parser process has returned. Supported optional generation providers must stop or join their work when their invocation is cancelled or their iterator is closed.

Full queues, wait expiry and temporarily unavailable storage return a sanitized HTTP `503` with `Retry-After`. Query streams that already sent their HTTP headers return a terminal SSE error with `retry_after_seconds`. Unchanged per-session logical quota errors return `409`.

SQLite capacity transactions also enforce `GLOBAL_MAX_ACTIVE_SESSIONS` (64), `GLOBAL_MAX_DOCUMENTS` (128), `GLOBAL_MAX_PDF_BYTES` (1 GiB), `GLOBAL_MAX_CHUNKS` (32,768) and `GLOBAL_MAX_VECTORS` (32,768). Outstanding work counts until verified release. Older rows above a lowered limit remain charged. Legacy uploads with unknown bytes block new global PDF reservations until verified cleanup. Expired or revoked sessions no longer count against new active sessions. Their storage counts until verified cleanup. The older total session-record ceiling still applies.

`RESOURCE_MINIMUM_FREE_BYTES` defaults to 256 MiB. It is checked on each backing filesystem before multipart spooling, private PDF copying, growth-oriented SQLite writes and Chroma indexing. The in-process ledger subtracts concurrent projected reservations for the same device. It reserves up to the applicable request body limit for unknown upload lengths, the charged PDF bytes for a private copy, 2 MiB for a growing SQLite transaction, and 4 MiB plus 16 KiB per allowed document chunk for indexing. Committed bytes may still appear alongside their reservation until settlement. Cleanup and small acknowledgement writes can operate below the floor.

Execution, queue and logical quotas are enforced limits inside the supported process. The free-space floor is an admission threshold. Filesystem quotas or separate bounded filesystems are needed to enforce hard physical capacity. Projected overhead, SQLite WAL growth, Chroma compaction, open-but-deleted files and external writers can differ from the estimate. Set deployment filesystem and process budgets separately. The parser keeps its independent OS limits. The recovery lifecycle below handles supported application process exits.

Use one application worker with private local Linux storage for anonymous PDF and index features. Shared database and PDF roots use exclusive directory leases. A competing application lifetime or a multi-worker `WEB_CONCURRENCY` setting fails closed. Keep the database, PDF and vector roots private. The leases and in-flight disk ledger do not coordinate separate deployments with unrelated roots.

## Recovery and shutdown

Startup checks an initial page of document obligations before serving requests. The existing cleanup sweep continues the keyset scan in bounded batches. A busy document stripe is deferred. The sweep rechecks owner, status and row generation under that stripe before touching storage. Expired or revoked owners go through the terminal journal. Cleanup bypasses upload and index admission and the growth-oriented disk floor.

Interrupted uploads can leave a staging file, a final file awaiting SQLite acknowledgement, or both names for one inode. Recovery checks the owner and inode before unlinking. Interrupted indexes keep their budget and stay ineligible until verified cleanup or successful reprocessing. Recovery removes only the affected document's vectors and releases their charges after confirming removal. Verified READY indexes keep their normal retrieval validation. Repeated recovery is safe if a crash occurs between an external deletion and the SQLite acknowledgement.

A missing resource root with outstanding charges is treated as unavailable. Opted-in startup does not create an empty replacement. Cleanup retains ambiguous entries, such as unexpected links, and reports content-free counts. Keep the same private Linux storage roots across restarts. Correct the filesystem issue and let the sweep retry, or use the existing deletion or reprocessing route for active resources.

Shutdown signals registered work and waits within the configured drain budget. An outstanding native call, parser supervisor, model warm-up or cleanup task keeps its execution permits and applicable storage leases until it settles. If a call outlasts shutdown, cleanup of clients and leases is deferred to that drain, or the OS releases process-owned resources at process exit. Already-started native I/O can finish, and the active-session fence still prevents late READY publication. Verification covers application process loss in the supported single-process Linux runtime. Power-loss durability and cross-store atomicity remain outside these checks.

## Storage and optional configuration

| Area | Supported keys and behavior |
| --- | --- |
| Temporary SQLite | `ANONYMOUS_SESSION_DB_PATH` uses an absolute private location outside source and synchronized folders. Compose uses `/app/temporary-sessions/sessions.sqlite3`. `ANONYMOUS_SESSION_BUSY_TIMEOUT_MS` defaults to 250. |
| Temporary PDFs and vectors | The default `pdfs` and `vectors` directories sit beside SQLite. `ANONYMOUS_PDF_ROOT` can select a different private absolute Linux PDF root, including through Compose. Keep it inside a private persistent mount when persistence is needed. Vectors stay with SQLite. |
| Historical storage | `UPLOAD_DIR`, `CHROMA_PERSIST_DIR` and `CHROMA_COLLECTION_PREFIX` retain existing compatibility and storage separation. Keep historical MongoDB, Redis, upload and vector volumes outside migration or deletion operations. |
| Admission | `MAX_FILE_SIZE_MB`, `ALLOWED_EXTENSIONS`, `SINGLE_UPLOAD_BODY_BYTES`, `BATCH_UPLOAD_BODY_BYTES`, `UPLOAD_MAX_FILES`, `UPLOAD_MAX_FIELDS`, `UPLOAD_MAX_FIELD_BYTES`, `UPLOAD_MAX_CONCURRENT`, `UPLOAD_BODY_TIMEOUT_SECONDS` and `JSON_BODY_BYTES` govern existing request admission. Preserve nginx limits when choosing overrides. |
| Session policy | `ANONYMOUS_SESSION_INACTIVITY_SECONDS`, `ANONYMOUS_SESSION_MAX_REQUESTS`, `ANONYMOUS_SESSION_CREATIONS_PER_MINUTE`, `ANONYMOUS_SESSION_ACTIVITIES_PER_MINUTE`, and `ANONYMOUS_SESSION_MAX_RECORDS`. |
| Cleanup and query | `ANONYMOUS_SESSION_SWEEP_SECONDS`, `ANONYMOUS_SESSION_CLEANUP_BATCH`, `ANONYMOUS_SESSION_DRAIN_SECONDS`, `ANONYMOUS_SESSION_HANDLER_SECONDS`, `ANONYMOUS_SESSION_RETRY_SECONDS`, `ANONYMOUS_SESSION_RETRY_MAX_SECONDS`, `ANONYMOUS_SESSION_OPERATION_LIMIT`, `ANONYMOUS_SESSION_OPERATION_POLL_SECONDS`, `ANONYMOUS_SESSION_COMPLETED_RETENTION_SECONDS`, `ANONYMOUS_QUERY_CONCURRENCY`, `ANONYMOUS_GENERATION_TIMEOUT_SECONDS` and `ANONYMOUS_CONVERSATIONS_PER_SESSION`. |
| Embeddings and provider diagnostics | Keep the approved `EMBEDDING_MODEL` for the anonymous index. `LLM_METADATA_PROBES` defaults false. `LLM_PROVIDER` and optional Gemini, Groq, Ollama and Hugging Face settings configure existing provider diagnostics. The provider catalog does not supply a default anonymous generator. |
| Application and ingress | `API_V1_PREFIX`, `CORS_ORIGINS`, `DEBUG`, `LOG_LEVEL`, `FRONTEND_PORT`, `HTTPS_PORT` and `FORWARDED_ALLOW_IPS`. Keep general CORS separate from exact session origins. |

### Generation context budget

`ANONYMOUS_GENERATION_CONTEXT_PROFILES` is an optional JSON object keyed by the trusted local provider's `model_name` or `model` identifier. Each profile specifies `context_tokens` and may set `reserved_output_tokens` and `tokenizer_path`. For example, a local deployment that verifies an 8,192-token window could configure:

```json
{"local-model":{"context_tokens":8192,"reserved_output_tokens":1024}}
```

The unknown-model fallback plans for a 4,096-token window with 1,024 reserved for output. Use a model profile when the deployment has a different known context window. Without a matching local tokenizer, the budget estimates one token per UTF-8 byte of the rendered system and user messages and adds 96 for chat framing. This estimate is a conservative planning rule for common tokenizers. Actual limits and framing depend on the provider and model.

For exact input counting, set `tokenizer_path` to an absolute, trusted local tokenizer directory accessible to the backend. Its chat template must match the deployed adapter's formatting. Mount the directory read-only if using Compose. The app loads it with local files only and remote custom code disabled. An unusable configured tokenizer causes a sanitized generation error. The embedding tokenizer is unrelated. The local answer guard checks the reserved output budget before delivery and persistence. Configure the provider itself to enforce its server-side output limit.

An opted-in local generation provider supplies the [structured excerpt response](session-query.md#local-provider-answer-contract). The application buffers it, validates the quoted text against the budgeted evidence and attaches authoritative citations. Retrieval-only requests require no provider.

Liveness is independent of storage. Readiness checks SQLite, shared Chroma, embeddings and enabled private PDF/vector stores. Optional provider status does not gate readiness. Shutdown keeps the storage clients and leases until tracked work drains. Keep one process per SQLite store under the current coordination model. Cleanup is logical deletion and recovery of owned resources. It does not establish forensic erasure.

Public release still requires target-environment resource validation, production ingress and certificate renewal verification, and production browser verification. The historical Chromium cancellation ordering issue remains open.
