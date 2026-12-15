"""Versioned approvals for offline fixtures and evaluator profiles."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DENSE = "tests/rag_dense_dataset_v1.json"
THRESHOLD = "tests/rag_threshold_dataset_v1.json"
FROZEN = "tests/baselines/dense_v1_0.json"
HANDBOOK = "tests/fixtures/eval_handbook.pdf"
GROUNDING = "tests/verification/generation_eval.py"
CONTEXT = "tests/verification/context_budget_eval.py"
FIXTURE_DIGESTS = {
    DENSE: "dd00f1e01d2da4a235b6d68debf579f8d022570f481330b479fd73da36a7acfa",
    THRESHOLD: "db792069de42d2827fb4d26609d8e4696a86e8a73a38225e0312547a8556cde8",
    FROZEN: "f1c7d09230334fde69d8a2e6956f6c933325165c4483114359f1628a1681005f",
    HANDBOOK: "971f3d2ec72fd9ef24b83048079e34158872deadde6c71f731abbcd61fa4016e",
    GROUNDING: "a1fc712ef184e8c97a5f3baca725b8c74639f7f7dc9db0113c4bb0684602d131",
    CONTEXT: "0dc3045f040b5fef8d3a6a4a53b1f8fbb52fefdf2d0d9585000a2622cec32460",
}
MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
INDEX_CONFIG = {"schema": 1, "model": "sentence-transformers/all-MiniLM-L6-v2", "revision": MODEL_REVISION,
                "dimensions": 384, "normalized": True, "splitter": "recursive-characters", "chunk_size": 1000,
                "overlap": 200, "distance": "l2", "page_base": 0}
HASH_LIMIT = 2 * 1024 * 1024
SPLITS = {1: "calibration", 2: "held_out", 3: "authored_protocol"}
STRATA = {0: "primary", 1: "median", 2: "p95", 3: "chunk_micro", 4: "passage_retention",
          5: "labelled_fact_retention", 6: "semantic_model_unverified"}
RANK_METRICS = {"precision": "precision_at_k", "recall": "recall_at_k", "mrr": "mrr_at_k",
                "ndcg": "ndcg_at_k", "hit_rate": "hit_rate_at_k"}


@dataclass(frozen=True, slots=True)
class Profile:
    registry_id: int
    files: tuple[str, ...]
    versions: tuple[str, ...]
    provenance: str
    evaluator: str
    generation: str = "disabled"
    fixture_kind: str = "synthetic"


PROFILES = {
    "dense-r51": Profile(1, (DENSE, HANDBOOK), ("docmind-dense-v1.0.0",),
                         "R5.1 original manually selected spans", "dense-v1.0"),
    "threshold-r52": Profile(2, (THRESHOLD,), ("docmind-threshold-v1.0.0",),
        "Frozen original labels. R5.2 AI-assisted second review saw aggregate results; C16 remains separately adjudicated",
        "threshold-no-cutoff-v1.0"),
    "grounding-r55": Profile(3, (DENSE, THRESHOLD, FROZEN, GROUNDING, CONTEXT),
        ("docmind-dense-v1.0.0", "docmind-threshold-v1.0.0", "authored-protocol-v1"),
        "Original retrieval labels plus authored adversarial cases and label-guided playback; R5.2 AI-assisted review",
        "budget-and-grounding-v1.0", "authored_playback"),
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest_file(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("A registered benchmark asset is unavailable")
    with path.open("rb") as file:
        data = file.read(HASH_LIMIT + 1)
    if len(data) > HASH_LIMIT:
        raise ValueError("A registered benchmark asset exceeds its limit")
    return hashlib.sha256(data).hexdigest()


def registered_manifest(name):
    profile = PROFILES[name]
    metadata = {
        "profile": name, "schema": 1, "versions": profile.versions, "fixture_kind": profile.fixture_kind,
        "hashes": {file: FIXTURE_DIGESTS[file] for file in profile.files}, "annotation_provenance": profile.provenance,
        "splits": ("calibration", "held_out", "authored_protocol") if name == "grounding-r55" else
        ("calibration", "held_out"), "evaluator": profile.evaluator, "generation": profile.generation,
        "index": INDEX_CONFIG, "cutoffs": (1, 2, 4, 8) if name == "dense-r51" else (4,),
        "retrieval": "V1 normalized squared L2, no threshold, no deduplication or refill",
        "split_policy": "Calibration and held-out membership sealed in annotated dataset hashes. No fitting on held-out.",
        "timing_threads": 2, "seed": 0, "output_token_counting": "estimated" if name == "grounding-r55" else None,
        "context_budget": [4096, 1024] if name == "grounding-r55" else None,
    }
    return metadata, hashlib.sha256(canonical(metadata)).digest()


def dataset_manifest(name, root=ROOT):
    metadata, digest = registered_manifest(name)
    if any(digest_file(root / file) != expected for file, expected in metadata["hashes"].items()):
        raise ValueError("Registered benchmark asset integrity check failed")
    return metadata, digest


def result_keys(name):
    if name == "grounding-r55":
        keys = {(metric, split, 0, stratum) for split in (1, 2) for metric, stratum in
                (("context_retention", 4), ("context_retention", 5), ("citation_completeness", 0))}
        keys.update((metric, 3, 0, 0) for metric in ("answer_correctness", "citation_validity",
                                                    "supported_claim_rate", "abstention_accuracy", "false_abstention_rate"))
        return keys | {("answer_correctness", 3, 0, 6)}
    cutoffs = (1, 2, 4, 8) if name == "dense-r51" else (4,)
    keys = {(metric, split, k, 0) for metric in RANK_METRICS.values() for split in (1, 2) for k in cutoffs}
    if name == "dense-r51":
        return keys | {("retrieval_latency_ms", split, 0, k * 10 + quantile)
                       for split in (1, 2) for k in cutoffs for quantile in (1, 2)}
    return keys | {(metric, split, 4, 3) for metric in ("precision_at_k", "recall_at_k") for split in (1, 2)}
