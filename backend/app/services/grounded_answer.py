"""Private provider output contract for citation-bound extractive answers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from unicodedata import category

from app.core.citations import SourceCitation
from app.services.rag_service import Evidence


INSUFFICIENT_EVIDENCE = "I couldn't find that information in the uploaded documents."
CLARIFICATION = "Please clarify which entity, time frame, or policy you mean."
_PREFIXES = {
    "answered": "",
    "partial": "The available evidence answers only part of the question.\n\n",
    "conflicting": "The available evidence contains conflicting accounts.\n\n",
}
_TERMINALS = {"insufficient_evidence": INSUFFICIENT_EVIDENCE, "ambiguous": CLARIFICATION}
_SENTENCE_BREAK = re.compile(r"(?<=[.!?。！？])\s+")


class InvalidGroundedAnswer(ValueError):
    """Provider output failed the contract. Never attach provider text to this error."""


@dataclass(frozen=True)
class GroundedAnswer:
    text: str
    sources: list[SourceCitation]
    status: str = "answered"


def insufficient_answer() -> GroundedAnswer:
    return GroundedAnswer(INSUFFICIENT_EVIDENCE, [], "insufficient_evidence")


def _unique_fields(fields):
    result = {}
    for key, value in fields:
        if key in result:
            raise InvalidGroundedAnswer()
        result[key] = value
    return result


def _normalized(text):
    return " ".join(text.split())


def _quote_units(text):
    # Whole normalized passages and whole sentence-like units only. A substring
    # can fabricate a policy by dropping an adjacent negation or qualification.
    full = _normalized(text)
    return {full, *_SENTENCE_BREAK.split(full)}


def validate_selected_answer(text: str, evidence: list[Evidence]) -> GroundedAnswer:
    """Accept source text and selectors, then render citations from authoritative evidence."""
    try:
        payload = json.loads(text, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise InvalidGroundedAnswer() from None
    if (not isinstance(payload, dict) or set(payload) != {"status", "excerpts"}
            or not isinstance(payload["status"], str) or not isinstance(payload["excerpts"], list)):
        raise InvalidGroundedAnswer()

    status, excerpts = payload["status"], payload["excerpts"]
    if status in _TERMINALS:
        if excerpts:
            raise InvalidGroundedAnswer()
        return GroundedAnswer(_TERMINALS[status], [], status)
    if status not in _PREFIXES or not 1 <= len(excerpts) <= 4:
        raise InvalidGroundedAnswer()

    by_id = {item.source_id: item for item in evidence}
    verified_units = {key: _quote_units(item.text) for key, item in by_id.items()}
    cites = {}
    used = set()
    quotes = set()
    rendered = []
    for excerpt in excerpts:
        if not isinstance(excerpt, dict) or set(excerpt) != {"source_id", "quote"}:
            raise InvalidGroundedAnswer()
        source, raw = excerpt["source_id"], excerpt["quote"]
        if not isinstance(source, str) or source not in by_id or not isinstance(raw, str):
            raise InvalidGroundedAnswer()
        quote = _normalized(raw)
        if (not quote or quote not in verified_units[source] or (source, quote) in used
                or any(ch in "[]［］" or category(ch).startswith("C") for ch in quote)):
            raise InvalidGroundedAnswer()
        used.add((source, quote))
        quotes.add(quote)
        cites[source] = by_id[source].citation()
        rendered.append(f"“{quote}” [{source}]")

    if status == "conflicting" and (len(cites) < 2 or len(quotes) < 2):
        raise InvalidGroundedAnswer()
    return GroundedAnswer(_PREFIXES[status] + "\n\n".join(rendered), list(cites.values()), status)
