import asyncio

import pytest

from eval_dedup import (Passage, choose_calibration, compact, overlap_chars, probe_profile, refill_order,
                        simulate)


def passage(key, text, *, document="selected.pdf", page=1):
    return Passage(key, document, page, text)


def test_exact_duplicates_preserve_first_source_key_and_position():
    first = passage("first", "Support reimburses $20.")
    copy = passage("copy", first.text)
    next_fact = passage("next", "Returns close Friday.")
    for _ in range(3):
        result, suppressed = compact([first, copy, next_fact], "page_exact")
        assert result == [first, next_fact]
        assert suppressed == [(copy, first)]


def test_literal_containment_retains_distinct_facts_and_preserves_token_boundaries():
    first = passage("large", "Clinic opens Tuesday. Reimbursement is USD 120. Close at 4pm.")
    contained = passage("included", "Clinic opens Tuesday.")
    distinct = passage("other_amount", "20")
    similar = passage("similar", "Clinic opens Wednesday. Reimbursement is USD 120.")
    result, suppressed = compact([first, contained, distinct, similar], "page_containment")
    assert result == [first, distinct, similar]
    assert suppressed == [(contained, first)]


def test_overlapping_adjacent_chunks_retain_unique_prefix_and_suffix():
    shared = " the reimbursement policy applies to approved travel."
    a = passage("a", "Approval comes from Finance;" + shared)
    b = passage("b", shared + " Receipts are due on Friday.")
    assert overlap_chars(a, b) == len(shared)
    assert compact([a, b], "page_containment") == ([a, b], [])


def test_same_text_across_pages_and_documents_keeps_citation_provenance():
    same = "Approval is required."
    a = passage("a", same)
    different_page = passage("second-page", same, page=2)
    different_document = passage("other-source", same, document="another-selected.pdf")
    for rule in ("page_exact", "page_containment"):
        assert compact([a, different_page, different_document], rule) == ([a, different_page, different_document], [])
    assert compact([a, different_page, different_document], "cross_exact") == (
        [a], [(different_page, a), (different_document, a)])


def test_refill_preserves_first_probe_order_when_expanded_order_has_ties():
    a = passage("a", "Retained text")
    duplicate = passage("dup", a.text)
    b, c, d, e = [passage(k, f"supporting fact {k}") for k in "bcde"]
    initial = [a, duplicate, b, c]
    expanded = [duplicate, a, b, c, d, e]
    assert refill_order(initial, expanded) == [a, duplicate, b, c, d, e]
    kept, suppressed, fetches = simulate(initial, expanded, "page_exact_refill")
    assert kept == [a, b, c, d] and suppressed == [(duplicate, a)]
    assert fetches == [4, 8]
    with pytest.raises(ValueError, match="cap"):
        refill_order(initial, expanded * 2)


@pytest.mark.asyncio
async def test_short_unique_result_does_not_trigger_refill():
    a = passage("first", "single selected fact")
    calls = []

    async def probe(k):
        calls.append(k)
        return [a]

    assert await probe_profile(probe, "page_exact_refill") == ([a], [], [4])
    assert calls == [4]


@pytest.mark.asyncio
async def test_cancelled_refill_propagates_without_a_third_probe():
    a, b = passage("a", "Repeated text"), passage("dup", "Repeated text")
    calls = []
    started, unwound = asyncio.Event(), asyncio.Event()

    async def probe(k):
        calls.append(k)
        if k == 4:
            return [a, b]
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            unwound.set()

    task = asyncio.create_task(probe_profile(probe, "page_exact_refill"))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert unwound.is_set() and calls == [4, 8]


def test_held_out_profile_cannot_select_production_strategy():
    with pytest.raises(ValueError, match="calibration only"):
        choose_calibration({"partition": "held_out"})
