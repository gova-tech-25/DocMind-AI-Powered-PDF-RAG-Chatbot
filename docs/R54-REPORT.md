# R5.4 context and token-budget management

**R5.4 COMPLETE.** The anonymous generation path now budgets the actual rendered messages and reserves output capacity. Retrieval still returns up to four checked passages, with squared L2 ordering and no fixed relevance threshold or production deduplication.

## Context budgeting

The packer preserves the system instructions and full validated current question. It then fits whole evidence passages in rank order, followed by the newest contiguous suffix of up to four owned prior user questions. It keeps that suffix in chronological order. A legacy question longer than 2,000 characters forms a history boundary. The previous prompt sliced each prior question at 500 characters. The new prompt keeps each included question intact and stores no summary.

Returned passages retain their original source IDs, one-based pages, document and chunk IDs. The answer validator sees only the passages included in the prompt. A citation to an omitted passage triggers the existing insufficient-evidence fallback. Generation results expose inclusion and omission counts, the input count and its counting method. A question or first passage that cannot fit terminates generation with a sanitized SSE error, without a provider invocation or persisted turn. Retrieval-only operations bypass the budget and provider.

Prompt packing and output validation run off the event loop under the existing query admission slot. Cancellation joins the active worker before releasing its claims. The generation path rechecks authorization and the selection snapshot after prompt preparation and before provider invocation. The existing SQLite commit fence still controls persistence.

## Limits and counting

| Area | Behavior |
| --- | --- |
| Unrecognized model | Plans for 4,096 context tokens, including a 1,024-token output reserve. |
| Model-specific profile | `ANONYMOUS_GENERATION_CONTEXT_PROFILES` keys exact provider `model_name` or `model` identifiers. Profiles specify 512–262,144 total context tokens and a 64–8,192 token reserve smaller than the window. |
| Estimated count | One token per UTF-8 byte of the rendered system and user messages, plus 96 for message framing and the assistant prefix. Actual provider accounting depends on its tokenizer and message template. |
| Exact count | An explicitly configured already-local tokenizer applies the matching chat template and generation prefix. It loads from an absolute directory with local-only loading and remote custom code disabled. A configured tokenizer that cannot run fails closed. |
| Generated answer | Before delivery and persistence, the application checks the answer against the reserve. The existing 4,000-character cap and generation deadline also apply. The provider must enforce its own server-side output limit. |

The stock application has no default anonymous generator. The MiniLM embedding tokenizer is unsuitable for generation. Exact counts are conditional on the deployed adapter using the same chat template. The local exact-count test used a synthetic tokenizer and downloaded no model. See [runtime configuration](runtime-configuration.md#generation-context-budget) and [SSE contract](session-query.md#selection-context-and-persistence).

## Frozen ranking and long-context evaluation

The offline study reused the 83 frozen R5.1 and R5.2 ranked queries, supplied four short synthetic prior questions each, and applied the default budget to their fixed Top-4 passages. Counts below measure post-budget evidence and fact retention, separate from ranked retrieval precision or recall. Original and budgeted prompts are compared using the same estimator.

| Split | Passages before → after | Supporting facts before → after | Whole prior questions retained | Mean message chars before → after | Mean estimated input before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| R5.1 calibration | 28 → 28 | 8 → 8 | 28/28 | 2,298 → 2,298 | 2,394 → 2,394 |
| R5.1 held out | 64 → 62 | 15 → 15 | 64/64 | 2,290 → 2,209 | 2,386 → 2,305 |
| R5.2 calibration | 120 → 120 | 20 → 20 | 120/120 | 1,846 → 1,846 | 1,942 → 1,942 |
| R5.2 held out | 120 → 120 | 19 → 19 | 120/120 | 1,829 → 1,829 | 1,925 → 1,925 |

All 62 annotated facts already present in the retrieved sets survived. The two omitted passages were lower-ranked and unlabelled. The measurements describe the frozen fixtures. In live documents the packer uses ranking and budget without a factual sufficiency judgment.

- Four long synthetic passages and four long prior questions produced an old prompt estimated at 6,834 input tokens, including four partial history entries. The 4,096-token fallback retained two of four supporting facts, zero history entries, and used 2,806 estimated input tokens. An explicit 8,192-token profile kept all four facts and one whole prior question at 6,519 estimated input tokens.
- A 1,500-character Unicode query failed at prompt packing with `query_context_limit`. A model window too small for the highest-ranked whole passage returned `evidence_context_limit`.
- Across the four frozen splits, median in-process preparation rose from **0.026–0.048 ms** for the old renderer to **0.135–0.235 ms** for the budgeted path. The comparison excludes worker scheduling, tokenizer loading, provider and storage I/O. It measures the estimated counter on this CPU environment.

Raw results are in `%TEMP%/docmind-r54-verification/reports/budget-evaluation.json`. The offline study is reproducible with [the verification runner](../backend/tests/verification/context_budget_eval.py) and sealed R5.1 and R5.2 rankings.

## Verification and R5.5 readiness

The 11 focused budget tests and the full 681-test backend suite passed with zero skips. The full run reported the 12 existing multipart and dependency warnings. Two fresh Chromium SSE runs passed 18/18 through local HTTPS with a disposable certificate, a certificate-specific Chromium pin and real nginx and Uvicorn. They covered owner scope, cancellation, revocation, validated generation and replay. Compose retained the opt-in defaults and passed the model profile JSON through correctly. `pip check` passed. The disposable Docker resources were removed and all 33 historical volume names and labels matched. No paid inference or new model downloads were used.

R5.5 can use the budgeted generation path and frozen retrieval baselines after explicit approval. Independent blind human annotation and metric reconciliation remain mandatory for R8. Resource APIs remain opt-in, historical Chromium cancellation ordering remains unresolved and public release stays blocked.
