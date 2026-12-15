"""Versioned schemas for the private, aggregate-only dashboard."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Availability = Literal["available", "unavailable", "suppressed"]
StorageState = Literal["available", "disabled", "empty", "unavailable"]
Window = Literal["latest", "previous", "two_weeks_back", "three_weeks_back"]
Metric = Literal[
    "query_volume", "index_volume", "upload_volume", "query_completion", "query_failure",
    "query_cancellation", "generation_abstention", "initial_admission_rejection",
    "admission_rejections", "index_parse", "index_chunk", "index_embed", "index_publish",
    "index_elapsed", "query_embed", "query_retrieve", "query_context", "query_generation",
    "query_validation", "query_first_response", "query_elapsed", "provider_first_output",
    "prompt_tokens", "output_tokens", "retrieved_evidence", "prompt_evidence",
]
Dimension = Literal["all", "exact_local", "exact_provider", "estimated"]
Unit = Literal["milliseconds", "tokens", "chunks", "operations", "fraction"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Count(Model):
    lower: Annotated[int, Field(ge=0)]
    upper: Annotated[int, Field(ge=0)]


class Range(Model):
    lower: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    upper: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None


class Bin(Model):
    label: Annotated[str, Field(max_length=24)]
    bounds: Range | None = None
    count: Count


class Distribution(Model):
    metric: Metric
    dimension: Dimension = "all"
    unit: Unit
    status: Availability
    samples: Count | None = None
    unavailable_samples: Count | None = None
    bins: Annotated[list[Bin], Field(max_length=14)] = Field(default_factory=list)
    p50: Range | None = None
    p95: Range | None = None


class Volume(Model):
    metric: Metric
    unit: Literal["operations"] = "operations"
    status: Availability
    samples: Count | None = None


class Rate(Model):
    metric: Metric
    unit: Literal["fraction"] = "fraction"
    status: Availability
    numerator: Count | None = None
    denominator: Count | None = None
    fraction: Range | None = None


class WeeklyMetrics(Model):
    version: Literal[1] = 1
    storage: StorageState
    window: Window
    week_start_utc: date | None = None
    week_end_exclusive_utc: date | None = None
    aggregation_cutoff_utc: date | None = None
    volumes: Annotated[list[Volume], Field(max_length=3)] = Field(default_factory=list)
    rates: Annotated[list[Rate], Field(max_length=5)] = Field(default_factory=list)
    distributions: Annotated[list[Distribution], Field(max_length=30)] = Field(default_factory=list)


class BenchmarkMetric(Model):
    metric: Literal[
        "precision_at_k", "recall_at_k", "hit_rate_at_k", "mrr_at_k", "ndcg_at_k",
        "retrieval_latency_ms", "context_retention", "citation_completeness", "citation_validity",
        "supported_claim_rate", "answer_correctness", "abstention_accuracy", "false_abstention_rate",
    ]
    split: Literal["calibration", "held_out", "authored_protocol"]
    k: Annotated[int, Field(ge=0, le=8)]
    stratum: Annotated[int, Field(ge=0, le=82)]
    unit: Literal["milliseconds", "fraction"]
    status: Literal["available", "unavailable"]
    value: Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)] | None
    denominator: Annotated[int, Field(ge=0, le=1_000_000)]
    coverage: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = None


class BenchmarkSummary(Model):
    profile: Literal["dense-r51", "threshold-r52", "grounding-r55"]
    dataset_versions: Annotated[list[str], Field(max_length=3)]
    pipeline: Literal["v1"] = "v1"
    evaluator: str
    method: Literal["deterministic_fixture"] = "deterministic_fixture"
    metrics: Annotated[list[BenchmarkMetric], Field(max_length=56)]


class DashboardBenchmarks(Model):
    version: Literal[1] = 1
    storage: StorageState
    profiles: Annotated[list[BenchmarkSummary], Field(max_length=3)] = Field(default_factory=list)
