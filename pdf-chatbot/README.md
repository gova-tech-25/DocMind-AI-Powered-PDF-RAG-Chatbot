# PDF RAG Chatbot

> AI-powered conversational platform that processes PDFs and provides contextual Q&A using Retrieval-Augmented Generation (RAG).

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688)
![React](https://img.shields.io/badge/frontend-React%2018%20%2B%20TypeScript-61DAFB)
![MongoDB](https://img.shields.io/badge/database-MongoDB-47A248)
![ChromaDB](https://img.shields.io/badge/vector%20store-ChromaDB-orange)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

---

## Features

- Upload, process, and search PDF documents
- RAG pipeline built on LangChain for contextual retrieval
- Real-time streaming chat with persistent history
- JWT authentication with per-user vector store isolation
- Multi-provider LLM support - Gemini, Groq, Ollama, HuggingFace
- Admin controls for user management and monitoring

---

## Tech Stack

| Layer | Stack |
|---|---|
| **Backend** | FastAPI (Python, async) |
| **Database** | MongoDB (Beanie ODM) |
| **Vector Store** | ChromaDB (per-user isolated collections) |
| **Auth** | JWT-based, role-based access control |

---

## Project Structure

```
pdf-rag-chatbot/
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── config.py
│   │   ├── database.py
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── api/
│   │   │   ├── v1/
│   │   └── services/
│   ├── Dockerfile
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   ├── hooks/
│   │   ├── pages/
│   │   ├── services/
│   │   ├── contexts/
│   │   ├── types/
│   └── vite.config.ts
├── docker-compose.yml
└── README.md
```

---

## API Endpoints

All API routes are under `/api/v1/` prefix:

```http
GET/POST/DELETE  /api/v1/auth/           # Authentication
GET/POST/DELETE  /api/v1/chats/          # Chat sessions
GET/POST/DELETE  /api/v1/messages/       # Messages
GET/POST/DELETE  /api/v1/documents/      # Document management
POST             /api/v1/query/          # RAG queries (streaming)
GET              /api/v1/health/         # Health checks
```

Interactive API docs available at `http://localhost:8000/docs` once the server is running.

---

## Getting Started

### Local Development

```bash
# Clone the repository
git clone <repo-url>
cd pdf-rag-chatbot

# Navigate to backend directory
cd backend

# Install dependencies
pip install -r requirements.txt

# Run the application
uvicorn app.main:app --reload
```

### Docker Deployment

```bash
# Build and run with Docker Compose

# Build the image
docker build -t pdf-rag-backend backend/

# Run with Docker Compose (with MongoDB)
docker-compose up -d

# View logs
docker-compose logs -f backend
```

### Environment Variables

Create a `.env` file in the `backend/` directory:

```env
# JWT Auth
SECRET_KEY=your-very-secure-production-secret-key-here
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
REFRESH_TOKEN_EXPIRE_DAYS=30

# MongoDB
MONGODB_URI=mongodb://localhost:27017
MONGODB_DB=pdf_chatbot

# LLM Provider (choose one)
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_api_key_here

# ChromaDB
CHROMA_PERSIST_DIR=./vectorstore

# Server
DEBUG=true
PORT=8000
```

### Local Development Setup

For local development, you'll need:

```bash
# Install MongoDB
# Visit https://www.mongodb.com/try/download/community for your platform

# Install dependencies
cd backend
pip install -r requirements.txt

# Run MongoDB
mongod --dbpath /tmp/mongodb

# Start the backend
uvicorn app.main:app --reload
```

The backend will create necessary directories for uploads, vector store, and logs.

---

## Development Roadmap

### Phase 1: Backend Implementation ✅
- FastAPI app factory with lifecycle management
- MongoDB models with Beanie ODM (User, ChatSession, Message, DocumentMeta)
- JWT authentication with bcrypt password hashing
- RAG pipeline integration with LangChain
- Complete API with 15+ endpoints
- Docker containerization

### Phase 2: Frontend Development 🔄
- React 18 + TypeScript application
- UI components with TailwindCSS + Radix UI
- Auth flows and protected routes
- Chat interface with streaming
- Document management

### Phase 3: Integration & Deployment 🔄
- Frontend-backend integration
- E2E testing with Playwright
- CI/CD pipeline setup
- Production deployment

---

## Project Status

| Component | Status | Description |
|-----------|--------|-------------|
| **Backend** | ✅ Complete | Production-ready FastAPI implementation |
| **Frontend** | 🔄 In Progress | React components being developed |
| **Testing** | 🔄 Planned | E2E and integration tests planned |
| **Documentation** | ✅ Complete | API docs, README, environment setup |

**Backend Feature Count:** 15+ API endpoints, 3 database collections, 4 LLM providers

---

## Security Features

- **Authentication**: JWT with refresh tokens, bcrypt password hashing
- **Authorization**: Role-based access control, user isolation
- **Data Protection**: TLS, secure headers, input validation
- **API Security**: CORS configuration, rate limiting planned
- **File Upload**: MIME type validation, size limits

---

## Scalability

- **Horizontal Scaling**: Docker containers, load balancer support
- **Database Isolation**: Per-user ChromaDB collections
- **Caching**: Redis integration planned for performance
- **Background Jobs**: Document processing via Celery planned

---

## Future Enhancements

1. Multi-format support: Add support for DOCX, TXT, EPUB
2. Advanced RAG: Web search, document summarization
3. Analytics: Usage analytics, performance monitoring
4. Admin Panel: User management, system monitoring
5. Mobile Apps: React Native applications
6. Cloud Hosting: AWS/Azure/GCP deployment options

---

## Technical Highlights

- User Isolation: Each user has dedicated vector store collections
- Real-time Chat: Streaming responses for better UX
- Memory Persistence: Chat history stored in MongoDB
- Multi-provider: Support for both cloud and self-hosted LLMs
- Production Ready: Error handling, health checks, monitoring ready

---

## License

This project is licensed under the MIT License.

```
Copyright (c) 2025 PDF RAG Chatbot Team

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Contributing

1. Fork the repository
2. Create a feature branch
3. Implement your changes
4. Add tests if applicable
5. Submit a pull request

For major changes, please open an issue first to discuss what you'd like to change.

---

## Acknowledgments

- Inspired by the original Streamlit-based PDF RAG Chatbot
- Built with love using FastAPI, LangChain, React
- Special thanks to the open-source communities for their amazing libraries

---

*Ready to build the future of document AI interaction! 🚀*