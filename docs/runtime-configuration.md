# Anonymous runtime configuration

The backend uses the Pydantic `Settings` model in `backend/app/config.py`. For direct development, run from `backend/` with values in `backend/.env` or the process environment. Compose expands the repository-root environment and explicitly selects the variables it sends to the backend. The supported deployment has backend and frontend services.

Set `SECRET_KEY` to a unique value of at least 32 characters. It signs anonymous CSRF tokens. Keep it outside source control. Configuration errors hide input values. Settings for retired JWT, WebSocket ticket, MongoDB and Redis features, including `ALGORITHM`, token expiry variables, `WS_*`, `MONGODB_URI`, `MONGODB_DB` and `REDIS_URL`, are ignored as extra settings. They cannot register routes or connect a service. `APP_NAME` and `RETRIEVAL_K` are also retired.

## Local profiles

The default exposes liveness, readiness and explicit anonymous session APIs. Session mutations require an exact allowed Origin and existing cookies require the existing CSRF flow. Session inactivity defaults to one hour. PDF upload, indexing, conversations, querying and generation are opt-in. Parser process isolation and aggregate resource containment remain open, so the container defaults leave these resource routes disabled.

For full retrieval-only development on a private Linux backend, enable `ANONYMOUS_PDF_ENABLED`, `ANONYMOUS_INDEX_ENABLED`, `ANONYMOUS_CONVERSATIONS_ENABLED`, and `ANONYMOUS_QUERY_ENABLED`. Configure the exact browser origin in `ANONYMOUS_SESSION_ALLOWED_ORIGINS`. Leave `ANONYMOUS_GENERATION_ENABLED=false`. Indexing and conversations each require PDFs. Querying requires both conversations and indexing. Generation requires querying and an explicitly configured trusted local provider factory. The default query mode is retrieval and requires selected indexed documents. Cloud credentials are optional.

For direct loopback HTTP, use an exact loopback Origin, explicitly enable `ANONYMOUS_SESSION_ALLOW_INSECURE_LOCAL`, and use Uvicorn with `--host 127.0.0.1 --no-proxy-headers`. The standard HTTP Compose ingress serves the transition and health endpoints. Forwarding through a container bridge does not make a request a direct loopback peer. Use the trusted HTTPS profile for browser session and resource workflows. For trusted local HTTPS, supply `DOCMIND_TLS_CERT` and `DOCMIND_TLS_KEY`, choose the exact HTTPS Origin and use both `docker-compose.yml` and `docker-compose.tls.yml`. The overlay disables the HTTP exception and trusts the exact private nginx address. Keep `DOCMIND_NGINX_IP` inside `DOCMIND_INGRESS_SUBNET`. Use a locally trusted certificate matching the hostname. Neither profile authorizes a public deployment.

The frontend remains the account-retirement transition shell. Local tools can use the enabled anonymous API directly. The frontend API base defaults to same-origin `/api/v1`. `VITE_API_URL` remains an optional build-time override for compatible clients.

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

Liveness is independent of storage. Readiness checks SQLite, shared Chroma, embeddings and enabled private PDF/vector stores. Optional provider status does not gate readiness. Shutdown drains tracked work where possible, keeps a still-in-use vector client open if safe drain cannot be established, cancels warmup, and releases the shared Chroma reference and SQLite repository. Keep one process per SQLite store under the current coordination model. Cleanup is logical deletion and recovery of owned resources. It does not establish forensic erasure.

Public release still requires parser process isolation, aggregate resource containment, production ingress and certificate renewal verification, and production browser verification. The historical Chromium cancellation ordering issue remains open.
