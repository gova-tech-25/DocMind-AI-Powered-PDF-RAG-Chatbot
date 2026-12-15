"""Bounded, process-local query measurements for the active visitor only."""

from collections import OrderedDict
from time import monotonic
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Duration = Annotated[float, Field(ge=0, allow_inf_nan=False)]
EvidenceCount = Annotated[int, Field(ge=0, le=4)]


class TokenUsage(Contract):
    count: Annotated[int, Field(ge=0, le=262144)]
    method: Literal["estimated", "exact_local", "exact_provider"]


class SessionQueryMetrics(Contract):
    version: Literal[1] = 1
    mode: Literal["retrieval", "generation"]
    status: Literal["complete", "cancelled", "failed", "rejected"]
    delivery: Literal["complete", "disconnect", "send_failure"] | None = None
    answer_status: Literal["answered", "partial", "conflicting", "ambiguous", "insufficient_evidence"] | None = None
    embed_ms: Duration | None = None
    retrieval_ms: Duration | None = None
    context_ms: Duration | None = None
    generation_ms: Duration | None = None
    validation_ms: Duration | None = None
    provider_first_output_ms: Duration | None = None
    provider_delivery: Literal["native", "buffered"] | None = None
    first_response_ms: Duration | None = None
    end_to_end_ms: Duration
    evidence_retrieved: EvidenceCount | None = None
    evidence_in_prompt: EvidenceCount | None = None
    prompt_tokens: TokenUsage | None = None
    output_tokens: TokenUsage | None = None

    @classmethod
    def from_attempt(cls, attempt):
        def value(metric, cohort=None):
            return attempt.samples.get(("query." + metric, cohort or attempt.mode))

        def duration(metric, cohort=None):
            ns = value(metric, cohort)
            return None if ns is None else ns / 1_000_000

        def tokens(metric):
            for method in ("exact_local", "exact_provider", "estimated"):
                count = value(metric, method)
                if count is not None:
                    return TokenUsage(count=count, method=method)
            return None

        provider = next((mode for mode in ("native", "buffered")
                         if ("query.provider_first_nonempty_ms", mode) in attempt.samples), None)
        return cls(mode=attempt.mode, status=attempt.outcome, delivery=attempt.delivery,
                   answer_status=attempt.answered if attempt.outcome == "complete" else None,
                   embed_ms=duration("embed_ms"), retrieval_ms=duration("retrieve_ms"),
                   context_ms=duration("context_ms"), generation_ms=duration("generation_ms"),
                   validation_ms=duration("validation_ms"), provider_delivery=provider,
                   provider_first_output_ms=duration("provider_first_nonempty_ms", provider),
                   first_response_ms=duration("first_response_ms"),
                   end_to_end_ms=(attempt.end - attempt.started) / 1_000_000,
                   evidence_retrieved=value("evidence_retrieved_count"),
                   evidence_in_prompt=value("evidence_in_prompt_count"),
                   prompt_tokens=tokens("prompt_tokens"), output_tokens=tokens("output_tokens"))


class TemporaryQueryMetrics:
    """Event-loop owned cache. Passive reads never refresh age or ordering."""

    def __init__(self, *, clock=monotonic, max_total=1024, max_owner=32, max_age=3600):
        self.clock = clock
        self.max_total = max_total
        self.max_owner = max_owner
        self.max_age = max_age
        self.entries = OrderedDict()
        self.owners = {}

    def _drop(self, key):
        self.entries.pop(key, None)
        owned = self.owners[key[0]]
        owned.pop(key, None)
        if not owned:
            del self.owners[key[0]]

    def put(self, owner, conversation, request_id, value):
        key = (owner, conversation, request_id)
        now = self.clock()
        if key in self.entries:
            self._drop(key)
        self.entries[key] = (now + self.max_age, value)
        owned = self.owners.setdefault(owner, OrderedDict())
        owned[key] = None
        if len(owned) > self.max_owner:
            self._drop(next(iter(owned)))
        if len(self.entries) > self.max_total:
            self._drop(next(iter(self.entries)))

    def get(self, owner, conversation, request_id):
        key = (owner, conversation, request_id)
        item = self.entries.get(key)
        if item is None:
            return None
        if self.clock() >= item[0]:
            self._drop(key)
            return None
        return item[1]

    def clear_owner(self, owner):
        for key in tuple(self.owners.get(owner, ())):
            self._drop(key)
