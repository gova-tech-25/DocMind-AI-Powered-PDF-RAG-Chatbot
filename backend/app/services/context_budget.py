"""Budget the actual generation messages before invoking a local provider."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from app.config import GenerationContextProfile

if TYPE_CHECKING:
    from collections.abc import Callable
    from app.services.rag_service import Evidence

MAX_QUESTION_CHARACTERS = 2000
MAX_HISTORY_QUESTIONS = 4

_UNKNOWN_PROFILE = GenerationContextProfile(context_tokens=4096, reserved_output_tokens=1024)
_ESTIMATED_MESSAGE_OVERHEAD = 96


class ContextBudgetError(RuntimeError):
    messages = {
        "query_context_limit": "The question and required instructions exceed the generation context budget.",
        "evidence_context_limit": "The highest-ranked passage does not fit the generation context budget.",
        "generation_context_unavailable": "The generation context configuration could not be used.",
        "generation_output_limit": "The generated answer exceeded the reserved output budget.",
    }

    def __init__(self, code):
        self.code = code
        super().__init__(self.messages[code])


@dataclass(frozen=True)
class ContextUsage:
    counting: str
    context_tokens: int
    reserved_output_tokens: int
    input_tokens: int
    included_evidence: int
    omitted_evidence: int
    included_history_questions: int
    omitted_history_questions: int


class EstimatedCounter:
    method = "estimated"

    @staticmethod
    def output(text: str) -> int:
        # One token per UTF-8 byte is deliberately conservative for common
        # byte/subword tokenizers. The actual model vocabulary remains unknown.
        return len(text.encode("utf-8"))

    def prompt(self, system: str, user: str) -> int:
        return self.output(system) + self.output(user) + _ESTIMATED_MESSAGE_OVERHEAD


class LocalChatCounter:
    method = "exact"

    def __init__(self, tokenizer):
        self.tokenizer = tokenizer

    def prompt(self, system: str, user: str) -> int:
        return len(self.tokenizer.apply_chat_template(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            tokenize=True, add_generation_prompt=True, truncation=False, return_dict=False,
        ))

    def output(self, text: str) -> int:
        return len(self.tokenizer.encode(text, add_special_tokens=False, truncation=False))


@lru_cache(maxsize=8)
def local_counter(path: str) -> LocalChatCounter:
    from transformers import AutoTokenizer

    directory = Path(path)
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError("A local tokenizer directory is required.")
    tokenizer = AutoTokenizer.from_pretrained(str(directory), local_files_only=True, trust_remote_code=False)
    if not tokenizer.chat_template:
        raise ValueError("The local tokenizer needs a matching chat template.")
    return LocalChatCounter(tokenizer)


@dataclass(frozen=True)
class BudgetedContext:
    user_message: str
    evidence: list[Evidence]
    usage: ContextUsage
    counter: EstimatedCounter | LocalChatCounter

    def check_output(self, text: str) -> int:
        try:
            count = self.counter.output(text)
        except Exception:
            raise ContextBudgetError("generation_context_unavailable") from None
        if count > self.usage.reserved_output_tokens:
            raise ContextBudgetError("generation_output_limit")
        return count


def provider_profile(provider, profiles: dict[str, GenerationContextProfile]) -> GenerationContextProfile:
    for attr in ("model_name", "model"):
        identifier = getattr(provider, attr, None)
        if isinstance(identifier, str) and identifier.strip():
            return profiles.get(identifier, _UNKNOWN_PROFILE)
    return _UNKNOWN_PROFILE


def pack_context(system: str, render: Callable[[list[str], list[Evidence]], str], history: list[str | None],
                 evidence: list[Evidence], profile: GenerationContextProfile) -> BudgetedContext:
    """Fit full evidence passages first and the longest contiguous recent history suffix second."""
    try:
        counter = local_counter(profile.tokenizer_path) if profile.tokenizer_path else EstimatedCounter()
        return _pack(system, render, history, evidence, profile, counter)
    except ContextBudgetError:
        raise
    except Exception:
        raise ContextBudgetError("generation_context_unavailable") from None


def _pack(system, render, history, evidence, profile, counter):
    maximum = profile.context_tokens - profile.reserved_output_tokens
    selected, recent = [], []
    user = render(recent, selected)
    used = counter.prompt(system, user)
    if used > maximum:
        raise ContextBudgetError("query_context_limit")

    for passage in evidence:
        trial = [*selected, passage]
        candidate = render(recent, trial)
        cost = counter.prompt(system, candidate)
        if cost > maximum:
            break
        selected, user, used = trial, candidate, cost

    if evidence and not selected:
        raise ContextBudgetError("evidence_context_limit")

    for question in reversed(history):
        if question is None:
            break
        trial = [question, *recent]
        candidate = render(trial, selected)
        cost = counter.prompt(system, candidate)
        if cost > maximum:
            break
        recent, user, used = trial, candidate, cost

    usage = ContextUsage(counter.method, profile.context_tokens, profile.reserved_output_tokens, used,
                         len(selected), len(evidence) - len(selected), len(recent), len(history) - len(recent))
    return BudgetedContext(user, selected, usage, counter)
