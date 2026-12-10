# DocMind - AI-Powered PDF RAG Chatbot

> AI-powered conversational platform that processes PDFs and provides contextual Q&A using Retrieval-Augmented Generation (RAG). Built with a FastAPI backend, React + TypeScript frontend, MongoDB, and ChromaDB.

![Python](https://img.shields.io/badge/python-3.13-blue)
![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688)
![React](https://img.shields.io/badge/frontend-React%2018%20%2B%20TypeScript-61DAFB)
![MongoDB](https://img.shields.io/badge/database-MongoDB-47A248)
![ChromaDB](https://img.shields.io/badge/vector%20store-ChromaDB-orange)

---

## Project Overview

This project converts the original Streamlit-based PDF RAG Chatbot into a production-ready fullstack web application with a decoupled frontend and backend architecture.

---

## Progress

**Overall Completion: ~90%**

| Component | Status | Completion | Details |
|-----------|--------|-----------|---------|
| **Backend API Framework** | Done | 95% | FastAPI app factory, routing, CORS, middleware |
| **Backend Models & Schemas** | Done | 100% | User, ChatSession, Message, DocumentMeta (Beanie + Pydantic) |
| **Backend Auth** | Done | 95% | JWT (access + refresh), bcrypt, register/login/logout/me |
| **Backend Chat & Messages** | Done | 90% | Full CRUD for chat sessions and messages |
| **Backend Documents** | Done | 85% | Upload, process, vectorize, delete, reprocess PDFs |
| **Backend RAG Pipeline** | Done | 90% | Full LangChain port: embed, split, retrieve, query |
| **Backend LLM Service** | Done | 100% | 4 providers: Gemini, Groq, Ollama, HuggingFace |
| **Backend Health Checks** | Done | 100% | MongoDB, ChromaDB, LLM readiness checks |
| **Backend Docker** | Done | 100% | Production-ready Dockerfile with non-root user |
| **Frontend Types & API Client** | Done | 100% | TypeScript interfaces + Axios client with token refresh |
| **Frontend UI Components** | Done | 100% | Button, Input, Card, Modal, Badge, Spinner, Textarea |
| **Frontend Pages** | Done | 100% | Login, Register, Chat, Documents, Settings, NotFound |
| **Frontend Layout** | Done | 100% | Header, Sidebar, Layout wrapper |
| **Frontend Auth** | Done | 100% | AuthContext, ProtectedRoute, useAuth hook |
| **Frontend Hooks** | Done | 100% | useChats, useMessages, useDocuments |
| **Frontend Theming** | Done | 100% | ThemeContext with light/dark/system support |
| **Frontend Styling** | Done | 100% | Global CSS with TailwindCSS variables |
| **Docker Compose** | Done | 100% | Full stack: MongoDB + Redis + Backend + Frontend (nginx) |
| **Testing** | Done | 70% | Backend pytest suite + Playwright E2E specs (requires running stack) |
| **CI/CD** | Done | 80% | GitHub Actions: backend tests, frontend lint/build, E2E job |

### Backend - What's Built (37 files)

```
backend/app/
├── main.py              # FastAPI app factory with lifespan
├── config.py            # Pydantic Settings (all env vars)
├── database.py          # MongoDB (Beanie) + ChromaDB init
├── api/v1/
│   ├── auth/auth.py     # Register, login, refresh, me, logout
│   ├── chats/chats.py   # Chat session CRUD + messages
│   ├── documents/       # Upload, list, delete, reprocess PDFs
│   ├── messages/        # List, get, delete messages
│   ├── query/query.py   # RAG query + SSE streaming
│   └── health/          # Health + readiness checks
├── models/              # User, ChatSession, Message, DocumentMeta
├── schemas/             # Pydantic request/response schemas
├── services/            # auth, chat, document, rag, llm, vector
├── core/                # JWT security, custom exceptions
└── utils/               # Loguru logging setup
```

### Frontend - What's Built (28 files)

```
frontend/src/
├── main.tsx                  # App entry point
├── App.tsx                   # Root component with routing
├── vite-env.d.ts             # Vite type declarations
├── lib/
│   ├── utils.ts              # cn(), formatDate, formatFileSize
│   ├── validators.ts         # Zod schemas for forms
│   └── query-client.ts       # TanStack Query config
├── styles/
│   └── globals.css           # TailwindCSS + CSS variables
├── contexts/
│   ├── auth-context.tsx      # Auth state + provider
│   └── theme-context.tsx     # Theme state + provider
├── hooks/
│   ├── use-chats.ts          # Chat CRUD operations
│   ├── use-messages.ts       # Messages + streaming
│   └── use-documents.ts      # Document management
├── components/
│   ├── ui/                   # Reusable primitives
│   │   ├── button.tsx
│   │   ├── input.tsx
│   │   ├── textarea.tsx
│   │   ├── card.tsx
│   │   ├── modal.tsx
│   │   ├── badge.tsx
│   │   └── spinner.tsx
│   ├── layout/
│   │   ├── header.tsx
│   │   ├── sidebar.tsx
│   │   └── layout.tsx
│   └── auth/
│       └── protected-route.tsx
├── pages/
│   ├── login.tsx
│   ├── register.tsx
│   ├── chat.tsx
│   ├── documents.tsx
│   ├── settings.tsx
│   └── not-found.tsx
├── services/
│   └── api.ts               # Axios client (auth, chat, document, health)
└── types/
    └── index.ts             # TypeScript interfaces for all domains
```

### Backend Issues (Resolved)

- ~~Duplicate `create_application()` in `main.py`~~ → removed the duplicate factory
- ~~Missing `List` import in `documents.py`~~ → multi-upload no longer crashes
- WebSocket connections use single-use tickets tied to an authenticated session and an owned chat.
- ~~Streaming is simulated (token splitting, not true LLM streaming)~~ → `/stream` now uses `chain.astream` via `llm_service.stream_chain` with a non-streaming fallback; also fixed the `await` on a sync `query_chain` that would crash all query endpoints
- Refresh tokens rotate atomically in MongoDB. Redis is optional for authentication.

---

## Tech Stack

| Layer | Stack |
|---|---|
| **Frontend** | React 18, TypeScript, Vite, TailwindCSS, Radix UI, TanStack Query, Axios |
| **Backend** | FastAPI (Python, async), Uvicorn |
| **Database** | MongoDB (Beanie ODM, PyMongo Async driver) |
| **Vector Store** | ChromaDB (per-user isolated collections) |
| **LLM Providers** | Gemini, Groq, Ollama, HuggingFace |
| **Auth** | JWT (access + refresh tokens), bcrypt |

---

## API Endpoints

All routes under `/api/v1/`:

| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| POST | `/auth/register` | Register new user | Public |
| POST | `/auth/login` | Login, return tokens | Public |
| POST | `/auth/refresh` | Refresh access token | Refresh token |
| GET | `/auth/me` | Get current user | Required |
| POST | `/auth/logout` | Invalidate token | Required |
| POST | `/chats/` | Create chat session | Required |
| GET | `/chats/` | List user's chats | Required |
| GET | `/chats/{chat_id}` | Get chat with messages | Required |
| PATCH | `/chats/{chat_id}` | Update chat title | Required |
| DELETE | `/chats/{chat_id}` | Delete chat | Required |
| POST | `/chats/{chat_id}/messages/` | Send message (SSE streaming) | Required |
| GET | `/chats/{chat_id}/messages/` | List messages | Required |
| POST | `/documents/upload` | Upload PDF(s) | Required |
| GET | `/documents/` | List documents | Required |
| DELETE | `/documents/{doc_id}` | Delete document | Required |
| POST | `/query/` | RAG query (non-streaming) | Required |
| POST | `/query/stream` | RAG query (SSE streaming) | Required |
| POST | `/query/ws/ticket` | Issue a WebSocket query ticket for an owned chat | Required |
| GET | `/health/` | Health check | Public |
| GET | `/health/ready` | Readiness check | Public |

Interactive docs at `http://localhost:8000/docs`

---

## Getting Started

Use Python 3.13 for the backend, Node.js 22 for the frontend, and MongoDB 7 or a compatible server. Docker and CI use the same Python and Node versions. Redis is optional for the application. Refresh sessions are stored in MongoDB.

### Run locally

From the repository root in PowerShell, create a separate virtual environment and set up the backend.

```powershell
$pythonEnv = Join-Path $env:LOCALAPPDATA 'DocMind\venv-313'
py -3.13 -m venv $pythonEnv
& "$pythonEnv\Scripts\python.exe" -m pip install -r backend/requirements.txt
if (-not (Test-Path backend/.env)) { Copy-Item backend/.env.example backend/.env }
& "$pythonEnv\Scripts\python.exe" -c 'import secrets; print(secrets.token_urlsafe(48))'
```

For a new environment, set `SECRET_KEY` to the generated value in `backend/.env`. Keep your existing signing key if it already meets the requirements. Set `MONGODB_URI` if MongoDB is elsewhere. On Linux, install the PyTorch CPU wheel from `https://download.pytorch.org/whl/cpu` with `pip install --index-url https://download.pytorch.org/whl/cpu 'torch==2.13.0'` before installing the backend requirements.

```powershell
Set-Location backend
& "$pythonEnv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

In a second terminal at the repository root, run `Set-Location frontend`, `npm ci`, and `npm run dev`. Open `http://localhost:5173`. Vite proxies `/api/v1` to the local backend. For a separately hosted API, set `VITE_API_URL` in `frontend/.env.local` and configure the backend CORS allowlist.

### Run with Docker Compose

Set `SECRET_KEY` in a private `.env` at the repository root. Set only the optional provider variables you intend to use. Run the following from the repository root.

```text
docker compose config --quiet
docker compose up --build --wait --wait-timeout 420
docker compose exec -T frontend nginx -t
```

Open `http://localhost`. Set `FRONTEND_PORT` in the root `.env` to use a different local port. The frontend binds to loopback, and MongoDB and Redis communicate over the Compose network. Named volumes retain database data, uploads, Chroma indexes, logs, and the CPU model cache. Docker warms MiniLM at startup. The first start can need network access to download the model weights.

The default upload policy is 50 MiB per PDF. nginx allows a 52 MiB single-upload request and a 105 MiB batch request, including multipart overhead. Update both the backend policy and the nginx limits if you change the default policy.

### Enable HTTPS and WSS with Compose

Use Docker Compose 2.24.4 or later. Set `DOCMIND_TLS_CERT` to the PEM certificate chain and `DOCMIND_TLS_KEY` to the PEM private key. Keep both outside the repository. Use a certificate that clients trust and that covers the hostname clients use. Set `WS_ALLOWED_ORIGINS` to the exact HTTPS UI origins as a JSON list, including any non-default port. `HTTPS_PORT` defaults to 443.

```text
docker compose -f docker-compose.yml -f docker-compose.tls.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.tls.yml up --build --wait --wait-timeout 420
docker compose -f docker-compose.yml -f docker-compose.tls.yml exec -T frontend nginx -t
```

The overlay publishes nginx HTTPS on loopback and replaces the base HTTP port mapping. nginx terminates TLS 1.2 or 1.3 and sets the upstream scheme and client address from its own connection. Uvicorn trusts forwarded headers from the single nginx IP on the dedicated ingress network. Keep this network limited to nginx and the backend, and keep the backend and data services unpublished. If the subnet conflicts with a local network, set `DOCMIND_INGRESS_SUBNET` and set `DOCMIND_NGINX_IP` to an unused address within it. Use an exact address. The bundled TLS configuration expects clients to connect to nginx as the TLS endpoint.

### Health endpoints

`GET /health` and `GET /api/v1/health/` report process liveness. `GET /api/v1/health/ready` returns `200` when MongoDB, ChromaDB, and MiniLM are ready, or `503` while a required dependency is unavailable. Redis and the default LLM provider report separate status. By default, cloud providers are checked for configuration only. Set `LLM_METADATA_PROBES=true` to enable cached metadata checks that submit no prompts. A metadata check establishes model visibility or installation, with generation and account quota verified separately.

### Provider configuration

The deployment `LLM_PROVIDER` is the default for new chats and one-off queries. An explicit request provider takes precedence, followed by the saved provider for an existing chat. Choose model IDs explicitly. Existing chats keep their recorded provider.

| Provider | Required settings | Example model |
| --- | --- | --- |
| Gemini | `GEMINI_API_KEY`, `GEMINI_MODEL` | `gemini-3.5-flash-lite` |
| Groq | `GROQ_API_KEY`, `GROQ_MODEL` | `openai/gpt-oss-20b` |
| Ollama | `OLLAMA_MODEL`. Set `OLLAMA_BASE_URL` if using another address. | `llama3.1` |
| Hugging Face | `HUGGINGFACE_API_TOKEN`, `HUGGINGFACE_MODEL`, `HUGGINGFACE_INFERENCE_PROVIDER` | Hugging Face documents `openai/gpt-oss-120b` via `cerebras`. Verify current access for your account. |

The example cloud IDs are documented by their providers. Account access, pricing, and quotas depend on your account and region. The app works for account and document operations without LLM credentials. Select `LLM_PROVIDER=ollama` and install the configured model in Ollama for local generation. Compose defaults to `host.docker.internal:11434` for Ollama. On Linux, a host Ollama instance must listen on an address reachable from the backend container.

`SECRET_KEY` is required. `MONGODB_URI`, `MONGODB_DB`, `CHROMA_PERSIST_DIR`, `UPLOAD_DIR`, `REDIS_URL`, `CORS_ORIGINS`, and logging or token settings are optional overrides with examples in `backend/.env.example`. Use the same embedding model for existing Chroma indexes.

### Retrieval and citations

The default model is `sentence-transformers/all-MiniLM-L6-v2` on CPU. It produces 384-dimensional L2-normalized vectors. Text is extracted per PDF page and split into chunks of up to 1,000 characters with a target overlap of 200. New local Chroma collections use the library's HNSW defaults with squared Euclidean distance. The default Top-K is 4 via `RETRIEVAL_K`, with per-request overrides from 1 to 20.

Standard, SSE, and WebSocket queries read the last ten chat messages and rewrite a follow-up before searching. Quick queries use the submitted question and skip chat storage. The search scope is the signed-in user's Chroma collection and the stored source keys of that user's READY documents. Each evidence block contains a response-local ID such as `S1`, the original PDF filename, the one-based page number, and the retrieved passage. The assistant message stores citations only for IDs used in the validated answer. The optional `score` field on new citations contains the raw Chroma distance, where lower values indicate nearer vectors.

Before subsection 1D, ordinary requests performed one search. The streaming fallback could perform a second search with the original question if the answer pipeline did not return sources. All four routes now share one search per attempt that reaches retrieval. Similarity is a ranking signal, and validating citation IDs establishes provenance for the selected passages. Neither measures whether the cited text entails the answer. Fixed-size text chunks and text-only PDF extraction can miss relevant evidence.

The 1D synthetic retrieval baseline used ten warm runs on four chunks. The final 1D first-turn medians were 11.55 ms for embedding and 3.10 ms for the Chroma query. Follow-up medians were 12.37 ms and 2.64 ms. Each performed one search. The older forced fallback made two searches with median embedding and Chroma times of 27.21 ms and 6.95 ms. These timings exclude rewriting, generation, persistence, and network transport.

### Streaming protocol

`POST /api/v1/query/stream` sends SSE `data:` frames with JSON payloads. The production UI uses this endpoint. The WebSocket API sends the same events as text frames. Send `question` and the chat ID as `chat_id`. The optional `request_id` is a UUID scoped to an existing owned chat. It is echoed in events when sent and lets a client retry a request explicitly after an interrupted connection.

| Event | Fields and meaning |
| --- | --- |
| `start` | `mode` is `native` for an asynchronous provider stream, `buffered` for one complete provider invocation, `no_evidence` when no passages were retrieved, or `replay` when the request ID already has a completed answer. |
| `delta` | `content` is provisional text. Native providers can emit multiple deltas. A buffered invocation can emit one. |
| `complete` | `result` contains the authoritative `answer`, validated `sources`, `chat_id`, assistant `message_id`, and `model_used`. Render this result in place of the accumulated preview. |
| `error` | `content` is a safe terminal error. An error can arrive before `start` if setup fails. |
| `cancelled` | Terminal acknowledgment for WebSocket cancellation before the commit checkpoint. |

HTTP Stop aborts the connection, which also prevents delivery of a cancellation frame. Navigation and account transitions cancel the active browser request. WebSocket clients can send `{"type":"cancel","request_id":"<the active UUID>"}` while a turn is running. Omit the ID when the original request omitted it. Send a new turn after the previous terminal event. Disconnecting cancels local provider consumption. How quickly remote generation stops depends on the provider.

Provisional text stays in the active view. A cancelled or failed generation before the commit checkpoint saves neither message. A validated write that already started may finish after the connection closes. Standalone MongoDB cannot atomically insert both history rows. An interrupted write can therefore leave a user-only row. Retrying the same request ID repairs or replays the turn without inserting another user message, and the browser offers that retry only after an explicit click. The browser retries a pre-acceptance HTTP `401` once through the shared refresh mechanism. Accepted streams are never replayed automatically.

#### WebSocket query clients

1. Use a current access token as the Bearer header for `POST /api/v1/query/ws/ticket` with JSON `{"chat_id":"<owned chat ID>"}`. Older access tokens must be refreshed or replaced by logging in again. The uncached response contains `ticket` and `expires_at`.
2. Connect to `wss://<deployment>/api/v1/query/ws/query?chat_id=<owned chat ID>`. Offer two WebSocket subprotocols, `docmind.query.v1` and `docmind.ticket.<ticket>`. The server selects only `docmind.query.v1`. The only permitted URL parameter is `chat_id`. The legacy JWT URL format is rejected.
3. Send a turn on the bound chat. You may omit `chat_id` in the turn payload to use that chat. For another connection, request a fresh ticket. On a ticket error or rejected handshake, discard the old ticket.

Set `WS_ALLOWED_ORIGINS` to an explicit JSON list such as `["https://docmind.example"]`. An empty list disables ticket issuance and upgrades. All clients, including CLI clients, must send exactly one matching Origin. Origins are checked in addition to session and ticket authentication. Shared deployments use HTTPS for issuance and WSS for connections. The Compose TLS overlay keeps the insecure exception off. For direct local development, bind Uvicorn to loopback with `--no-proxy-headers`, set `WS_ALLOW_INSECURE_LOCAL=true`, and allow the exact loopback client origin including its port. The exception requires a loopback client address and hostname.

Tickets last 30 seconds by default (`WS_TICKET_TTL_SECONDS`, 1–60 seconds), capped by the issuing access token's expiry. MongoDB stores a SHA-256 digest and consumes it with one conditional delete against the database clock. TTL indexes clean up expired records in the background. Issuance is limited to ten tickets per account per fixed UTC minute. Ticket issuance requires a session-bound access token, a live session, and an active account. Before accepting an upgrade the backend rechecks the account, session, and chat ownership.

An open socket checks account existence, active status, session validity, and the original access-token expiry before each turn, before committing an answer, and before delivering any completed or replayed answer. The background watcher checks the same conditions every two seconds after the previous check returns. Each check has a shared two-second store deadline, shortened to the remaining access-token lifetime. With a responsive event loop, the watcher normally detects visible account or session changes within roughly four seconds, including the store deadline. Provisional text can arrive between checks. Any frame that cleared its last applicable check may already be in transit when authorization changes.

When authorization is lost or cannot be verified, the server closes the connection with code `1008` and reason `WebSocket authorization failed`. Detection before commit cancels generation without saving a turn. A turn that already crossed the commit boundary may finish its shielded write, and the closed socket does not receive its completed answer. The check and database write are separate operations, so a change racing the boundary can still leave a committed turn. Refreshing the session leaves the socket bound to its original access-token expiry. Legacy access tokens continue to work on the existing HTTP routes until expiry.

nginx and Uvicorn access records keep the path and status while omitting query strings. The bundled nginx startup script emits native error severity, a diagnostic category, and a connection number when available. Use the connection number to correlate nginx access and error records. Keep this startup command when running the bundled nginx configuration. Keep proxy, APM, and load balancer logging free of Authorization and offered subprotocol headers.

The 1E comparison used five warm Chromium runs per version against nginx and the same deterministic provider. Post-1D → 1E medians were 766.8 → 342.6 ms to first visible text, 766.8 → 757.4 ms to the final visible answer, 220.37 → 220.21 ms to the provider's first delta, and 660.57 → 662.96 ms for provider generation. Retrieval was 39.94 → 49.64 ms with one search in each run. Citation validation was 0.07 → 0.09 ms and persistence was 4.77 → 4.96 ms. One abort sample per version closed local provider consumption in 14.63 → 5.26 ms. These are synthetic comparisons.

### Document lifecycle

The [anonymous-session foundation](docs/anonymous-sessions.md) initializes separate
temporary SQLite metadata alongside existing accounts. Its [cookie lifecycle API](docs/anonymous-session-api.md)
defaults to a one-hour inactivity timeout and requires exact configured origins.
It does not change document/chat ownership: existing protected endpoints require accounts.

The [ownership foundation](docs/ownership-foundation.md) defines typed server owner
contexts, scoped resource/selection checks and namespaces for later storage integration.
It exposes no anonymous document or query routes and migrates no account data.
The [termination coordinator](docs/session-termination.md) adds durable cleanup
claims and bounded cooperative cancellation for a single application process.

`POST /api/v1/documents/upload` returns `201` and the READY document. The upload reader enforces the configured 50 MiB default while copying and checks the PDF signature and readability independently of the supplied MIME type. Unreadable, encrypted, and image-only PDFs get a safe error. Upload authorization now runs before multipart parsing, including requests made directly to the backend. Endpoint authorization runs again after receiving the body so an account disabled during an upload cannot start document processing.

Admission counts actual streamed request bytes as well as checking Content-Length. Defaults are 52 MiB per single-upload body, 105 MiB per batch body and five PDFs per batch. Each form permits at most five non-file fields of 16 KiB each. The individual PDF limit remains 50 MiB; five maximum-size PDFs will not fit in one batch. Standard API bodies are limited to 1 MiB without limiting SSE response streaming.

Configure `SINGLE_UPLOAD_BODY_BYTES`, `BATCH_UPLOAD_BODY_BYTES`, `UPLOAD_MAX_FILES`, `UPLOAD_MAX_FIELDS`, `UPLOAD_MAX_FIELD_BYTES` and `JSON_BODY_BYTES` through the backend environment or Compose `.env`. Keep nginx body limits aligned when changing these values. nginx disables request buffering for upload routes and uses HTTP/1.1 upstream forwarding, allowing early backend rejection; it still has its own client buffers, connection costs and idle timeouts.

`UPLOAD_MAX_CONCURRENT` defaults to two admitted upload requests per application process, with no wait queue. Overload returns `503` with `Retry-After`; body-size violations return `413`. `UPLOAD_BODY_TIMEOUT_SECONDS` defaults to 120 seconds from admission's first body-read phase to the final body event, including waits between reads. This is a total receive deadline, separate from nginx's idle timeout. It does not impose a PDF parser, embedding or indexing execution deadline. Rejected, truncated, timed-out and disconnected bodies are rejected before document processing, and multipart temporary files are explicitly closed. A fully admitted upload can still finish shielded persistence after a later disconnect; parser hangs, process crashes, deployment-wide quotas and ingestion execution deadlines require further protection.

`POST /api/v1/documents/upload-multi` returns `201` when all files succeed and `207` when one or more files fail. Both responses include `succeeded`, `failed`, and one `outcomes` entry per input in request order. Each entry has `original_filename`, `document_id` when available, `status`, `success`, and optional `error_code` and `error_message`. Rejected input leaves no document record. An indexing error retains the valid PDF and its record so the owner can retry processing without uploading again.

Document states are `uploading`, `processing`, `ready`, `error`, and `deleting`. Only READY documents are eligible for new retrieval. Reprocessing replaces the selected document's vectors and verifies the resulting chunk IDs before setting READY. Per-document operation locks prevent simultaneous writes in the shared upload directory and release when their process exits. An interrupted processing row can be retried. The configured embedded Chroma deployment uses a single backend service and its persistent local volume.

Deletion first sets `deleting`, then verifies removal of the document's Chroma vectors and removes its stored PDF before deleting the MongoDB row. A cleanup failure returns `503` and leaves a retryable, non-retrievable record. Once deletion finishes, another request for the absent record returns `404`. Saved assistant messages retain their historical citations. If an upload connection is lost before a response, check the document list for its outcome before uploading again.

### Testing

Install the backend development dependencies with `pip install -r backend/requirements.txt -r backend/requirements-dev.txt`. Run `pytest` from `backend`. For live tests, set `BACKEND_URL` and `DOCMIND_AUTH_TEST_URL` to a disposable backend connected to test-only MongoDB, upload, and Chroma storage. Set `DOCMIND_RAG_TEST_MONGODB_URI` to a disposable MongoDB server for the citation persistence and transport tests. Those tests use a unique database, synthetic PDFs, and a deterministic provider.

From `frontend`, install dependencies with `npm ci` and Chromium with `npx playwright install chromium`. Start a disposable DocMind stack with a ready backend, test-only MongoDB, Chroma and upload storage, and embeddings enabled for PDF processing. Point `PLAYWRIGHT_BASE_URL` at its frontend origin. For the default loopback Docker Compose port, set `$env:PLAYWRIGHT_BASE_URL = 'http://localhost'` in PowerShell. Without this variable, Playwright uses `http://localhost:5173` and expects the frontend and its API proxy to already be running.

- `npm test` and `npm run test:e2e` run the same Playwright Chromium suite in `e2e/`. CI uses `npm run test:e2e`. Browser tests exercise live account, chat, and PDF workflows. Selected streaming, citation display, and response-handling cases use mocked responses.
- `npm run test:unit` runs Vitest once against JavaScript and TypeScript `*.test.*` and `*.spec.*` files under `src/`. The repository currently has zero Vitest unit or component tests. The command exits with an error when it finds no tests.
- `npm run typecheck`, `npm run lint`, and `npm run build` run the frontend static checks and production build.

## Project Structure

```
pdf-rag-chatbot/
├── backend/
│   ├── app/
│   │   ├── api/v1/          # Route handlers
│   │   ├── core/            # Security, exceptions
│   │   ├── models/          # Beanie document models
│   │   ├── schemas/         # Pydantic schemas
│   │   ├── services/        # Business logic
│   │   ├── utils/           # Logging
│   │   ├── config.py        # Settings
│   │   ├── database.py      # DB init
│   │   └── main.py          # App factory
│   ├── tests/               # (empty)
│   ├── Dockerfile
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── components/        # UI + Layout + Auth components
│   │   ├── pages/             # Login, Register, Chat, Documents, Settings
│   │   ├── hooks/             # useChats, useMessages, useDocuments
│   │   ├── contexts/          # AuthContext, ThemeContext
│   │   ├── services/          # API client
│   │   ├── types/             # TypeScript types
│   │   ├── lib/               # Utils, validators, query client
│   │   └── styles/            # Global CSS
│   ├── package.json
│   ├── vite.config.ts
│   └── tailwind.config.cjs
└── docker-compose.yml         # MongoDB + Redis + backend + frontend
```

---

## Development Roadmap

### Phase 1: Backend Implementation (Done)
- [x] FastAPI app factory with lifecycle management
- [x] MongoDB models (User, ChatSession, Message, DocumentMeta)
- [x] JWT authentication (register, login, refresh, logout)
- [x] Chat CRUD + message management
- [x] Document upload, processing, and vector store integration
- [x] RAG pipeline (LangChain: embed, split, retrieve, query)
- [x] Multi-provider LLM support (Gemini, Groq, Ollama, HuggingFace)
- [x] SSE streaming query endpoint
- [x] Health and readiness checks
- [x] Docker containerization

### Phase 2: Frontend Development (Done)
- [x] Project setup (Vite + React + TypeScript + TailwindCSS)
- [x] TypeScript type definitions
- [x] Axios API client with token refresh
- [x] App entry point (main.tsx) and routing (App.tsx)
- [x] UI component library (Button, Input, Card, Modal, Badge, Spinner, Textarea)
- [x] Layout components (Header, Sidebar, Layout wrapper)
- [x] Auth pages (Login, Register) + AuthContext + ProtectedRoute
- [x] Chat interface (MessageList, MessageInput, StreamingResponse, Markdown rendering)
- [x] Document management page (Upload, List, Delete, Reprocess)
- [x] Settings page (Profile, Theme toggle)
- [x] Custom hooks (useAuth, useChats, useMessages, useDocuments)
- [x] Theme support (light/dark/system mode)

### Phase 3: Integration & Polish (Done)
- [x] Connect frontend to backend
- [x] Fix CORS, auth flow, token refresh
- [x] Error boundaries and loading states
- [x] Performance optimization (code splitting, LLM provider caching, real streaming)

### Phase 4: Deployment (In Progress)
- [x] docker-compose.yml (MongoDB + Redis + Backend + Frontend)
- [x] E2E testing with Playwright
- [x] CI/CD pipeline (GitHub Actions)
- [ ] Production deployment

---

## Security Features

- **Authentication**: JWT with access + refresh tokens, bcrypt password hashing
- **Authorization**: Per-user data isolation, ownership verification
- **File Upload**: MIME type validation, size limits
- **API Security**: CORS configuration, input validation (Pydantic)
- **Data Protection**: No secrets in logs, secure token handling

---

## Future Enhancements

1. Multi-format support (DOCX, TXT, EPUB)
2. Advanced RAG (web search, document summarization)
3. Admin dashboard with user management
4. Usage analytics and monitoring
5. Mobile apps (React Native)
6. Cloud deployment (AWS/Azure/GCP)

---

## License

MIT License - see [LICENSE](LICENSE) for details.
