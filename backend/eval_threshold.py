"""Offline, split-locked dense threshold study. Uses the production Top-4 probe only."""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from random import Random
import secrets
from tempfile import TemporaryDirectory

from eval_dense import (HERE, ORIGIN, catalogue_for, distribution, provision, ranked, resolve_labels,
                        serialize_hits, verify_api)

DATASET = HERE / "tests" / "rag_threshold_dataset_v1.json"
K = 4
MARGIN = .05
MIN_FALSE_ACCEPTANCE_DROP = .20
BOOTSTRAP_RESAMPLES = 5000
BOOTSTRAP_SEED = 52001
GRID = (.8, 1., 1.2, 1.4, 1.6)


def dataset_hash():
    return sha256(DATASET.read_bytes()).hexdigest()


def load_dataset():
    dataset = json.loads(DATASET.read_bytes())
    validate_splits(dataset)
    return dataset


def validate_splits(dataset):
    splits = dataset["splits"]
    if set(splits) != {"calibration", "held_out"}:
        raise ValueError("Calibration and held-out partitions are required.")
    seen_ids, seen_questions, seen_families, seen_documents, seen_pages = set(), set(), set(), set(), set()
    for block in splits.values():
        documents = set(block["fixtures"])
        page_text = {" ".join(text.casefold().split()) for doc in block["fixtures"].values() for text in doc["pages"]}
        families = {case["family"] for case in block["cases"]}
        ids = {case["id"] for case in block["cases"]}
        questions = {" ".join(case["question"].casefold().split()) for case in block["cases"]}
        if (seen_documents & documents or seen_pages & page_text or seen_families & families
                or seen_ids & ids or seen_questions & questions or len(ids) != len(block["cases"])
                or len(questions) != len(block["cases"])):
            raise ValueError("Documents, fixture pages, questions, IDs and families must be partition-exclusive.")
        for case in block["cases"]:
            if any(not group or any(label["document"] not in documents for label in group)
                   for group in case["groups"]):
                raise ValueError(f"Invalid evidence group in {case['id']}.")
        seen_ids.update(ids)
        seen_questions.update(questions)
        seen_families.update(families)
        seen_documents.update(documents)
        seen_pages.update(page_text)


def evidence_groups(cases, catalogue, split):
    """Resolve each independently satisfiable fact group against actual indexed chunks."""
    mapping = {}
    for case in cases:
        groups = []
        for group in case["groups"]:
            row = {"id": case["id"], "family": case["family"], "split": split,
                   "category": "answerable", "relevance": group}
            groups.append(resolve_labels({"cases": [row]}, catalogue)[case["id"]])
        mapping[case["id"]] = groups
    return mapping


async def collect(split, dataset):
    import httpx

    from app.main import app
    from app.sessions.query import TOP_K
    from app.sessions.vector_index import FINGERPRINT, CONFIG

    block = dataset["splits"][split]
    if TOP_K != K:
        raise ValueError("Calibration requires the production cutoff of four passages.")
    transport = httpx.ASGITransport(app=app)
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client,
                httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as other):
        state = app.state
        owner, conversation, documents, fixture_hashes = await provision(client, state, block)
        catalogue, by_id, _ = catalogue_for(state.session_index, owner, documents)
        groups = evidence_groups(block["cases"], catalogue, split)
        results = []
        async with state.session_operations.register(owner) as op:
            snapshot = await state.session_selections.snapshot(owner, conversation)
            for case in block["cases"]:
                hits, vector, _ = await ranked(state, op, conversation, snapshot, case["question"], TOP_K)
                all_hits, _, _ = await ranked(state, op, conversation, snapshot, case["question"],
                                              len(catalogue), vector=vector)
                if {hit.chunk_id for hit in all_hits} != set(by_id):
                    raise RuntimeError("Distance analysis requires every selected synthetic chunk.")
                results.append({**case, "groups": groups[case["id"]], "top_four": serialize_hits(hits, by_id),
                                "all_hits": serialize_hits(all_hits, by_id)})
        anchor = results[0]
        verification = await verify_api(client, other, state, owner, conversation, documents,
            {"question": anchor["question"], "by_k": {str(K): {"hits": anchor["top_four"]}}}, K, by_id)
    return {"split": split, "dataset_version": dataset["version"], "dataset_sha256": dataset_hash(),
            "fixture_sha256": fixture_hashes, "index_config": CONFIG, "index_fingerprint": FINGERPRINT,
            "k": TOP_K, "verification": verification, "cases": results}


def collect_disposable(split):
    original = Path.cwd()
    with TemporaryDirectory(prefix="docmind-threshold-") as workspace:
        os.chdir(workspace)
        for name in ("uploads", "logs"):
            Path(name).mkdir()
        os.environ.update(SECRET_KEY=secrets.token_hex(32), ANONYMOUS_SESSION_DB_PATH=str(Path(workspace, "sessions", "db.sqlite3")),
            CHROMA_PERSIST_DIR=str(Path(workspace, "shared-chroma")), UPLOAD_DIR=str(Path(workspace, "uploads")),
            ANONYMOUS_PDF_ROOT=str(Path(workspace, "pdfs")), ANONYMOUS_SESSION_ALLOWED_ORIGINS=ORIGIN,
            ANONYMOUS_PDF_ENABLED="true", ANONYMOUS_INDEX_ENABLED="true", ANONYMOUS_CONVERSATIONS_ENABLED="true",
            ANONYMOUS_QUERY_ENABLED="true", ANONYMOUS_GENERATION_ENABLED="false", LLM_METADATA_PROBES="false",
            HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", ANONYMIZED_TELEMETRY="false", WEB_CONCURRENCY="1")
        os.environ.setdefault("OMP_NUM_THREADS", "2")
        os.environ.setdefault("MKL_NUM_THREADS", "2")
        try:
            return asyncio.run(collect(split, load_dataset()))
        finally:
            os.chdir(original)


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def f1(precision, recall):
    if precision is None or recall is None:
        return None
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.


def relevance(row):
    return set().union(*row["groups"])


def at_threshold(row, threshold):
    relevant = relevance(row)
    retrieved = {hit["chunk"] for hit in row["top_four"]}
    accepted = {hit["chunk"] for hit in row["top_four"] if threshold is None or hit["distance"] <= threshold}
    return {"labelled": len(relevant), "returned_relevant": len(retrieved & relevant),
            "returned_irrelevant": len(retrieved - relevant),
            "retained_relevant": len(accepted & relevant), "retained_irrelevant": len(accepted - relevant),
            "answerable": bool(relevant), "accepted": bool(accepted),
            "complete": bool(relevant) and all(accepted.intersection(group) for group in row["groups"]),
            "has_support": bool(accepted & relevant), "family": row["family"], "id": row["id"],
            "accepted_chunks": sorted(accepted)}


def metrics(decisions):
    totals = {key: sum(row[key] for row in decisions) for key in ("labelled", "returned_relevant",
        "returned_irrelevant", "retained_relevant", "retained_irrelevant", "answerable", "accepted", "complete", "has_support")}
    tp, fp = totals["retained_relevant"], totals["retained_irrelevant"]
    precision, recall = ratio(tp, tp + fp), ratio(tp, totals["labelled"])
    answerable = totals["answerable"]
    unanswerable = len(decisions) - answerable
    falsely_accepted = sum(row["accepted"] and not row["answerable"] for row in decisions)
    falsely_rejected = sum(not row["accepted"] and row["answerable"] for row in decisions)
    question_precision = ratio(answerable - falsely_rejected, totals["accepted"])
    question_recall = ratio(answerable - falsely_rejected, answerable)
    return {**totals, "questions": len(decisions), "unanswerable": unanswerable,
            "false_accepts": falsely_accepted, "false_rejects": falsely_rejected,
            "chunk_precision": precision, "chunk_recall": recall, "chunk_f1": f1(precision, recall),
            "chunk_false_acceptance": ratio(fp, totals["returned_irrelevant"]),
            "chunk_false_rejection": ratio(totals["returned_relevant"] - tp, totals["returned_relevant"]),
            "question_precision": question_precision, "question_recall": question_recall,
            "question_f1": f1(question_precision, question_recall),
            "question_false_acceptance": ratio(falsely_accepted, unanswerable),
            "question_false_rejection": ratio(falsely_rejected, answerable),
            "abstention": ratio(len(decisions) - totals["accepted"], len(decisions)),
            "complete_support": ratio(totals["complete"], answerable),
            "any_support": ratio(totals["has_support"], answerable)}


def score(rows, threshold):
    return metrics([at_threshold(row, threshold) for row in rows])


def distances(rows):
    positive, negative, unsupported, nearest = [], [], [], []
    for row in rows:
        known = relevance(row)
        if known:
            for hit in row["all_hits"]:
                (positive if hit["chunk"] in known else negative).append(hit["distance"])
        else:
            unsupported.extend(hit["distance"] for hit in row["all_hits"])
            nearest.append(row["top_four"][0]["distance"])
    return {name: distribution(values) for name, values in
            (("relevant", positive), ("irrelevant_on_answerable", negative),
             ("all_on_unanswerable", unsupported), ("nearest_on_unanswerable", nearest))}


def calibrate(evidence):
    if evidence["split"] != "calibration":
        raise ValueError("Threshold selection accepts only the calibration partition.")
    rows = evidence["cases"]
    baseline = score(rows, None)
    values = sorted({hit["distance"] for row in rows for hit in row["top_four"]})
    candidates = [dict(threshold=value, metrics=score(rows, value)) for value in values]
    def admissible(result):
        return all(result[name] >= baseline[name] - MARGIN - 1e-12
                   for name in ("chunk_recall", "complete_support", "question_recall"))
    admissible_candidates = [entry for entry in candidates if admissible(entry["metrics"])]
    chosen = min(admissible_candidates, key=lambda entry: (
        entry["metrics"]["question_false_acceptance"], -(entry["metrics"]["chunk_f1"] or 0), entry["threshold"]))
    gain = baseline["question_false_acceptance"] - chosen["metrics"]["question_false_acceptance"]
    return {key: evidence[key] for key in ("dataset_sha256", "dataset_version", "index_config", "index_fingerprint", "k")} | {
        "selection_split": "calibration", "calibration_fixture_sha256": evidence["fixture_sha256"],
        "max_recall_or_coverage_loss": MARGIN, "minimum_false_acceptance_drop": MIN_FALSE_ACCEPTANCE_DROP,
        "calibration_no_threshold": baseline, "calibration_candidate": chosen,
        "calibration_grid": [dict(threshold=value, metrics=score(rows, value)) for value in GRID],
        "searched_breakpoints": len(candidates), "admissible_breakpoints": len(admissible_candidates),
        "calibration_false_acceptance_drop": gain, "calibration_distances": distances(rows),
        "trial_candidate_only": gain < MIN_FALSE_ACCEPTANCE_DROP}


def quantile(values, prob):
    values.sort()
    index = (len(values) - 1) * prob
    lower = int(index)
    weight = index - lower
    return values[lower] * (1 - weight) + values[min(lower + 1, len(values) - 1)] * weight


def paired_intervals(rows, threshold):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["family"]].append((at_threshold(row, None), at_threshold(row, threshold)))
    groups = list(grouped.values())
    names = ("chunk_recall", "complete_support", "question_recall", "question_false_acceptance")
    samples = {name: [] for name in names}
    random = Random(BOOTSTRAP_SEED)
    for _ in range(BOOTSTRAP_RESAMPLES):
        draw = [pair for group in random.choices(groups, k=len(groups)) for pair in group]
        old, new = zip(*draw, strict=True)
        old_scores, new_scores = metrics(old), metrics(new)
        for name in names:
            if new_scores[name] is not None and old_scores[name] is not None:
                samples[name].append(new_scores[name] - old_scores[name])
    return {name: {"lower": quantile(values, .025), "upper": quantile(values, .975), "draws": len(values)}
            for name, values in samples.items()}


def assess(evidence, frozen):
    if evidence["split"] != "held_out" or frozen["selection_split"] != "calibration":
        raise ValueError("Final evaluation requires fresh held-out evidence and a frozen calibration file.")
    for field in ("dataset_sha256", "dataset_version", "index_fingerprint", "index_config", "k"):
        if frozen[field] != evidence[field]:
            raise ValueError(f"Held-out evidence conflicts with frozen calibration: {field}.")
    if set(evidence["fixture_sha256"].values()) & set(frozen["calibration_fixture_sha256"].values()):
        raise ValueError("Calibration and held-out documents must be independent.")
    threshold = frozen["calibration_candidate"]["threshold"]
    rows = evidence["cases"]
    reference, candidate = score(rows, None), score(rows, threshold)
    uncertainty = paired_intervals(rows, threshold)
    meets_quantitative_gate = (
        not frozen["trial_candidate_only"]
        and reference["question_false_acceptance"] - candidate["question_false_acceptance"] >= MIN_FALSE_ACCEPTANCE_DROP
        and uncertainty["question_false_acceptance"]["upper"] < 0
        and all(uncertainty[key]["lower"] >= -MARGIN for key in ("chunk_recall", "complete_support", "question_recall"))
    )
    return {"threshold": threshold, "held_out_no_threshold": reference, "held_out_candidate": candidate,
            "held_out_distances": distances(rows), "paired_delta_intervals_95_percent": uncertainty,
            "bootstrap_seed": BOOTSTRAP_SEED, "bootstrap_resamples": BOOTSTRAP_RESAMPLES,
            "bootstrap_cluster": "family", "quantitative_gate": meets_quantitative_gate,
            "verification": evidence["verification"], "held_out_fixture_sha256": evidence["fixture_sha256"],
            "per_question": [{"id": row["id"], "category": row["category"],
                "no_threshold": at_threshold(row, None), "candidate": at_threshold(row, threshold)}
                for row in rows]}


def read(path):
    return json.loads(path.read_bytes())


def compare_collects(first, second):
    metadata = ("split", "dataset_version", "dataset_sha256", "fixture_sha256", "index_fingerprint", "index_config", "k", "verification")
    if any(first[key] != second[key] for key in metadata):
        raise ValueError("Repeat metadata differs.")
    if first["cases"] != second["cases"]:
        raise ValueError("Repeat rankings, exact distances or fact groups differ.")
    return {"partition": first["split"], "questions": len(first["cases"]),
            "rankings_compared": 2 * len(first["cases"]), "exact_match": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--collect", choices=["calibration", "held_out"])
    task.add_argument("--calibrate", type=Path)
    task.add_argument("--assess", nargs=2, type=Path, metavar=("HOLDOUT", "FROZEN_CALIBRATION"))
    task.add_argument("--compare", nargs=2, type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    output = args.out.resolve()
    if output.exists():
        parser.error("Choose a new output file.")
    if args.collect:
        result = collect_disposable(args.collect)
    elif args.calibrate:
        result = calibrate(read(args.calibrate))
        result["source_sha256"] = sha256(args.calibrate.read_bytes()).hexdigest()
    elif args.assess:
        holdout, frozen = args.assess
        result = assess(read(holdout), read(frozen))
        result["holdout_sha256"] = sha256(holdout.read_bytes()).hexdigest()
        result["frozen_calibration_sha256"] = sha256(frozen.read_bytes()).hexdigest()
    else:
        result = compare_collects(*(read(path) for path in args.compare))
    with output.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(result, file, ensure_ascii=False, indent=2, sort_keys=True)
        file.write("\n")


if __name__ == "__main__":
    main()
