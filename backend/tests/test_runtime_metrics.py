import asyncio
from threading import Event

import pytest

from app.api.v1.session_query import SessionQueryStream
from app.research.runtime import Attempt, _bucket, current_attempt
from app.research.writer import ResearchWriter


class Capture:
    def __init__(self):
        self.observations = []

    def offer(self, observation):
        self.observations.append(observation)
        return True


def test_exact_clock_boundaries_and_unavailable_buckets():
    clock = iter((0, 2_000_000, 7_000_000, 32_000_000, 50_000_000)).__next__
    writer = Capture()
    attempt = Attempt("query", writer, clock=clock)
    attempt.mode = "generation"
    started = attempt.duration_start("query.context_ms")
    attempt.duration_end("query.context_ms", started)
    attempt.count("query.evidence_in_prompt_count", 0)
    attempt.tokens("query.output_tokens")
    attempt.tokens("query.prompt_tokens", 128, "exact_local")
    attempt.first_response()
    attempt.terminal("complete", "complete")
    attempt.finish()
    attempt.finish()
    found = {(item.metric, item.cohort): item.bucket for item in writer.observations}
    assert found[("query.context_ms", "generation")] == _bucket("query.context_ms", 5_000_000) == 2
    assert found[("query.first_response_ms", "generation")] == 4
    assert found[("query.e2e_ms", "generation")] == 5
    assert found[("query.evidence_in_prompt_count", "generation")] == 0
    assert found[("query.output_tokens", "unavailable")] == -1
    assert found[("query.prompt_tokens", "exact_local")] == 2
    assert len(found) == len(writer.observations)
    assert len({item.event_id for item in writer.observations}) == len(found)
    assert len({item.day for item in writer.observations}) == 1
    assert [_bucket("query.evidence_kept_ratio", value) for value in (0, .25, .5, .75, .9, 1)] == list(range(6))


@pytest.mark.parametrize("drop", [False, True])
async def test_sse_records_sent_result_and_ignores_start_and_heartbeat(drop):
    now = 0
    attempt = Attempt("query", Capture(), clock=lambda: now)
    attempt.mode = "retrieval"

    async def frames():
        for kind, content in (("start", "data: start\n\n"), (None, ": heartbeat\n\n"),
                              ("response", "data: result\n\n"), ("complete", "data: complete\n\n")):
            assert current_attempt.get() is attempt
            stream.frame = (kind, None) if kind else None
            yield content

    stream = SessionQueryStream(frames(), Event(), attempt)

    async def read():
        await asyncio.Future()

    async def send(message):
        nonlocal now
        if not message.get("body"):
            return
        now += 10_000_000
        if drop and message["body"].startswith(b"data: result"):
            raise OSError("synthetic closed transport")

    await stream({"type": "http", "asgi": {"spec_version": "2.4"}}, read, send)
    assert current_attempt.get() is None
    assert attempt.samples[("query.first_response_ms", "retrieval")] == (None if drop else 30_000_000)
    assert attempt.samples[("query.e2e_ms", "retrieval")] == (30_000_000 if drop else 40_000_000)
    assert attempt.outcome == ("failed" if drop else "complete")
    assert attempt.delivery == ("send_failure" if drop else "complete")


def test_admission_counts_first_rejection_and_preserves_initial_decision():
    writer = Capture()
    attempt = Attempt("index", writer)
    attempt.admitted()
    attempt.reject("parse", "wait_timeout")
    attempt.classify("storage_capacity")
    attempt.terminal("rejected")
    attempt.finish()
    found = {item.metric: (item.cohort, item.bucket) for item in writer.observations}
    assert found["admission.rejection"] == ("parse", 1)
    assert found["admission.decision"] == ("index", 0)

    for code, cohort, bucket in (("operation_capacity", "session", 0), ("query_in_flight", "query", 4),
                                 ("document_busy", "query", 4)):
        writer.observations.clear()
        attempt = Attempt("query" if code != "document_busy" else "index", writer)
        attempt.terminal(attempt.classify(code))
        attempt.finish()
        row = next(row for row in writer.observations if row.metric == "admission.rejection")
        assert (row.cohort, row.bucket) == (("index" if code == "document_busy" else cohort), bucket)


def test_delivery_exception_is_counted_without_reentering_offer():
    class BrokenWriter:
        failed = 0
        offered = 0

        def offer(self, _):
            self.offered += 1
            raise OSError("secret detail")

        def projection_failed(self):
            self.failed += 1

    writer = BrokenWriter()
    attempt = Attempt("index", writer)
    attempt.terminal("complete")
    attempt.finish()
    assert writer.offered == writer.failed == 2


def test_terminal_projection_stays_bounded_when_queue_is_full(tmp_path):
    writer = ResearchWriter(tmp_path, queue_size=1)
    attempt = Attempt("index", writer)
    attempt.admitted()
    attempt.terminal("complete")
    attempt.finish()
    assert writer.counts() == {"offered": 3, "accepted": 1, "queue_full": 2}
    assert list(tmp_path.iterdir()) == []
