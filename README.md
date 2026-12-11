# DocMind — AI-Powered PDF RAG Chatbot

A privacy-oriented document intelligence system using anonymous sessions, local embeddings, temporary document storage and retrieval-augmented generation.

**V1 is under active development.** The anonymous backend passed controlled local integration verification. The browser UI still uses account routes, the anonymous resource APIs are disabled by default, and the frontend migration and legacy backend removal are pending. Public deployment has not been approved.

## Contents

- [Overview and capabilities](#overview-and-capabilities)
- [Architecture](#architecture)
- [RAG pipeline](#rag-pipeline)
- [Session lifecycle](#session-lifecycle)
- [Technology stack](#technology-stack)
- [Local development](#local-development)
- [Verification and testing](#verification-and-testing)
- [Research direction and roadmap](#research-direction-and-roadmap)
- [Known limitations](#known-limitations)
- [Repository layout](#repository-layout)

## Overview and capabilities

DocMind retrieves relevant passages from uploaded PDFs and returns page references. Retrieval-augmented generation (RAG) gives an optional model bounded evidence from the selected documents so readers can check the answer against the source. Retrieval-only mode returns the evidence directly.

The project is moving from permanent user accounts toward temporary document workspaces. An explicit anonymous session gives a visitor a private place to work without creating a long-lived account. Expiration and revocation bound access, and cleanup removes session resources asynchronously. Local embeddings keep document and query vectors on the host and reduce reliance on external inference services.

| Verified anonymous backend capability | Behavior |
| --- | --- |
| Session access | Explicit creation, a server-issued secure cookie over HTTPS, exact Origin checks and CSRF protection for existing-session mutations. An active session can be restored after browser refresh or an application restart with its storage retained. |
| PDFs and indexing | Upload multiple owner-scoped PDFs. An explicit indexing request extracts page text, chunks it, computes local MiniLM embeddings and verifies the private Chroma index before the document becomes READY. |
| Conversations | A session can hold multiple temporary conversations, each with its own ordered selection of documents. |
| Query and persistence | Dense retrieval searches eligible selected documents. Retrieval-only mode is the default. Optional trusted local generation returns buffered output with validated citation IDs. SSE delivers responses with original page references after the completed turn is saved atomically in SQLite. Matching completed requests can be replayed. |
| Resource lifecycle | Inactivity expiry or Clear Session cuts off access. The durable cleanup worker drains operations, removes owned resources, retries failed obligations and resumes interrupted work after restart. |

The shipped React UI still exposes account sign-in, documents and chat. The anonymous workflow was verified through backend APIs and browser integration harnesses. The corresponding public UI is pending.

## Architecture

### Current transitional implementation

The two paths coexist in one FastAPI process and use separate resource namespaces. MongoDB remains required at startup and for readiness. Redis reports optional readiness diagnostics. The existing JWT account routes, account Chroma storage and ticket-authenticated WebSocket query remain present.

```mermaid
flowchart LR
    UI["React UI: current account experience"] --> Ingress["nginx or Vite proxy"]
    Client["Opt-in anonymous API client"] --> Ingress
    Ingress --> API["FastAPI"]
    API --> Account["Account API: JWT, REST, SSE and WebSocket tickets"]
    Account --> Mongo["MongoDB via Beanie and PyMongo"]
    Account --> AccountStore["Account uploads and account Chroma"]
    API --> Ready["Readiness diagnostics"]
    Ready --> Redis["Optional Redis diagnostic"]
    API --> Auth["Anonymous session cookie, Origin and CSRF"]
    Auth --> SQL["Private SQLite: registry, resources, turns and journal"]
    Auth --> PDFs["Private PDF filesystem"]
    PDFs --> Ingest["PDF extraction and page-aware ingestion"]
    Ingest --> MiniLM["Pinned local MiniLM for indexing"]
    MiniLM --> Vectors["Session-owned Chroma collections"]
    Auth --> Query["Selected-document retrieval"]
    Query --> QueryModel["Pinned local MiniLM for question embeddings"]
    QueryModel --> Match["Filter and rank selected chunks"]
    Vectors --> Match
    Match --> Generate["Optional trusted local generation"]
    Match --> Save["Verified completed-turn transaction"]
    Generate --> Save
    Save --> SQL
    Save --> SSE["SSE response and completion"]
    SSE --> Client
    SQL --> Clean["Durable cleanup worker"]
    Clean --> PDFs
    Clean --> Vectors
```

### Intended anonymous-only V1

The planned React workspace will use the anonymous cookie and SSE APIs directly. The target backend retains FastAPI, private SQLite, PDF storage, local MiniLM, Chroma and the cleanup worker behind nginx. Retiring legacy account routes, JWT sessions, MongoDB, Beanie, Redis diagnostics and WebSockets requires separate migration work and an approved data-preservation plan. The production frontend migration is still pending.

## RAG pipeline

```mermaid
flowchart TD
    Upload["Upload PDF to the owned private store"] --> Index["Explicit index request"]
    Index --> Extract["Extract text per original PDF page"]
    Extract --> Split["Split text without crossing page boundaries"]
    Split --> Encode["Embed locally with MiniLM"]
    Encode --> Store["Write and verify owned Chroma records"]
    Store --> Publish["Publish READY in SQLite"]

    Question["Question and request ID"] --> Authorize["Authorize the active session"]
    Authorize --> Start["SSE start after operation admission"]
    Start --> Selection["Validate the owned conversation and READY selection"]
    Selection --> Embed["Embed the question locally"]
    Embed --> Dense["Dense retrieval within selected documents"]
    Publish -.-> Dense
    Dense --> Context["Validated passages and page metadata"]
    Context --> Retrieve["Prepare retrieval-only result"]
    Context --> Generate["Optional local generation and citation validation"]
    Retrieve --> Commit["Persist the completed turn in SQLite"]
    Generate --> Commit
    Commit --> Deliver["Recheck authorization and delivery state"]
    Deliver --> SSE["SSE response then complete"]
```

| Anonymous retrieval parameter | Implementation |
| --- | --- |
| Embedding model | `sentence-transformers/all-MiniLM-L6-v2`, CPU, 384 L2-normalized dimensions |
| Model revision | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` |
| PDF chunking | Recursive character splitting, up to 1,000 characters, target overlap of 200. Pages remain separate. Citations use the original one-based page number. |
| Similarity and Top-K | Chroma HNSW with squared L2 distance, nearest first, at most four chunks per anonymous query. |
| Selection | One ordered snapshot of 1–16 compatible READY documents, with at most 16,384 indexed chunks in total. Checks combine owner namespace, selected IDs and index fingerprint. Empty, stale and ineligible selections fail closed. |
| Query behavior | Retrieval mode uses the submitted question without rewriting. A valid search with no matches returns `no_evidence`. Generation uses checked passages and can use up to four preceding owned user questions as reference context. |

A query may emit `start` while work is in progress. The SQLite write checks authorization, conversation and selected-index state and stores both messages, citations and replay state together. The server emits `response` and `complete` only after that write or a validated replay, with additional delivery checks. A connection can drop after commit, so a matching retry can recover the saved pair. Changed inputs require a new request ID.

See the [indexing contract](docs/session-vector-index.md) and [anonymous query and SSE contract](docs/session-query.md).

## Session lifecycle

```mermaid
flowchart TD
    Active["Active session"] -->|Inactivity deadline| Terminal["Expired or revoked: immediate access denial"]
    Active -->|Explicit Clear Session| Terminal
    Terminal --> Pending["Durable cleanup job"]
    Pending --> Drain["Signal cancellation and drain owned operations"]
    Drain --> Files["Delete owned PDFs and partial uploads"]
    Files --> Vectors["Delete the owned Chroma collection"]
    Vectors --> Verify["Verify external resource absence"]
    Verify --> DB["Delete visitor rows in one SQLite transaction"]
    DB --> Done["Verify row absence and mark cleanup complete"]
    Drain -.-> Retry["Retain recovery metadata and retry with backoff"]
    Files -.-> Retry
    Vectors -.-> Retry
    Verify -.-> Retry
    DB -.-> Retry
    Retry --> Pending
```

The default inactivity window is one hour. Explicit activity renews it. A refresh can restore an active cookie and its session without extending the deadline. An expired or revoked session cannot be restored. A newly created session gets a new owner identity and cannot inherit the earlier session's resources.

Access denial takes effect before asynchronous physical cleanup completes. SQLite and Chroma deletion can leave storage remnants, and filesystem deletion does not guarantee secure forensic erasure. The [session API](docs/anonymous-session-api.md) and [cleanup contract](docs/session-cleanup.md) describe retention, retries and restart recovery.

## Technology stack

| Layer | Current development stack |
| --- | --- |
| Frontend | React 18.3.1, TypeScript 5.9.3, Vite 5.4.21, Tailwind CSS, TanStack Query, Axios and React Router |
| Backend | Python 3.13, FastAPI 0.166.0, Pydantic 2.13.4, Uvicorn and SQLite |
| Transitional account dependencies | MongoDB 7, Beanie 2.0.0, PyMongo, JWT and optional Redis diagnostics |
| PDF and retrieval | pypdf 7.3.1, sentence-transformers 5.6.1, local MiniLM and ChromaDB 1.5.9 |
| Provider adapters | Ollama, Gemini, Groq and Hugging Face for the account path. Anonymous generation uses an explicitly supplied trusted local provider factory. |
| Infrastructure and tests | Docker Compose, nginx, trusted TLS ingress, SSE, pytest 8.2.1, Playwright 1.62.1 and local integration harnesses |

The intended post-R3 backend keeps FastAPI, SQLite, private PDF storage, local MiniLM, Chroma and SSE. React and TypeScript remain the frontend stack, with the anonymous UI delivered in a later milestone. Python and frontend dependency versions come from the [Python requirements](backend/requirements.txt) and [frontend lockfile](frontend/package-lock.json).

## Local development

Use Git, Docker with Compose, and a trusted local TLS certificate for anonymous API verification. Compose 2.24.4 or later is required for the TLS overlay. Native development uses Python 3.13, Node.js 22 and a reachable MongoDB 7 instance. Use synthetic PDFs and disposable test storage. The verified anonymous PDF filesystem configuration is private Linux storage. Docker provides that environment on Windows.

```bash
git clone --branch v1-anonymous https://github.com/gova-tech-25/DocMind-AI-Powered-PDF-RAG-Chatbot.git
cd DocMind-AI-Powered-PDF-RAG-Chatbot
```

### Docker Compose

Create a private root `.env` and set `SECRET_KEY` to a unique value of at least 32 characters. Generate it locally with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and keep it out of Git. Optional backend values are documented in [backend/.env.example](backend/.env.example). For ordinary account UI development, leave anonymous resource features disabled and run:

```bash
docker compose config --quiet
docker compose up --build --wait --wait-timeout 420
docker compose exec -T frontend nginx -t
```

Open `http://localhost`, or set `FRONTEND_PORT` for another loopback port. Compose starts MongoDB, Redis, FastAPI and nginx. MongoDB and Redis stay on Docker networks. The initial embedding warm-up may download model weights. `GET /health` and `GET /api/v1/health/` are liveness checks. `GET /api/v1/health/ready` checks MongoDB, Chroma and embeddings. Redis and provider status are reported separately. For a normal shutdown, run `docker compose down` to retain named volumes.

### Opt in to anonymous APIs over local HTTPS

Use a trusted certificate for `localhost`. Set `DOCMIND_TLS_CERT` and `DOCMIND_TLS_KEY` in the private root `.env` to the paths of the chain and key outside the checkout. Add the following environment settings. If you change `HTTPS_PORT` from 443, include the port in the allowed origin.

```dotenv
ANONYMOUS_SESSION_ALLOWED_ORIGINS=["https://localhost"]
ANONYMOUS_SESSION_ALLOW_INSECURE_LOCAL=false
ANONYMOUS_PDF_ENABLED=true
ANONYMOUS_INDEX_ENABLED=true
ANONYMOUS_CONVERSATIONS_ENABLED=true
ANONYMOUS_QUERY_ENABLED=true
ANONYMOUS_GENERATION_ENABLED=false
```

Anonymous indexing loads the exact pinned snapshot from the local model cache. For a fresh model cache, build the backend image and provision that revision before starting the app. Downloading weights is a provisioning step. Indexing and queries run locally.

```bash
docker compose build backend
docker compose run --rm --no-deps --entrypoint python backend -c 'from huggingface_hub import snapshot_download; snapshot_download("sentence-transformers/all-MiniLM-L6-v2", revision="1110a243fdf4706b3f48f1d95db1a4f5529b4d41")'
docker compose -f docker-compose.yml -f docker-compose.tls.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.tls.yml up --build --wait --wait-timeout 420
docker compose -f docker-compose.yml -f docker-compose.tls.yml exec -T frontend nginx -t
curl --fail https://localhost/api/v1/health/ready
```

Use the [session API](docs/anonymous-session-api.md) to create a session through a client that retains the cookie and supplies the exact Origin and session-bound CSRF header where required. The Compose TLS overlay publishes HTTPS on loopback and keeps the insecure session exception off. For shutdown with the overlay, use `docker compose -f docker-compose.yml -f docker-compose.tls.yml down`.

Optional anonymous generation requires `ANONYMOUS_GENERATION_ENABLED=true` and a deployment app that passes `anonymous_local_provider_factory` to `create_application`. The stock app supplies no factory. Changing account provider variables such as `LLM_PROVIDER`, `OLLAMA_BASE_URL` or `OLLAMA_MODEL` does not enable anonymous generation. Retrieval-only mode works without a provider.

### Native backend and frontend

From the checkout root on Linux, prepare a private backend environment and set `SECRET_KEY` in the copied `backend/.env`. Set `MONGODB_URI` if MongoDB is not at the sample loopback address. Run the Docker HTTPS workflow for the verified anonymous filesystem and cookie configuration.

```bash
python3.13 -m venv "${HOME}/.venvs/docmind-313"
source "${HOME}/.venvs/docmind-313/bin/activate"
python -m pip install --index-url https://download.pytorch.org/whl/cpu 'torch==2.13.0'
python -m pip install -r backend/requirements.txt
test -f backend/.env || cp backend/.env.example backend/.env
```

After configuring the environment, start the backend from `backend/`.

```bash
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

In a separate terminal from the checkout root, start the frontend. Open `http://localhost:5173`. Vite proxies `/api` to port 8000, and direct backend API docs are available at `http://127.0.0.1:8000/docs`. For a separately hosted API, configure `VITE_API_URL` and the matching backend CORS settings. Stop the native servers with Ctrl+C.

```bash
cd frontend
npm ci
npm run dev
```

### No mandatory paid inference

Local MiniLM and retrieval-only operation require no paid inference API. The optional anonymous generation path uses a trusted local provider and has no automatic paid fallback. R2 verification used a deterministic provider and spent zero on paid APIs. Hosting and optional external account providers can have separate costs.

## Verification and testing

| R2 checkpoint verification | Result |
| --- | --- |
| Acceptance criteria | 357/357 |
| Full backend and focused regression | 644/644 on each of two runs, plus 246/246 focused |
| Cleanup and process lifecycle | 5/5 supplemental recovery checks, 150/150 repeated teardown, 35 real Uvicorn lifecycle cycles |
| Browser and HTTPS | 98/98 historical Chromium and HTTPS checks, 18/18 integrated lifecycle checks |
| Playwright account UI | 24/24 with one worker. Two parallel runs each reached 23/24 and timed out in the same account-streaming test. Root cause remains unresolved and is accepted for the local checkpoint only. |
| Dependency and static checks | 149/149 pins, lint, typecheck, build, pip check and evaluation self-test passed |

Run backend tests from the checkout root using the local Python environment. For live integration, set `BACKEND_URL` and `DOCMIND_AUTH_TEST_URL` to a disposable backend and `DOCMIND_RAG_TEST_MONGODB_URI` to disposable MongoDB. Use test-only upload and Chroma storage. Infrastructure-dependent tests need those fixtures for the full baseline.

```bash
python -m pip install -r backend/requirements.txt -r backend/requirements-dev.txt
python -m pip check
cd backend
python -m pytest tests
python eval_rag.py --selftest
```

For browser verification, point `PLAYWRIGHT_BASE_URL` at the disposable frontend origin and trust its certificate if using HTTPS. Run from `frontend/`.

```bash
npm ci
npx playwright install chromium
npm run lint
npm run typecheck
npm run build
npm run test:e2e -- --workers=1
```

`npm test` also runs the Playwright suite. The `test:unit` script is wired to Vitest and currently has no unit or component test files.

## Research direction and roadmap

**V1** establishes a traditional dense retrieval baseline using local embeddings and vector similarity. The controlled storage and query boundaries make it possible to compare retrieval approaches against the same document sets and relevance judgments.

**V2** is planned as adaptive, structure-aware hybrid retrieval inspired by STAIR, with contextual retrieval and a fallback for documents without reliable structure. V2 implementation starts after V1 completes. Future evaluation can compare retrieval precision, recall, mean reciprocal rank, nDCG, answer quality, citation accuracy, query latency, ingestion latency and resource use. Permanent metrics and benchmark infrastructure remain future work.

| Milestone | Scope | Status |
| --- | --- | --- |
| R0 | Architecture audit | COMPLETE |
| R4A | Security foundation | COMPLETE |
| R1 | Anonymous session management | COMPLETE |
| R2 | Temporary resource storage | COMPLETE |
| R3 | Backend simplification | PENDING |
| R4B | Parser isolation and resource quotas | PENDING |
| R5 | Traditional dense RAG optimization | PENDING |
| R6 | Permanent research metrics | PENDING |
| R7 | Frontend and dashboard | PENDING |
| R8 | Research evaluation framework | PENDING |
| R9 | V1 verification and release | PENDING |

**4 of 11 milestones complete (36.4%).** This measures completed milestones and does not estimate time or effort remaining.

## Known limitations

- Anonymous resource APIs remain default-off. The production frontend migration and removal of legacy account infrastructure are pending.
- The parallel Playwright account-streaming timeout remains unresolved. Real-model answer quality was not measured in R2. Generated results are buffered before SSE delivery.
- Cleanup was verified for a single application process. Blocking work can outlast cooperative cancellation. SQLite, Chroma and the filesystem have separate transaction boundaries.
- Logical deletion can leave storage remnants. Text-only PDF extraction cannot index scanned pages without embedded text. Parser isolation, aggregate quotas and permanent research metrics remain pending.
- Public deployment remains blocked.

## Repository layout

```text
backend/
  app/api/v1/       Account and opt-in anonymous HTTP interfaces
  app/sessions/     Anonymous authorization, resources, retrieval and cleanup
  app/services/     Shared extraction, retrieval and provider services
  tests/            Backend regression and integration tests
  eval_rag.py       Evaluation helper and self-test
frontend/
  src/              Current React account UI
  e2e/              Playwright browser tests
  nginx/            TLS and ingress support
docs/              Architecture and feature contracts
docker-compose.yml
docker-compose.tls.yml
```

Further reading includes the [session model](docs/anonymous-sessions.md), [temporary SQLite resources](docs/temporary-resources.md), [PDF storage](docs/session-pdf-storage.md), [conversations and selections](docs/session-conversations.md), and [termination coordination](docs/session-termination.md). The earlier account-oriented README remains available through the [main branch and Git history](https://github.com/gova-tech-25/DocMind-AI-Powered-PDF-RAG-Chatbot/blob/main/README.md).
