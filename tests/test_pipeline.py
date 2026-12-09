"""Seam: commish.writer.pipeline.generate_weekly / generate_notebook with a scripted provider."""

import pytest

from commish.llm.base import LLMRefusal, LLMTruncated
from commish.llm.fake_provider import FakeProvider
from commish.stats.facts import compute_day_facts
from commish.writer.pipeline import ValidationFailed, generate_notebook, generate_weekly
from commish.writer.schema import NotebookIssue, NotebookItem
from commish.writer.tones import ResolvedTone, Tone
from tests.conftest import make_matchup
from tests.test_facts_day import with_designations
from tests.test_facts_week import four_team_week_one
from tests.test_validate import KNOWN_PLAYERS, correct_newsletter

HYPE = ResolvedTone(primary=Tone.hype, accent=None, heat=1)


async def test_valid_output_is_returned_first_time(facts):
    provider = FakeProvider([correct_newsletter(facts)])
    issue = await generate_weekly(facts, HYPE, provider, previous_storylines=[], previous_headline=None, known_player_names=KNOWN_PLAYERS)

    assert (issue.edition, issue.season, issue.week, issue.attempts) == ("weekly", "2026", 1, 1)
    assert issue.storylines == ["Jesse's hot start", "Dana's bench blunder"]
    assert issue.output.headline == "Jesse routs Jason, Norman survives Dana"
    assert provider.prompts[0].turns[0].role == "user" and "<fact_sheet>" in provider.prompts[0].turns[0].text


async def test_one_validation_retry_sends_previous_json_and_violations(facts):
    bad = correct_newsletter(facts)
    bad.lede = "Jesse beat Jason 150.2-98.1 in a rout."
    provider = FakeProvider([bad, correct_newsletter(facts)])
    issue = await generate_weekly(facts, HYPE, provider, previous_storylines=[], previous_headline=None, known_player_names=KNOWN_PLAYERS)

    assert issue.attempts == 2 and provider.calls == 2
    retry = provider.prompts[1]
    assert [t.role for t in retry.turns] == ["user", "assistant", "user"]
    assert "150.2-98.1" in retry.turns[1].text  # the previous JSON is echoed back
    assert "Fix only these violations" in retry.turns[2].text and "150.2" in retry.turns[2].text
    assert retry.stable_instructions == provider.prompts[0].stable_instructions  # cached prefix unchanged


async def test_persistent_violations_raise_and_nothing_is_returned(facts):
    bad = correct_newsletter(facts)
    bad.closing = "Patrick Mahomes would have scored more."
    provider = FakeProvider([bad, bad])
    with pytest.raises(ValidationFailed) as excinfo:
        await generate_weekly(facts, HYPE, provider, previous_storylines=[], previous_headline=None, known_player_names=KNOWN_PLAYERS)
    assert excinfo.value.attempts == 2 and any("Patrick Mahomes" in v.message for v in excinfo.value.violations)


async def test_refusal_at_high_heat_retries_one_notch_cooler(facts):
    hot = ResolvedTone(primary=Tone.roast, accent=None, heat=3)
    provider = FakeProvider([LLMRefusal(None, "too mean"), correct_newsletter(facts)])
    issue = await generate_weekly(facts, hot, provider, previous_storylines=[], previous_headline=None, known_player_names=KNOWN_PLAYERS)

    assert issue.tone.heat == 2 and issue.attempts == 2
    assert provider.prompts[0].volatile_instructions != provider.prompts[1].volatile_instructions


async def test_refusal_at_low_heat_is_not_retried(facts):
    provider = FakeProvider([LLMRefusal("cyber", None)])
    with pytest.raises(LLMRefusal):
        await generate_weekly(facts, HYPE, provider, previous_storylines=[], previous_headline=None, known_player_names=KNOWN_PLAYERS)
    assert provider.calls == 1


async def test_truncated_output_is_retried_once(facts):
    provider = FakeProvider([LLMTruncated("max_tokens"), correct_newsletter(facts)])
    issue = await generate_weekly(facts, HYPE, provider, previous_storylines=[], previous_headline=None, known_player_names=KNOWN_PLAYERS)
    assert issue.attempts == 2


async def test_notebook_generation_validates_against_day_facts():
    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {})]
    day = compute_day_facts(league, users, rosters, with_designations(players), week=2, edition="fri", transactions=[], trending=[],
                            matchups_by_week=matchups, previous_injury_statuses={}, names={"u1": "Jesse"})
    good = NotebookIssue(headline="Nacua out for Jesse", storylines_for_next_issue=[],
                         items=[NotebookItem(subhead="Nacua ruled Out", body="Puka Nacua is Out with a knee injury, so Jesse needs a new WR2.", roster_ids=[1], matchup_id=1)])
    issue = await generate_notebook(day, HYPE, FakeProvider([good]), previous_storylines=[], known_player_names=KNOWN_PLAYERS)
    assert issue.edition == "fri" and issue.week == 2 and issue.output.items[0].roster_ids == [1]

    bad = good.model_copy(deep=True)
    bad.items[0].roster_ids = [9]
    with pytest.raises(ValidationFailed):
        await generate_notebook(day, HYPE, FakeProvider([bad, bad]), previous_storylines=[], known_player_names=KNOWN_PLAYERS)

    wrong_matchup = good.model_copy(deep=True)
    wrong_matchup.items[0].matchup_id = 7  # no such preview: the item would be pinned to a fact line that does not exist
    with pytest.raises(ValidationFailed):
        await generate_notebook(day, HYPE, FakeProvider([wrong_matchup, wrong_matchup]), previous_storylines=[], known_player_names=KNOWN_PLAYERS)
