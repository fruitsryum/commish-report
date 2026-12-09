"""Deterministic in-memory provider for tests and dry runs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from commish.llm.base import GenerationResult, LLMError, LLMSchemaError, Prompt, T, Usage

OutputFactory = Callable[[Prompt, type[BaseModel]], BaseModel]


class FakeProvider:
    """Returns scripted outputs in order (or from a callable) and records every prompt it saw.

    An exception instance in `outputs` (or raised by the callable) is raised from `generate`.
    """

    name = "fake"

    def __init__(
        self,
        outputs: list[BaseModel | BaseException] | OutputFactory,
        *,
        model: str = "fake-model",
        usage: Usage | None = None,
    ) -> None:
        self._factory: OutputFactory | None = outputs if callable(outputs) else None
        self._outputs: list[BaseModel | BaseException] = [] if callable(outputs) else list(outputs)
        self.model = model
        self.usage = usage or Usage()
        self.prompts: list[Prompt] = []
        self.output_models: list[type[BaseModel]] = []

    @property
    def calls(self) -> int:
        return len(self.prompts)

    async def generate(self, prompt: Prompt, output_model: type[T]) -> GenerationResult[T]:
        self.prompts.append(prompt)
        self.output_models.append(output_model)
        produced = self._next_output(prompt, output_model)
        if isinstance(produced, BaseException):
            raise produced
        output = _coerce(produced, output_model)
        return GenerationResult(
            output=output,
            raw_text=output.model_dump_json(),
            model=self.model,
            stop_reason="end_turn",
            usage=self.usage,
            request_id=f"fake-{self.calls}",
        )

    def _next_output(self, prompt: Prompt, output_model: type[BaseModel]) -> Any:
        if self._factory is not None:
            return self._factory(prompt, output_model)
        if not self._outputs:
            raise LLMError(f"FakeProvider has no output left for call {self.calls}")
        return self._outputs.pop(0)


def _coerce(produced: Any, output_model: type[T]) -> T:
    if isinstance(produced, output_model):
        return produced
    if isinstance(produced, BaseModel):
        try:
            return output_model.model_validate(produced.model_dump(mode="json"))
        except ValidationError as exc:
            raise LLMSchemaError(f"fake output does not fit {output_model.__name__}: {exc}") from exc
    raise LLMSchemaError(f"fake output must be a {output_model.__name__}, got {type(produced).__name__}")
