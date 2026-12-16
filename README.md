<h1 align="center">DocMind</h1>

<p align="center"><strong>Ask questions about your PDFs and trace the answers back to the page.</strong></p>

<p align="center">DocMind V1 is a privacy-conscious PDF workspace and a reproducible baseline for traditional dense retrieval-augmented generation (RAG).</p>

<p align="center">
  <img src="https://img.shields.io/badge/V1-v1.0.0-0F766E" alt="V1 local checkpoint v1.0.0">
  <img src="https://img.shields.io/badge/Retrieval-Dense%20Top--4-0F766E" alt="Dense retrieval, Top-K four">
  <img src="https://img.shields.io/badge/Frontend-React-334155" alt="React frontend">
  <img src="https://img.shields.io/badge/Backend-FastAPI-334155" alt="FastAPI backend">
</p>

<p align="center">
  <a href="#getting-started">Getting started</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#research-and-performance">Benchmarks</a>
</p>

> **V1 release status** Approved for controlled local retrieval-only use over trusted loopback HTTPS. Public deployment remains blocked. `v1.0.0` is a local Git tag. [Deployment readiness](docs/R9-READINESS.md)

## Overview

Finding an answer across several PDFs often means manually checking each document and page. DocMind indexes uploaded PDFs, searches the documents you select, and returns relevant passages with page-level citations. Visitors work in temporary anonymous sessions, and the default retrieval path runs on local embeddings without a generation service.

V1 also provides the control for future retrieval research. Frozen fixtures, explicit relevance judgments and separate retrieval and generation measurements make it possible to compare changes without conflating search quality with answer quality.

## Key features

| Capability | What V1 delivers |
| --- | --- |
| Anonymous workspace | Start without an account, restore an active session after refresh, and end it explicitly. Automatic expiry cuts off access and starts cleanup. |
| PDF management | Upload multiple PDFs, index them, and select the ready documents for each conversation. Local MiniLM embeddings drive semantic search within that selection. |
| Evidence and answers | Retrieval-only responses show passages directly. An optional trusted local generator can use budgeted evidence and return validated excerpts with document and page citations. |
| Conversations and metrics | Server-sent events (SSE) deliver chat results. Per-query panels expose available latency, evidence and token measurements to the session owner. |
| Research analytics | The optional dashboard presents suppressed weekly aggregates and approved benchmark summaries. Frozen fixtures support controlled retrieval and generation evaluation. |

## Screenshots

Existing local verification captures use synthetic or approved benchmark fixtures.

**Chat and page citations**

<p align="center">
  <img src="docs/assets/r74-desktop.png" width="900" alt="DocMind conversation workspace with selected documents, retrieved passages and page citations">
</p>

**PDF management and document selection**

<p align="center">
  <img src="docs/assets/r73-desktop.png" width="900" alt="DocMind document management with PDF upload, processing status and query selection controls">
</p>

<details>
<summary><strong>Research analytics dashboard</strong></summary>

<p align="center">
  <img src="docs/assets/r76-desktop.png" width="900" alt="DocMind analytics dashboard with sealed weekly aggregates, latency distributions and versioned benchmark results">
</p>

</details>

## Architecture

```mermaid
flowchart TB
    UI["React workspace and analytics"] <-->|"HTTPS and SSE"| Edge["Loopback nginx"]
    Edge <--> API["FastAPI session and resource API"]
    API --> Session["Private SQLite sessions, turns and cleanup"]
    API --> PDF["Session-owned PDFs"]
    PDF --> Worker["Isolated pypdf worker and chunking"]
    Worker --> Embed["Local MiniLM embeddings"]
    API --> Search["Selected-document dense retrieval"]
    Search --> Embed
    Embed --> Vectors["Owner-scoped Chroma"]
    Search -->|"Searches"| Vectors
    Search -->|"Optional"| Gen["Trusted local generation and citation validation"]
    Gen --> Session
    API -.-> Writer["Optional bounded research writer"]
    Writer --> Research["Separate research SQLite"]
    API -.-> Adapter["Opt-in read-only analytics adapter"]
    Adapter --> Socket["Private Unix-socket metrics API"]
    Socket --> Research
```

The standard Compose profile keeps the backend private and the analytics adapter off. When explicitly configured, the adapter can read sealed weekly aggregates and approved benchmark summaries through the private socket. Per-query metrics stay within the visitor's session. [Runtime configuration](docs/runtime-configuration.md) · [Analytics contract](docs/R76-REPORT.md)

## RAG pipeline

```mermaid
flowchart TD
    subgraph Ingest["1. Index the PDF"]
        Upload["Upload PDF"] --> Extract["Extract text in a bounded worker"]
        Extract --> Chunk["Split within original page boundaries"]
        Chunk --> Vectorize["Embed chunks with MiniLM"]
        Vectorize --> Ready["Verify Chroma vectors and mark the document ready"]
    end

    subgraph Query["2. Ask a question"]
        Ask["Question and selected ready documents"] --> Match["Embed the question and rank eligible chunks"]
        Match --> Evidence["Keep up to four passages with page metadata"]
        Evidence --> Direct["Return retrieved evidence"]
        Evidence -->|"Optional generation"| Pack["Fit whole passages into the context budget"]
        Pack --> Ground["Generate and validate cited excerpts"]
        Direct --> Save["Commit the turn and citations to SQLite"]
        Ground --> Save
        Save --> Stream["Deliver the result over SSE"]
    end

    Ready -->|"Eligible index"| Match
```

V1 uses 384-dimensional L2-normalized `sentence-transformers/all-MiniLM-L6-v2` embeddings and squared L2 similarity. The recursive splitter uses 1,000-character chunks with a target overlap of 200. Retrieval keeps the nearest four eligible chunks without a fixed score cutoff or a reranking stage. When generation is enabled, the server verifies source IDs and verbatim excerpts against the passages in the prompt before delivering the completed turn. [Vector index](docs/session-vector-index.md) · [Query and SSE contract](docs/session-query.md)

## Technology stack

| Layer | Technologies |
| --- | --- |
| Frontend | React, TypeScript, Vite, Tailwind CSS, React Router |
| Backend | Python 3.13, FastAPI, Pydantic Settings, Uvicorn, SSE |
| PDF and AI/ML | pypdf, sentence-transformers, MiniLM, LangChain provider adapters |
| Storage | SQLite for sessions, conversations and separate opt-in research metrics. Chroma for vectors and private filesystem storage for PDFs. |
| Infrastructure | Docker Compose and nginx with a trusted local TLS profile |
| Verification | pytest, Vitest, Playwright Chromium and offline benchmark evaluators |

## Research and performance

### Frozen dense retrieval baseline

`docmind-dense-v1.0.0` has 23 questions split into seven calibration and 16 held-out cases. These Top-4 macro averages cover the six calibration and 12 held-out questions with relevance labels. No-evidence cases are evaluated separately. [R5.1 methods and results](docs/R51-REPORT.md) · [Frozen baseline JSON](backend/tests/baselines/dense_v1_0.json)

| Split | Precision@4 | Recall@4 | Hit Rate@4 | MRR@4 | nDCG@4 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Calibration | 0.333 | 1.000 | 1.000 | 0.889 | 0.917 |
| Held out | 0.333 | 1.000 | 1.000 | 1.000 | 1.000 |

Controlled lookup latency at Top-4 was 56.6 ms median and 85.1 ms p95 on calibration, and 73.6 ms median and 109.7 ms p95 on the holdout. These warm fixture measurements cover query encoding, selection and rank validation, and vector lookup. They exclude ingestion, HTTP and generation. The separate R5.2 cutoff and R5.3 deduplication and refill experiments left production retrieval unchanged. [Threshold study](docs/R52-REPORT.md) · [Deduplication study](docs/R53-REPORT.md)

### Controlled generation evaluation

The separate R8 run used Groq `openai/gpt-oss-120b` with the frozen evidence. It does not represent the default visitor runtime. [R8 case judgments and scoring](docs/R8-REPORT.md)

| Measure | Observed result | Evaluation |
| --- | ---: | --- |
| Validated generation | 15/23 (65.2%) | Recorded outcomes, including two correct abstentions. The other eight returned retrieval only. |
| Strict answer correctness | 12/13 (92.3%) | AI-assisted review of generated answers against full evidence. One additional answer was partial. |
| End-to-end semantic success | 14/23 (60.9%) | AI-assisted review, including correct abstentions and counting retrieval-only outcomes in the denominator. |
| Citation attribution | 14/14 cited excerpts | Automated source and passage matching. One preview omitted the supporting sentence even though the full citation was correct. |

Independent human validation is deferred. These results describe a small controlled fixture.

### Regression evidence

| Checkpoint | Verified scope |
| --- | --- |
| R7.6 | 767 backend tests, 56 frontend unit tests, five live local HTTPS scenario groups and six OpenAPI profiles. [Integration evidence](docs/R76-REPORT.md#verification-and-closure) |
| R7.7 | Production build and type checking, plus 26 Chromium cases using fixture-backed responses. [Browser checkpoint](docs/R77-REPORT.md) |
| R8 | 39 unique targeted tests across Windows and Linux. The final Linux run covered 30 of those tests. [Regression scope](docs/R8-REPORT.md#verification-limits-and-handoff) |

## Getting started

**Prerequisites.** Use Docker Engine or Docker Desktop in Linux-container mode with Docker Compose 2.24.4 or later, a locally trusted certificate for `localhost`, private writable storage, and the approved MiniLM snapshot already available in the Compose model-cache volume. Compose mounts `backend_model_cache` at `/app/model-cache`. The verified release uses one backend process.

From the V1 checkout root, create a private `.env` with the settings below. Replace the example values with a unique signing secret of at least 32 characters and paths to your local certificate chain and key. Store the TLS files outside the checkout. Use the exact browser origin, including the port if you change `HTTPS_PORT`.

```dotenv
SECRET_KEY=<replace-with-a-unique-secret>
DOCMIND_TLS_CERT=/path/to/localhost-fullchain.pem
DOCMIND_TLS_KEY=/path/to/localhost-key.pem
ANONYMOUS_SESSION_ALLOWED_ORIGINS=["https://localhost"]
ANONYMOUS_PDF_ENABLED=true
ANONYMOUS_INDEX_ENABLED=true
ANONYMOUS_CONVERSATIONS_ENABLED=true
ANONYMOUS_QUERY_ENABLED=true
ANONYMOUS_GENERATION_ENABLED=false
```

```bash
docker compose -f docker-compose.yml -f docker-compose.tls.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.tls.yml up --build --wait --wait-timeout 420
curl --fail https://localhost/api/v1/health/ready
```

Open [https://localhost](https://localhost), start an anonymous session, upload and index a text-based PDF, select it, and ask a question. Retrieval-only use needs no model API credentials. Stop the stack with `docker compose -f docker-compose.yml -f docker-compose.tls.yml down` to retain its named volumes.

<details>
<summary><strong>Local profile details</strong></summary>

The base HTTP profile binds to loopback for the shell and health checks. Use the TLS overlay for document and chat workflows. The standard profiles leave research storage and the browser analytics adapter off. See the [runtime configuration](docs/runtime-configuration.md) and [optional analytics configuration](docs/R76-REPORT.md#adapter-and-release-boundary).

</details>

## Privacy and security

- Anonymous workspaces use HTTPS cookies, exact Origin checks and session-bound CSRF protection. Documents, vectors and conversations are scoped to their owner.
- The default expiry is **one hour of inactivity**. Passive restoration and metrics reads leave the deadline alone. Expiry or explicit termination blocks access and starts cleanup with retries and restart recovery. Logical deletion provides no guarantee of forensic erasure.
- Optional research storage holds allowlisted, sanitized observations separately from visitor data. Sanitized events are retained for 30 days and aggregates for 365 days. The dashboard uses coarse buckets and small-cohort suppression.
- Parser and quota controls bound work in the supported local profile. Scanned PDFs without embedded text require OCR outside DocMind. The PDF worker shares the application UID and namespaces. [Resource limits](docs/runtime-configuration.md#global-admission-and-storage-headroom)

**Public release gates remain open.** Public use requires a patched ingress with verified TLS renewal, hard resource and storage limits including a separate research filesystem quota, target recovery checks, and resolution of the Chromium post-EOF cancellation discrepancy. Keep the current ingress on loopback. [Release blockers](docs/R9-READINESS.md#outstanding-items)

## Project structure

```text
backend/
  app/api/v1/       Session and resource APIs
  app/sessions/     Owner-scoped storage, retrieval and cleanup
  app/services/     PDF, embedding and generation services
  app/research/     Private metrics and benchmark contracts
  tests/            Regression suites and frozen fixtures
frontend/
  src/features/     Workspace, chat, documents, metrics and analytics
  e2e/              Browser scenarios
  nginx/            Local TLS ingress configuration
docs/
  assets/           Verified UI captures
docker-compose.yml
docker-compose.tls.yml
```

## Roadmap

| Version | Scope |
| --- | --- |
| **V1 · complete** | Traditional dense retrieval with a local PDF workspace and a frozen research baseline. |
| **V2 · planned** | STAIR-inspired retrieval, contextual retrieval and hybrid search. Compare against V1 using matched datasets, split definitions, quality metrics, latency and resource use. [V1-to-V2 handoff](docs/V1-TO-V2-HANDOFF.md) |

## Documentation and author

- [Runtime configuration](docs/runtime-configuration.md) · [Anonymous session API](docs/anonymous-session-api.md) · [Frontend architecture](docs/R7-FRONTEND-ARCHITECTURE.md)
- [Frozen retrieval study](docs/R51-REPORT.md) · [Generation evaluation](docs/R8-REPORT.md) · [Local deployment readiness](docs/R9-READINESS.md)
- [Author on GitHub · gova-tech-25](https://github.com/gova-tech-25) · [DocMind repository](https://github.com/gova-tech-25/DocMind-AI-Powered-PDF-RAG-Chatbot)
