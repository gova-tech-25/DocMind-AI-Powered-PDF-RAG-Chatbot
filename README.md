# DocMind — AI-Powered PDF RAG Chatbot

A privacy-oriented document intelligence system using anonymous sessions, local embeddings, temporary document storage and retrieval-augmented generation.

**V1 is under active development.** The anonymous backend passed controlled local integration verification. The frontend shows the account-retirement transition, and anonymous resource routes are opt-in for local verification. Public deployment remains outside the verified scope.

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

DocMind uses temporary document workspaces. An explicit anonymous session gives a visitor a private place to work without creating a long-lived account. Expiration and revocation bound access, and cleanup removes session resources asynchronously. Local embeddings keep document and query vectors on the host and reduce reliance on external inference services.

| Verified anonymous backend capability | Behavior |
| --- | --- |
| Session access | Explicit creation, a server-issued secure cookie over HTTPS, exact Origin checks and CSRF protection for existing-session mutations. An active session can be restored after browser refresh or an application restart with its storage retained. |
| PDFs and indexing | Upload multiple owner-scoped PDFs. An explicit indexing request extracts page text, chunks it, computes local MiniLM embeddings and verifies the private Chroma index before the document becomes READY. |
| Conversations | A session can hold multiple temporary conversations, each with its own ordered selection of documents. |
| Query and persistence | Dense retrieval searches eligible selected documents. Retrieval-only mode is the default. Optional trusted local generation uses checked evidence and validated citation IDs. SSE delivers responses with original page references after the completed turn is saved atomically in SQLite. Matching completed requests can be replayed. |
| Resource lifecycle | Inactivity expiry or Clear Session cuts off access. The durable cleanup worker drains operations, removes owned resources, retries failed obligations and resumes interrupted work after restart. |

The anonymous workflow is available through the opted-in backend API and was verified through local browser integration harnesses. The React frontend shows the account-retirement transition.

## Architecture

Docker Compose runs the FastAPI backend and the React transition shell served by nginx. Backend traffic stays on the private Compose network. The trusted HTTPS overlay binds ingress to loopback and supplies the exact nginx proxy address. Anonymous cookie, Origin, CSRF and request-admission checks run before expensive resource work.

```mermaid
flowchart LR
    Browser["React transition shell"] --> Ingress["Loopback nginx"]
    Client["Opt-in anonymous API client"] --> Ingress
    Ingress --> API["FastAPI session and resource API"]
    API --> Metadata["Private SQLite: sessions, turns and cleanup journal"]
    API --> PDFs["Private PDF filesystem"]
    PDFs --> Index["pypdf and pinned local MiniLM"]
    Index --> Vectors["Owner-scoped Chroma"]
    Vectors --> Retrieval["Selected-document retrieval"]
    Retrieval --> Turns["Verified SQLite turn commit"]
    Retrieval --> Local["Optional trusted local generation"]
    Local --> Turns
    Turns --> Stream["SSE response and completion"]
    Stream --> Client
    Metadata --> Cleanup["Durable cleanup and restart recovery"]
    Cleanup --> PDFs
    Cleanup --> Vectors
```

Account routes, JWT sessions, the application WebSocket route and its ticket store, MongoDB, Beanie, PyMongo and Redis have been retired from the active backend. Existing account storage and historical volumes remain preserved. Uvicorn and other installed dependencies can still use their own WebSocket libraries. The planned anonymous workspace belongs to R7. The current UI shows the transition notice and clears old account credentials from browser storage.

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

| Layer | Local development stack |
| --- | --- |
| Frontend | React, TypeScript, Vite, Tailwind CSS and React Router |
| Backend | Python 3.13, FastAPI, Pydantic Settings, Uvicorn and SQLite |
| PDF and retrieval | pypdf, sentence-transformers, pinned MiniLM and embedded Chroma |
| Streaming and ingress | HTTP SSE, nginx and the trusted local TLS Compose overlay |
| Verification | pytest, Playwright, deterministic local provider fixtures and the offline evaluator self-test |

See [Python requirements](backend/requirements.txt), [dependency constraints](backend/constraints.txt), and the [frontend lockfile](frontend/package-lock.json).

## Local development

Use Docker with Compose for the verified private Linux storage layout, including on Windows. The TLS overlay requires Compose 2.24.4 or later. Native development uses Python 3.13 and Node.js 22. Use synthetic PDFs and isolated storage for verification.

### Docker Compose

From the checkout root, set `SECRET_KEY` in a private root `.env`. Use a unique value of at least 32 characters and keep it out of Git. The application uses it for session-bound CSRF signing. The default profile starts the transition UI and anonymous session foundation. The resource and generation gates default off.

```bash
docker compose config --quiet
docker compose up --build --wait --wait-timeout 420
docker compose exec -T frontend nginx -t
```

Open `http://localhost` or set `FRONTEND_PORT` to another loopback port. `GET /health` and `GET /api/v1/health/` are liveness endpoints. `GET /api/v1/health/ready` checks SQLite, shared Chroma, embeddings and any enabled private PDF or vector stores. Optional provider diagnostics do not determine readiness. Run `docker compose down` to retain the named volumes.

### Opt in to anonymous APIs over local HTTPS

Use a locally trusted certificate for the ingress hostname. Set `DOCMIND_TLS_CERT` and `DOCMIND_TLS_KEY` to certificate and key files outside the checkout. Specify the exact origin, including the port if HTTPS uses a port other than 443.

```dotenv
ANONYMOUS_SESSION_ALLOWED_ORIGINS=["https://localhost"]
ANONYMOUS_SESSION_ALLOW_INSECURE_LOCAL=false
ANONYMOUS_PDF_ENABLED=true
ANONYMOUS_INDEX_ENABLED=true
ANONYMOUS_CONVERSATIONS_ENABLED=true
ANONYMOUS_QUERY_ENABLED=true
ANONYMOUS_GENERATION_ENABLED=false
```

Use the existing cache for the approved MiniLM revision. Compose mounts the model cache at `/app/model-cache`. The checkpoint used a read-only cached snapshot with offline loading.

```bash
docker compose -f docker-compose.yml -f docker-compose.tls.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.tls.yml up --build --wait --wait-timeout 420
docker compose -f docker-compose.yml -f docker-compose.tls.yml exec -T frontend nginx -t
curl --fail https://localhost/api/v1/health/ready
```

Use the [session API](docs/anonymous-session-api.md) to create a session explicitly and retain its cookie. Supply the exact Origin and session-bound CSRF header where required. The overlay keeps the direct HTTP exception off. Use the same Compose files with `down` to stop the stack while retaining its volumes.

### Native backend and frontend

Create a private Python 3.13 environment, install the pinned CPU dependencies, and configure values from [backend/.env.example](backend/.env.example). Start from `backend/` so the settings loader can find that environment file.

```bash
python3.13 -m venv "${HOME}/.venvs/docmind-313"
source "${HOME}/.venvs/docmind-313/bin/activate"
python -m pip install --index-url https://download.pytorch.org/whl/cpu 'torch==2.13.0'
python -m pip install -r backend/requirements.txt
python -m pip check
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

Use the direct HTTP exception only with an exact loopback Origin and a direct loopback peer. For browser sessions through Compose, use the trusted HTTPS setup. In another terminal, run `npm ci` followed by `npm run dev` from `frontend/`. Vite proxies `/api` to the native backend. `VITE_API_URL` remains optional for compatible clients. See [runtime configuration](docs/runtime-configuration.md) for flags, storage paths and lifecycle settings.

### Retrieval-only and zero-paid-API policy

The default query mode returns selected-document evidence and citations using local embeddings. It requires no provider credentials or paid inference. Optional generation requires opt-in and a trusted local provider factory supplied to the application. The stock application supplies no such factory. The checkpoint used only deterministic local generation fixtures, made zero paid API calls, and used cached model weights.

## Resource containment

The opt-in anonymous resource API runs on one application process with stable, private Linux storage. The default limits are 50 MiB of input, 1,000 pages, 64,000 extracted characters per page, 4 million extracted characters and 4,096 chunks per document. The pypdf worker has a 15-second wall deadline, a 10-second CPU soft limit, a 384 MiB virtual address-space limit and a 16 MiB output limit.

SQLite reserves per-session and global logical capacity before costly work. Per-session defaults are eight documents, 100 MiB of PDF payload, 8 million extracted characters, 8,192 chunks and 8,192 vectors. Global defaults are 64 live sessions, 128 documents, 1 GiB of PDF payload, 32,768 chunks and 32,768 vectors. Upload, parser, embedding, indexing and query stages have separate concurrency limits. Recovery reconciles interrupted writes on startup and through the cleanup sweep. See [runtime configuration](docs/runtime-configuration.md#global-admission-and-storage-headroom).

## Verification and testing

| R4B.6 checkpoint verification | Fresh result |
| --- | --- |
| Backend | 651/651, zero skips. The full run includes six controlled process-crash cases. |
| Integrated gate | 18/18 Chromium SSE checks across cold and warm runs. Local HTTPS security and live Uvicorn overload, cancellation and permit recovery passed. |
| Contracts and tooling | Six unchanged OpenAPI profiles. Python 3.13.18 matched 141 active pins and passed pip check. Frontend typecheck, production build and offline evaluator self-test passed. |

| R3.8 checkpoint verification (historical) | Result |
| --- | --- |
| Backend | 571/571 with zero skips in one fresh full run |
| Browser | 36/36 Chromium SSE cases with five workers, and 8/8 frontend transition cases |
| Trusted HTTPS | 32 fresh R3.8 integration and cleanup cases, plus 84 inherited R3.6 cases |
| Lifecycle | 35 loopback Uvicorn scenarios and 150 repeated teardown checks |
| Contracts and packaging | Six exact OpenAPI profiles, lint (four existing warnings), typecheck, production build and offline evaluator self-test. The fresh Python 3.13.18 install matched all 141 active pins and passed pip check. |

Use isolated test storage and the pinned requirements. From the checkout root in the development environment, install the dev requirements after the runtime dependencies. Run the backend tests from `backend/`.

```bash
python -m pip install --index-url https://download.pytorch.org/whl/cpu 'torch==2.13.0'
python -m pip install -r backend/requirements.txt -r backend/requirements-dev.txt
python -m pip check
cd backend
python -m pytest tests
python eval_rag.py --selftest
```

For frontend checks, run `npm run lint`, `npm run typecheck` and `npm run build` from `frontend/`. Point `PLAYWRIGHT_BASE_URL` at the isolated frontend for `npm run test:e2e`. The separate five-worker SSE gate in `frontend/verification/anonymous-sse/` uses a trusted HTTPS fixture and deterministic provider. The offline evaluator self-test is the supported evaluator check. The historical live evaluator still targets retired account endpoints.

## Research direction and roadmap

**V1** establishes a traditional dense retrieval baseline using local embeddings and vector similarity. The controlled storage and query boundaries make it possible to compare retrieval approaches against the same document sets and relevance judgments.

**V2** is planned as adaptive, structure-aware hybrid retrieval inspired by STAIR, with contextual retrieval and a fallback for documents without reliable structure. V2 implementation starts after V1 completes. Future evaluation can compare retrieval precision, recall, mean reciprocal rank, nDCG, answer quality, citation accuracy, query latency, ingestion latency and resource use. Permanent metrics and benchmark infrastructure remain future work.

| Milestone | Scope | Status |
| --- | --- | --- |
| R0 | Architecture audit | COMPLETE |
| R4A | Security foundation | COMPLETE |
| R1 | Anonymous session management | COMPLETE |
| R2 | Temporary resource storage | COMPLETE |
| R3 | Anonymous runtime consolidation | COMPLETE. R3.8 integration, local Git checkpoint and cleanup verified. |
| R4B | Parser isolation and resource quotas | Local integration and Git checkpoint verified. Disposable host cleanup pending. Public release remains gated. |
| R5 | Traditional dense RAG optimization | PENDING |
| R6 | Permanent research metrics | PENDING |
| R7 | Frontend and dashboard | PENDING |
| R8 | Research evaluation framework | PENDING |
| R9 | V1 verification and release | PENDING |

## Known limitations

- Anonymous uploads, indexing, conversations, querying and generation remain opt-in. The browser currently shows the account-retirement transition. The anonymous workspace and dashboard are future R7 work.
- The historical Chromium cancellation timestamp discrepancy remains unresolved. The local composite SSE gate passed, including browser EOF, byte integrity, ASGI and nginx completion, cleanup and persistence checks. Production browser release verification remains open.
- Cleanup and cancellation coordination require one application process per private Linux store. Blocking work can outlast cooperative cancellation and retains its permits until it drains. Power-loss durability and cross-store atomicity remain unverified. Logical deletion does not guarantee forensic erasure.
- The PDF worker shares the application UID and filesystem and network namespaces. pypdf extracts embedded text. Scanned pages without text require a separate OCR workflow. Logical quotas count application payload and index units. Chroma files, SQLite WAL and temporary disk use can grow independently. The 256 MiB free-disk floor is an admission threshold. Use deployment-level hard disk quotas where required. See [PDF extraction limits](docs/runtime-configuration.md#pdf-extraction-limits) and [storage headroom](docs/runtime-configuration.md#global-admission-and-storage-headroom).
- The production ingress, automated certificate renewal and public-release gates remain open.

## Repository layout

```text
backend/
  app/api/v1/       Session and opt-in anonymous resource HTTP interfaces
  app/sessions/     Anonymous authorization, resources, retrieval and cleanup
  app/services/     Shared extraction, retrieval and provider services
  tests/            Backend regression and integration tests
  eval_rag.py       Evaluation helper and self-test
frontend/
  src/              React account-retirement transition shell
  e2e/              Playwright browser tests
  nginx/            TLS and ingress support
docs/              Architecture and feature contracts
docker-compose.yml
docker-compose.tls.yml
```

Further reading includes the [session model](docs/anonymous-sessions.md), [temporary SQLite resources](docs/temporary-resources.md), [PDF storage](docs/session-pdf-storage.md), [conversations and selections](docs/session-conversations.md), and [termination coordination](docs/session-termination.md). The earlier account-oriented README remains available through the [main branch and Git history](https://github.com/gova-tech-25/DocMind-AI-Powered-PDF-RAG-Chatbot/blob/main/README.md).
