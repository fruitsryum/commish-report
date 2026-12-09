"""Seam: commish.writer.tones (vote -> tone) and commish.writer.prompts (byte-stable prompts)."""

import pytest

from commish.writer.prompts import build_weekly_prompt
from commish.writer.tones import ResolvedTone, Tone, ToneMix, mix_from_votes, parse_tone_spec, resolve, tone_block


def test_strong_runner_up_becomes_the_accent():
    assert resolve(ToneMix({Tone.hype: 0.6, Tone.roast: 0.4}), heat=1) == ResolvedTone(Tone.hype, Tone.roast, 1)
    assert resolve(ToneMix({Tone.hype: 0.8, Tone.roast: 0.2}), heat=1) == ResolvedTone(Tone.hype, None, 1)
    assert resolve(ToneMix({Tone.broadcast: 1.0}), heat=0) == ResolvedTone(Tone.broadcast, None, 0)


def test_the_accent_line_is_thirty_percent_of_the_votes_inclusive():
    """Q25: a runner-up with 30 percent or more becomes the accent. 3 of 10 votes is exactly the line; 2 of 7
    (28.6 percent) is just under it."""
    assert resolve(mix_from_votes({Tone.roast: 7, Tone.hype: 3}, multi_select_mix=True), heat=1).accent == Tone.hype
    assert resolve(mix_from_votes({Tone.roast: 5, Tone.hype: 2}, multi_select_mix=True), heat=1).accent is None


def test_tone_spec_parsing():
    assert parse_tone_spec("hype").weights == {Tone.hype: 1.0}
    weights = parse_tone_spec("hype:0.6,roast:0.4").weights
    assert weights[Tone.hype] == pytest.approx(0.6) and weights[Tone.roast] == pytest.approx(0.4)
    assert parse_tone_spec("mock-epic").weights == {Tone.mock_epic: 1.0}
    with pytest.raises(ValueError):
        parse_tone_spec("sarcastic")


def test_votes_become_a_mix():
    mix = mix_from_votes({Tone.broadcast: 3, Tone.roast: 2, Tone.hype: 0, Tone.mock_epic: 0}, multi_select_mix=True)
    assert resolve(mix, heat=1) == ResolvedTone(Tone.broadcast, Tone.roast, 1)
    assert mix_from_votes({Tone.hype: 0, Tone.roast: 0}, multi_select_mix=True).weights[Tone.broadcast] == pytest.approx(1.0)


def test_prompt_is_byte_stable_and_tone_lives_only_in_the_volatile_block(facts):
    hype = ResolvedTone(Tone.hype, None, 1)
    roast = ResolvedTone(Tone.roast, None, 2)
    a = build_weekly_prompt(facts, hype, ["Jesse's hot start"], "Last week's headline")
    b = build_weekly_prompt(facts, hype, ["Jesse's hot start"], "Last week's headline")
    c = build_weekly_prompt(facts, roast, ["Jesse's hot start"], "Last week's headline")

    assert a == b
    assert a.stable_instructions == c.stable_instructions and a.turns == c.turns
    assert a.volatile_instructions != c.volatile_instructions
    assert "roast" not in a.turns[0].text.lower() and "<fact_sheet>" in a.turns[0].text
    assert "Jesse's hot start" in a.turns[0].text and "Last week's headline" in a.turns[0].text


def test_tone_examples_contain_no_numbers_and_no_real_manager_names():
    """Audit finding prov-1: the examples used to invent scores and events about the real league
    members and sat in the cached prompt on every call. A narrative with no digits passes the
    validator untouched, so the safest place to stop it is before it is ever suggested."""
    from commish.writer.tones import TONE_EXAMPLES

    for tone, examples in TONE_EXAMPLES.items():
        for example in examples:
            assert not any(ch.isdigit() for ch in example), f"{tone} example states a figure: {example}"
    joined = " ".join(e for examples in TONE_EXAMPLES.values() for e in examples)
    for name in ("Jesse", "Jason", "Norman", "Dana", "Burrow"):
        assert name not in joined, f"{name} is a real league name and must not appear in a style example"


def test_the_tone_block_says_the_examples_are_register_only():
    block = tone_block(ResolvedTone(Tone.hype, None, 1))
    assert "register" in block.lower() or "not facts" in block.lower()
    assert not any(ch.isdigit() for ch in block.replace("Heat 1", "").replace("0-3", ""))


def test_the_notebook_prompt_puts_previews_first_and_names_the_baseline_for_changes():
    """Q36: manager-versus-manager items open the notebook and a commish recap closes it; Q34: Sunday leads
    with what changed since the previous notebook. The tone block applies to notebooks exactly as to the weekly."""
    from commish.stats.facts import compute_day_facts
    from commish.writer.prompts import build_notebook_prompt
    from tests.test_facts_week import four_team_week_one

    league, users, rosters, matchups, players = four_team_week_one()
    wed = compute_day_facts(league, users, rosters, players, week=2, edition="wed", transactions=[], trending=[], previous_injury_statuses={})
    sun = compute_day_facts(league, users, rosters, players, week=2, edition="sun", transactions=[], trending=[], previous_injury_statuses={},
                            changes_since="Friday")
    hype = ResolvedTone(Tone.hype, None, 1)
    wed_prompt, sun_prompt = build_notebook_prompt(wed, hype, []), build_notebook_prompt(sun, hype, [])
    wed_text, sun_text = wed_prompt.turns[0].text, sun_prompt.turns[0].text
    assert "one item per entry in previews" in wed_text and "Commish recap" in wed_text
    assert "Changed since Friday" not in wed_text and sun_text.index("Changed since Friday") < sun_text.index("one item per entry in previews")
    assert wed_prompt.volatile_instructions == tone_block(hype)


def test_the_weekly_prompt_points_standings_note_at_the_bracket_only_in_playoff_weeks(facts):
    from commish.stats.facts import compute_week_facts
    from tests.conftest import make_state
    from tests.test_facts_week import four_team_week_one, playoff_bracket_rows, playoff_league

    league, users, rosters, matchups, players = four_team_week_one()
    playoff = compute_week_facts(playoff_league(), users, rosters, matchups, [], players, [], [], week=1, next_week=2,
                                 state=make_state(), winners_bracket=playoff_bracket_rows(), losers_bracket=[])
    hype = ResolvedTone(Tone.hype, None, 1)
    assert "standings_note covers the bracket" in build_weekly_prompt(playoff, hype, [], None).turns[0].text
    assert "standings_note covers the bracket" not in build_weekly_prompt(facts, hype, [], None).turns[0].text


def test_the_finale_prompt_asks_for_a_send_off_to_the_champion():
    from tests.test_facts_week import finale_facts

    text = build_weekly_prompt(finale_facts(), ResolvedTone(Tone.hype, None, 1), [], None).turns[0].text
    assert "season's send-off" in text
