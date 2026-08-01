# DocMind - AI-Powered PDF RAG Chatbot

> AI-powered conversational platform that processes PDFs and provides contextual Q&A using Retrieval-Augmented Generation (RAG). Built with a FastAPI backend, React + TypeScript frontend, MongoDB, and ChromaDB.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688)
![React](https://img.shields.io/badge/frontend-React%2018%20%2B%20TypeScript-61DAFB)
![MongoDB](https://img.shields.io/badge/database-MongoDB-47A248)
![ChromaDB](https://img.shields.io/badge/vector%20store-ChromaDB-orange)

---

## Project Overview

This project converts the original Streamlit-based PDF RAG Chatbot into a production-ready fullstack web application with a decoupled frontend and backend architecture.

---

## Progress

**Overall Completion: ~35%**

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
| **Frontend UI Components** | Not Started | 0% | No components, pages, hooks, or contexts built yet |
| **Frontend Styling** | Not Started | 0% | TailwindCSS configured but no styles written |
| **Docker Compose** | Not Started | 0% | No docker-compose.yml yet |
| **Testing** | Not Started | 0% | No tests written |
| **CI/CD** | Not Started | 0% | No pipeline configured |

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

### Frontend - What's Built (2 files)

```
frontend/src/
├── services/api.ts      # Axios client (auth, chat, document, health services)
└── types/index.ts       # TypeScript interfaces for all domain objects
```

**Frontend still needs:** main.tsx, App.tsx, all components (30+), all pages (7), all hooks (6), contexts, styling, routing.

### Known Backend Issues

- Duplicate `create_application()` in `main.py` (lines 44 and 125)
- Missing `List` import in `documents.py` (multi-upload will crash)
- WebSocket endpoint has hardcoded `user_id` (not production-ready)
- Streaming is simulated (token splitting, not true LLM streaming)
- Token blacklist is in-memory (Redis not wired yet)

---

## Tech Stack

| Layer | Stack |
|---|---|
| **Frontend** | React 18, TypeScript, Vite, TailwindCSS, Radix UI, TanStack Query, Axios |
| **Backend** | FastAPI (Python, async), Uvicorn |
| **Database** | MongoDB (Beanie ODM, Motor async driver) |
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
| GET | `/health/` | Health check | Public |
| GET | `/health/ready` | Readiness check | Public |

Interactive docs at `http://localhost:8000/docs`

---

## Getting Started

### Prerequisites

- Python 3.10+
- MongoDB 7.0+
- Node.js 18+ (for frontend)
- An LLM API key (Gemini, Groq, or HuggingFace)

### Backend Setup

```bash
cd backend

# Install dependencies
pip install -r requirements.txt

# Create .env file (see .env.example)
cp .env.example .env
# Edit .env with your keys

# Start MongoDB (if running locally)
mongod --dbpath /tmp/mongodb

# Run the server
uvicorn app.main:app --reload
```

### Frontend Setup

```bash
cd frontend

# Install dependencies
npm install

# Run dev server
npm run dev
```

Frontend runs on `http://localhost:5173` and proxies API requests to the backend on port 8000.

### Environment Variables

See `backend/.env.example` for the full list. Key variables:

```env
# MongoDB
MONGODB_URI=mongodb://localhost:27017
MONGODB_DB=pdf_chatbot

# Auth
SECRET_KEY=your-secret-key-min-32-chars
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30

# LLM (choose one)
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_key

# ChromaDB
CHROMA_PERSIST_DIR=./vectorstore
```

---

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
│   │   ├── services/        # API client
│   │   ├── types/           # TypeScript types
│   │   ├── components/      # (planned)
│   │   ├── pages/           # (planned)
│   │   ├── hooks/           # (planned)
│   │   └── contexts/        # (planned)
│   ├── package.json
│   ├── vite.config.ts
│   └── tailwind.config.cjs
├── pdf-chatbot/             # Original Streamlit app
│   ├── src/                 # Original RAG modules
│   └── app.py               # Streamlit UI
└── FULLSTACK_REQUIREMENTS.md # Full project spec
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

### Phase 2: Frontend Development (In Progress)
- [x] Project setup (Vite + React + TypeScript + TailwindCSS)
- [x] TypeScript type definitions
- [x] Axios API client with token refresh
- [ ] App entry point (main.tsx) and routing (App.tsx)
- [ ] UI component library (Button, Input, Card, Modal, etc.)
- [ ] Layout components (Header, Sidebar, Footer)
- [ ] Auth pages (Login, Register) + AuthContext
- [ ] Chat interface (MessageList, MessageInput, StreamingResponse)
- [ ] Document management page (Upload, List, Delete)
- [ ] Settings page
- [ ] Custom hooks (useAuth, useChats, useMessages, useDocuments)
- [ ] Theme support (light/dark mode)

### Phase 3: Integration & Polish
- [ ] Connect frontend to backend
- [ ] Fix CORS, auth flow, token refresh
- [ ] Error boundaries and loading states
- [ ] Performance optimization

### Phase 4: Deployment
- [ ] docker-compose.yml (MongoDB + Redis + Backend + Frontend)
- [ ] E2E testing with Playwright
- [ ] CI/CD pipeline (GitHub Actions)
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