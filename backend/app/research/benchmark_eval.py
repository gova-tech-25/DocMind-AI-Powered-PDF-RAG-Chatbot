"""Disposable worker. The parent accepts only validated aggregate results."""

import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import secrets
import signal
import subprocess
import sys
from statistics import mean

from app.research.benchmark_catalog import FROZEN, INDEX_CONFIG, RANK_METRICS, ROOT, canonical, dataset_manifest
from app.research.contract import ExperimentResult

METRIC_LIMIT = 64 * 1024
SCRATCH_FILE_LIMIT = 64 * 1024 * 1024


def result(metric, split, value, count, *, k=0, stratum=0, coverage=None):
    return ExperimentResult(metric=metric, split=split, k=k, stratum=stratum,
                            value=value, denominator=count, coverage=coverage, method="deterministic")


def dense_metrics(report):
    if report["index_config"] != INDEX_CONFIG or report["execution"]["production_k"] != 4:
        raise ValueError("Dense evaluation configuration differs from the approved profile")
    for split, partition in enumerate(("calibration", "held_out"), 1):
        block = report["summary"][partition]
        for k, scores in block["by_k"].items():
            for key, metric in RANK_METRICS.items():
                yield result(metric, split, scores[key], block["answerable"], k=int(k),
                             coverage=block["answerable"] / block["questions"])
            timing = scores["lookup_latency_ms"]
            for stratum, quantile in ((1, "median"), (2, "p95")):
                yield result("retrieval_latency_ms", split, timing[quantile], timing["n"],
                             stratum=10 * int(k) + stratum)


def threshold_metrics(partitions):
    from eval_dense import metric_at
    from eval_threshold import relevance, score

    for split, data in enumerate(partitions, 1):
        if data["index_config"] != INDEX_CONFIG or data["k"] != 4:
            raise ValueError("Threshold evaluation configuration differs from the approved profile")
        rows = data["cases"]
        scores = [metric_at([hit["chunk"] for hit in row["top_four"]], relevance(row), 4)
                  for row in rows if relevance(row)]
        for key, metric in RANK_METRICS.items():
            yield result(metric, split, mean(row[key] for row in scores) if scores else None,
                         len(scores), k=4, coverage=len(scores) / len(rows))
        micro = score(rows, None)
        yield result("precision_at_k", split, micro["chunk_precision"],
                     micro["returned_relevant"] + micro["returned_irrelevant"], k=4, stratum=3)
        yield result("recall_at_k", split, micro["chunk_recall"], micro["labelled"], k=4, stratum=3)


def hydrate_frozen_catalogue(frozen, fresh):
    if (any(frozen[field] != fresh[field] for field in ("dataset_version", "dataset_sha256", "fixture_sha256",
                                                        "index_config", "index_fingerprint"))
            or frozen["catalogue"].keys() != fresh["catalogue"].keys()):
        raise ValueError("Rebuilt evidence differs from the frozen catalogue")
    catalogue = {}
    for key, saved in frozen["catalogue"].items():
        new = fresh["catalogue"][key]
        text = new["text"]
        if (any(saved[field] != new[field] for field in ("document", "page", "ordinal"))
                or saved["text_sha256"] != sha256(text.encode()).hexdigest()):
            raise ValueError("Rebuilt passage differs from its frozen digest or source")
        catalogue[key] = {**saved, "text": text}
    if frozen["ranking_row_fields"] != ["chunk", "squared_l2"] or set(frozen["case_map"]) != {
        row["id"] for row in fresh["cases"]
    }:
        raise ValueError("Frozen ranking schema or question inventory differs")

    def hits(rows):
        return [{"chunk": chunk, "distance": squared_l2} for chunk, squared_l2 in rows]

    cases = []
    for current in fresh["cases"]:
        saved = frozen["case_map"][current["id"]]
        if saved["relevant"] != current["relevant"]:
            raise ValueError("Rebuilt relevance labels differ from the frozen baseline")
        annotation = {field: current[field] for field in ("id", "question", "split", "category", "relevance")}
        cases.append({**annotation, "relevant": saved["relevant"], "all_hits": hits(saved["all_hits"]),
                      "by_k": {k: {**entry, "hits": hits(entry["hits"])} for k, entry in saved["top_k"].items()}})
    return {**frozen, "catalogue": catalogue, "cases": cases}


def grounding_metrics(partitions):
    from eval_dense import evaluate_disposable

    # Boot the evaluator inside its disposable configuration before importing
    # application services, which cache settings on their first import.
    frozen = hydrate_frozen_catalogue(json.loads((ROOT / FROZEN).read_bytes()), evaluate_disposable(1))
    sys.path.insert(0, str(ROOT / "tests" / "verification"))
    from app.services.grounded_answer import InvalidGroundedAnswer, validate_selected_answer
    from app.services.llm_service import prepare_selected_answer
    from app.services.rag_service import Evidence
    from context_budget_eval import study
    from generation_eval import frozen_study, synthetic_study
    context = study(frozen, *partitions)
    replays = frozen_study(frozen, *partitions, Evidence, prepare_selected_answer, validate_selected_answer)
    for split, partition in enumerate(("calibration", "held_out"), 1):
        rows = [row for name, row in context["summary"].items() if name.endswith(" " + partition)]
        for stratum, noun in ((4, "evidence"), (5, "facts")):
            before = sum(row["baseline_" + noun] for row in rows)
            after = sum(row["retained_" + noun] for row in rows)
            yield result("context_retention", split, after / before if before else None, before, stratum=stratum)
        known = [row for row in replays if row["split"] == partition]
        required = sum(row["required_facts"] for row in known)
        yield result("citation_completeness", split,
                     sum(row["quoted_facts"] for row in known) / required if required else None, required)
    authored, _ = synthetic_study(Evidence, validate_selected_answer, InvalidGroundedAnswer)
    abstention = {"ambiguous", "insufficient_evidence"}
    expected = [row for row in authored if row["expected_semantic_status"] in abstention]
    substantive = [row for row in authored if row["expected_semantic_status"] not in abstention]
    claims = sum(row["accepted_claims"] for row in authored)
    yield result("answer_correctness", 3, sum(row["judged_correct"] for row in authored) / len(authored), len(authored))
    yield result("answer_correctness", 3, None, 0, stratum=6)
    yield result("citation_validity", 3, sum(row["valid_cited_claims"] for row in authored) / claims, claims)
    yield result("supported_claim_rate", 3, sum(row["supported_claims"] for row in authored) / claims, claims)
    yield result("abstention_accuracy", 3,
                 sum(row["actual"] == row["expected_semantic_status"] for row in expected) / len(expected), len(expected))
    yield result("false_abstention_rate", 3,
                 sum(row["actual"] in abstention for row in substantive) / len(substantive), len(substantive))


def _r52_partitions():
    values = []
    for split in ("calibration", "held_out"):
        target = Path.cwd() / (split + ".json")
        subprocess.run([sys.executable, "-m", "app.research.benchmark_eval", "--split", split, str(target)], check=True)
        with target.open("rb") as stream:
            raw = stream.read(METRIC_LIMIT * 32 + 1)
        if len(raw) > METRIC_LIMIT * 32:
            raise ValueError("Controlled rank evidence exceeded its limit")
        evidence = json.loads(raw)
        if evidence["index_config"] != INDEX_CONFIG or evidence["k"] != 4 or evidence["split"] != split:
            raise ValueError("Collected evidence differs from the approved profile or split")
        values.append(evidence)
    return values


def _limits():
    owner = os.getppid()
    if owner == 1 or ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise RuntimeError("Benchmark supervisor is unavailable")
    if os.getppid() != owner:
        raise RuntimeError("Benchmark supervisor changed")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (SCRATCH_FILE_LIMIT, SCRATCH_FILE_LIMIT))
    resource.setrlimit(resource.RLIMIT_CPU, (115, 120))
    resource.setrlimit(resource.RLIMIT_AS, (12 * 1024**3, 12 * 1024**3))


def main():
    _limits()
    os.environ["SECRET_KEY"] = secrets.token_hex(32)
    if sys.argv[1] == "--split":
        from eval_threshold import collect_disposable

        _, split, target = sys.argv[1:]
        if split not in ("calibration", "held_out"):
            raise ValueError("Unknown benchmark split")
        dataset_manifest("threshold-r52")
        with Path(target).open("xb") as stream:
            stream.write(canonical(collect_disposable(split)))
        return
    profile, target = sys.argv[1:]
    dataset_manifest(profile)
    if profile == "dense-r51":
        from eval_dense import evaluate_disposable

        metrics = dense_metrics(evaluate_disposable(2))
    else:
        partitions = _r52_partitions()
        metrics = threshold_metrics(partitions) if profile == "threshold-r52" else grounding_metrics(partitions)
    payload = canonical([record.model_dump() for record in metrics])
    if len(payload) > METRIC_LIMIT:
        raise ValueError("Benchmark result exceeded its limit")
    with Path(target).open("xb") as stream:
        stream.write(payload)


if __name__ == "__main__":
    main()
