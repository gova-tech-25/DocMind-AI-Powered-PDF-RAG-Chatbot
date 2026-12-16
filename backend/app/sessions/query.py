"""Anonymous retrieval and completed turns within one verified session scope."""

import asyncio
import hashlib
import json
from contextlib import aclosing, contextmanager, suppress
from dataclasses import asdict

from anyio import CancelScope, fail_after
from fastapi import HTTPException

from app.research.runtime import current_attempt
from app.services import llm_service
from app.services.context_budget import ContextBudgetError
from app.services.grounded_answer import InvalidGroundedAnswer, insufficient_answer, validate_selected_answer
from app.services.provider_config import ProviderUnavailable
from app.sessions.http import error
from app.sessions.repository import SessionStoreUnavailable
from app.sessions.resources import ResourceConflict, SelectionRepository
from app.sessions.vector_index import FINGERPRINT, MAX_CHUNKS, IndexMissing, IndexUnavailable


TOP_K = 4
MAX_SELECTED = 16
MAX_SELECTED_CHUNKS = 16384
MAX_ANSWER = 4000


class QueryCancelled(Exception):
    """The transport disconnected before the commit guard."""


def _fingerprint(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _eligible(snapshot):
    if not snapshot:
        raise error(409, "empty_selection", "Select an indexed PDF before querying.")
    if len(snapshot) > MAX_SELECTED:
        raise error(409, "selection_limit", "Select at most 16 documents for querying.")
    if any(row.status != "ready" or row.index_version != FINGERPRINT or row.page_count < 1
           or not 1 <= row.chunk_count <= MAX_CHUNKS for row in snapshot):
        raise error(409, "selection_unavailable", "A selected document is unavailable for querying.")
    if sum(row.chunk_count for row in snapshot) > MAX_SELECTED_CHUNKS:
        raise error(409, "selection_limit", "The selected indexes are too large for one query.")


def scope_revision(snapshot):
    """Identify the ordered, compatible metadata snapshot without exposing index internals."""
    _eligible(snapshot)
    return _fingerprint([asdict(row) for row in snapshot])


def _check_and_count_output(context, answer, raw):
    count = context.check_output(answer)
    if answer == raw:
        return count
    try:
        return context.counter.output(raw)
    except Exception:
        return None


class SessionQueries:
    def __init__(self, *, admission, generation_timeout, context_profiles=None):
        self._active = set()
        self.admission = admission
        self.generation_timeout = generation_timeout
        self.context_profiles = context_profiles or {}

    @contextmanager
    def claim(self, owner, conversation, request_id):
        key = (owner.owner_id, conversation, request_id)
        if key in self._active:
            raise error(409, "query_in_flight", "This request is already running.")
        self._active.add(key)
        try:
            yield
        finally:
            self._active.remove(key)

    async def _answer(self, operation, factory, question, history, evidence, *, worker, authorize_prompt):
        if not evidence:
            return insufficient_answer(), None, None
        attempt = current_attempt.get()
        scope = CancelScope()

        async def stop_on_termination():
            await operation.cancelled.wait()
            scope.cancel()

        watcher = asyncio.create_task(stop_on_termination())
        try:
            with scope:
                with fail_after(self.generation_timeout):
                    provider = factory()
                    arguments = (question, history, evidence, provider, self.context_profiles)
                    if attempt is None:
                        prepared = await worker(llm_service.prepare_selected_answer, *arguments)
                    else:
                        prepared = await worker(attempt.timed_work, "query.context_ms",
                                                llm_service.prepare_selected_answer, *arguments)
                        retained = prepared.context.usage.included_evidence
                        attempt.count("query.evidence_in_prompt_count", retained)
                        attempt.count("query.evidence_kept_ratio", retained / len(evidence))
                    await authorize_prompt()
                    delivery = llm_service.streaming_mode(prepared)
                    pieces, length = [], 0
                    first_output = True
                    if attempt is not None:
                        usage = prepared.context.usage
                        method = "exact_local" if usage.counting == "exact" else "estimated"
                        attempt.tokens("query.prompt_tokens", usage.input_tokens, method)
                        attempt.tokens("query.output_tokens")
                        generation_start = attempt.duration_start("query.generation_ms")
                        attempt.count("query.provider_first_nonempty_ms", None, delivery)
                    async with aclosing(llm_service.stream_answer_text(prepared, native=delivery == "native")) as stream:
                        async for text in stream:
                            length += len(text)
                            if length > MAX_ANSWER or "\0" in text:
                                raise ProviderUnavailable("Generation output exceeds the supported bounds.")
                            if attempt is not None and first_output and text and not text.isspace():
                                attempt.duration_end("query.provider_first_nonempty_ms", generation_start, delivery)
                                first_output = False
                            pieces.append(text)
                    if attempt is not None:
                        attempt.duration_end("query.generation_ms", generation_start)
                        validation_start = attempt.duration_start("query.validation_ms")
                    raw_answer = "".join(pieces)
                    answer = raw_answer.strip()
                    if not answer:
                        raise ProviderUnavailable("Generation returned no text.")
                    output_count = await worker(_check_and_count_output, prepared.context, answer, raw_answer)
                    if attempt is not None:
                        if output_count is not None:
                            attempt.tokens("query.output_tokens", output_count, method)
                    grounded = validate_selected_answer(answer, prepared.evidence)
                    if attempt is not None:
                        attempt.duration_end("query.validation_ms", validation_start)
                    return grounded, delivery, prepared.context.usage
            await operation.checkpoint()
            raise QueryCancelled()
        except (TimeoutError, HTTPException, QueryCancelled, ContextBudgetError, InvalidGroundedAnswer):
            raise
        except Exception:
            raise ProviderUnavailable("Generation did not complete.") from None
        finally:
            watcher.cancel()
            with CancelScope(shield=True), suppress(asyncio.CancelledError):
                await watcher

    async def _execute(self, app, operation, conversation, request_id, question, mode, cancelled, snapshot):
        attempt = current_attempt.get()
        sessions = app.state
        messages, selections = sessions.session_messages, sessions.session_selections
        owner = await operation.checkpoint()
        saved = await messages.find_turn(owner, conversation, request_id)
        request_fingerprint = _fingerprint({
            "schema": 1, "question": question, "mode": mode, "top_k": TOP_K,
            "selection": [asdict(row) for row in snapshot],
        })
        if saved:
            query = saved[-1].get("query_state")
            if len(saved) != 2 or query is None or query["request"] != request_fingerprint:
                raise ResourceConflict()
            _eligible(snapshot)
            if attempt is not None:
                attempt.replayed = True
            return saved, True
        if attempt is not None:
            attempt.commit = "no_commit"
        _eligible(snapshot)
        history = await messages.recent_questions(owner, conversation) if mode == "generation" else []
        async with self.admission.embedding.claim(owner.owner_id, operation.cancelled):
            await operation.checkpoint()
            if attempt is not None:
                attempt.count("query.embed_ms", None)
            vector = await sessions.session_index.embed_question(question)
        owner = await operation.checkpoint()
        if await selections.snapshot(owner, conversation) != snapshot:
            raise error(409, "selection_changed", "The selected documents changed during this request.")
        retrieve_start = attempt.duration_start("query.retrieve_ms") if attempt is not None else None
        if attempt is not None:
            attempt.count("query.evidence_retrieved_count", None)
        result = await sessions.session_index.probe(operation, conversation, vector, limit=TOP_K, snapshot=snapshot)
        owner = await operation.checkpoint()
        evidence = await sessions.session_index.pdfs._io(
            sessions.session_index.rank, owner, snapshot, result, limit=TOP_K)
        if attempt is not None:
            attempt.duration_end("query.retrieve_ms", retrieve_start)
            attempt.count("query.evidence_retrieved_count", len(evidence))
        await operation.checkpoint()
        if await selections.snapshot(owner, conversation) != snapshot:
            raise error(409, "selection_changed", "The selected documents changed during this request.")

        delivery = None
        generation_status = None
        context_usage = None
        passages = []
        answer = None
        if mode == "generation":
            async def authorize_prompt():
                current = await operation.checkpoint()
                if cancelled.is_set():
                    raise QueryCancelled()
                if await selections.snapshot(current, conversation) != snapshot:
                    raise error(409, "selection_changed", "The selected documents changed during this request.")
                if cancelled.is_set():
                    raise QueryCancelled()

            generated, delivery, context_usage = await self._answer(
                operation, sessions.session_query_provider_factory, question, history, evidence,
                worker=sessions.session_index.pdfs._io, authorize_prompt=authorize_prompt)
            answer, citations = generated.text, generated.sources
            generation_status = generated.status
            if attempt is not None:
                attempt.answered = generation_status
            content = answer
        else:
            if attempt is not None:
                attempt.count("query.retrieval_outcome", "evidence" if evidence else "no_evidence")
            citations = [item.citation() for item in evidence]
            passages = [asdict(item) for item in evidence]
            content = "\n\n".join(f"[{item.source_id}] {item.text}" for item in evidence) or "No passages retrieved."

        query = {"request": request_fingerprint, "execution": _fingerprint({
            "request": request_fingerprint, "history": history,
        }), "result": {
            "mode": mode, "outcome": "evidence" if evidence else "no_evidence",
            "delivery": "retrieval" if mode == "retrieval" else "buffered",
            "provider_delivery": delivery, "distance_metric": "squared_l2",
            "answer": answer, "passages": passages,
            "citations": [c.model_dump(mode="json") for c in citations],
        }}
        if context_usage is not None:
            query["result"]["context_budget"] = asdict(context_usage)
        if generation_status is not None:
            query["result"]["generation_status"] = generation_status

        def selection_guard(db, key):
            if SelectionRepository.read_snapshot(db, key, conversation) != snapshot:
                raise error(409, "selection_changed", "The selected documents changed during this request.")

        def commit_guard():
            if cancelled.is_set():
                raise QueryCancelled()

        owner = await operation.checkpoint()
        commit_guard()
        # Join any started SQLite write. The worker checks disconnect again immediately
        # before releasing the savepoint. Authorization and selection are checked in SQL.
        with CancelScope(shield=True):
            if attempt is not None:
                attempt.commit = "unknown"
            try:
                saved = await messages.save_turn(
                    owner, conversation, request_id, question=question, answer=content, citations=citations,
                    query_state=query, selection_guard=selection_guard, commit_guard=commit_guard)
            except (QueryCancelled, HTTPException, ResourceConflict):
                if attempt is not None:
                    attempt.commit = "no_commit"
                raise
            if attempt is not None:
                attempt.commit = "committed"
        return saved, False

    async def events(self, app, owner, conversation, request_id, question, mode, cancelled, *, expected_scope=None):
        attempt = current_attempt.get()
        def event(kind, **data):
            return {"type": kind, "request_id": request_id, "mode": mode, **data}

        def failure(code, message):
            if attempt is not None:
                attempt.classify(code)
            return event("error", code=code, message=message)

        try:
            with self.claim(owner, conversation, request_id):
                async with app.state.session_operations.register(owner) as operation:
                    async with self.admission.query.claim(owner.owner_id, operation.cancelled):
                        await operation.checkpoint()
                        if attempt is not None:
                            attempt.admitted()
                        yield event("start")
                        selections = app.state.session_selections
                        snapshot = await selections.snapshot(await operation.checkpoint(), conversation)
                        if expected_scope is not None and scope_revision(snapshot) != expected_scope:
                            raise error(409, "selection_changed", "The selected documents changed during this request.")
                        saved, replayed = await self._execute(
                            app, operation, conversation, request_id, question, mode, cancelled, snapshot)

                        async def authorize_delivery():
                            if cancelled.is_set():
                                raise QueryCancelled()
                            if await selections.snapshot(await operation.checkpoint(), conversation) != snapshot:
                                raise error(409, "selection_changed", "The selected documents changed during this request.")
                            if cancelled.is_set():
                                raise QueryCancelled()

                        await authorize_delivery()
                        yield event("response", replayed=replayed, result=saved[-1]["query_state"]["result"])
                        await authorize_delivery()
                        yield event("complete", replayed=replayed, turn=[
                            {key: row[key] for key in ("id", "role", "content", "created_at")} for row in saved
                        ])
        except QueryCancelled:
            yield event("cancelled")
        except ResourceConflict:
            yield failure("request_conflict", "This request ID was used for different query inputs.")
        except IndexMissing:
            yield failure("index_missing", "The selected index is missing.")
        except IndexUnavailable:
            yield failure("index_unavailable", "The selected index cannot serve this query.")
        except TimeoutError:
            yield failure("generation_timeout", "Generation timed out.")
        except ContextBudgetError as exc:
            yield failure(exc.code, str(exc))
        except InvalidGroundedAnswer:
            yield failure("generation_invalid_answer", "The generated answer failed evidence validation.")
        except ProviderUnavailable:
            yield failure("generation_unavailable", "Generation did not complete.")
        except HTTPException as exc:
            detail = exc.detail
            if isinstance(detail, dict) and "code" in detail and "message" in detail:
                retry_after = (exc.headers or {}).get("Retry-After")
                frame = failure(detail["code"], detail["message"])
                if retry_after:
                    frame["retry_after_seconds"] = int(retry_after)
                yield frame
            else:
                yield failure("query_unavailable", "The query could not be completed.")
        except SessionStoreUnavailable:
            yield failure("session_store_unavailable", "Session storage is temporarily unavailable.")
        except Exception:
            yield failure("query_unavailable", "The query could not be completed.")
