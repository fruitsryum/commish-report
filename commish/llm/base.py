"""Provider-neutral LLM interface. Providers map `stable`/`volatile` to their own caching."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class Prompt:
    stable_instructions: str  # byte-stable across runs (style guide); cacheable
    volatile_instructions: str  # tone block, heat; changes per issue
    turns: tuple[Turn, ...]  # first turn is the user fact sheet; retries append assistant JSON + user violations


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass
class GenerationResult[T: BaseModel]:
    output: T
    raw_text: str
    model: str
    stop_reason: str
    usage: Usage = field(default_factory=Usage)
    request_id: str | None = None
    fallback_used: bool = False


class LLMError(RuntimeError):
    pass


class LLMNotConfigured(LLMError):
    """No credentials at all: a setting to fill in, not a failed attempt."""


class LLMRefusal(LLMError):
    def __init__(self, category: str | None, explanation: str | None = None) -> None:
        super().__init__(f"model refused (category={category}): {explanation or ''}")
        self.category = category
        self.explanation = explanation


class LLMTruncated(LLMError):
    pass


class LLMSchemaError(LLMError):
    pass


class LLMProvider(Protocol):
    name: str

    async def generate(self, prompt: Prompt, output_model: type[T]) -> GenerationResult[T]: ...
