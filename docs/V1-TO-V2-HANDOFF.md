# V1-to-V2 handoff

V1 is approved for controlled local retrieval-only deployment. The verified scope is single-process Linux, trusted loopback HTTPS, private storage and the approved cached MiniLM model. Public deployment and V2 work each await explicit approval. [R9 readiness assessment](R9-READINESS.md)

## Frozen V1 comparison baseline

- **Runtime** Owner-scoped, selected-document Chroma search with normalized MiniLM embeddings at revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` and squared L2 distance. Chunk size is 1,000 characters with 200-character overlap. Production returns at most four passages. Fixed thresholding, production deduplication and refill stay disabled. [R5 checkpoint](R56-REPORT.md)
- **Dataset** `docmind-dense-v1.0.0`, seven calibration and 16 held-out questions. Use the [frozen result](../backend/tests/baselines/dense_v1_0.json) and [labelled dataset](../backend/tests/rag_dense_dataset_v1.json). Held-out Top-4 macro Precision, Recall, Hit Rate, MRR and nDCG were **.333, 1.000, 1.000, 1.000 and 1.000** across 12 relevance-labelled questions. Keep the no-evidence cases separate for metrics requiring relevant chunks. [R5.1 methodology](R51-REPORT.md)
- **Experiments** The [R5.2 frozen cutoff and adjudication](R52-REPORT.md) and [R5.3 deduplication and refill comparison](R53-REPORT.md) preserve the experiments that left V1 retrieval unchanged. [Context budgeting](R54-REPORT.md) and [deterministic grounding](R55-REPORT.md) measure different stages and retain their own denominators.
- **Generation evidence** The separate 23-case Groq run delivered 15 generated responses and eight retrieval-only outcomes. AI-assisted strict end-to-end success was 14/23, with 14/14 citations matching full evidence. The small sample, incomplete attempt ledger and H14 preview truncation remain documented. Independent blind human validation and metric reconciliation remain future research requirements. [R8 case report](R8-REPORT.md)

## Comparison and release boundaries

- Use identical frozen datasets, splits, relevance definitions, metric formulas and denominators for matched comparisons. Select any new configuration on calibration data and reserve the held-out set for final evaluation. Record model, chunking, distance metric, candidate depth and filters. Report ranked retrieval, context retention, structural citation checks and semantic judgment separately.
- Preserve anonymous owner isolation, selected-document scope, expiry, cancellation and cleanup. Keep cloud generation and research analytics opt-in. Controlled benchmark evidence stays separate from visitor data.
- Public blockers carry forward. Verify patched ingress, TLS and automated renewal, hard workload and storage quotas including the separate research filesystem quota, target recovery and rollback, and the Chromium post-EOF cancellation gate. Power-loss durability, cross-store atomicity and forensic erasure remain outside V1’s verified guarantees. [Public-release requirements](R9-READINESS.md#outstanding-items)
