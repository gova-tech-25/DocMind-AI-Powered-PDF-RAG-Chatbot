import asyncio
import json
from threading import Event
from uuid import uuid4

import pytest

from app.config import GenerationContextProfile
from app.services import llm_service
from app.services.context_budget import ContextBudgetError, EstimatedCounter, local_counter, pack_context
from app.services.rag_service import Evidence
from test_anonymous_session_api import api
from test_session_conversations import indexed_conversations
from test_session_documents import pdf_api
from test_session_query import asgi_query, events, query_api, select, send, setup, synthetic_query, table
from test_session_vector_index import UNIT, add, index_api, index_post, pdf


def passage(rank, text):
    return Evidence(f"S{rank}", f"chunk-{rank}", f"doc-{rank}", f"document-{rank}.pdf", rank + 2, text, rank, 0.1)


def profile(window=4096, reserve=1024, **kwargs):
    return GenerationContextProfile(context_tokens=window, reserved_output_tokens=reserve, **kwargs)


def test_exact_estimated_budget_boundary_and_oversized_query():
    config = profile(512, 64)
    system = "Required system"
    limit = config.context_tokens - config.reserved_output_tokens
    fixed = EstimatedCounter().prompt(system, "")
    user = "q" * (limit - fixed)
    budget = pack_context(system, lambda *_: user, [], [], config)
    assert budget.usage.input_tokens == limit and budget.usage.counting == "estimated"
    assert budget.user_message == user
    budget.check_output("a" * 64)
    with pytest.raises(ContextBudgetError, match="reserved output"):
        budget.check_output("a" * 65)
    with pytest.raises(ContextBudgetError) as error:
        pack_context(system, lambda *_: user + "!", [], [], config)
    assert error.value.code == "query_context_limit"
    assert EstimatedCounter().output("界🙂") == 7


def test_packing_keeps_whole_passages_before_a_contiguous_recent_history_suffix():
    first, second, third = passage(1, "a" * 160), passage(2, "b" * 120), passage(3, "c" * 120)
    history = ["old" * 90, "latest"]
    query = "unmodified"
    system = "System rules"
    render = lambda recent, evidence: llm_service.selected_user_message(query, recent, evidence)
    guidance_cost = EstimatedCounter().prompt(system, render(["latest"], [first, second]))
    config = profile(guidance_cost + 64, 64)
    budget = pack_context(system, render, history, [first, second, third], config)
    assert budget.user_message == render(["latest"], [first, second])
    assert budget.evidence == [first, second]
    assert budget.usage.included_history_questions == budget.usage.omitted_history_questions == 1
    assert budget.usage.omitted_evidence == 1
    assert first.citation().page == 3 and second.citation().document_id == "doc-2"


def test_missing_legacy_question_is_a_history_boundary():
    render = lambda recent, _: json.dumps(recent)
    budget = pack_context("system", render, ["unrelated older", None, "new question"], [], profile())
    assert json.loads(budget.user_message) == ["new question"]
    assert budget.usage.omitted_history_questions == 2


def test_no_lower_ranked_substitution_when_top_evidence_cannot_fit():
    with pytest.raises(ContextBudgetError) as error:
        pack_context("system", lambda _, rows: "".join(row.text for row in rows), [],
                     [passage(1, "x" * 400), passage(2, "short")], profile(512, 64))
    assert error.value.code == "evidence_context_limit"


def test_matching_cached_local_chat_template_counts_actual_roles_and_special_tokens(tmp_path):
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import WhitespaceSplit
    from transformers import PreTrainedTokenizerFast

    words = ["[UNK]", "<bos>", "system", "user", "assistant", "instruction", "query"]
    raw = Tokenizer(WordLevel({word: i for i, word in enumerate(words)}, unk_token="[UNK]"))
    raw.pre_tokenizer = WhitespaceSplit()
    model = PreTrainedTokenizerFast(tokenizer_object=raw, unk_token="[UNK]", bos_token="<bos>")
    model.chat_template = "{{ bos_token }} {% for m in messages %}{{ m.role }} {{ m.content }} {% endfor %}assistant"
    model.save_pretrained(tmp_path)
    configured = profile(512, 64, tokenizer_path=str(tmp_path))
    budget = pack_context("instruction", lambda *_: "query", [], [], configured)
    assert budget.usage.counting == "exact"
    assert budget.usage.input_tokens == 6
    assert local_counter(str(tmp_path)).output("query") == 1
    budget.check_output("query " * 64)
    with pytest.raises(ContextBudgetError, match="reserved output"):
        budget.check_output("query " * 65)


def test_unknown_model_fallback_and_bad_explicit_tokenizer_are_safe(tmp_path):
    class Provider:
        model_name = "uncatalogued"

    prepared = llm_service.prepare_selected_answer("What?", [], [passage(1, "First fact")], Provider())
    assert prepared.context.usage.context_tokens == 4096
    assert prepared.context.usage.reserved_output_tokens == 1024
    assert prepared.context.usage.counting == "estimated"
    invalid = profile(4096, 1024, tokenizer_path=str(tmp_path / "absent-private"))
    with pytest.raises(ContextBudgetError) as error:
        llm_service.prepare_selected_answer("What?", [], [passage(1, "Fact")], Provider(), {"uncatalogued": invalid})
    assert error.value.code == "generation_context_unavailable" and "absent-private" not in str(error.value)


@pytest.mark.parametrize(("kind", "expected"), [
    ("unicode", "query_context_limit"), ("evidence", "evidence_context_limit"),
    ("output", "generation_output_limit"),
])
def test_generation_budget_failure_is_sanitized_and_never_persisted(synthetic_query, kind, expected):
    from langchain_core.messages import AIMessage
    api, _ = synthetic_query
    text = "private fixture " * (50 if kind == "evidence" else 1)
    session, _, root, doc = setup(api, pages=(text,))
    select(api, session, root, doc)
    calls = []

    class Provider:
        model_name = "budget-fixture"

        async def ainvoke(self, _prompt):
            calls.append(True)
            return AIMessage(content="x" * 1200 + " [S1]")

    app = api.app.state
    app.session_generation_enabled = True
    app.session_query_provider_factory = Provider
    if kind == "evidence":
        app.session_queries.context_profiles = {"budget-fixture": profile(1150, 128)}
    question = "界" * 1500 if kind == "unicode" else "What does the document say?"
    response = send(api, session, root, mode="generation", question=question)
    result = events(response)
    assert [frame["type"] for frame in result] == ["start", "error"]
    assert result[-1]["code"] == expected
    assert calls == ([True] if kind == "output" else [])
    assert "private fixture" not in response.text and not table(api, "messages")


def test_generation_drops_lower_passage_without_relabeling_and_retrieval_is_unchanged(synthetic_query, monkeypatch):
    from langchain_core.messages import AIMessage
    api, index = synthetic_query
    session, _, root, first = setup(api, pages=("Primary selected fact about deliveries.",))
    other = add(api, session, pdf("Secondary detailed fact. " * 34))
    assert index_post(api, session, other).status_code == 200
    select(api, session, root, first, other)

    def embed(texts):
        return [[-value for value in UNIT] if text.startswith("Secondary") else UNIT[:] for text in texts]

    # Reindex the second document so its rank stays below the first during the query.
    monkeypatch.setattr(index, "_embed", embed)
    assert index_post(api, session, other).status_code == 200
    app = api.app.state
    app.session_generation_enabled = True

    class Provider:
        model_name = "small"

        async def ainvoke(self, prompt):
            text = prompt.to_messages()[1].content
            assert "Primary selected fact" in text and "Secondary detailed fact" not in text
            return AIMessage(content=json.dumps({"status": "answered", "excerpts": [
                {"source_id": "S2", "quote": "Secondary detailed fact."}]}))

    app.session_queries.context_profiles = {"small": profile(1200, 128)}
    app.session_query_provider_factory = Provider
    response = events(send(api, session, root, mode="generation"))
    assert [frame["type"] for frame in response] == ["start", "error"]
    assert response[-1]["code"] == "generation_invalid_answer" and not table(api, "messages")
    app.session_query_provider_factory = lambda: pytest.fail("Retrieval must not instantiate a provider.")
    retrieval = events(send(api, session, root))
    assert {item["document_id"] for item in retrieval[1]["result"]["citations"]} == {first, other}
    assert "context_budget" not in retrieval[1]["result"]


def test_disconnect_joins_context_worker_without_a_provider_call_or_late_turn(synthetic_query, monkeypatch):
    api, _ = synthetic_query
    session, token, root, doc = setup(api)
    select(api, session, root, doc)
    entered, release = Event(), Event()
    original = llm_service.prepare_selected_answer

    def blocked(*args):
        entered.set()
        if not release.wait(5):
            raise RuntimeError("Context worker synchronization timed out")
        return original(*args)

    class Provider:
        async def ainvoke(self, _prompt):
            pytest.fail("Disconnected request reached the generation provider.")

    monkeypatch.setattr(llm_service, "prepare_selected_answer", blocked)
    app = api.app.state
    app.session_generation_enabled = True
    app.session_query_provider_factory = Provider

    async def run():
        signal = asyncio.Future()

        async def hook(frame, disconnect):
            if frame["type"] == "start":
                signal.set_result(disconnect)

        task = asyncio.create_task(asgi_query(api, session, token, root, str(uuid4()), hook, mode="generation"))
        try:
            disconnect = await asyncio.wait_for(signal, 3)
            assert await asyncio.to_thread(entered.wait, 3)
            disconnect()
            await asyncio.sleep(0.02)
            assert not task.done() and app.session_operations.active_count == 1
        finally:
            release.set()
        assert [frame["type"] for frame in await asyncio.wait_for(task, 5)] == ["start"]

    api.http.portal.call(run)
    assert not table(api, "messages") and app.session_operations.active_count == 0
