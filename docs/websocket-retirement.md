# WebSocket retirement

DocMind V1 streams query responses over Server-Sent Events (SSE). The account
WebSocket query endpoint (/api/v1/query/ws/query) and its ticket issuer
(POST /api/v1/query/ws/ticket) are retired.

- Account clients should use POST /api/v1/query/stream with the existing bearer
  token and JSON query body. Consume text/event-stream and stop an active stream
  by cancelling the request. Account REST query paths POST /api/v1/query/ and
  POST /api/v1/query/q remain available.
- Anonymous clients continue to use the existing authenticated session SSE
  route and [anonymous SSE contract](session-query.md).
- Ticket origin, local-transport and TTL settings are retired. TLS, trusted
  forwarded headers, anonymous origin checks and SSE proxy behavior are kept.
- Account login, JWTs, refresh sessions and MongoDB/Beanie remain active.
  Startup no longer initializes the ticket collections or their TTL indexes.
  Existing ticket collections, rows and indexes remain in place. MongoDB can
  still expire historical rows according to existing TTL indexes.

Legacy socket clients need to switch transport and handle the existing HTTP
SSE event and disconnect contracts. The published README's legacy references
are due for correction at the final documentation checkpoint. The historical
parallel account-streaming timeout remains a release and test-retirement gate.
