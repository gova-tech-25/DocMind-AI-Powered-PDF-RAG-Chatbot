# Anonymous RAG query and SSE

R2.5 adds one opt-in endpoint to the temporary conversation API. Set
`ANONYMOUS_QUERY_ENABLED=true` only when anonymous conversations, anonymous PDFs
and private indexing are enabled. All four settings default off. Enabling
anonymous generation additionally requires `ANONYMOUS_GENERATION_ENABLED=true`
and an explicitly installed trusted local provider factory passed to
`create_application(anonymous_local_provider_factory=...)`. The stock app supplies
no factory and builds no anonymous provider. A factory belongs to deployment
code and must stay local and non-billable. Anonymous requests cannot configure
providers, secrets or endpoint URLs. The account provider settings have no role
in this path.

## Dependencies and ownership

| Existing component | Use in R2.5 |
|---|---|
| Session authorizer, CSRF and HTTP admission | Cookie-only, exact origin, active owner; authorizes before parsing the request |
| Account SSE response transport | Monitors disconnect while waiting for work and closes event iterators |
| R1 operation coordinator | Registers requests before protected work, polls terminal authorization and tracks unresolved operations |
| R2.4 conversations, selections and messages | Captures one owned selection, loads bounded prior question context when generating and persists completed turns |
| R2.3 MiniLM and Chroma | Reuses the pinned embedding worker, one private owned collection and the dense filtered probe |
| Shared evidence context and citation validation | Encodes untrusted passage text and maps answer citations only to authorized sources |

The account REST and SSE routes continue to use account
authorization, account collections and their existing query preparation.

## HTTP and SSE contract

`POST /api/v1/session/conversations/{identifier}/query/stream` requires an active
anonymous session cookie, matching `X-DocMind-CSRF` header and trusted Origin.
The body is `{"question":"…","request_id":"<UUID>","mode":"retrieval"}`.
Question length after trimming is 1–2,000 characters. Mode is `retrieval`
(default) or `generation`. Unknown fields and malformed values are rejected.
The existing JSON body limit and 32 KiB conversation ingress limit apply.

The browser first reads `GET .../{identifier}/documents?for_query=true`. This
passive owner-scoped read checks the ordered READY metadata against the current
index format and returns `document_ids`, an opaque `revision` and
`generation_available`. Compare the ordered IDs with the reviewed selection.
Send the revision as `expected_scope` in the POST body. The query service checks
it against the operation's own snapshot before embedding or replay. A change
returns an SSE error and leaves the scope unchanged. Physical index checks and
the existing commit and delivery fences still run at execution time. Earlier
callers can continue omitting `expected_scope`.

Before streaming, HTTP 400 covers conflicting credentials, 401 missing or
terminal sessions, 403 Origin or CSRF failures, 404 malformed conversation
IDs, 409 generation disabled, 413 oversized bodies, 422 invalid body fields,
and 503 unavailable admission or provider configuration. Once started, the
transport returns `text/event-stream`, `Cache-Control: no-store` and
`X-Accel-Buffering: no`. Nginx buffering and compression are disabled for
these conversation paths. OpenAPI gains one path when queries are enabled.

Each SSE frame is a JSON object in a `data:` line, with `type`, `request_id`
and `mode`. Successful streams emit `start`, `response`, then `complete`.
`response.result` contains ranked passages and citations for retrieval, or an
answer, `generation_status`, and validated citations for generation. Ranked passages include
source ID, document ID, chunk ID, filename, one-based page, text, rank, and
raw squared L2 distance. A completed event includes the ordered pair of
persisted messages. The `replayed` flag marks completed-turn retries.
`error` carries a stable code and safe message. Registration/capacity failures
can emit an error before a start. Selection, resource and provider failures
after acceptance terminate the stream with an error. A deliverable
`cancelled` is terminal. A lost connection can prevent delivery of any
terminal frame.

Retrieval responses distinguish `delivery: "retrieval"` from generated
`delivery: "buffered"`. Provider output is validated before being emitted.
`provider_delivery` indicates whether a trusted provider internally produced
native chunks or returned one buffered answer. The API does not emit
pre-validation token deltas. That avoids delivering fabricated source IDs and
leaking provisional output from a failed turn.

## Selection, context and persistence

The accepted operation reads one ordered SQLite selection, including document
status, index fingerprint, index update stamp and page/chunk counts. Retrieval
requires one to 16 compatible READY documents and at most 16,384 indexed
chunks across that selection. Empty, excessive, or ineligible
selections fail without broadening scope. The single-process document claims
exclude overlapping index mutations while Chroma is being inspected. The
filter passed to Chroma always combines selected IDs, the owner namespace
and the index fingerprint. The result is independently checked against the
same snapshot. Missing collections and failed storage operations are distinct.

Query embedding uses `sentence-transformers/all-MiniLM-L6-v2` at revision
`1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. It is local-only, CPU-based, 384
dimensions, finite and L2-normalized. Chroma keeps existing squared-L2
ascending ranking and returns at most four chunks of up to 1,000 characters.
Page references correspond to original PDF pages. There is no cross-owner,
account collection, all-documents or global fallback.

Retrieval requires no provider and performs no query rewriting. No matches
produce an explicit `no_evidence` result. Generation consumes only the checked
retrieved evidence as supporting context. It preserves the system instructions
and current question, then fits a rank-ordered prefix of whole passages before
considering history. Up to four preceding owned user questions can supply
reference context as a contiguous recent suffix in chronological order. Whole
questions are kept up to the 2,000-character request limit. An oversized legacy
entry breaks that suffix. Stored turns stay intact. The application treats PDF
text and history as untrusted data. Citations can refer only to original source
IDs included in the prompt. The server renders the final excerpts and citation
metadata after validating the provider response.

Generation with evidence includes a `context_budget` object in `response.result`.
It reports `counting` (`exact` or `estimated`), context and reserved-output
limits, input token usage, and included/omitted evidence and history counts.
Failed generation emits a terminal SSE error and saves no turn.
`query_context_limit` means the current question and system instructions cannot
fit. `evidence_context_limit` means the highest-ranked whole passage cannot
fit. `generation_context_unavailable` identifies an unusable context profile,
and `generation_output_limit` identifies an answer above the reserved output
budget. The local 4,000-character output cap and 45-second default cooperative
timeout also apply. See [generation context configuration](runtime-configuration.md#generation-context-budget).

### Local provider answer contract

The opt-in local generation factory must return one JSON object with `status`
and `excerpts`. Native chunks may split that object across messages. The server
buffers the entire object before validation and delivery. For example:

```json
{"status":"answered","excerpts":[{"source_id":"S1","quote":"Office hours begin at 8 am."}]}
```

`answered` and `partial` require one to four supported excerpts. `conflicting`
requires distinct quotes from at least two included source IDs. The model
proposes whether the quotes are relevant, represent a partial answer or conflict.
`ambiguous` and `insufficient_evidence` require an empty excerpt list and produce
fixed server notices. The first asks for clarification. The second abstains.
The `generation_status` field records that decision. The existing `outcome`
field describes whether retrieval produced evidence.

Every quote must match a whole budgeted passage or a whole sentence-like unit
after whitespace normalization. The server attaches the original document ID,
chunk ID and page from the authorized evidence. Duplicate keys, unknown or
omitted source IDs, model-supplied page metadata, embedded citation brackets,
unsupported quotes and other malformed output produce terminal
`generation_invalid_answer` without a saved turn. Provider failures keep the
existing terminal error behavior. A valid abstention can be stored and replayed
as its own generation status. The format and citation checks verify provenance
and verbatim text. Relevance, qualifier scope, factual completeness and whether
two quotations truly conflict still require independent evaluation.

The read and write path rechecks the same selection and READY generations.
Index start and completion advance a monotonic document stamp. The final
protected SQLite transaction checks the session, conversation and selected
document snapshot, then stores both messages and citations together. SQLite
schema version 4 adds a nullable, bounded assistant-row JSON envelope.
Legacy turns retain their old shape. Conversation history exposes response
mode for new turns and keeps the internal fingerprint private.

The chat interface uses `GET .../{identifier}/messages?latest=true&limit=20`
to load the latest committed messages in chronological order. Pass the returned
`next_before` as `before` to read an earlier page. The opted-in view includes
the query request ID, retrieval outcome and generation status on committed
assistant messages where available. It also preserves authoritative citation
metadata. The existing forward `after` pagination keeps its original payload.

The persisted request fingerprint binds normalized question, response mode,
top-K, and the ordered authoritative document snapshot. A separate execution
fingerprint binds the captured generation history as well. Matching retries
replay the stored pair, with current session and selected-index checks and
without another embedding or provider call. Changing the request mode,
question, selection or index generation requires a fresh request ID. A
concurrent duplicate receives an in-flight error. The database uniqueness
constraint protects persisted pairs across restart. The four-slot default
query admission limit and R1 operation caps are process-local.

## Disconnect, deletion and residual boundaries

Disconnect sets a transport flag and requests cancellation. Started worker
threads are joined before unregistering their operation. The final SQLite
worker checks for disconnect just before releasing its savepoint. Cancellation
noticed by that guard rolls back the pair. After the guard, the finite commit
may complete and remain replayable even if delivery is lost. Terminal
authorization is checked before and after the SQLite mutation. The R1
monitor polls by default every second, and explicit revocations signal
operations locally. Passive queries and polling do not renew inactivity.

Deleting a conversation or selected document, replacing the selection, or
reindexing a selected document invalidates an in-flight snapshot at the next
comparison. Document mutations competing with an active Chroma claim can
receive the existing busy error and retry. The final fence prevents stale
turns from committing after SQLite observes a terminal session, a deleted
conversation or a different document snapshot. Bytes already delivered or in
transit cannot be recalled. SQLite, Chroma and the filesystem retain separate
transaction boundaries. Uncooperative provider or thread work cannot always
be interrupted immediately. Full physical cleanup, parser isolation, aggregate
quotas and public deployment remain outside R2.5.
