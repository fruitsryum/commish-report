"""Boundary: commish.llm.anthropic_provider.AnthropicProvider with a fake Anthropic client (no network)."""

from types import SimpleNamespace

import pytest

from commish.llm.anthropic_provider import AnthropicProvider
from commish.llm.base import LLMRefusal, LLMSchemaError, LLMTruncated, Prompt, Turn
from commish.writer.schema import NotebookIssue, NotebookItem

PROMPT = Prompt(stable_instructions="STYLE", volatile_instructions="TONE", turns=(Turn("user", "<fact_sheet>{}</fact_sheet>"),))
ISSUE = NotebookIssue(headline="H", items=[NotebookItem(subhead="S", body="B", roster_ids=[1], matchup_id=None)], storylines_for_next_issue=[])


class FakeStream:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def get_final_message(self):
        return self._response


class FakeMessages:
    def __init__(self, response, reject_fallbacks=False):
        self.response = response
        self.reject_fallbacks = reject_fallbacks
        self.calls: list[dict] = []

    def stream(self, **kwargs):
        if self.reject_fallbacks and "fallbacks" in kwargs:
            raise TypeError("unexpected keyword argument 'fallbacks'")
        self.calls.append(kwargs)
        return FakeStream(self.response)


def fake_client(response, **kw):
    messages = FakeMessages(response, **kw)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def response(*, stop_reason="end_turn", parsed=ISSUE, model="claude-opus-5-5", iterations=(), category=None):
    usage = SimpleNamespace(input_tokens=1200, output_tokens=300, cache_read_input_tokens=1000, cache_creation_input_tokens=0,
                            iterations=list(iterations))
    details = SimpleNamespace(category=category, explanation="declined") if stop_reason == "refusal" else None
    return SimpleNamespace(stop_reason=stop_reason, stop_details=details, parsed_output=parsed, model=model, usage=usage,
                           content=[SimpleNamespace(type="text", text=parsed.model_dump_json() if parsed else "")],
                           _request_id="req_123")


async def test_successful_generation_returns_parsed_output_usage_and_request_id():
    client, messages = fake_client(response())
    result = await AnthropicProvider("claude-opus-5-5", "medium", client=client).generate(PROMPT, NotebookIssue)

    assert result.output == ISSUE and result.model == "claude-opus-5-5" and result.request_id == "req_123"
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.cache_read_tokens) == (1200, 300, 1000)
    assert result.fallback_used is False and result.raw_text.startswith("{")


async def test_request_shape_matches_the_verified_call():
    client, messages = fake_client(response())
    await AnthropicProvider("claude-opus-5-5", "medium", client=client).generate(PROMPT, NotebookIssue)
    kwargs = messages.calls[0]

    assert kwargs["model"] == "claude-opus-5-5" and kwargs["max_tokens"] == 32000
    assert kwargs["thinking"] == {"type": "adaptive"} and kwargs["output_config"] == {"effort": "medium"}
    assert [b["text"] for b in kwargs["system"]] == ["STYLE", "TONE"]
    assert all(b["cache_control"] == {"type": "ephemeral", "ttl": "1h"} for b in kwargs["system"])
    assert kwargs["messages"] == [{"role": "user", "content": "<fact_sheet>{}</fact_sheet>"}]
    assert kwargs["output_format"] is NotebookIssue
    assert kwargs["betas"] == ["server-side-fallback-2026-07-01"] and kwargs["fallbacks"] == "default"
    assert "temperature" not in kwargs and "top_p" not in kwargs


async def test_refusal_and_truncation_and_missing_parse_raise_typed_errors():
    client, _ = fake_client(response(stop_reason="refusal", category="cyber"))
    with pytest.raises(LLMRefusal) as refusal:
        await AnthropicProvider("claude-opus-5-5", "medium", client=client).generate(PROMPT, NotebookIssue)
    assert refusal.value.category == "cyber"

    client, _ = fake_client(response(stop_reason="max_tokens"))
    with pytest.raises(LLMTruncated):
        await AnthropicProvider("claude-opus-5-5", "medium", client=client).generate(PROMPT, NotebookIssue)

    client, _ = fake_client(response(parsed=None))
    with pytest.raises(LLMSchemaError):
        await AnthropicProvider("claude-opus-5-5", "medium", client=client).generate(PROMPT, NotebookIssue)


async def test_fallback_served_response_is_flagged():
    served = response(model="claude-opus-4-8", iterations=[SimpleNamespace(type="message"), SimpleNamespace(type="fallback_message")])
    client, _ = fake_client(served)
    result = await AnthropicProvider("claude-opus-5-5", "medium", client=client).generate(PROMPT, NotebookIssue)
    assert result.fallback_used is True and result.model == "claude-opus-4-8"


async def test_sdk_without_fallback_support_is_retried_without_those_kwargs():
    client, messages = fake_client(response(), reject_fallbacks=True)
    provider = AnthropicProvider("claude-opus-5-5", "medium", client=client)
    result = await provider.generate(PROMPT, NotebookIssue)
    assert result.output == ISSUE and "fallbacks" not in messages.calls[0]
    await provider.generate(PROMPT, NotebookIssue)
    assert len(messages.calls) == 2  # the second call does not retry the rejected kwargs


async def test_a_missing_api_key_is_reported_as_a_missing_api_key():
    """Without a key the SDK raises a bare TypeError about header resolution, which reads like a bug in the bot.
    The boundary turns it into the one sentence that fixes it."""
    from commish.llm.base import LLMError

    class NoCredentials:
        def stream(self, **kwargs):
            raise TypeError("Could not resolve authentication method. Expected one of api_key, auth_token, or "
                            "credentials to be set. Or for one of the `X-Api-Key` or `Authorization` headers to be "
                            "explicitly omitted")

    provider = AnthropicProvider(model="m", effort="low", client=SimpleNamespace(beta=SimpleNamespace(messages=NoCredentials())))
    with pytest.raises(LLMError) as excinfo:
        await provider.generate(PROMPT, NotebookIssue)
    assert "ANTHROPIC_API_KEY" in str(excinfo.value)
