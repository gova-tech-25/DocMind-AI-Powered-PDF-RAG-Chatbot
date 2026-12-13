# MongoDB retirement

The anonymous backend starts with its private SQLite session database and embedded Chroma. It initializes the anonymous PDF root and index when enabled and retains the existing prompt, embedding, recovery and cleanup lifecycle. MongoDB is absent from the application, supported Compose topology and backend CI prerequisites. Stale `MONGODB_URI` and `MONGODB_DB` entries in local environments are ignored and can be deleted.

## Health and readiness

The existing liveness routes retain their response contracts. Readiness removes the `mongodb` key from `checks` and `details` and reports `sqlite`, plus `pdf_storage` and `vector_storage` when enabled. An unavailable required store produces HTTP 503. The probes check that the SQLite file and table can be opened, the private PDF directory remains accessible, and the private vector directory and client remain available. Redis and provider diagnostics retain their optional status. The named checks are entries in the existing OpenAPI maps.

## Historical account storage

Account MongoDB models and services were retired. Existing MongoDB data, collections, TTL indexes, account uploads and vector volumes stay in their original storage. No migration runs on startup. Historical Mongo volumes can be identified by the Docker Compose volume label `mongodb_data` and the original project label. Identify and back up the exact original volumes before any recovery. Use a historical checkout and an isolated recovery environment with copies of those backups for inspection. Keep legacy storage separate from the current anonymous application.

Shared Chroma collection naming and evaluator self-tests remain available. The historical live evaluator targets retired account endpoints. Moving that client to the anonymous API is a separate task.
