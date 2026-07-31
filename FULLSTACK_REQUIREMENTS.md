# PDF RAG Chatbot - Fullstack Conversion Requirements

## Project Overview
Convert the existing Streamlit-based PDF RAG Chatbot into a production-ready fullstack web application with:
- **Frontend**: React + TypeScript (Vite)
- **Backend**: FastAPI (Python)
- **Database**: MongoDB (users, chats, documents metadata)
- **Vector Store**: ChromaDB (persistent, unchanged)
- **Auth**: JWT-based authentication with register/login

---

## 1. Backend Requirements (FastAPI)

### 1.1 Tech Stack
| Component | Technology | Version |
|-----------|------------|---------|
| API Framework | FastAPI | 0.110+ |
| ASGI Server | Uvicorn | 0.29+ |
| ORM/ODM | Beanie (async MongoDB) | 1.23+ |
| Database | MongoDB | 7.0+ |
| Vector Store | ChromaDB | 1.5+ |
| Auth | python-jose (JWT), passlib (bcrypt) | latest |
| Validation | Pydantic v2 | 2.7+ |
| Background Tasks | FastAPI BackgroundTasks / Celery + Redis | optional |
| File Upload | python-multipart | latest |
| Logging | loguru | latest |
| Config | pydantic-settings | 2.3+ |

### 1.2 Project Structure
```
backend/
├── app/
│   ├── __init__.py
│   ├── main.py                 # FastAPI app factory
│   ├── config.py               # Pydantic settings
│   ├── database.py             # MongoDB + ChromaDB init
│   ├── models/
│   │   ├── __init__.py
│   │   ├── user.py             # User document model
│   │   ├── chat.py             # Chat session model
│   │   ├── message.py          # Message model
│   │   └── document.py         # Document metadata model
│   ├── schemas/
│   │   ├── __init__.py
│   │   ├── auth.py             # Login, Register, Token schemas
│   │   ├── chat.py             # Chat schemas
│   │   ├── message.py          # Message schemas
│   │   └── document.py         # Document schemas
│   ├── api/
│   │   ├── __init__.py
│   │   ├── deps.py             # Dependencies (auth, db, etc.)
│   │   ├── v1/
│   │   │   ├── __init__.py
│   │   │   ├── auth.py         # POST /register, /login, /me
│   │   │   ├── chats.py        # CRUD chat sessions
│   │   │   ├── messages.py     # Chat messages + streaming
│   │   │   ├── documents.py    # Upload, list, delete PDFs
│   │   │   ├── query.py        # RAG query endpoint
│   │   │   └── health.py       # Health check
│   ├── services/
│   │   ├── __init__.py
│   │   ├── auth_service.py     # JWT, password hashing
│   │   ├── chat_service.py     # Chat logic
│   │   ├── document_service.py # PDF processing pipeline
│   │   ├── rag_service.py      # RAG chain (reused from src/)
│   │   └── vector_service.py   # ChromaDB operations
│   ├── core/
│   │   ├── __init__.py
│   │   ├── security.py         # JWT, password utils
│   │   └── exceptions.py       # Custom exceptions
│   └── utils/
│       ├── __init__.py
│       ├── file_utils.py       # File handling
│       └── logging.py
├── tests/
├── requirements.txt
├── Dockerfile
└── .env.example
```

### 1.3 API Endpoints

#### Authentication (`/api/v1/auth`)
| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| POST | `/register` | Register new user | Public |
| POST | `/login` | Login, return access + refresh tokens | Public |
| POST | `/refresh` | Refresh access token | Refresh token |
| GET | `/me` | Get current user profile | Required |
| POST | `/logout` | Invalidate refresh token | Required |

#### Chat Sessions (`/api/v1/chats`)
| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| POST | `/` | Create new chat session | Required |
| GET | `/` | List user's chat sessions (paginated) | Required |
| GET | `/{chat_id}` | Get chat session with messages | Required |
| PATCH | `/{chat_id}` | Update chat title | Required |
| DELETE | `/{chat_id}` | Delete chat session | Required |

#### Messages (`/api/v1/chats/{chat_id}/messages`)
| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| POST | `/` | Send message, get AI response (streaming) | Required |
| GET | `/` | Get messages (paginated) | Required |
| DELETE | `/{message_id}` | Delete specific message | Required |

#### Documents (`/api/v1/documents`)
| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| POST | `/upload` | Upload PDF(s), process, add to vector store | Required |
| GET | `/` | List user's uploaded documents | Required |
| GET | `/{doc_id}` | Get document details | Required |
| DELETE | `/{doc_id}` | Delete document + remove from vector store | Required |
| POST | `/{doc_id}/reprocess` | Re-process document | Required |

#### Query (`/api/v1/query`)
| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| POST | `/` | Query RAG chain (non-streaming) | Required |
| POST | `/stream` | Query RAG chain (Server-Sent Events) | Required |

#### Health (`/api/v1/health`)
| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| GET | `/` | Basic health check | Public |
| GET | `/ready` | Readiness (DB, vector store, LLM) | Public |

### 1.4 Data Models (MongoDB + Beanie)

#### User
```python
class User(Document):
    email: EmailStr
    hashed_password: str
    full_name: Optional[str]
    is_active: bool = True
    is_superuser: bool = False
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    last_login: Optional[datetime]
    
    # Settings
    default_llm_provider: str = "gemini"
    retrieval_k: int = 4
    
    class Settings:
        name = "users"
        indexes = [
            IndexModel("email", unique=True),
        ]
```

#### ChatSession
```python
class ChatSession(Document):
    user_id: PydanticObjectId
    title: str
    document_ids: List[PydanticObjectId] = []  # Referenced documents
    llm_provider: str = "gemini"
    system_prompt: Optional[str]
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    message_count: int = 0
    
    class Settings:
        name = "chat_sessions"
        indexes = [
            IndexModel([("user_id", 1), ("created_at", -1)]),
        ]
```

#### Message
```python
class Message(Document):
    chat_id: PydanticObjectId
    role: Literal["user", "assistant"]
    content: str
    sources: List[SourceCitation] = []  # file, page, chunk_id
    tokens_used: Optional[int]
    model_used: Optional[str]
    created_at: datetime = Field(default_factory=datetime.utcnow)
    
    class Settings:
        name = "messages"
        indexes = [
            IndexModel([("chat_id", 1), ("created_at", 1)]),
        ]
```

#### Document (Metadata)
```python
class DocumentMeta(Document):
    user_id: PydanticObjectId
    filename: str
    original_filename: str
    file_size: int
    page_count: int
    chunk_count: int
    mime_type: str = "application/pdf"
    storage_path: str  # Path in uploads/
    vectorstore_collection: str
    status: Literal["uploading", "processing", "ready", "error"] = "uploading"
    error_message: Optional[str]
    created_at: datetime = Field(default_factory=datetime.utcnow)
    processed_at: Optional[datetime]
    
    class Settings:
        name = "documents"
        indexes = [
            IndexModel([("user_id", 1), ("created_at", -1)]),
        ]
```

### 1.5 Authentication Flow
1. **Register**: POST `/auth/register` → create user, return tokens
2. **Login**: POST `/auth/login` → verify password, return access + refresh tokens
3. **Access Token**: JWT, 15-30 min expiry, sent in `Authorization: Bearer <token>`
4. **Refresh Token**: JWT, 7-30 days expiry, stored in HttpOnly cookie or returned
5. **Token Refresh**: POST `/auth/refresh` with refresh token → new access token
6. **Logout**: POST `/auth/logout` → blacklist refresh token (Redis) or invalidate

### 1.6 RAG Pipeline Integration
- Reuse existing `src/` modules: `chatbot.py`, `vectordb.py`, `retriever.py`, `memory.py`, `embeddings.py`, `loader.py`, `splitter.py`, `prompts.py`
- Adapt to async where possible
- Each user gets isolated vector store collection: `user_{user_id}_pdf_chatbot`
- Document processing as background task (Celery + Redis) or FastAPI BackgroundTasks

### 1.7 Environment Variables (`.env`)
```env
# App
APP_NAME="PDF RAG Chatbot API"
DEBUG=false
API_V1_PREFIX="/api/v1"

# MongoDB
MONGODB_URI="mongodb://localhost:27017"
MONGODB_DB="pdf_chatbot"

# ChromaDB
CHROMA_PERSIST_DIR="./vectorstore"
CHROMA_COLLECTION_PREFIX="user_"

# Auth
SECRET_KEY="your-super-secret-key-min-32-chars"
ALGORITHM="HS256"
ACCESS_TOKEN_EXPIRE_MINUTES=30
REFRESH_TOKEN_EXPIRE_DAYS=30

# LLM Providers (at least one required)
LLM_PROVIDER="gemini"
GEMINI_API_KEY=""
GROQ_API_KEY=""
GROQ_MODEL="llama3-8b-8192"
OLLAMA_BASE_URL="http://localhost:11434"
OLLAMA_MODEL="llama3.1"
HUGGINGFACE_API_TOKEN=""
HUGGINGFACE_MODEL="mistralai/Mistral-7B-Instruct-v0.2"

# Embeddings
EMBEDDING_MODEL="sentence-transformers/all-MiniLM-L6-v2"

# Retrieval
RETRIEVAL_K=4

# File Upload
UPLOAD_DIR="./uploads"
MAX_FILE_SIZE_MB=50
ALLOWED_EXTENSIONS=".pdf"

# Redis (for token blacklist / Celery)
REDIS_URL="redis://localhost:6379/0"

# CORS
CORS_ORIGINS="http://localhost:5173,http://localhost:3000"

# Logging
LOG_LEVEL="INFO"
```

---

## 2. Frontend Requirements (React + TypeScript)

### 2.1 Tech Stack
| Component | Technology | Version |
|-----------|------------|---------|
| Framework | React | 18.2+ |
| Language | TypeScript | 5.3+ |
| Build Tool | Vite | 5.0+ |
| Routing | React Router | 6.20+ |
| State Management | TanStack Query (React Query) | 5.17+ |
| HTTP Client | Axios | 1.6+ |
| UI Components | Radix UI + Tailwind CSS | latest |
| Forms | React Hook Form + Zod | latest |
| Markdown | react-markdown + remark-gfm | latest |
| Syntax Highlighting | react-syntax-highlighter | latest |
| Notifications | Sonner / react-hot-toast | latest |
| Icons | Lucide React | latest |
| Date Formatting | date-fns | latest |

### 2.2 Project Structure
```
frontend/
├── public/
├── src/
│   ├── main.tsx                 # App entry
│   ├── App.tsx                  # Root component
│   ├── vite-env.d.ts
│   ├── styles/
│   │   ├── index.css            # Tailwind imports
│   │   └── globals.css
│   ├── components/
│   │   ├── ui/                  # Reusable UI primitives
│   │   │   ├── button.tsx
│   │   │   ├── input.tsx
│   │   │   ├── textarea.tsx
│   │   │   ├── select.tsx
│   │   │   ├── dropdown.tsx
│   │   │   ├── modal.tsx
│   │   │   ├── toast.tsx
│   │   │   ├── avatar.tsx
│   │   │   ├── badge.tsx
│   │   │   ├── spinner.tsx
│   │   │   ├── card.tsx
│   │   │   ├── scroll-area.tsx
│   │   │   ├── separator.tsx
│   │   │   └── tooltip.tsx
│   │   ├── layout/
│   │   │   ├── header.tsx
│   │   │   ├── sidebar.tsx
│   │   │   └── footer.tsx
│   │   ├── chat/
│   │   │   ├── chat-window.tsx
│   │   │   ├── message-bubble.tsx
│   │   │   ├── message-input.tsx
│   │   │   ├── source-citations.tsx
│   │   │   ├── streaming-response.tsx
│   │   │   └── empty-state.tsx
│   │   ├── documents/
│   │   │   ├── document-uploader.tsx
│   │   │   ├── document-list.tsx
│   │   │   ├── document-card.tsx
│   │   │   └── processing-status.tsx
│   │   ├── auth/
│   │   │   ├── login-form.tsx
│   │   │   ├── register-form.tsx
│   │   │   └── protected-route.tsx
│   │   └── sidebar/
│   │       ├── chat-history.tsx
│   │       ├── model-selector.tsx
│   │       └── user-menu.tsx
│   ├── pages/
│   │   ├── login.tsx
│   │   ├── register.tsx
│   │   ├── chat.tsx             # Main chat page
│   │   ├── chat-history.tsx     # List all chats
│   │   ├── documents.tsx        # Document management
│   │   ├── settings.tsx
│   │   └── not-found.tsx
│   ├── hooks/
│   │   ├── use-auth.tsx
│   │   ├── use-chats.tsx
│   │   ├── use-messages.tsx
│   │   ├── use-documents.tsx
│   │   ├── use-streaming.tsx
│   │   └── use-local-storage.ts
│   ├── lib/
│   │   ├── api.ts               # Axios instance + interceptors
│   │   ├── query-client.ts      # TanStack Query config
│   │   ├── utils.ts             # cn(), formatters, etc.
│   │   ├── validators.ts        # Zod schemas
│   │   └── constants.ts
│   ├── types/
│   │   ├── auth.ts
│   │   ├── chat.ts
│   │   ├── message.ts
│   │   ├── document.ts
│   │   └── api.ts
│   ├── contexts/
│   │   ├── auth-context.tsx
│   │   └── theme-context.tsx
│   └── services/
│       ├── auth-service.ts
│       ├── chat-service.ts
│       ├── document-service.ts
│       └── query-service.ts
├── index.html
├── package.json
├── tsconfig.json
├── tsconfig.node.json
├── vite.config.ts
├── tailwind.config.js
├── postcss.config.js
├── .env.example
└── Dockerfile
```

### 2.3 Key Features

#### Authentication Pages
- **Login Page**: Email/password, "Remember me", link to register
- **Register Page**: Full name, email, password, confirm password
- **Protected Routes**: Redirect to login if unauthenticated
- **Token Management**: Auto-refresh on 401, store in memory (not localStorage)

#### Main Chat Page (`/chat/:chatId?`)
- **Sidebar** (collapsible on mobile):
  - New chat button
  - Chat history list (title, last message preview, date)
  - Model provider selector (Gemini, Groq, Ollama, HuggingFace)
  - User menu (profile, settings, logout)
- **Chat Area**:
  - Message list with virtualization
  - User messages: right-aligned, blue
  - Assistant messages: left-aligned, gray, with sources expander
  - Streaming response with token-by-token display
  - Source citations: file name, page number, click to view
  - Message actions: copy, regenerate, delete
- **Input Area**:
  - Textarea with auto-resize
  - Enter to send, Shift+Enter for newline
  - File attachment (future: images)
  - Send button with loading state
  - Character count

#### Document Management Page (`/documents`)
- Drag-and-drop uploader (multiple files)
- Upload progress per file
- Document list: name, pages, chunks, status, upload date, actions
- Processing status: pending → processing → ready / error
- Delete document (with confirmation)
- Re-process button for failed docs

#### Settings Page (`/settings`)
- Profile: name, email, avatar
- Default LLM provider
- Retrieval K (number of chunks)
- Theme: light / dark / system
- API keys management (if BYOK)
- Danger zone: delete account

### 2.4 State Management
- **TanStack Query**: Server state (chats, messages, documents)
  - Optimistic updates for mutations
  - Infinite scroll for chat history
  - Background refetch on window focus
- **React Context**: Auth state (user, tokens)
- **LocalStorage**: Theme preference, sidebar collapse state

### 2.5 Streaming Implementation
```typescript
// Server-Sent Events for streaming
const eventSource = new EventSource(`/api/v1/query/stream?chat_id=${chatId}`, {
  headers: { Authorization: `Bearer ${accessToken}` }
});

eventSource.onmessage = (event) => {
  const data = JSON.parse(event.data);
  if (data.type === 'token') appendToken(data.content);
  else if (data.type === 'sources') setSources(data.sources);
  else if (data.type === 'done') finishStreaming();
};
```

---

## 3. Database Schema (MongoDB)

### 3.1 Collections
| Collection | Description | Indexes |
|------------|-------------|---------|
| `users` | User accounts | email (unique), created_at |
| `chat_sessions` | Chat conversations | user_id + created_at |
| `messages` | Individual messages | chat_id + created_at |
| `documents` | PDF metadata | user_id + created_at |
| `refresh_tokens` | Token blacklist (optional) | token (unique), expires_at (TTL) |

### 3.2 Relationships
```
User 1──∞ ChatSession
ChatSession 1──∞ Message
User 1──∞ DocumentMeta
ChatSession ∞──∞ DocumentMeta (referenced via document_ids)
```

### 3.3 ChromaDB Collections
- Per-user isolation: `user_{user_id}_pdf_chatbot`
- Created on first document upload
- Persisted in `./vectorstore/` (Docker volume)

---

## 4. Deployment & Infrastructure

### 4.1 Docker Compose (Local Development)
```yaml
services:
  mongodb:
    image: mongo:7
    volumes:
      - mongodb_data:/data/db
    ports:
      - "27017:27017"
    environment:
      MONGO_INITDB_DATABASE: pdf_chatbot

  redis:
    image: redis:7-alpine
    volumes:
      - redis_data:/data
    ports:
      - "6379:6379"

  chromadb:
    image: chromadb/chroma:1.5
    volumes:
      - chroma_data:/chroma/chroma
    ports:
      - "8000:8000"

  backend:
    build: ./backend
    ports:
      - "8000:8000"
    env_file:
      - ./backend/.env
    volumes:
      - ./backend/uploads:/app/uploads
      - ./backend/vectorstore:/app/vectorstore
      - ./backend/logs:/app/logs
    depends_on:
      - mongodb
      - redis
      - chromadb

  frontend:
    build: ./frontend
    ports:
      - "5173:5173"
    env_file:
      - ./frontend/.env
    depends_on:
      - backend

volumes:
  mongodb_data:
  redis_data:
  chroma_data:
```

### 4.2 Production Considerations
- **Reverse Proxy**: Nginx / Traefik for SSL termination
- **Process Manager**: Gunicorn + Uvicorn workers (backend)
- **Static Files**: Serve frontend build via Nginx or CDN
- **Monitoring**: Prometheus + Grafana / Datadog
- **Logging**: Structured JSON logs → Loki / ELK
- **Secrets**: Docker secrets / HashiCorp Vault / AWS Secrets Manager
- **Backups**: MongoDB automated backups, ChromaDB snapshots

### 4.3 Environment-Specific Configs
| Environment | Debug | DB | Replicas |
|-------------|-------|-----|----------|
| Development | true | Local Docker | 1 |
| Staging | false | Managed MongoDB | 2 |
| Production | false | Atlas / Managed | 3+ |

---

## 5. Migration Strategy from Streamlit

### 5.1 Phase 1: Backend API (Week 1-2)
1. Set up FastAPI project structure
2. Implement MongoDB models + Beanie
3. Port `src/` RAG logic to services
4. Implement auth endpoints (JWT)
5. Implement document upload + processing
6. Implement chat/query endpoints
6. Add streaming support (SSE)
7. Write integration tests

### 5.2 Phase 2: Frontend (Week 2-3)
1. Set up React + Vite + TypeScript + Tailwind
2. Build UI component library (Radix + Tailwind)
3. Implement auth pages + context
4. Build chat interface with streaming
5. Build document management
6. Build settings page
7. E2E tests with Playwright

### 5.3 Phase 3: Integration & Polish (Week 3-4)
1. Connect frontend to backend
2. Fix CORS, auth flow, token refresh
3. Add error boundaries, loading states
4. Performance optimization (virtualization, caching)
5. Docker production builds
6. Documentation

### 5.4 Phase 4: Deployment (Week 4)
1. CI/CD pipeline (GitHub Actions)
2. Staging deployment
3. Production deployment
4. Monitoring setup
5. Load testing

---

## 6. Security Requirements

### 6.1 Authentication
- bcrypt password hashing (cost factor 12)
- JWT with HS256, short-lived access tokens
- Refresh token rotation + reuse detection
- HttpOnly, Secure, SameSite=Strict cookies for refresh token
- Rate limiting on auth endpoints (10 req/min)

### 6.2 Authorization
- User isolation: users only access own data
- Document ownership verification
- Chat session ownership verification

### 6.3 Data Protection
- TLS 1.3 in production
- Input validation on all endpoints (Pydantic)
- File upload validation (MIME, size, extension)
- Sanitize filenames
- No secrets in logs

### 6.4 API Security
- CORS restricted to known origins
- Helmet-style headers (CSP, HSTS, etc.)
- Request size limits
- API versioning in URL

---

## 7. Performance Requirements

| Metric | Target |
|--------|--------|
| API response (non-streaming) | < 500ms p95 |
| First token latency (streaming) | < 2s |
| Document processing (10MB PDF) | < 30s |
| Concurrent users | 100+ |
| Chat history load | < 200ms |
| Search/retrieval | < 1s |

---

## 8. Testing Requirements

### 8.1 Backend
- Unit tests: services, utils (pytest, >80% coverage)
- Integration tests: API endpoints (httpx)
- Auth flow tests
- RAG pipeline tests with mock LLM

### 8.2 Frontend
- Component tests: React Testing Library
- E2E tests: Playwright (auth, chat, documents)
- Visual regression: Chromatic (optional)

### 8.3 Load Testing
- Locust / k6 scripts for API endpoints
- Target: 100 concurrent users

---

## 9. Documentation

### 9.1 API Documentation
- Auto-generated OpenAPI/Swagger at `/docs`
- ReDoc at `/redoc`
- Example requests/responses for each endpoint

### 9.2 Developer Docs
- Architecture decision records (ADRs)
- Setup guide (README)
- Deployment guide
- Contributing guide

---

## 10. Future Enhancements (Post-MVP)

- [ ] Multi-modal: image/pdf analysis with vision models
- [ ] Document collections / folders
- [ ] Share chat sessions (public links)
- [ ] Webhook notifications
- [ ] Admin dashboard
- [ ] Usage analytics / billing
- [ ] Fine-tuned embeddings per domain
- [ ] Hybrid search (BM25 + vector)
- [ ] Agentic RAG (tools, web search)
- [ ] Mobile app (React Native)

---

## Appendix: Current Code Reusability Assessment

| Module | Reusability | Changes Needed |
|--------|-------------|----------------|
| `src/chatbot.py` | High | Async wrapper, remove Streamlit deps |
| `src/vectordb.py` | High | Per-user collection naming |
| `src/retriever.py` | High | Minimal |
| `src/memory.py` | Medium | Adapt to per-chat MongoDB storage |
| `src/embeddings.py` | High | Minimal |
| `src/loader.py` | High | Async file handling |
| `src/splitter.py` | High | None |
| `src/prompts.py` | High | None |
| `src/utils.py` | Medium | Extract logging, file utils |

---

**Next Steps**: Review this document, confirm priorities, then begin Phase 1 implementation.