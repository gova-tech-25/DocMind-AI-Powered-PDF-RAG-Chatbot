# Anonymous-session cookie API (R1.2)

This API uses the [R1.1 SQLite lifecycle](anonymous-sessions.md). It does not allow
anonymous uploads or queries, migrate account data or change the login UI. No
production frontend calls it yet. Existing document/chat/query routes require JWT
account authorization; an anonymous cookie or CSRF token grants no such access.

## Contracts

The four endpoints accept **no request body**, query parameters or Authorization
header. Session credentials come only from the appropriate cookie. Nonempty bodies
are rejected (400, or 413 for bodies over the 1024-byte receive guard). Empty-body
receive has a five-second total deadline; no full request-body buffer is added.

| Endpoint | Success | Semantics |
|---|---|---|
| `POST /api/v1/session` | 201 new; 200 existing | Missing cookie: deliberate creation. Valid active cookie: preserve, without renewal/reissue, requiring CSRF. Invalid/expired/revoked cookie: 401 and clear; another explicit POST without it is needed to create. |
| `GET /api/v1/session` | 200 | Restore current active status/deadline/CSRF token. Never create or renew. Missing/invalid/expired/revoked: 401 and clear. |
| `POST /api/v1/session/activity` | 200 | Explicit accepted activity intent. Active cookie and CSRF required; reuse atomic R1.1 renewal. |
| `DELETE /api/v1/session` | 204 | Valid cookie and CSRF required. Atomically revoke, mark cleanup pending, then clear cookies. Repeating with the same known revoked credential and CSRF is idempotent 204; missing/unknown credential is 401. |

200/201 JSON: `{"status":"active","expires_at":"<UTC ISO timestamp>","csrf_token":"<session-bound token>"}`.
No owner ID, digest or bearer credential is returned in JSON. DELETE has no body.
All session responses, errors and preflights use `Cache-Control: no-store`,
`Pragma: no-cache`, `Expires: 0`. CSRF/Origin/transport rejection does not clear a
valid cookie. Ambiguous or invalid cookie rejection clears both known cookie names.
SQLite failures return 503 without falsely claiming revocation or clearing the
client credential. Unexpected session-route failures return static safe 500 errors.

Handled session-operation errors use `{"detail":{"code":"...","message":"..."}}`.
Unsupported paths/methods retain framework 404/405 details; CORS preflight failures
may be plain text and nginx body-limit errors may be HTML. They still use no-store.
Codes include `session_invalid` (401), `ambiguous_session_cookie`/`invalid_headers`/
`session_request`/`session_body_not_allowed` (400/413), `session_transport`/
`session_origin`/`session_fetch_site`/`csrf_invalid` (403), `body_timeout` (408),
`session_creation_rate`/`session_activity_rate` (429), `session_busy`/
`session_store_unavailable`/`session_capacity` (503), `session_internal` (500).
Rate/capacity/availability errors include Retry-After. Header errors and body
limits may be rejected before cookie lookup; their status is not a validity oracle.

## Cookie lifetime and transport

HTTPS: `__Host-docmind_session`, HttpOnly, Secure, SameSite=Lax, Path=/, no Domain.
Creation alone sets the bearer cookie. It is a **browser-session cookie**, with no
Max-Age/Expires; renewal never reissues it. This avoids a fixed client deadline
prematurely cutting off a renewed server session and prevents a late successful
activity response from reinstalling a revoked cookie. Browser refresh and other
tabs in the same context share it. Closing a tab is not ending the browser session;
session restore features may retain session cookies even across browser restarts.
The server's inactivity deadline is authoritative regardless of cookie presence.
See [MDN Set-Cookie](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie).

HTTP defaults to rejection. Explicit `ANONYMOUS_SESSION_ALLOW_INSECURE_LOCAL=true`
allows only HTTP with loopback hostname (localhost/127.0.0.1/::1) **and** loopback
ASGI client. It uses a separate HttpOnly/Lax/Path=/, non-Secure
`docmind_session_local` cookie. The production cookie attributes never change.
TLS Compose explicitly disables local HTTP support. A development proxy must be
explicitly trusted by Uvicorn for loopback client forwarding; do not trust arbitrary
forwarded headers. Anonymous HTTP opt-in is independent of WS local opt-in.

nginx session locations cap request bodies at 1 KiB, disable response caching and
apply no-store even to ingress-generated errors. Its bounded request buffering
and idle timeouts remain separate from the backend receive deadline.

The API uses ASGI scheme/client normalized by the server's trusted proxy policy,
not raw Forwarded/X-Forwarded headers. nginx overwrites forwarding headers and
preserves the external Host including its port. Backend/database remain private.
Do not set `FORWARDED_ALLOW_IPS=*`; use the existing exact trusted nginx boundary.

## CSRF, origins and CORS

`ANONYMOUS_SESSION_ALLOWED_ORIGINS` defaults to `[]`: the HTTP API fails closed
until exact HTTP(S) origins are configured. No wildcard, userinfo, path or query is
allowed. Configure the browser/API origin including nondefault ports. Example
`["https://docmind.example"]`; for explicit local development add the exact local
origin and separately enable local HTTP. No Host-derived automatic allowlist.

Every mutation, including empty-cookie bootstrap, requires a trusted Origin.
There is no Referer fallback for missing Origin. GET with a present Origin must
also match. A same-origin GET without Origin is permitted only when the canonical
request origin is explicitly allowed. Fetch Metadata, when present, must be
same-origin or (with exact trusted Origin) same-site. Cross-site, none and unknown
values are rejected, including on sensitive GETs. Missing Fetch Metadata falls
back to these Origin rules and CSRF checks. A bookmarked top-level session API
navigation is not a supported UI flow; use fetch from the same-origin application.

A separate CORS boundary for the session namespace overrides the account API's
policy: exact allowed origins, credentials=true, GET/POST/DELETE, custom
`X-DocMind-CSRF` header and preflight max-age=0. Untrusted Origin requests cannot
obtain the CSRF response through the more permissive parent account CORS policy.

The browser obtains the CSRF token from creation/restoration JSON without reading
the HttpOnly bearer. It is base64url HMAC-SHA256 with the existing server secret
over a domain-separated session credential digest. It is stable across tabs,
bound to the specific session, compared in constant time after format validation,
and neither the raw bearer nor the stored digest. No extra secret token is stored
in SQLite. Send it in `X-DocMind-CSRF` for activity, DELETE and POST preserving an
existing session. A key change invalidates old CSRF tokens; GET can retrieve a new
one while a still-active anonymous cookie remains valid. Do not log token JSON.

Bootstrap has no existing-session token, so exact Origin and Fetch Metadata checks
plus same-origin browser policy protect it. Existing mutations add the token, not
SameSite alone. This combines [OWASP CSRF defenses](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).
Missing Metadata compatibility does not mean missing-Origin mutation acceptance.

## Admission and concurrent requests

| Setting | Default | Scope |
|---|---:|---|
| `ANONYMOUS_SESSION_MAX_REQUESTS` | 8 | Nonwaiting in-flight session API requests/process; 503 when full |
| `ANONYMOUS_SESSION_CREATIONS_PER_MINUTE` | 30 | Token bucket burst/refill per process; new creation attempts only |
| `ANONYMOUS_SESSION_ACTIVITIES_PER_MINUTE` | 120 | Token bucket burst/refill per process; activity attempts |
| `ANONYMOUS_SESSION_MAX_RECORDS` | 10000 | Atomic SQLite public-creation cap over all rows, including terminal/pending rows |

Creation cap is checked in the same write transaction as insert. It is shared
across callers using the same database, unlike process-local rates. Trusted direct
service callers can omit that optional cap; no public endpoint does. Restarting
workers resets token buckets, not stored row counts. Multiple workers multiply
the rates/concurrent slots; no distributed/session/IP quota is claimed. These
global limits have no per-user fairness and can deny service to legitimate users.
Retained expired/revoked rows count toward the cap until later cleanup/retention
integration; capacity rejection does not silently discard cleanup-required IDs.

Simultaneous empty-cookie requests may each create a session; the browser's last
creation response wins and other rows can be orphans. Rate and absolute row caps
bound this behavior. No cross-tab frontend coordinator is implemented. Restore and
activity responses never reissue cookies. Concurrent revocation/renewal follows
R1.1 transactions; late renewal cannot revive terminal rows. A network-delayed
creation or cookie-clear response can still arrive out of order relative to a new
user action; server revocation remains authoritative. Future UI integration must
coordinate these actions rather than infer complete cross-tab synchronization.

The activity endpoint records accepted intent; a server cannot prove human
interaction or prevent a same-origin script from invoking it. No background
heartbeat was added. Future accepted uploads/queries will renew through explicit
integration later. Cookie theft/XSS, hostile extensions/local users and compromised
trusted origins remain threats; HttpOnly/CSRF do not solve them. No new rotation,
IP binding, anonymous resource access or physical cross-storage deletion is added.
