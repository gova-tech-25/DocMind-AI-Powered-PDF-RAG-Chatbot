# R8 readiness handoff

The R7 local checkpoint covers anonymous session lifecycle, document management, SSE chat and citations, per-query metrics and the read-only research dashboard. The latest integrated browser baseline is 26/26 on a production build. The R7.6 backend, live HTTPS, OpenAPI and frozen benchmark results carry forward. [R7.7 verification](R77-REPORT.md)

- Obtain independent blind human annotations for all 60 R5.2 questions. Withhold the prior annotations, retrieval rankings and aggregate experimental results. Preserve both annotation sets, report agreement and Cohen’s kappa where applicable, adjudicate disagreements and reconcile metrics at the frozen cutoff. The AI-assisted review remains development evidence. [R5.2 acceptance criteria](R52-REPORT.md#mandatory-r8-acceptance-criteria)
- Carry forward the unresolved Chromium post-EOF cancellation discrepancy, the separate filesystem quota for research SQLite and its auxiliary files, and unverified real-model semantic answer quality. Keep the public-release gate open. [R7.6 report](R76-REPORT.md)
- Preserve unfiltered Top-K = 4, the default-off analytics adapter, the resource API opt-in gates, research suppression and retention, historical storage, and the zero-paid-API policy.

R8 awaits explicit authorization.
