"""Anthropic provider: streamed structured output with 1h prompt caching and server-side refusal fallbacks."""

from __future__ import annotations

import logging
from typing import Any

import anthropic
from anthropic import AsyncAnthropic

from commish.llm.base import (
    GenerationResult,
    LLMError,
    LLMNotConfigured,
    LLMRefusal,
    LLMSchemaError,
    LLMTruncated,
    Prompt,
    T,
    Usage,
)

log = logging.getLogger(__name__)

MAX_OUTPUT_TOKENS = 32000
REQUEST_TIMEOUT_SECONDS = 300.0
FALLBACK_BETA = "server-side-fallback-2026-07-01"
CACHE_CONTROL: dict[str, str] = {"type": "ephemeral", "ttl": "1h"}
TRUNCATED_STOP_REASONS = {"max_tokens", "model_context_window_exceeded"}


class AnthropicProvider:
    """LLMProvider backed by the Anthropic Messages API (beta surface, streaming)."""

    name = "anthropic"

    def __init__(
        self,
        model: str,
        effort: str,
        api_key: str | None = None,
        *,
        client: AsyncAnthropic | None = None,
    ) -> None:
        self.model = model
        self.effort = effort
        # api_key None lets the SDK resolve env vars or an `ant auth login` profile.
        self._client = client or AsyncAnthropic(api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS, max_retries=1)
        self._fallbacks_supported = True

    async def generate(self, prompt: Prompt, output_model: type[T]) -> GenerationResult[T]:
        kwargs = self._request_kwargs(prompt, output_model)
        try:
            response = await self._stream_final_message(kwargs)
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Anthropic connection error: {exc}") from exc
        except TypeError as exc:
            # With no credentials the SDK raises a bare TypeError about header resolution, which reads
            # like a bug in this bot rather than an empty line in .env.
            if "authentication" not in str(exc).lower():
                raise
            raise LLMNotConfigured("No Anthropic credentials: set ANTHROPIC_API_KEY in .env (or log in with the "
                           "Anthropic CLI) before generating an issue.") from exc
        return self._to_result(response, output_model)

    # ----- request -----

    def _request_kwargs(self, prompt: Prompt, output_model: type[T]) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
            "system": [
                {"type": "text", "text": prompt.stable_instructions, "cache_control": dict(CACHE_CONTROL)},
                {"type": "text", "text": prompt.volatile_instructions, "cache_control": dict(CACHE_CONTROL)},
            ],
            "messages": [{"role": turn.role, "content": turn.text} for turn in prompt.turns],
            "output_format": output_model,
        }

    async def _stream_final_message(self, kwargs: dict[str, Any]) -> Any:
        manager = self._open_stream(kwargs)
        async with manager as stream:
            return await stream.get_final_message()

    def _open_stream(self, kwargs: dict[str, Any]) -> Any:
        """Open the stream with server-side fallbacks; drop them if this SDK rejects the kwargs."""
        messages = self._client.beta.messages
        if self._fallbacks_supported:
            try:
                return messages.stream(**kwargs, betas=[FALLBACK_BETA], fallbacks="default")
            except TypeError as exc:
                log.warning("anthropic SDK rejected fallback kwargs (%s); retrying without them", exc)
                self._fallbacks_supported = False
        return messages.stream(**kwargs)

    # ----- response -----

    def _to_result(self, response: Any, output_model: type[T]) -> GenerationResult[T]:
        stop_reason = getattr(response, "stop_reason", None) or "end_turn"
        if stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise LLMRefusal(
                category=getattr(details, "category", None) if details else None,
                explanation=getattr(details, "explanation", None) if details else None,
            )
        if stop_reason in TRUNCATED_STOP_REASONS:
            raise LLMTruncated(f"output truncated (stop_reason={stop_reason}, max_tokens={MAX_OUTPUT_TOKENS})")
        parsed = getattr(response, "parsed_output", None)
        if parsed is None:
            raise LLMSchemaError(f"model returned no parseable {output_model.__name__} (stop_reason={stop_reason})")
        return GenerationResult(
            output=parsed,
            raw_text=_first_text(response),
            model=str(getattr(response, "model", None) or self.model),
            stop_reason=stop_reason,
            usage=_usage(response),
            request_id=getattr(response, "_request_id", None),
            fallback_used=_fallback_used(response),
        )


def _first_text(response: Any) -> str:
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) == "text":
            return str(getattr(block, "text", "") or "")
    return ""


def _usage(response: Any) -> Usage:
    usage = getattr(response, "usage", None)
    if usage is None:
        return Usage()
    return Usage(
        input_tokens=getattr(usage, "input_tokens", None) or 0,
        output_tokens=getattr(usage, "output_tokens", None) or 0,
        cache_read_tokens=getattr(usage, "cache_read_input_tokens", None) or 0,
        cache_write_tokens=getattr(usage, "cache_creation_input_tokens", None) or 0,
    )


def _fallback_used(response: Any) -> bool:
    iterations = getattr(getattr(response, "usage", None), "iterations", None) or []
    return any(getattr(item, "type", None) == "fallback_message" for item in iterations)
