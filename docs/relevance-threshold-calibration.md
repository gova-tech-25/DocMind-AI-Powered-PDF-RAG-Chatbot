# Offline relevance threshold protocol

The R5.2 study keeps the [R5.1 baseline](../backend/tests/baselines/dense_v1_0.json) and production Top-4 unchanged. Candidate filters retain a selected passage when its squared L2 distance is less than or equal to the cutoff. No production filter is involved.

## Split and labels

The [versioned dataset](../backend/tests/rag_threshold_dataset_v1.json) has separate Orchard/Maple calibration and Lake/Ridge held-out corpora. No document, exact fixture page, question or intent family crosses the split. A question is answerable when all of its explicit required fact groups have support. Each group contains interchangeable source annotations. A source annotation names a document, page and literal evidence span. Match it to an indexed chunk before viewing search results. Labels apply only to the selected fixture documents. Carry out an independent review on a blind packet of passages and questions before treating the labels as reviewed.

## The decision rule

1. Collect calibration through the production owner-scoped index without generation. Keep Top-4 and the embedding model fixed. Sweep inclusive cutoffs at every observed calibration Top-4 distance. Compare with retaining all four passages.
2. An eligible cutoff may reduce calibration corpus chunk recall, answerable-question acceptance or complete fact-group coverage by at most 5 absolute percentage points versus retaining all four. Among eligible cutoffs, minimize question false acceptance, then maximize chunk F1, then choose the lower cutoff. Freeze the selected distance before scoring the held-out partition. A candidate with less than 20 absolute percentage points of calibration false-acceptance improvement remains exploratory.
3. Evaluate only the frozen cutoff and the unfiltered reference on the held-out set. Use 5,000 paired bootstrap draws over intent families with seed 52001. Require at least a 20-point held-out false-acceptance reduction with a 95% paired interval excluding zero. Require the lower confidence bound for each of the three recall or coverage deltas to be at least −5 points. The bootstrap describes this synthetic fixture population. It cannot establish portability to other documents or production traffic. Production activation requires additional independent evidence and explicit approval.

Chunk precision measures the fraction of retained passages that support a required fact. Chunk recall includes every labelled relevant chunk in the denominator, even beyond Top-4. Chunk false acceptance and false rejection use initially returned irrelevant and relevant passages as their respective denominators. Question acceptance means at least one passage remains. It can be a false acceptance for a no-evidence question or a weak acceptance for a partially supported answerable question. Complete fact-group coverage is reported separately. Neither level measures generated answer correctness.

## Reproduce

Use the [offline Linux setup](dense-retrieval-baseline.md) and approved cache. In the pinned verification environment, with `/source` mounted read-only, `/cache` containing the cached model and `/reports` writable, run the commands in this order. Make the ranking collections in independent disposable processes so the held-out corpus cannot affect selection.

```bash
python /source/eval_threshold.py --collect calibration --out /reports/calibration.json
python /source/eval_threshold.py --calibrate /reports/calibration.json --out /reports/frozen-calibration.json
python /source/eval_threshold.py --collect held_out --out /reports/held-out.json
python /source/eval_threshold.py --assess /reports/held-out.json /reports/frozen-calibration.json --out /reports/held-out-assessment.json
```

For repeatability, collect each split again into a different report file and compare the results with `--compare REFERENCE REPEAT --out RESULT`. The comparison checks exact distances, ranks, fact groups and configuration. Independent annotation is a separate verification step.
