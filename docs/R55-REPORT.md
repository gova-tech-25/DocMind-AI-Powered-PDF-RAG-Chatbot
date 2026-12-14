# R5.5 grounded answers, citations and abstention

**R5.5 COMPLETE.** Anonymous generation now accepts a structured, extractive response from the explicitly configured local provider. Production dense retrieval still returns up to four passages from the authorized selection, with no fixed distance threshold. Retrieval-only requests still need no provider.

## Grounding and persistence

The system instructions treat the question, prior questions and retrieved PDF text as data. Evidence keeps the existing JSON escaping and R5.4 context budget. The provider supplies a status and up to four source-ID and quote pairs. The server checks the final buffered response against only the passages actually included in the prompt. Quotes must match a whole normalized passage or sentence-like unit. The server emits the quote as source text and attaches the original citation metadata, including the document, chunk and one-based page. Model-supplied page numbers and document metadata are outside the provider contract.

The validator rejects malformed JSON, duplicate fields, unknown or omitted source IDs, unsupported quote text, repeated source–quote pairs and embedded citation brackets. An injected instruction from a PDF cannot create a new source ID or authorize an uncited claim. The application does not execute retrieved text or tool instructions. A provider can still select a misleading or irrelevant verbatim excerpt, including text written to mislead it. The quote matcher checks textual grounding and provenance. It cannot establish relevance, factual truth, qualifier scope or entailment.

| Provider status | Server behavior |
| --- | --- |
| `answered` | Render the checked excerpts with authoritative citations. |
| `partial` | Render supported excerpts and a notice that the evidence answers only part of the request. |
| `conflicting` | Present distinct excerpts from at least two sources with a conflict notice. Whether the sources genuinely contradict each other remains a semantic judgment. |
| `ambiguous` | Ask the user to clarify the entity, time frame or policy. |
| `insufficient_evidence` | Return the fixed abstention notice, with no citations. No retrieved evidence also takes this path without invoking a provider. |

Valid answer and abstention statuses can be persisted and replayed. An invalid provider response emits terminal `generation_invalid_answer`, exposes no provider text and saves no turn. Provider failures retain the existing terminal error. Native provider chunks are buffered before validation. Auth, selection checks, cancellation and the atomic SQLite turn write still govern delivery and persistence. An invalid attempt leaves its request ID available for retry. A completed valid turn replays without a provider call. The [provider and SSE contract](session-query.md#local-provider-answer-contract) records the internal response format.

## Evaluation

The verification used the sealed R5.1 and R5.2 rankings and authored synthetic responses. It made no generation-model or judge calls. The frozen run is label-guided oracle playback through current prompt preparation and the validator. Labels select the supplied quotes and expected decision, so these totals measure compatibility and evidence coverage.

| Frozen corpus | Questions | Answered | Partial | Ambiguous | Insufficient | Available fact groups quoted | Authoritative citations |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| R5.1 | 23 | 16 | 0 | 2 | 5 | 19/23 | 20 |
| R5.2 | 60 | 29 | 2 | 1 | 28 | 38/39 | 38 |

The three clarification cases intentionally omitted five available fact groups. Two additional required R5.2 groups were unavailable in the fixed retrieved and budgeted context. The evaluation preserves the R5.2 C16 adjudication. None of these counts establishes a general end-to-end answer-quality rate.

The 14 authored protocol cases all matched their expected accept or reject disposition. Six invalid proposals were rejected, including fabricated or omitted citations, unsupported claims, incorrect page metadata, injected bracket references and malformed JSON. Among the eight accepted outputs, the fixture judged six answer or abstention decisions correct. Four of five substantive answers were correct. All six delivered excerpt claims carried a valid authoritative citation, while five of six supported the question under the authored semantic labels. The validator correctly carried both expected abstention or clarification outcomes and did not detect one deliberately false abstention among 12 substantive cases. These are diagnostic counts from deliberately constructed cases. The irrelevant verbatim excerpt is the counterexample to treating citation checks as a factual correctness guarantee.

Median server-side validation time was **0.021 ms** and p95 **0.064 ms** over 420 in-process samples. This excludes provider execution, tokenization, retrieval and network time. No approved local generation model was identified in the existing model inventory. Real-model answer quality, hallucination and abstention rates, and generation latency remain unverified. The strict contract trades free-form paraphrase and synthesis for verifiable excerpt text and source attribution.

## Verification and R5.6 readiness

The focused suite passed 97 tests covering provider failure, cancellation and replay, invalid citation rejection, context-budget omission, authoritative pages, abstention and session isolation. Two isolated Chromium SSE runs passed 20/20 through local nginx and Uvicorn, including rejection without persistence and a completed abstention. The first browser run had one indexing-setup HTTP 503 before generation while the focused suite was active. The isolated rerun passed without changing limits, timeouts or assertions. The original failed transcript was retained.

The fresh full backend run passed 699 tests with zero skips. `pip check` passed. The existing 12 multipart and dependency warnings remain. The R5.4 comparison runner also processed all 83 fixture queries with the current system prompt for budgeted counts and the historical prompt for the unbudgeted reference. Disposable resources were removed, all 33 historical volume names and labels matched, and no paid API calls or new model downloads were used. Sealed evidence is under `%TEMP%/docmind-r55-verification/reports/`.

Use the validated extractive contract and the frozen dense retrieval baseline for R5.6 once approved. The full verification evidence and [offline evaluation runner](../backend/tests/verification/generation_eval.py) keep deterministic protocol checks separate from real-model evaluation. Independent blind human validation remains mandatory for R8. Resource APIs stay opt-in. Historical Chromium cancellation ordering remains unresolved and public release stays blocked.
