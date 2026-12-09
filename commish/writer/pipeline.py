"""Generate, validate, retry. One validation retry, one truncation retry, one refusal retry at lower heat."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace

from pydantic import BaseModel

from commish.llm.base import GenerationResult, LLMProvider, LLMRefusal, LLMTruncated, Prompt, Usage
from commish.stats.models import DayFacts, WeekFacts
from commish.writer.prompts import build_notebook_prompt, build_weekly_prompt, retry_prompt
from commish.writer.schema import Newsletter, NotebookIssue
from commish.writer.tones import ResolvedTone, tone_block
from commish.writer.validate import Violation, validate_newsletter, validate_notebook

log = logging.getLogger(__name__)

REFUSAL_RETRY_MIN_HEAT = 2


@dataclass
class Issue:
    edition: str
    season: str
    week: int
    tone: ResolvedTone
    output: Newsletter | NotebookIssue
    storylines: list[str]
    raw_text: str
    model: str
    usage: Usage
    attempts: int


class ValidationFailed(Exception):
    def __init__(self, violations: list[Violation], attempts: int, raw_text: str = "") -> None:
        summary = "; ".join(f"[{v.section}] {v.message}" for v in violations[:5])
        if len(violations) > 5:
            summary += f"; and {len(violations) - 5} more"
        super().__init__(f"output failed validation after {attempts} attempts: {summary}")
        self.violations = violations
        self.attempts = attempts
        self.raw_text = raw_text


def _add_usage(a: Usage, b: Usage) -> Usage:
    return Usage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        cache_read_tokens=a.cache_read_tokens + b.cache_read_tokens,
        cache_write_tokens=a.cache_write_tokens + b.cache_write_tokens,
    )


def _raw_json[T: BaseModel](result: GenerationResult[T]) -> str:
    return result.raw_text or result.output.model_dump_json()


class _Runner[T: BaseModel]:
    """Tracks attempts, usage, and the tone in effect across a generation's provider calls."""

    def __init__(self, provider: LLMProvider, output_model: type[T], tone: ResolvedTone) -> None:
        self.provider = provider
        self.output_model = output_model
        self.tone = tone
        self.attempts = 0
        self.usage = Usage()

    async def _generate(self, prompt: Prompt) -> GenerationResult[T]:
        self.attempts += 1
        result = await self.provider.generate(prompt, self.output_model)
        self.usage = _add_usage(self.usage, result.usage)
        return result

    async def call(self, prompt: Prompt) -> tuple[Prompt, GenerationResult[T]]:
        """Returns the prompt actually used (heat may have dropped) and the result."""
        try:
            return prompt, await self._generate(prompt)
        except LLMTruncated:
            log.warning("%s output truncated; retrying once", self.output_model.__name__)
            return prompt, await self._generate(prompt)
        except LLMRefusal as refusal:
            if self.tone.heat < REFUSAL_RETRY_MIN_HEAT:
                raise
            cooler = replace(self.tone, heat=self.tone.heat - 1)
            log.warning("model refused at heat %d (%s); retrying at heat %d", self.tone.heat, refusal.category, cooler.heat)
            self.tone = cooler
            cooler_prompt = replace(prompt, volatile_instructions=tone_block(cooler))
            return cooler_prompt, await self._generate(cooler_prompt)


async def _generate_validated[T: BaseModel](
    runner: _Runner[T],
    prompt: Prompt,
    validate: Callable[[T], list[Violation]],
) -> GenerationResult[T]:
    prompt, result = await runner.call(prompt)
    violations = validate(result.output)
    if not violations:
        return result
    log.info("%d validation violation(s) on attempt %d; retrying", len(violations), runner.attempts)
    for v in violations:
        log.debug("violation [%s] %s", v.section, v.message)
    fix_prompt = retry_prompt(prompt, _raw_json(result), violations)
    _, result = await runner.call(fix_prompt)
    violations = validate(result.output)
    if violations:
        raise ValidationFailed(violations, runner.attempts, _raw_json(result))
    return result


async def generate_weekly(
    facts: WeekFacts,
    tone: ResolvedTone,
    provider: LLMProvider,
    *,
    previous_storylines: list[str],
    previous_headline: str | None,
    known_player_names: set[str],
) -> Issue:
    runner: _Runner[Newsletter] = _Runner(provider, Newsletter, tone)
    prompt = build_weekly_prompt(facts, tone, previous_storylines, previous_headline)
    result = await _generate_validated(
        runner, prompt, lambda n: validate_newsletter(n, facts, known_player_names)
    )
    return Issue(
        edition="weekly",
        season=facts.season,
        week=facts.week,
        tone=runner.tone,
        output=result.output,
        storylines=list(result.output.storylines_for_next_issue),
        raw_text=_raw_json(result),
        model=result.model,
        usage=runner.usage,
        attempts=runner.attempts,
    )


async def generate_notebook(
    day: DayFacts,
    tone: ResolvedTone,
    provider: LLMProvider,
    *,
    previous_storylines: list[str],
    known_player_names: set[str],
) -> Issue:
    runner: _Runner[NotebookIssue] = _Runner(provider, NotebookIssue, tone)
    prompt = build_notebook_prompt(day, tone, previous_storylines)
    result = await _generate_validated(
        runner, prompt, lambda n: validate_notebook(n, day, known_player_names)
    )
    return Issue(
        edition=day.edition,
        season=day.season,
        week=day.week,
        tone=runner.tone,
        output=result.output,
        storylines=list(result.output.storylines_for_next_issue),
        raw_text=_raw_json(result),
        model=result.model,
        usage=runner.usage,
        attempts=runner.attempts,
    )
