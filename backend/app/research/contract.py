"""Closed version-one vocabulary for research persistence."""

from dataclasses import dataclass
from time import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

CONTRACT_VERSION = 1
MAX_DAY = 2_932_896  # Last representable UTC date, measured from 1970-01-01.
UNAVAILABLE = -1
DURATION_EDGES_MS = (0, 1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 15000, 60000)

# Metric -> (cohorts, allowed bins). Cohorts are separate finite partitions.
METRICS = {
    **{f"index.{stage}_ms": (("all",), range(-1, len(DURATION_EDGES_MS)))
       for stage in ("parse", "chunk", "embed", "publish", "e2e")},
    **{f"query.{stage}_ms": (("retrieval", "generation"), range(-1, len(DURATION_EDGES_MS)))
       for stage in ("embed", "retrieve", "first_response", "e2e")},
    **{f"query.{stage}_ms": (("generation",), range(-1, len(DURATION_EDGES_MS)))
       for stage in ("context", "generation", "validation")},
    "query.provider_first_nonempty_ms": (("native", "buffered"), range(-1, len(DURATION_EDGES_MS))),
    "query.evidence_retrieved_count": (("retrieval", "generation"), range(-1, 5)),
    "query.evidence_in_prompt_count": (("generation",), range(-1, 5)),
    "query.evidence_kept_ratio": (("generation",), range(-1, 6)),
    **{f"query.{kind}_tokens": (("exact_local", "exact_provider", "estimated", "unavailable"), range(-1, 8))
       for kind in ("prompt", "output")},
    # Stable bin order is part of the V1 contract.
    "operation.outcome": (("index", "query", "upload"), ("complete", "cancelled", "failed", "rejected", "replayed")),
    "query.delivery": (("retrieval", "generation"), ("complete", "disconnect", "send_failure")),
    "query.turn_commit": (("retrieval", "generation"), ("committed", "no_commit", "unknown")),
    "query.answer_status": (("generation",), ("answered", "partial", "conflicting", "ambiguous", "insufficient_evidence")),
    "query.retrieval_outcome": (("retrieval",), ("evidence", "no_evidence")),
    "admission.decision": (("upload", "index", "query", "session"), ("admitted", "rejected")),
    "admission.rejection": (("upload", "parse", "embed", "index", "query", "storage", "session"),
                            ("capacity", "wait_timeout", "quota", "disk_headroom", "other")),
}

LOSS_REASONS = ("invalid", "queue_full", "sealed_day", "capacity", "writer_unavailable", "shutdown")
HEALTH_COUNTERS = ("offered", "accepted", "committed", "duplicate", "retry", "write_outcome_unknown", *LOSS_REASONS)


def utc_day() -> int:
    return int(time() // 86_400)


def bucket_choices(metric, cohort, bins):
    if metric.endswith("_tokens"):
        return (-1,) if cohort == "unavailable" else tuple(range(8))
    if metric == "operation.outcome" and cohort != "query":
        return tuple(range(len(bins) - 1))
    return tuple(bins) if isinstance(bins, range) else tuple(range(len(bins)))


@dataclass(frozen=True, slots=True)
class Observation:
    event_id: UUID
    day: int
    metric: str
    cohort: str
    bucket: int

    @classmethod
    def new(cls, metric: str, cohort: str, bucket: int, *, day: int | None = None) -> "Observation":
        observation = cls(uuid4(), utc_day() if day is None else day, metric, cohort, bucket)
        observation.validate()
        return observation

    def validate(self) -> None:
        if (type(self.event_id) is not UUID or self.event_id.version != 4
                or type(self.day) is not int or not 0 <= self.day <= MAX_DAY
                or type(self.metric) is not str or len(self.metric) > 40
                or type(self.cohort) is not str or len(self.cohort) > 20
                or type(self.bucket) is not int):
            raise ValueError("Invalid research observation")
        cohorts, bins = METRICS.get(self.metric, ((), ()))
        if self.cohort not in cohorts or self.bucket not in bucket_choices(self.metric, self.cohort, bins):
            raise ValueError("Invalid research observation")


Digest = Annotated[bytes, Field(min_length=32, max_length=32)]
RegistryId = Annotated[int, Field(ge=1, le=65535)]
MetricValue = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
UnitValue = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class ExperimentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class ExperimentConfig(ExperimentModel):
    # Registry keys resolve to approved versioned profiles in the offline catalog.
    stack: Literal[1, 2]
    embedding_revision: RegistryId
    preprocessing_profile: RegistryId
    execution_profile: RegistryId
    generation_profile: RegistryId | None = None
    chunk_size: Annotated[int, Field(ge=1, le=65535)]
    chunk_overlap: Annotated[int, Field(ge=0, le=65534)]
    distance: Literal["squared_l2", "cosine", "inner_product"]
    normalized: bool
    top_k: Annotated[int, Field(ge=1, le=100)]
    retrieval_profile: RegistryId  # Threshold, deduplication and refill settings.
    context_tokens: Annotated[int, Field(ge=0, le=262144)]
    output_reserve: Annotated[int, Field(ge=0, le=8192)]


class ExperimentRun(ExperimentModel):
    dataset_revision: RegistryId
    labels_revision: RegistryId
    protocol_revision: RegistryId
    scorer_revision: RegistryId
    fixture_kind: Literal["public", "synthetic"]
    code_revision: Digest  # SHA-256 source manifest, not a live visitor fingerprint.
    manifest_digest: Digest
    result_digest: Digest
    utc_minute: Annotated[int, Field(ge=0, le=(MAX_DAY + 1) * 1440 - 1)]
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)]
    repetition: Annotated[int, Field(ge=0, le=65535)]
    outcome: Literal["complete", "failed", "cancelled"]


EXPERIMENT_METRICS = (
    "precision_at_k", "recall_at_k", "hit_rate_at_k", "mrr_at_k", "ndcg_at_k",
    "answer_correctness", "supported_claim_rate", "abstention_accuracy", "false_abstention_rate",
    "citation_validity", "citation_completeness", "retrieval_latency_ms", "context_retention",
)


class ExperimentResult(ExperimentModel):
    metric: str
    split: RegistryId
    k: Annotated[int, Field(ge=0, le=100)]
    stratum: Annotated[int, Field(ge=0, le=65535)]
    value: MetricValue | None
    denominator: Annotated[int, Field(ge=0, le=1_000_000)]
    coverage: UnitValue | None
    interval_low: MetricValue | None = None
    interval_high: MetricValue | None = None
    method: Literal["deterministic", "ai_assisted", "blind_human", "human_review", "real_model"]
