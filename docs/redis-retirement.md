# Redis retirement

The anonymous backend uses private SQLite for session and resource metadata, local filesystem storage for PDFs, and embedded Chroma for vectors. Session admission, cleanup, retrieval and SSE do not require an external Redis service. Redis was an optional health diagnostic and the application no longer reads `REDIS_URL`.

The liveness routes and their payloads are unchanged. `GET /api/v1/health/ready` no longer reports `checks.redis` or `details.redis`. Its existing map schemas are unchanged. SQLite, Chroma, embeddings and configured private PDF and vector storage continue to govern readiness. Provider diagnostics remain optional.

The supported local and HTTPS Compose topology has a backend and a frontend. Historical Redis and MongoDB volumes, account PDF volumes and account vector data retain their existing storage. Operators can identify legacy Redis volumes by the original Compose project label and the `redis_data` volume label. Use copies in an isolated historical recovery environment if inspection is necessary.
