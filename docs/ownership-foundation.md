# Ownership foundation and migration boundary (R1.3)

## Existing dependency map (inspected before implementation)

| Existing location | Identity / dependency | Later migration boundary |
|---|---|---|
| `app/core/security.py:get_current_user`, `services/auth_service.py` | HTTPBearer JWT access subject, live active User; `get_user_by_id` requires Mongo ObjectId. Refresh rows use account ID and sid. | Keep unchanged through coexistence; R3 decides account removal, not fallback authentication. |
| `app/api/deps.py` | `get_user_document` / `get_user_chat_session` first require account User and call account-scoped services. | New session dependencies remain separate. |
| `app/models/__init__.py` | User/DocumentMeta/ChatSession/Message are Beanie documents with ObjectId `_id`; document/chat `user_id` strings; Message has chat_id, not direct owner. | R2/R3 temporary storage and ownership schemas; no migration here. |
| `services/document_service.py:54–65,93–140,226–295` | PDF path `<upload_dir>/<account-id>/<server-uuid>.pdf`; DocumentMeta stores account user_id and path; get/list/READY snapshots filter account ID, get validates ObjectId. | R2 anonymous document repository/paths; never feed anon IDs into this legacy adapter. |
| `api/v1/documents/documents.py` | Upload/list depend on get_current_user; get/view/delete/reprocess use owned document dependency. | Keep all routes account-only. |
| `services/chat_service.py` | Chat create/list/get use User.id; get validates ObjectId and scopes by user_id. Update/delete/messages accept an already-authorized chat. Deterministic message ObjectIds derive from chat/request UUID/role. | R2 conversation/message adapters must preserve the ownership chain and write fences. |
| `api/v1/chats`, `api/v1/messages/messages.py` | Chat operations authorize account-owned chat first. Message lookup includes message ObjectId and that authorized chat ID. | Do not expose resource IDs alone or migrate data in R1.3. |
| `schemas/chat.py`, `schemas/query.py` | Chat creation accepts document_ids strings; QueryRequest has chat_id but no explicit selected-document list. WS handlers require 24-hex chat IDs. Stored chat document_ids do not constrain current query preparation, which uses the account's READY snapshot. | R2 selected-document contract must validate every selected ID; no retrieval rewrite now. |
| `database.py:get_user_collection_name`, `services/rag_service.py` | Legacy collection `<configured-prefix><account-id>_pdf_chatbot`; retrieval/index/delete APIs accept account IDs. | New typed namespaces never alias/rename these collections. |
| `services/document_service.py:_write_index`, `services/rag_service.py:retrieve_evidence`, `services/llm_service.py` | Stored chunks carry source/original_source/page metadata; citation document_id is derived from the READY document map after lookup by source filename. Isolation primarily comes from account collection and READY map. | R2 adds owner-scoped metadata/query adapters; dense retrieval remains unchanged. |
| `api/v1/query/query.py` | REST/quick/SSE get_current_user; chat lookup scopes by account. `_prepare_query` selects account READY docs/collection; persistence consumes authorized chat/User. Active request key includes account/chat/request UUID. | No anonymous query endpoint here; later revalidate delivery and commit. |
| `services/websocket_tickets.py`, query WS handlers | JWT subject/account ObjectId, refresh sid, owned chat and origin/transport validated; tickets bind user/sid/chat/expiry. Live account/session checks and commit callbacks. | Existing WS unchanged; R1.4/R2 handle new long-running session boundaries. |
| `core/admission.py` | UploadAdmission accepts injected async authorize callback; production default uses get_current_user before parsing. UploadRoute repeats endpoint authorization after body and retains body/count/concurrency/deadline cleanup. | R1.3 supplies an optional anonymous callback for controlled tests only, not production wiring. |
| `sessions/models.py`, `repository.py`, `service.py` | Immutable session metadata; independent anon_ UUID owner; digest-only SQLite; atomic expiry/renew/revoke. | Reuse, extend only internal-owner lookup for credential-free revalidation. |
| `sessions/http.py`, `api/v1/session.py`, `main.py` | Canonical cookie parsing; HMAC CSRF; exact Origin/Fetch Metadata/transport; dedicated CORS/no-store; lifecycle service on app.state. | Reuse validation for future protected routes without API-specific empty-body/query restrictions. |

The new ownership contracts are a foundation, not anonymous document/conversation
storage or actual PDF/RAG authorization integration. Synthetic resource fixtures
must be labeled as such. No existing account data, collections or files move.

## Implemented authorization contracts

`sessions.authorization.require_session_owner` is a reusable FastAPI dependency.
It reuses R1.2 cookie parsing, transport, exact Origin/Fetch Metadata rules and CSRF
for unsafe methods, then R1.1 active lookup. It never creates, renews or adopts an
identity from body/query/path/owner headers. Anonymous routes reject Authorization
headers even alongside a valid cookie. Account routes retain JWT-only behavior:
a valid JWT remains an account identity regardless of unrelated cookies; an
invalid JWT never falls back to anonymous access. The optional account adapter
reuses get_current_user (one User lookup) and decodes the JWT again locally to
extract its verified deadline. It does not add refresh-session revocation to
legacy REST semantics. No production routes switch to either new adapter here.

OwnerContext is immutable, with only owner_type, owner_id and authorized_until.
Its public constructor rejects deserialization; private server issuers accept
verified identities. There are no credentials, credential digests, JWTs, CSRF or
personal fields. Python code inside the trusted server can bypass Python privacy;
this is an application trust boundary, not a cryptographic capability for clients.
Never return or accept contexts as request schemas or bearer tokens.

SessionAuthorizer.revalidate uses internal owner lookup with existing lifecycle
rules, without retaining a credential/digest or renewing. It may observe legitimate
renewal by another accepted operation. Invalid/expired/revoked sessions deny401,
unavailable storage503; no fallback/replacement. Account revalidation is separate
and requires its current JWT, which is not stored in the context. Each HTTP request
must obtain a fresh context. Do not cache contexts across requests as authorization.

## Resource and selection contracts

Future adapters receive OwnerScope(owner_type, owner_id, resource kind, namespace)
for listing or ResourceKey including resource_id for individual lookup. Queries
must constrain every field in storage, e.g. SQL WHERE owner_type=? AND owner_id=?
AND kind=? AND resource_id=? AND namespace=?, with parameterized values. A resource
ID alone is insufficient. OwnedResource is storage-produced metadata, never
client-supplied document metadata or a body authorization claim.

authorize_resource and authorize_listing require a live revalidation callback
before and after lookup and verify returned scope exactly. Unknown, wrong-owner
and mismatched-namespace records get the same generic404 without private IDs/data.
Adapter failures become static503. Listing is bounded (1–100), permits empty output
but rejects an entire wrong-owner/oversized result; future pagination belongs to
storage integration. No uniform timing guarantee is claimed for not-found cases.

authorize_selection accepts only 1–100 distinct opaque IDs, preserves order and
validates ALL against the owner/document namespace and state='ready', retrievable
true. Empty/None/duplicate/non-list selections get422, malformed/unknown/foreign/
deleted/not-ready/unavailable records404. No invalid selection becomes all-docs
retrieval and no partial selection is returned. AuthorizedSelection cannot be
constructed from a client payload; vector_filter requires it and the same owner.

The pre/post checks are snapshots, not a transaction across SQLite/Chroma/files.
Revoke/delete can occur immediately after a check. R1.4/R2 must revalidate before
delivery and commits, coordinate cancellation/writer fences and cleanup, and set
appropriate no-store headers for future protected data responses. Current pure
namespace helpers enforce the snapshot deadline but do not query storage; they
must not substitute for fresh authorization. Actual anonymous document isolation
is not fully implemented until real R2 repositories and routes use these contracts.

## Namespace conventions

All new namespaces use version1 and SHA-256 of a domain-separated owner TYPE + ID,
not the credential or its digest. Even identical identifiers across owner types
remain distinct. New names do not alias legacy `<prefix><id>_pdf_chatbot` collections.

- Temporary record keys include owner_type, owner_id, resource kind and resource_id;
  namespace is also validated. No new production resource table is created here.
- Namespace strings / future Chroma documents collections:
  `dm_v1_<session|account>_<64hex>_<documents|conversations|messages>_v1`.
  Real installed Chroma compatibility and owner/selection filter tests use explicit
  synthetic vectors, without embedding downloads or anonymous PDF ingestion.
- Future PDF directory: `<trusted absolute root>/dm_v1/<type>/<ownerhash>/`.
  PDF filename: SHA-256 of an authorized document's resource ID plus `.pdf`.
  No client filenames or path segments are used; IDs allow only bounded ASCII
  letters/digits/underscore/hyphen. Names are deterministic, not access grants.
- Namespace path resolution rejects symlink redirection below the trusted root.
  It does not create/open/move/delete files and cannot prevent local filesystem
  TOCTOU after validation. R2 must use safe opens and private directory permissions.
- Vector metadata uses owner_type, owner_id, owner_namespace and document_id;
  vector_filter returns AND of owner equality predicates and a nonempty authorized
  document_id IN list. No fallback to legacy collections or unfiltered retrieval.
- Ingestion/cleanup namespace: `dm_v1:<type>:<ownerhash>:<purpose>`; this is a prefix,
  not a unique job ID, job repository, cancellation lease or completed cleanup.

## Early admission and coexistence

authorize_session_upload can be injected into the existing UploadAdmission.authorize
callback before multipart parsing. Production still uses account authorization.
Controlled test routes demonstrate unauthorized/invalid-CSRF requests consume zero
body events, preserve byte/count/deadline/concurrency controls, and revalidate at
the endpoint after a potentially slow body. Two SQLite checks around an upload
are intentional to catch revocation/expiry during receive; no stale identity cache
replaces the second check. Ordinary dependency reuse can use FastAPI's per-request
dependency caching. No public diagnostic/upload/query route is registered here.

R2 must implement real owner-scoped temporary document/conversation/vector adapters,
READY filtering and safe paths without migrating account data implicitly. R3 may
remove account-era authentication/storage only through an explicit verified cutover.
There is no try-JWT-then-cookie fallback during coexistence. Dense retrieval, legacy
account collections/PDFs/messages, JWT refresh, SSE/WS and ownership remain unchanged.
