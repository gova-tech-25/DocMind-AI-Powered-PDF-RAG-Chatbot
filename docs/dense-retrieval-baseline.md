# Offline dense retrieval baseline

Run the evaluator with the pinned backend and development dependencies in the supported Linux runtime. Use the cached, approved `all-MiniLM-L6-v2` revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. The index loader requires a local snapshot. Mount the cache read-only and disable container networking when available. Run the evaluator in a fresh process with no deployment environment or production mounts.

```bash
# In the pinned Linux verification environment, with the repository mounted read-only.
export HF_HOME=/cache
export OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
cd /source
python eval_dense.py --trials 2 --out /reports/dense-v1-baseline.json
python eval_dense.py --trials 2 --out /reports/dense-v1-repeat.json
python eval_dense.py --compare /reports/dense-v1-baseline.json /reports/dense-v1-repeat.json
```

For these commands `/source` is the backend directory, `/cache/hub` contains the existing Hugging Face snapshot, and `/reports` is the only writable host mount. The evaluator creates temporary SQLite, PDF, Chroma and log directories inside the process environment. It indexes the approved handbook and a generated synthetic companion through the anonymous API, calls the owner-scoped production `probe` and `rank` methods for each cutoff, and checks direct Top-4 results against the retrieval-only SSE response. It uses a separate session to check the foreign-conversation fence and a narrower selection to check document isolation. No provider or generated answer is involved.

## Labels and scoring

- [`rag_dense_dataset_v1.json`](../backend/tests/rag_dense_dataset_v1.json) fixes the corpus, questions, cutoff values, splits and literal evidence anchors. The companion provides a second document, topical distractors, duplicated content and one longer page. An anchor must resolve to exactly one chunk in the stated document and one-based page before retrieval begins. A chunk receives binary relevance if it supports a stated part of the question. Both copies of a relevant duplicate may have annotations. Audit exact-text duplicate rates separately.
- The same intent family stays in one split. The held-out split shares documents and some chunks with calibration. Treat the results as a question holdout on two synthetic documents. Document-scale generalization needs separate fixtures.
- Precision uses a fixed K denominator. Recall divides by all labelled chunks for the question. Hit Rate measures whether any labelled chunk appeared. MRR and nDCG are truncated at K. `all_relevant` reports complete labelled chunk coverage. Macro averages exclude no-evidence questions, which are reported separately. Metrics assess passage ranking and coverage rather than answer quality. Exact-distance ties retain their observed order in exported rankings.
- Top-K evaluation uses a separate production index query for each K. The all-chunk probe exists only for offline distance analysis. Warm timings include normalized query embedding, selection validation, Chroma probe and passage validation. They exclude application startup, ingestion, HTTP overhead and optional generation. Context size is the character count of the JSON-escaped evidence blocks. It does not estimate a generator's token budget.
- Keep model and fixture hashes, chunk catalogue, per-question ranks and separate split summaries for later comparisons. The comparison command validates configuration, labels, ranks and cutoff metrics. Physical chunks can swap in an exact-distance tie only when their text hashes and relevance agree. Keep latency comparisons on equivalent hardware and concurrency settings. See [R5.1 results](R51-REPORT.md).
