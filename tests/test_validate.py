"""Seam: commish.writer.validate.validate_newsletter. A correct issue passes; each class of false fact is caught."""

import pytest

from commish.stats.facts import compute_week_facts
from commish.writer.schema import AwardEntry, InjuryNote, MatchupRecap, Newsletter, PowerRankingEntry, Preview
from commish.writer.validate import validate_newsletter
from tests.conftest import make_matchup, make_player, make_state
from tests.test_facts_week import four_team_week_one

KNOWN_PLAYERS = {"Joe Burrow", "Bijan Robinson", "Ja'Marr Chase", "Puka Nacua", "Rico Dowdle", "Josh Allen", "Derrick Henry",
                 "CeeDee Lamb", "Nico Collins", "Zack Moss", "Jalen Hurts", "Saquon Barkley", "A.J. Brown", "DeVonta Smith",
                 "Jahan Dotson", "Lamar Jackson", "Kyren Williams", "Zay Flowers", "Rashee Rice", "Jaxon Smith-Njigba",
                 "Patrick Mahomes", "Tyreek Hill"}


def correct_newsletter(facts) -> Newsletter:
    """A newsletter that copies every id and canonical string from the fact sheet, with deliberately tricky prose."""
    m1, m2 = facts.matchups
    p1, p2 = facts.previews

    def name(roster_id: int) -> str:
        return facts.manager(roster_id).name

    return Newsletter(
        headline="Jesse routs Jason, Norman survives Dana",
        lede=f"Jesse beat Jason {m1.score_line} for his first win of the 2026 season, while Norman edged Dana {m2.score_line} in Week 1.",
        matchups=[
            MatchupRecap(matchup_id=m1.matchup_id, winner_roster_id=m1.winner_roster_id, loser_roster_id=m1.loser_roster_id,
                         winner_score=m1.winner_score, loser_score=m1.loser_score, headline="Jesse buries Jason",
                         recap=f"Jesse won {m1.score_line}. Ja'Marr Chase led the way. Jason left points on the bench."),
            MatchupRecap(matchup_id=m2.matchup_id, winner_roster_id=m2.winner_roster_id, loser_roster_id=m2.loser_roster_id,
                         winner_score=m2.winner_score, loser_score=m2.loser_score, headline="Norman by a whisker",
                         recap=f"Norman held on {m2.score_line}, despite the talk in the chat."),
        ],
        game_of_week_matchup_id=2,
        standings_note=" ".join(f"{facts.manager(r.roster_id).name} is {r.record.text}." for r in facts.standings) + " " + facts.playoff_note,
        power_rankings=[PowerRankingEntry(rank=r.rank, roster_id=r.roster_id, blurb="Steady.") for r in facts.power_rankings],
        awards=[AwardEntry(key=a.key, roster_id=a.roster_id, line=a.detail) for a in facts.awards],
        transactions_note="No moves this week.",
        injury_notes=[InjuryNote(roster_id=1, player_name="Puka Nacua", status="Out", note="Jesse starts Week 2 without his WR2.")],
        previews=[
            Preview(matchup_id=p1.matchup_id, storyline=f"{name(p1.roster_a)} ({p1.record_a}) meets {name(p1.roster_b)} ({p1.record_b}) with Puka Nacua out.",
                    predicted_winner_roster_id=p1.favorite_roster_id or p1.roster_a, margin_bucket="comfortable", upset_reason=None),
            Preview(matchup_id=p2.matchup_id, storyline=f"{name(p2.roster_a)} ({p2.record_a}) and {name(p2.roster_b)} ({p2.record_b}) both need a win in Week {facts.next_week}.",
                    predicted_winner_roster_id=p2.favorite_roster_id or p2.roster_b, margin_bucket="close", upset_reason=None),
        ],
        closing="Back Tuesday.",
        storylines_for_next_issue=["Jesse's hot start", "Dana's bench blunder"],
    )


def test_correct_newsletter_has_no_violations(facts):
    assert validate_newsletter(correct_newsletter(facts), facts, KNOWN_PLAYERS) == []


def test_wrong_score_string_is_rejected(facts):
    n = correct_newsletter(facts)
    n.matchups[0].winner_score = "143.62"
    assert any("142.56" in v.message or "winner_score" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_invented_score_in_prose_is_rejected(facts):
    n = correct_newsletter(facts)
    n.lede = "Jesse beat Jason 150.20-98.10 in a rout."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) != []


def test_missing_matchup_is_rejected(facts):
    n = correct_newsletter(facts)
    n.matchups = n.matchups[:1]
    assert any("matchup" in v.message.lower() for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_unrostered_player_name_is_rejected(facts):
    n = correct_newsletter(facts)
    n.closing = "Patrick Mahomes would have scored more."
    assert any("Patrick Mahomes" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_fabricated_quote_is_rejected_and_verbatim_quote_accepted(facts):
    n = correct_newsletter(facts)
    n.closing = 'Jesse said "we are not scared of anyone in this league" after the win.'
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) != []

    from commish.stats.models import QuoteFact
    facts_with_quote = facts.model_copy(update={"quotes": [QuoteFact(author_roster_id=1, author_name="Jesse",
                                                                      text="we are not scared of anyone in this league", posted_at="2026-09-15T10:00:00")]})
    assert validate_newsletter(n, facts_with_quote, KNOWN_PLAYERS) == []


def test_prediction_against_the_favorite_needs_a_reason(facts):
    n = correct_newsletter(facts)
    facts = facts.model_copy(update={"previews": [facts.previews[0].model_copy(update={"favorite_roster_id": 3, "projected_a": 50.0, "projected_b": 60.0, "projected_margin": 10.0}), facts.previews[1]]})
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) != []  # picks Jesse against favorite Norman with no reason
    n.previews[0].upset_reason = "Norman starts a Questionable quarterback and Jesse has the higher recent average."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_digits_in_storylines_are_rejected(facts):
    n = correct_newsletter(facts)
    n.storylines_for_next_issue = ["Jesse's 7-game streak"]
    assert any("storyline" in v.section.lower() for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_power_rankings_must_match_the_fact_sheet(facts):
    n = correct_newsletter(facts)
    n.power_rankings[0].roster_id, n.power_rankings[1].roster_id = n.power_rankings[1].roster_id, n.power_rankings[0].roster_id
    assert any("power" in v.section.lower() for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


# --- Holes the approved plan and the style guide promised were closed ---

@pytest.fixture
def facts_with_stat_lines():
    """Week one where two starters have real stat lines, so invented figures have something to contradict."""
    from commish.stats.facts import compute_week_facts
    from tests.conftest import make_matchup, make_stat
    from tests.test_facts_week import four_team_week_one

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out", injury_body_part="Knee")
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    stats = [make_stat("qb1", 1, {"pass_cmp": 24, "pass_att": 35, "pass_yd": 312, "pass_td": 3, "pass_int": 1}, team="CIN"),
             make_stat("wr1", 1, {"rec": 7, "rec_tgt": 9, "rec_yd": 112, "rec_td": 1}, team="CIN")]
    return compute_week_facts(league, users, rosters, matchups, [], players, [], stats, week=1, next_week=2, state=make_state())


def test_stat_figures_in_prose_must_come_from_the_fact_sheet(facts_with_stat_lines):
    """The approved plan: 'the validator checks any yards/TD/reception figure in prose against them'."""
    facts = facts_with_stat_lines
    n = correct_newsletter(facts)
    n.closing = "Joe Burrow threw for 412 yards and 5 touchdowns."
    violations = validate_newsletter(n, facts, KNOWN_PLAYERS)
    assert any("412" in v.message for v in violations), "an invented yardage figure must be rejected"


def test_stat_figures_that_match_the_fact_sheet_pass(facts_with_stat_lines):
    facts = facts_with_stat_lines
    n = correct_newsletter(facts)
    n.closing = "Joe Burrow threw for 312 yards and 3 touchdowns, and Ja'Marr Chase caught 7 receptions on 9 targets."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_ordinary_counts_near_no_stat_word_are_not_flagged(facts_with_stat_lines):
    """Guard against false positives: these numbers are not stat figures and must pass."""
    facts = facts_with_stat_lines
    n = correct_newsletter(facts)
    n.closing = "In Week 2 the 4 managers meet again, and 2 of them are 1-0."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_a_short_quote_with_an_attribution_verb_must_be_verbatim(facts):
    """The style guide allows no quotations except entries in quotes[]; three words is still a quotation."""
    n = correct_newsletter(facts)
    n.closing = 'Norman said "we choke again" afterward.'
    assert any("quotation" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_quote_marks_used_for_emphasis_are_not_treated_as_quotations(facts):
    n = correct_newsletter(facts)
    n.closing = 'That one was the "Game of the Week".'
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_a_real_short_quote_is_accepted_when_it_is_in_the_fact_sheet(facts):
    from commish.stats.models import QuoteFact

    with_quote = facts.model_copy(update={"quotes": [QuoteFact(author_roster_id=3, author_name="Norman",
                                                               text="we choke again", posted_at="2026-09-15T10:00:00")]})
    n = correct_newsletter(with_quote)
    n.closing = 'Norman said "we choke again" afterward.'
    assert validate_newsletter(n, with_quote, KNOWN_PLAYERS) == []


# --- code-1 (confirmed blocker): bare integers and spelled-out numbers were never checked ---

def test_an_invented_whole_number_point_total_is_rejected(facts):
    n = correct_newsletter(facts)
    n.closing = "Jesse scored 300 points this week."
    assert any("300" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_an_invented_faab_bid_is_rejected(facts):
    n = correct_newsletter(facts)
    n.closing = "Jason paid $47 of FAAB for that claim."
    assert any("47" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_an_invented_streak_length_is_rejected_in_digits_and_in_words(facts):
    """The user's own target sentence is 'on a hot 7 win streak', and the style guide tells the
    model to spell counts out, so both forms have to be visible to the validator."""
    for closing in ("Jesse is on a 9-game winning streak.", "Jesse has won nine straight."):
        n = correct_newsletter(facts)
        n.closing = closing
        assert validate_newsletter(n, facts, KNOWN_PLAYERS) != [], f"unchecked: {closing}"


def test_a_true_streak_passes_in_both_forms(facts):
    """Every manager is 1-0 after week one, so 'one straight' and 'a 1-game streak' are true."""
    for closing in ("Jesse has won one straight.", "Jesse is on a 1-game winning streak."):
        n = correct_newsletter(facts)
        n.closing = closing
        assert validate_newsletter(n, facts, KNOWN_PLAYERS) == [], f"false positive: {closing}"


def test_ordinary_prose_numbers_are_not_false_positives(facts):
    """Week numbers, ranks, roster counts and years all appear in the fact sheet and must pass."""
    n = correct_newsletter(facts)
    n.closing = "In Week 2 of the 2026 season the four managers meet again, and Jesse sits first."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


# --- Q12 option 2: close the remaining holes, accepting a stricter validator ---

def test_a_wrong_streak_length_is_rejected_even_when_the_number_appears_elsewhere(facts):
    """12 is a point value in this fixture, so a value-set check alone lets 'twelfth straight' through.
    A streak claim has to be checked against the standings."""
    n = correct_newsletter(facts)
    n.closing = "It was his twelfth straight win."
    assert any("streak" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_a_true_streak_claim_passes(facts):
    n = correct_newsletter(facts)
    n.closing = "It was his first straight win of the year."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_an_invented_transaction_count_is_rejected(facts):
    n = correct_newsletter(facts)
    n.closing = "Jesse made three waiver claims and won all of them."
    assert any("transaction" in v.message or "moves" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_an_invented_injury_cause_is_rejected(facts):
    """The fact sheet says Puka Nacua is Out with a Knee injury. It does not say he tore anything."""
    n = correct_newsletter(facts)
    n.closing = "Puka Nacua tore his ACL and is done for the year."
    assert any("injury" in v.message.lower() for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_the_real_injury_wording_passes(facts):
    n = correct_newsletter(facts)
    n.closing = "Puka Nacua is Out with a knee injury."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_an_invented_person_is_rejected(facts):
    n = correct_newsletter(facts)
    n.closing = "Bob leads the league after a big week."
    assert any("Bob" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_ordinary_capitalised_newsletter_words_are_not_flagged(facts):
    n = correct_newsletter(facts)
    n.closing = "Sunday brings the Week 2 slate, and the Game of the Week is on Monday night in the NFL."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_a_score_belonging_to_another_manager_is_rejected(facts):
    """101.00 is Norman's score. Attributing it to Jason is false even though the number is real."""
    n = correct_newsletter(facts)
    n.closing = "Jason scored 101.00 points on the week."
    assert any("Jason" in v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS))


def test_a_managers_own_score_passes(facts):
    n = correct_newsletter(facts)
    n.closing = "Jason scored 98.10 points on the week."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_league_wide_counts_in_a_sentence_naming_one_manager_still_pass(facts):
    n = correct_newsletter(facts)
    n.closing = "Jesse sits first of the 4 managers in Week 2."
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def test_quote_appears_matches_the_fragment_rule_the_validator_uses():
    """The validator accepts a quoted span that is part of a stored reply, so "was this quote printed?" has to
    ask the same question. An exact-text search misses the fragment and a veto silently does nothing."""
    from commish.writer.validate import quote_appears

    stored = "honestly I should have benched him three weeks ago and I knew it"
    assert quote_appears('Jason said "I should have benched him three weeks ago".', stored)
    assert quote_appears(f'Jason said "{stored}".', stored)
    assert not quote_appears('Jason said "we were robbed by the kicker".', stored)
    assert not quote_appears("Jason had nothing to say about it.", stored)
    assert not quote_appears('The headline was "benched".', stored), "too short to be a quotation of anyone"


def _violations_about(facts, note: str, figure: str) -> list[str]:
    n = correct_newsletter(facts)
    n.standings_note = note
    return [v.message for v in validate_newsletter(n, facts, KNOWN_PLAYERS) if figure in v.message]


@pytest.mark.parametrize("note, figure", [
    ("Jason put up a total of 777.77.", "777.77"),
    ("The league combined for 4321.", "4321"),
    ("Jesse won it 999.99-1.00.", "999.99-1.00"),
    ("Dana finished 9-0.", "9-0"),
])
def test_an_invented_figure_that_ends_a_sentence_is_still_rejected(facts, note, figure):
    """The number patterns refused to match a figure followed by a full stop, so "scored 777.77." passed while
    "scored 777.77 points" did not. Ending a sentence on a number is how most score sentences are written."""
    assert _violations_about(facts, note, figure), f"{note!r} should be rejected"


@pytest.mark.parametrize("note", [
    "Jesse finished with 142.56.",
    "Jesse won it 142.56-98.10.",
    "Norman is 1-0.",
    "Dana left 25.00 on the bench.",
])
def test_a_true_figure_that_ends_a_sentence_is_still_allowed(facts, note):
    n = correct_newsletter(facts)
    n.standings_note = note
    assert validate_newsletter(n, facts, KNOWN_PLAYERS) == []


def _preview_day(edition="wed"):
    from commish.stats.facts import compute_day_facts
    from tests.conftest import make_matchup, make_player, make_stat
    from tests.test_facts_week import four_team_week_one

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out")
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.06}),
                   make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    full = [make_stat(pid, 2, {"pts_ppr": pts}) for pid, pts in
            [("qb1", 20.0), ("rb1", 19.0), ("wr1", 21.0), ("qb3", 14.0), ("rb3", 16.0), ("wr5", 9.0), ("wr6", 5.0)]]
    return compute_day_facts(league, users, rosters, players, week=2, edition=edition, transactions=[], trending=[],
                             matchups_by_week=matchups, projections=full, previous_injury_statuses={})


def test_a_notebook_may_state_a_managers_true_projection():
    """The notebook prompt asks for the projected favorite and margin, but the notebook check gave every manager
    an empty set of numbers, so a true projection in a one-manager sentence was always rejected and nothing posted."""
    from commish.writer.schema import NotebookIssue, NotebookItem
    from commish.writer.validate import validate_notebook

    day = _preview_day()
    assert day.previews[0].projected_a == 60.0
    n = NotebookIssue(headline="Jesse favored", storylines_for_next_issue=[], items=[
        NotebookItem(subhead="Jesse vs Norman", body="Jesse is projected for 60.00 points this week.", roster_ids=[1, 3],
                     matchup_id=1)])
    assert validate_notebook(n, day, KNOWN_PLAYERS) == []

    wrong = n.model_copy(deep=True)
    wrong.items[0].body = "Norman is projected for 60.00 points this week."
    assert validate_notebook(wrong, day, KNOWN_PLAYERS), "the same number pinned on the other manager is still false"


def test_the_weekly_may_state_the_league_median_and_the_last_place_gap_about_a_manager():
    """Both are printed on the page, but neither was in any manager's set of numbers, so a sentence naming one
    manager beside either figure blocked the whole newsletter."""
    from commish.stats.facts import compute_week_facts
    from commish.stats.models import LastPlaceFact
    from tests.conftest import make_league, make_matchup, make_state
    from tests.test_facts_week import four_team_week_one

    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 15, "league_average_match": 1})
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())
    assert facts.median_results[0].median == 100.25

    n = correct_newsletter(facts)
    n.standings_note = "Jesse finished well above the 100.25 league median this week."
    assert [v for v in validate_newsletter(n, facts, KNOWN_PLAYERS) if "100.25" in v.message] == []

    far = facts.model_copy(update={"last_place": LastPlaceFact(title="Sacko watch", roster_id=2, record="0-1", points_for=98.1,
                                                              next_roster_id=4, points_behind_next=150.3, games_behind_next=0)})
    n.standings_note = "Jason trails the pack by 150.30 points in the Sacko race."
    assert [v for v in validate_newsletter(n, far, KNOWN_PLAYERS) if "150.30" in v.message] == []


def _with(n: Newsletter, field: str, index: int | None = None, **changes) -> Newsletter:
    """The correct newsletter with one entry (or one top-level field) changed."""
    if index is None:
        return n.model_copy(update={field: changes["value"]})
    items = list(getattr(n, field))
    items[index] = items[index].model_copy(update=changes)
    return n.model_copy(update={field: items})


STRUCTURE_CASES = [
    ("matchup id the fact sheet lacks", lambda n: _with(n, "matchups", 1, matchup_id=9),
     ["matchup_id 9 is not in the fact sheet", "matchup_id 2 is missing"]),
    ("wrong winner", lambda n: _with(n, "matchups", 0, winner_roster_id=2), ["winner_roster_id must be 1"]),
    ("wrong loser", lambda n: _with(n, "matchups", 0, loser_roster_id=1), ["loser_roster_id must be 2"]),
    ("wrong loser score", lambda n: _with(n, "matchups", 0, loser_score="98.01"), ["loser_score must be '98.10'"]),
    ("recap without the score", lambda n: _with(n, "matchups", 0, recap="Jesse won big."),
     ["recap must contain the score line '142.56-98.10'"]),
    ("a matchup told twice", lambda n: n.model_copy(update={"matchups": [n.matchups[0], *n.matchups]}),
     ["matchup_id 1 appears 2 times"]),
    ("game of the week the fact sheet lacks", lambda n: _with(n, "game_of_week_matchup_id", value=9),
     ["matchup_id 9 is not in the fact sheet"]),
    ("power ranks swapped", lambda n: _with(_with(n, "power_rankings", 0, rank=2), "power_rankings", 1, rank=1),
     ["ranks and roster_ids must match the fact sheet: missing rank 1 roster 1, rank 2 roster 3; "
      "unexpected rank 1 roster 3, rank 2 roster 1"]),
    ("award to the wrong manager", lambda n: _with(n, "awards", 0, roster_id=n.awards[0].roster_id % 4 + 1),
     ["roster_id must be"]),
    ("an award dropped", lambda n: n.model_copy(update={"awards": n.awards[1:]}), ["is missing"]),
    ("an award given twice", lambda n: n.model_copy(update={"awards": [n.awards[0], *n.awards]}), ["appears 2 times"]),
    ("injury note for someone not injured", lambda n: _with(n, "injury_notes", 0, player_name="Joe Burrow"),
     ["no injury for roster 1 and player 'Joe Burrow'", "missing note for 'Puka Nacua' (Out) on roster 1"]),
    ("injury status softened", lambda n: _with(n, "injury_notes", 0, status="Questionable"), ["status must be 'Out'"]),
    ("preview the fact sheet lacks", lambda n: _with(n, "previews", 1, matchup_id=9),
     ["preview matchup_id 9 is not in the fact sheet", "is missing"]),
    ("pick from outside the matchup", lambda n: _with(n, "previews", 0, predicted_winner_roster_id=99),
     ["predicted_winner_roster_id must be"]),
    ("a preview given twice", lambda n: n.model_copy(update={"previews": [n.previews[0], *n.previews]}), ["appears 2 times"]),
]


@pytest.mark.parametrize("label,corrupt,expected", STRUCTURE_CASES, ids=[c[0] for c in STRUCTURE_CASES])
def test_each_structural_echo_of_the_fact_sheet_is_checked(facts, label, corrupt, expected):
    """The model copies ids, winners, scores, ranks, awards, injuries and picks from the fact sheet. Each way of
    getting one wrong is named in the violation, so the retry prompt tells the model exactly what to fix."""
    messages = [v.message for v in validate_newsletter(corrupt(correct_newsletter(facts)), facts, KNOWN_PLAYERS)]
    for needle in expected:
        assert any(needle in m for m in messages), f"{label}: {needle!r} not in {messages}"


def test_an_upset_pick_needs_a_reason_and_passes_with_one(facts):
    """Q22: a pick against Sleeper's projected favorite must say why, from the fact sheet."""
    previews = list(facts.previews)
    p = previews[0]
    previews[0] = p.model_copy(update={"favorite_roster_id": p.roster_a})
    favored = facts.model_copy(update={"previews": previews})
    upset = _with(correct_newsletter(favored), "previews", 0, predicted_winner_roster_id=p.roster_b)

    messages = [v.message for v in validate_newsletter(upset, favored, KNOWN_PLAYERS)]
    assert f"predicted winner differs from favorite {p.roster_a} without an upset_reason" in messages
    explained = _with(upset, "previews", 0, upset_reason="Puka Nacua is out.")
    assert not any("upset_reason" in v.message for v in validate_newsletter(explained, favored, KNOWN_PLAYERS))


def test_the_fetch_time_and_the_eye_test_are_not_facts_the_prose_can_lean_on(facts):
    """The validator allowed every number in the fact sheet's dump, the fetch timestamp included: built at
    09:44:47.003, an invented "$47 of FAAB" passed (one test failed that way, at random). The eye test is the
    commissioner's opinion and the model never sees it, so a number in it proves nothing either."""
    stamped = facts.model_copy(update={"data_as_of": "2026-11-24T09:44:47.003000+00:00",
                                       "commissioner_note": "Dana is a 61 point favorite in my book."})
    for closing in ("Jason paid $47 of FAAB for that claim.", "Dana is a 61 point favorite now."):
        n = correct_newsletter(stamped)
        n.closing = closing
        assert validate_newsletter(n, stamped, KNOWN_PLAYERS) != [], f"accepted: {closing}"
