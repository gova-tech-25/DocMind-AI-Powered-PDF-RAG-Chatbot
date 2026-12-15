"""Request-local scalar measurements and a terminal projection to research."""

import asyncio
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter_ns

from fastapi import HTTPException

from app.research.contract import DURATION_EDGES_MS, METRICS, Observation, utc_day

current_attempt = ContextVar("research_attempt", default=None)
_TOKEN_EDGES = (0, 1, 128, 512, 1024, 2048, 4096, 8192)
_CAPACITIES = {
    "upload_capacity": "upload", "parser_capacity": "parse", "parse_capacity": "parse",
    "embedding_capacity": "embed", "index_capacity": "index", "query_capacity": "query",
    "session_busy": "session", "session_capacity": "session", "session_creation_rate": "session",
    "session_activity_rate": "session", "operation_capacity": "session",
}
_QUOTAS = frozenset(f"session_{item}_quota" for item in ("document", "pdf_bytes", "text", "chunk", "vector"))
_GLOBAL = frozenset(f"global_{item}_capacity" for item in ("document", "pdf_bytes", "chunk", "vector"))
_CANCELLED = frozenset(("owner_authorization", "pdf_parser_cancelled", "upload_disconnected"))


def _code(exc):
    if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
        value = exc.detail.get("code")
        return value if type(value) is str else None
    return None


class Attempt:
    """One HTTP attempt, with no IDs, text, or owner context."""

    def __init__(self, kind, writer, *, clock=None):
        self.kind = kind
        self.writer = writer
        self.clock = perf_counter_ns if clock is None else clock
        self.started = self.clock()
        self.end = None
        self.mode = None
        self.samples = {}
        self.rejection = None
        self.admission = None
        self.outcome = None
        self.delivery = None
        self.commit = None
        self.replayed = False
        self.answered = None
        self.finished = False
        self.owner_terminated = False

    @contextmanager
    def bind(self):
        token = current_attempt.set(self)
        try:
            yield
        finally:
            current_attempt.reset(token)

    def duration_start(self, metric, cohort=None):
        self.samples[(metric, cohort or self.mode or "all")] = None
        return self.clock()

    def duration_end(self, metric, started, cohort=None):
        self.samples[(metric, cohort or self.mode or "all")] = self.clock() - started

    def timed_work(self, metric, call, *args):
        start = self.duration_start(metric)
        result = call(*args)
        self.duration_end(metric, start)
        return result

    def count(self, metric, value, cohort=None):
        self.samples[(metric, cohort or self.mode or "all")] = value

    def tokens(self, metric, count=None, method=None):
        self.samples.pop((metric, "unavailable"), None)
        self.count(metric, count, method or "unavailable")

    def admitted(self):
        if self.admission is None:
            self.admission = "admitted"

    def classify(self, code):
        if code in _CANCELLED:
            if code == "owner_authorization":
                self.owner_terminated = True
            return "cancelled"
        if code in _CAPACITIES:
            rejection = (_CAPACITIES[code], "capacity")
        elif code == "storage_capacity":
            rejection = ("storage", "disk_headroom")
        elif code in _QUOTAS or code in _GLOBAL:
            rejection = (self.kind, "quota")
        elif code in {"document_busy", "query_in_flight"}:
            rejection = (self.kind, "other")
        else:
            return "failed"
        self.reject(*rejection)
        return "rejected"

    def reject(self, stage, reason):
        if self.rejection is None:
            self.rejection = (stage, reason)
        if self.admission is None:
            self.admission = "rejected"

    def first_response(self):
        key = ("query.first_response_ms", self.mode)
        if self.samples.get(key) is None:
            self.samples[key] = self.clock() - self.started

    def terminal(self, outcome, delivery=None):
        if self.end is None:
            self.end = self.clock()
            self.outcome = outcome
            self.delivery = delivery

    def finish(self):
        if self.finished:
            return
        self.finished = True
        if self.writer is None:
            return
        # A request failing before validated query input has no known mode or query timing.
        if self.kind == "query" and self.mode:
            self.samples.setdefault(("query.first_response_ms", self.mode), None)
            self.count("query.e2e_ms", self.end - self.started)
            if self.delivery:
                self.count("query.delivery", self.delivery)
            if self.commit and not self.replayed:
                self.count("query.turn_commit", self.commit)
            if self.answered and self.outcome == "complete" and not self.replayed:
                self.count("query.answer_status", self.answered)
        elif self.kind == "index":
            self.count("index.e2e_ms", self.end - self.started)
        if self.kind != "session" and (self.mode or self.kind != "query" or self.rejection):
            self.count("operation.outcome", self.outcome, self.kind)
        if self.admission:
            self.count("admission.decision", self.admission, self.kind)
        if self.rejection:
            stage, reason = self.rejection
            self.count("admission.rejection", reason, stage)
        day = utc_day()
        for (metric, cohort), value in self.samples.items():
            try:
                self.writer.offer(Observation.new(metric, cohort, _bucket(metric, value), day=day))
            except Exception:
                # Metrics errors never replace a response or create another observation.
                try:
                    self.writer.projection_failed()
                except Exception:
                    pass


def _bucket(metric, value):
    if value is None:
        return -1
    if metric.endswith("_ms"):
        return bisect_right(DURATION_EDGES_MS, value // 1_000_000) - 1
    if metric.endswith("_tokens"):
        return bisect_right(_TOKEN_EDGES, value) - 1
    if metric == "query.evidence_kept_ratio":
        return 5 if value == 1 else bisect_left((0, .25, .5, .75), value)
    return METRICS[metric][1].index(value) if isinstance(value, str) else value


def report_admitted():
    attempt = current_attempt.get()
    if attempt is not None:
        attempt.admitted()


def report_rejection(exc):
    attempt = current_attempt.get()
    if attempt is not None:
        attempt.classify(_code(exc))


def observed_route(handler, kind):
    async def run(request):
        writer = getattr(request.app.state, "research_metrics", None)
        if writer is None and kind != "query":
            return await handler(request)
        attempt = Attempt(kind, writer)
        with attempt.bind():
            try:
                result = await handler(request)
            except asyncio.CancelledError:
                attempt.terminal("cancelled")
                attempt.finish()
                raise
            except Exception as exc:
                attempt.terminal(attempt.classify(_code(exc)))
                attempt.finish()
                raise
        if kind != "query":
            outcome = "complete" if result.status_code < 400 else (
                "rejected" if attempt.rejection else "failed"
            )
            attempt.terminal(outcome)
            attempt.finish()
        return result

    return run
