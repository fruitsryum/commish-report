"""Seam: commish.stats.facts.compute_week_facts (pure). Expected values are hand-computed."""

import pytest

from commish.stats.facts import compute_week_facts
from tests.conftest import make_league, make_matchup, make_player, make_roster, make_state, make_user

PLAYERS = {
    "qb1": make_player("qb1", "Joe Burrow", "QB", "CIN"),
    "rb1": make_player("rb1", "Bijan Robinson", "RB", "ATL"),
    "wr1": make_player("wr1", "Ja'Marr Chase", "WR", "CIN"),
    "wr2": make_player("wr2", "Puka Nacua", "WR", "LAR"),
    "bn1": make_player("bn1", "Rico Dowdle", "RB", "CAR"),
    "qb2": make_player("qb2", "Josh Allen", "QB", "BUF"),
    "rb2": make_player("rb2", "Derrick Henry", "RB", "BAL"),
    "wr3": make_player("wr3", "CeeDee Lamb", "WR", "DAL"),
    "wr4": make_player("wr4", "Nico Collins", "WR", "HOU"),
    "bn2": make_player("bn2", "Zack Moss", "RB", "CIN"),
}


def two_team_week_one():
    league = make_league()
    users = [make_user("u1", "jesse_ff", "Burrow's Boys", is_owner=True), make_user("u2", "jason_ff")]
    r1 = make_roster(1, "u1", ["qb1", "rb1", "wr1", "wr2", "bn1"], ["qb1", "rb1", "wr1", "wr2"],
                     wins=1, fpts=142, fpts_decimal=56, fpts_against=98, fpts_against_decimal=10)
    r2 = make_roster(2, "u2", ["qb2", "rb2", "wr3", "wr4", "bn2"], ["qb2", "rb2", "wr3", "wr4"],
                     losses=1, fpts=98, fpts_decimal=10, fpts_against=142, fpts_against_decimal=56)
    matchups = {1: [
        make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.06, "wr1": 42.0, "wr2": 30.0, "bn1": 12.0}),
        make_matchup(2, 1, ["qb2", "rb2", "wr3", "wr4"], {"qb2": 25.1, "rb2": 30.0, "wr3": 23.0, "wr4": 20.0, "bn2": 5.0}),
    ]}
    return league, users, [r1, r2], matchups


def test_week_one_matchup_scores_winner_and_names():
    league, users, rosters, matchups = two_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2,
                               state=make_state(week=2), names={"u1": "Jesse", "u2": "Jason"})

    assert facts.season == "2026" and facts.week == 1 and facts.scoring_label == "PPR"
    assert [m.name for m in facts.managers] == ["Jesse", "Jason"]
    assert facts.manager(1).team_name == "Burrow's Boys"
    assert facts.manager(2).team_name == "jason_ff"  # no team name set: falls back to display name

    assert len(facts.matchups) == 1
    m = facts.matchups[0]
    assert (m.winner_roster_id, m.loser_roster_id, m.is_tie) == (1, 2, False)
    assert (m.winner_score, m.loser_score, m.score_line) == ("142.56", "98.10", "142.56-98.10")
    assert round(m.margin, 2) == 44.46


def test_an_orphaned_roster_is_called_team_n_and_a_nickname_beats_the_sleeper_name():
    """A roster whose manager left the league has no owner: it is "Team 2", never a blank or another person's name."""
    league, users, rosters, matchups = two_team_week_one()
    rosters[1] = make_roster(2, None, ["qb2"], ["qb2"])
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2,
                               state=make_state(week=2), names={"u1": "Jesse"})
    assert [(m.name, m.team_name, m.user_id) for m in facts.managers] == [
        ("Jesse", "Burrow's Boys", "u1"), ("Team 2", "Team 2", None)]


def test_week_one_standings_records_and_streaks():
    league, users, rosters, matchups = two_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2,
                               state=make_state(week=2), names={"u1": "Jesse", "u2": "Jason"})

    top, bottom = facts.standings
    assert (top.rank, top.roster_id, top.record.text, top.streak) == (1, 1, "1-0", "W1")
    assert (bottom.rank, bottom.roster_id, bottom.record.text, bottom.streak) == (2, 2, "0-1", "L1")
    assert (top.points_for, top.points_against) == (142.56, 98.1)


def test_tie_has_no_winner_and_records_a_t_streak():
    league = make_league()
    users = [make_user("u1", "Jesse"), make_user("u2", "Jason")]
    rosters = [make_roster(1, "u1", ["qb1"], ["qb1"], ties=1, fpts=100), make_roster(2, "u2", ["qb2"], ["qb2"], ties=1, fpts=100)]
    matchups = {1: [make_matchup(1, 1, ["qb1"], {"qb1": 100.0}), make_matchup(2, 1, ["qb2"], {"qb2": 100.0})]}
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2, state=make_state())

    m = facts.matchups[0]
    assert (m.winner_roster_id, m.loser_roster_id, m.is_tie, m.score_line, m.margin) == (None, None, True, "100.00-100.00", 0.0)
    assert [row.record.text for row in facts.standings] == ["0-0-1", "0-0-1"]
    assert {row.streak for row in facts.standings} == {"T1"}


def test_bye_week_roster_is_excluded_from_matchups_but_kept_in_standings():
    league = make_league(total_rosters=3, settings={"playoff_teams": 2, "playoff_week_start": 15})
    users = [make_user("u1", "Jesse"), make_user("u2", "Jason"), make_user("u3", "Norman")]
    rosters = [make_roster(1, "u1", ["qb1"], ["qb1"], wins=1, fpts=30), make_roster(2, "u2", ["qb2"], ["qb2"], losses=1, fpts=25),
               make_roster(3, "u3", ["wr1"], ["wr1"])]
    matchups = {1: [make_matchup(1, 1, ["qb1"], {"qb1": 30.0}), make_matchup(2, 1, ["qb2"], {"qb2": 25.0}),
                    make_matchup(3, None, ["wr1"], {"wr1": 40.0})]}
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2, state=make_state())

    assert [m.matchup_id for m in facts.matchups] == [1]
    norman = next(row for row in facts.standings if row.roster_id == 3)
    assert (norman.record.text, norman.streak, norman.rank) == ("0-0", "-", 3)


def test_commissioner_override_points_win_over_computed_points():
    league = make_league()
    users = [make_user("u1", "Jesse"), make_user("u2", "Jason")]
    rosters = [make_roster(1, "u1", ["qb1"], ["qb1"], wins=1, fpts=120, fpts_decimal=50), make_roster(2, "u2", ["qb2"], ["qb2"], losses=1, fpts=100)]
    matchups = {1: [make_matchup(1, 1, ["qb1"], {"qb1": 90.0}, custom_points=120.5), make_matchup(2, 1, ["qb2"], {"qb2": 100.0})]}
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2, state=make_state())

    m = facts.matchups[0]
    assert (m.winner_roster_id, m.score_line) == (1, "120.50-100.00")


def test_two_weeks_streaks_and_points_for_tiebreak():
    league = make_league()
    users = [make_user("u1", "Jesse"), make_user("u2", "Jason")]
    rosters = [make_roster(1, "u1", ["qb1"], ["qb1"], wins=1, losses=1, fpts=180, fpts_against=190),
               make_roster(2, "u2", ["qb2"], ["qb2"], wins=1, losses=1, fpts=190, fpts_against=180)]
    matchups = {
        1: [make_matchup(1, 1, ["qb1"], {"qb1": 100.0}), make_matchup(2, 1, ["qb2"], {"qb2": 80.0})],
        2: [make_matchup(1, 1, ["qb1"], {"qb1": 80.0}), make_matchup(2, 1, ["qb2"], {"qb2": 110.0})],
    }
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=2, next_week=3, state=make_state(week=3))

    assert facts.matchups[0].winner_roster_id == 2  # week 2 only
    first, second = facts.standings
    assert (first.roster_id, first.streak, first.record.text) == (2, "W1", "1-1")  # same record, more points for
    assert (second.roster_id, second.streak) == (1, "L1")


def test_optimal_lineup_bench_points_and_stat_lines():
    from tests.conftest import make_stat

    league, users, rosters, matchups = two_team_week_one()
    # Jason benched a 35-point running back behind a 30-point starter: FLEX takes the 30, RB takes the 35.
    matchups[1][1] = make_matchup(2, 1, ["qb2", "rb2", "wr3", "wr4"],
                                  {"qb2": 25.1, "rb2": 30.0, "wr3": 23.0, "wr4": 20.0, "bn2": 35.0})
    stats = [make_stat("qb1", 1, {"pass_cmp": 24, "pass_att": 35, "pass_yd": 312, "pass_td": 3, "pass_int": 1}, team="CIN"),
             make_stat("wr1", 1, {"rec": 7, "rec_tgt": 9, "rec_yd": 112, "rec_td": 1}, team="CIN")]
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], stats, week=1, next_week=2, state=make_state())

    jesse, jason = facts.matchups[0].a, facts.matchups[0].b
    assert (jesse.points, jesse.optimal_points, jesse.points_left_on_bench, jesse.bench_points) == (142.56, 142.56, 0.0, 12.0)
    assert (jason.points, jason.optimal_points, jason.points_left_on_bench, jason.bench_points) == (98.1, 113.1, 15.0, 35.0)
    assert jason.best_bench_player.name == "Zack Moss" and jason.best_bench_player.points == 35.0
    assert jason.worst_starter.name == "Nico Collins"
    assert [p.name for p in jesse.top_performers] == ["Ja'Marr Chase", "Bijan Robinson", "Joe Burrow"]

    by_name = {p.name: p for p in jesse.starters}
    assert by_name["Joe Burrow"].stat_line == "24/35, 312 yds, 3 TD, 1 INT"
    assert by_name["Ja'Marr Chase"].stat_line == "7 rec, 112 yds, 1 TD (9 tgt)"
    assert by_name["Puka Nacua"].stat_line is None  # no stats row: nothing is invented
    assert by_name["Joe Burrow"].slot == "QB" and by_name["Puka Nacua"].slot == "FLEX"


def four_team_week_one():
    """Two matchups: Jesse 142.56 over Jason 98.1 (blowout), Norman 101.0 over Dana 99.5 (closest).
    Dana benched a 45-point receiver behind a 20-point starter (25.0 left on bench, the league's worst)."""
    players = dict(PLAYERS)
    players.update({
        "qb3": make_player("qb3", "Jalen Hurts", "QB", "PHI"), "rb3": make_player("rb3", "Saquon Barkley", "RB", "PHI"),
        "wr5": make_player("wr5", "A.J. Brown", "WR", "PHI"), "wr6": make_player("wr6", "DeVonta Smith", "WR", "PHI"),
        "bn3": make_player("bn3", "Jahan Dotson", "WR", "PHI"),
        "qb4": make_player("qb4", "Lamar Jackson", "QB", "BAL"), "rb4": make_player("rb4", "Kyren Williams", "RB", "LAR"),
        "wr7": make_player("wr7", "Zay Flowers", "WR", "BAL"), "wr8": make_player("wr8", "Rashee Rice", "WR", "KC"),
        "bn4": make_player("bn4", "Jaxon Smith-Njigba", "WR", "SEA"),
    })
    league = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 15, "num_teams": 4})
    users = [make_user("u1", "Jesse"), make_user("u2", "Jason"), make_user("u3", "Norman"), make_user("u4", "Dana")]
    rosters = [
        make_roster(1, "u1", ["qb1", "rb1", "wr1", "wr2", "bn1"], ["qb1", "rb1", "wr1", "wr2"], wins=1, fpts=142, fpts_decimal=56),
        make_roster(2, "u2", ["qb2", "rb2", "wr3", "wr4", "bn2"], ["qb2", "rb2", "wr3", "wr4"], losses=1, fpts=98, fpts_decimal=10),
        make_roster(3, "u3", ["qb3", "rb3", "wr5", "wr6", "bn3"], ["qb3", "rb3", "wr5", "wr6"], wins=1, fpts=101),
        make_roster(4, "u4", ["qb4", "rb4", "wr7", "wr8", "bn4"], ["qb4", "rb4", "wr7", "wr8"], losses=1, fpts=99, fpts_decimal=50),
    ]
    matchups = {1: [
        make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.06, "wr1": 42.0, "wr2": 30.0, "bn1": 12.0}),
        make_matchup(2, 1, ["qb2", "rb2", "wr3", "wr4"], {"qb2": 25.1, "rb2": 30.0, "wr3": 23.0, "wr4": 20.0, "bn2": 35.0}),
        make_matchup(3, 2, ["qb3", "rb3", "wr5", "wr6"], {"qb3": 28.0, "rb3": 31.0, "wr5": 22.0, "wr6": 20.0, "bn3": 8.0}),
        make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {"qb4": 30.0, "rb4": 25.0, "wr7": 24.5, "wr8": 20.0, "bn4": 45.0}),
    ]}
    return league, users, rosters, matchups, players


def test_awards_and_matchup_flags():
    league, users, rosters, matchups, players = four_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    flags = {m.matchup_id: (m.is_closest, m.is_biggest_blowout) for m in facts.matchups}
    assert flags == {1: (False, True), 2: (True, False)}

    awards = {a.key: (a.roster_id, a.value) for a in facts.awards}
    assert awards["top_scorer"] == (1, "142.56")
    assert awards["low_scorer"] == (2, "98.10")
    assert awards["closest_game"] == (3, "1.50")
    assert awards["biggest_blowout"] == (1, "44.46")
    assert awards["bench_blunder"] == (4, "25.00")
    assert awards["most_forgotten"] == (4, "45.00")
    assert awards["luckiest"] == (3, "101.00")  # won with the fewest points of any winner
    assert awards["unluckiest"] == (4, "99.50")  # lost with the most points of any loser
    assert "most_active" not in awards  # no transactions this week
    assert "Jaxon Smith-Njigba" in next(a.detail for a in facts.awards if a.key == "most_forgotten")


def test_transactions_are_summarized_from_data_and_count_toward_most_active():
    from tests.conftest import make_transaction

    league, users, rosters, matchups, players = four_team_week_one()
    players["fa1"] = make_player("fa1", "Tank Bigsby", "RB", "JAX")
    transactions = [
        make_transaction("t1", "waiver", [2], adds={"bn2": 2}, drops={"wr4": 2}, settings={"waiver_bid": 12}),
        make_transaction("t2", "free_agent", [2], adds={"fa1": 2}),
        make_transaction("t3", "trade", [1, 3], adds={"wr1": 3, "wr5": 1}, drops={"wr1": 1, "wr5": 3}),
        make_transaction("t4", "waiver", [4], adds={"fa1": 4}, status="failed", metadata={"notes": "Insufficient FAAB"}),
    ]
    facts = compute_week_facts(league, users, rosters, matchups, transactions, players, [], [], week=1, next_week=2, state=make_state())

    by_id = {t.index: t for t in facts.transactions}
    assert [t.kind for t in facts.transactions] == ["waiver", "free_agent", "trade", "waiver"]
    assert by_id[0].summary == "Jason claimed Zack Moss (RB, CIN) for $12, dropping Nico Collins"
    assert by_id[0].faab_bid == 12 and [a.player_name for a in by_id[0].adds] == ["Zack Moss"]
    assert by_id[1].summary == "Jason added Tank Bigsby (RB, JAX)"
    assert by_id[2].summary == "Trade: Jesse sent Ja'Marr Chase to Norman; Norman sent A.J. Brown to Jesse"
    assert by_id[2].roster_ids == [1, 3]
    assert by_id[3].summary == "Dana's claim for Tank Bigsby failed (Insufficient FAAB)"
    assert by_id[3].status == "failed" and by_id[3].note == "Insufficient FAAB"

    most_active = next(a for a in facts.awards if a.key == "most_active")
    assert (most_active.roster_id, most_active.value) == (2, "2")  # failed claims do not count


def test_injury_report_lists_designated_starters_and_ir_but_not_bench():
    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out", injury_body_part="Knee",
                                 practice_participation="DNP", injury_notes="Nacua (knee) will not play Sunday.")
    players["bn1"] = make_player("bn1", "Rico Dowdle", "RB", "CAR", injury_status="Questionable")  # bench: not reported
    players["ir1"] = make_player("ir1", "Christian McCaffrey", "RB", "SF", injury_status="IR", injury_body_part="Achilles")
    players["qb3"] = make_player("qb3", "Jalen Hurts", "QB", "PHI", injury_status="Questionable", practice_participation="Limited")
    rosters[0] = rosters[0].model_copy(update={"reserve": ["ir1"], "players": rosters[0].players + ["ir1"]})
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    rows = [(i.roster_id, i.player.name, i.status, i.body_part, i.practice, i.is_starter) for i in facts.injuries]
    assert rows == [
        (1, "Puka Nacua", "Out", "Knee", "DNP", True),
        (1, "Christian McCaffrey", "IR", "Achilles", None, False),
        (3, "Jalen Hurts", "Questionable", None, "Limited", True),
    ]
    assert facts.injuries[0].note == "Nacua (knee) will not play Sunday."


def test_previews_project_starters_with_league_scoring_and_pick_a_favorite():
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out")
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    # Scoring: pass_yd 0.04, pass_td 4, rush_yd 0.1, rush_td 6, rec 1, rec_yd 0.1, rec_td 6.
    projections = [
        make_stat("qb1", 2, {"pass_yd": 300, "pass_td": 2}),                 # 12 + 8 = 20.0
        make_stat("rb1", 2, {"rush_yd": 80, "rush_td": 1, "rec": 3, "rec_yd": 20}),  # 8 + 6 + 3 + 2 = 19.0
        make_stat("wr1", 2, {"rec": 6, "rec_yd": 90, "rec_td": 1}),          # 6 + 9 + 6 = 21.0
        make_stat("wr2", 2, {"rec": 5, "rec_yd": 60}),                       # Out: counts 0, not 11.0
        make_stat("qb3", 2, {"pass_yd": 250, "pass_td": 1}),                 # 10 + 4 = 14.0
        make_stat("rb3", 2, {"rush_yd": 100, "rush_td": 1}),                 # 16.0
        make_stat("wr5", 2, {"rec": 4, "rec_yd": 50}),                       # 9.0
        make_stat("wr6", 2, {"rec": 0, "rec_yd": 0}),                        # 0.0, projected but blanked
        make_stat("qb2", 2, {"pts_ppr": 18.0, "pts_half_ppr": 17.0}),        # no stat keys: falls back to pts_ppr,
                                                                             # but this team is otherwise unprojected
    ]
    facts = compute_week_facts(league, users, rosters, matchups, [], players, projections, [], week=1, next_week=2, state=make_state())

    assert [(p.roster_a, p.roster_b) for p in facts.previews] == [(1, 3), (2, 4)]
    p1, p2 = facts.previews
    assert (p1.projected_a, p1.projected_b, p1.favorite_roster_id, p1.projected_margin) == (60.0, 39.0, 1, 21.0)
    assert (p1.record_a, p1.record_b, p1.streak_a, p1.streak_b) == ("1-0", "1-0", "W1", "W1")
    assert [a.player.name for a in p1.key_absences] == ["Puka Nacua"]
    assert p1.head_to_head_note is None
    # Only one of roster 2's four starters is projected, so the team total is withheld entirely
    # rather than published as a partial sum that would name a false favorite.
    assert (p2.projected_a, p2.projected_b, p2.favorite_roster_id, p2.projected_margin) == (None, None, None, None)


def test_preview_head_to_head_note_when_teams_met_earlier():
    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(2, 1, ["qb2", "rb2", "wr3", "wr4"], {}),
                   make_matchup(3, 2, ["qb3", "rb3", "wr5", "wr6"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    assert facts.previews[0].head_to_head_note == "Jesse beat Jason 142.56-98.10 in Week 1"


def test_power_rankings_order_and_trend_against_previous_week():
    league, users, rosters, matchups, players = four_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state(),
                               previous_power_ranks={1: 2, 3: 1, 4: 3, 2: 4})

    # Worked example: wins split 1-0 / 1-0 / 0-1 / 0-1; among equals, points for decides: 142.56 > 101.0 and 99.5 > 98.1.
    assert [(r.rank, r.roster_id) for r in facts.power_rankings] == [(1, 1), (2, 3), (3, 4), (4, 2)]
    assert [(r.previous_rank, r.trend) for r in facts.power_rankings] == [(2, 1), (1, -1), (3, 0), (4, 0)]
    scores = [r.score for r in facts.power_rankings]
    assert scores == sorted(scores, reverse=True) and scores[0] > scores[-1]


def test_every_position_gets_its_own_box_score_line_from_the_stats_row_alone():
    """The validator checks every yard and touchdown in prose against these lines, so each one is worked out by
    hand from its stats row. A QB's rushing is labelled as rushing; a running back's targets are not shown; a tight
    end's are; half sacks stay halves; zero points allowed is a real figure; a row with no box-score keys is no line."""
    from tests.conftest import make_stat

    league, users, rosters, matchups = two_team_week_one()
    players = {**PLAYERS, "te9": make_player("te9", "Sam LaPorta", "TE", "DET"), "k9": make_player("k9", "Brandon Aubrey", "K", "DAL"),
               "def9": make_player("def9", "Ravens", "DEF", "BAL"), "lb9": make_player("lb9", "Fred Warner", "LB", "SF")}
    starters = ["qb2", "rb2", "te9", "k9", "def9", "lb9", "wr3"]
    matchups[1][1] = make_matchup(2, 1, starters, {pid: 10.0 for pid in starters})
    stats = [
        make_stat("qb2", 1, {"pass_cmp": 18, "pass_att": 30, "pass_yd": 220, "pass_td": 1, "rush_att": 6, "rush_yd": 45,
                             "rush_td": 2, "fum_lost": 1}),
        make_stat("rb2", 1, {"rush_att": 22, "rush_yd": 104, "rush_td": 1, "rec": 3, "rec_tgt": 4, "rec_yd": 21}),
        make_stat("te9", 1, {"rec": 5, "rec_tgt": 8, "rec_yd": 61, "rush_att": 1, "rush_yd": -2}),
        make_stat("k9", 1, {"fgm": 3, "fga": 4, "xpm": 2, "xpa": 2}),
        make_stat("def9", 1, {"sack": 1, "int": 2, "def_td": 1, "pts_allow": 0}),
        make_stat("lb9", 1, {"idp_tkl": 7, "idp_sack": 0.5, "idp_ff": 1}),
        make_stat("wr3", 1, {"pts_half_ppr": 0.0}),
    ]
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], stats, week=1, next_week=2, state=make_state())

    lines = {p.name: p.stat_line for p in facts.matchups[0].b.starters}
    assert lines == {
        "Josh Allen": "18/30, 220 yds, 1 TD, 45 rush yds, 2 rush TD; 1 fum lost",
        "Derrick Henry": "22 car, 104 yds, 1 TD; 3 rec, 21 yds",
        "Sam LaPorta": "5 rec, 61 yds (8 tgt); 1 car, -2 yds",
        "Brandon Aubrey": "3/4 FG, 2/2 XP",
        "Ravens": "1 sack, 2 INT, 1 TD, 0 pts allowed",
        "Fred Warner": "7 tkl, 0.5 sacks, 1 FF",
        "CeeDee Lamb": None,
    }


def two_week_season():
    """Week 1: Jesse 200 beat Jason 110, Norman 100 beat Dana 90. Week 2: Norman 100 beat Jesse 50, Dana 120 beat
    Jason 110. Shared by the hand-worked standings and power-ranking tests below."""
    def week(pairs):
        return [make_matchup(rid, mid, [], {}, custom_points=pts) for mid, game in enumerate(pairs, start=1) for rid, pts in game]
    return {1: week([((1, 200.0), (2, 110.0)), ((3, 100.0), (4, 90.0))]),
            2: week([((1, 50.0), (3, 100.0)), ((2, 110.0), (4, 120.0))])}


def test_power_ranking_score_is_seventy_percent_all_play_and_thirty_percent_points_for_rank():
    """Q5/Q17. In a one-week league all-play order and points-for order are the same, so any weighting gives the
    same ranking and nothing pinned the 0.7 / 0.3. Two weeks where the two measures disagree, worked by hand:

        week 1: Jesse 200, Jason 110, Norman 100, Dana 90     week 2: Jesse 50, Jason 110, Norman 100, Dana 120
        all-play: Jesse 3-3 (.5), Jason 4-2 (.6667), Norman 2-4 (.3333), Dana 3-3 (.5)
        points for: Jesse 250 (1st, 1.0), Jason 220 (2nd, .6667), Dana 210 (3rd, .3333), Norman 200 (4th, 0)
        score: Jason .7*.6667+.3*.6667 = .6667; Jesse .35+.3 = .65; Dana .35+.1 = .45; Norman .2333+0 = .2333
    """
    league, users, rosters, _, players = four_team_week_one()
    matchups = two_week_season()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=2, next_week=None,
                               state=make_state(week=3))

    assert [(r.roster_id, r.score, r.all_play) for r in facts.power_rankings] == [
        (2, 0.6667, "4-2-0"), (1, 0.65, "3-3-0"), (4, 0.45, "3-3-0"), (3, 0.2333, "2-4-0")]


def test_standings_are_as_of_the_week_written_about_not_as_of_today():
    """Sleeper's roster totals are today's. An issue for an earlier week printed today's records and points next to
    that week's streaks, and the validator passed prose repeating them. On real data in week 8, a week 5 issue said
    6-1 and 962.12 for the leader. Worked by hand from the two-week league above:

        week 1: Jesse 200 beat Jason 110, Norman 100 beat Dana 90
        week 2: Norman 100 beat Jesse 50, Dana 120 beat Jason 110
        after week 1: Jesse 1-0 200/110, Norman 1-0 100/90, Dana 0-1 90/100, Jason 0-1 110/200
        after week 2: Norman 2-0 200/140, Jesse 1-1 250/210, Dana 1-1 210/210, Jason 0-2 220/320
    """
    league, users, rosters, _, players = four_team_week_one()  # its rosters carry Sleeper's totals: 142.56, 1-0, ...
    matchups = two_week_season()

    def table(week):
        facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=week, next_week=None,
                                   state=make_state(week=3))
        return [(r.roster_id, r.record.text, r.points_for, r.points_against, r.streak) for r in facts.standings]

    assert table(1) == [(1, "1-0", 200.0, 110.0, "W1"), (3, "1-0", 100.0, 90.0, "W1"),
                        (2, "0-1", 110.0, 200.0, "L1"), (4, "0-1", 90.0, 100.0, "L1")]
    assert table(2) == [(3, "2-0", 200.0, 140.0, "W2"), (1, "1-1", 250.0, 210.0, "L1"),
                        (4, "1-1", 210.0, 210.0, "W1"), (2, "0-2", 220.0, 320.0, "L2")]


def test_power_rankings_without_history_have_no_trend():
    league, users, rosters, matchups, players = four_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())
    assert all((r.previous_rank, r.trend) == (None, 0) for r in facts.power_rankings)


def test_playoff_picture_early_season():
    league, users, rosters, matchups, players = four_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    assert facts.weeks_left_in_regular_season == 13
    assert [(r.roster_id, r.playoff_status) for r in facts.standings] == [(1, "in"), (3, "in"), (4, "bubble"), (2, "bubble")]
    assert facts.playoff_note == "2 of 4 teams make the playoffs. 13 weeks left in the regular season. Nobody has clinched or been eliminated."


def season_with_records(target_wins: dict[int, int], weeks: int) -> dict[int, list]:
    """Four teams, rotating pairings, winners chosen so each roster ends on its target wins. Winners score 100,
    losers 90, so the season is a real one: every game has two sides and total wins equal games played."""
    pairings = [((1, 2), (3, 4)), ((1, 3), (2, 4)), ((1, 4), (2, 3))]
    games: list[list[tuple[int, int]]] = []

    def go(week: int, wins: dict[int, int]) -> bool:
        if week == weeks:
            return wins == target_wins
        left = weeks - week
        for (a, b), (c, d) in [pairings[week % 3]]:
            for w1, l1 in ((a, b), (b, a)):
                for w2, l2 in ((c, d), (d, c)):
                    nxt = {**wins, w1: wins[w1] + 1, w2: wins[w2] + 1}
                    if all(nxt[r] <= target_wins[r] <= nxt[r] + left - 1 for r in nxt):
                        games.append([(w1, l1), (w2, l2)])
                        if go(week + 1, nxt):
                            return True
                        games.pop()
        return False

    assert go(0, {r: 0 for r in target_wins}), "those records cannot all happen"
    return {w + 1: [m for i, (win, lose) in enumerate(pair, start=1)
                    for m in (make_matchup(win, i, [], {}, custom_points=100.0), make_matchup(lose, i, [], {}, custom_points=90.0))]
            for w, pair in enumerate(games)}



def test_a_median_league_race_counts_both_results_each_week():
    """Each week a median-league team plays its opponent and the median. Every order of the week's scores is taken
    as equally likely, so the top half is any half, and a game inside either half is a coin flip. Wins 1:6 2:5 3:5
    4:2 (records include median results), games 1 v 2 and 3 v 4, two spots. By hand, 12 distinct endings covering
    24 equally likely orderings. Team 3 at 2-0 is in (10 of 10); at 1-1 in 1, on points 2, out 1 (of 4); at 0-2 on
    points 4, out 6 (of 10)."""
    from commish.stats.race import playoff_race

    race = playoff_race(_rows({1: 6, 2: 5, 3: 5, 4: 2}, 8), [(1, 2), (3, 4)], spots=2, weeks_left=1, median=True)

    assert (race.games_left, race.endings, race.median) == (2, 12, True)
    rows = {r.roster_id: r for r in race.rows}
    assert _outcomes(rows[3]) == [(2, 10, 10, 0, 0), (1, 4, 1, 2, 1), (0, 10, 0, 4, 6)]
    assert [(o.wins, o.losses) for o in rows[3].outcomes] == [(2, 0), (1, 1), (0, 2)]


def test_median_leagues_get_the_race_in_their_last_week():
    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 3, "league_average_match": 1})
    week2 = [make_matchup(1, 1, [], {}), make_matchup(3, 1, [], {}), make_matchup(2, 2, [], {}), make_matchup(4, 2, [], {})]
    facts = compute_week_facts(league, users, rosters, {**matchups, 2: week2}, [], players, [], [], week=1, next_week=2,
                               state=make_state())
    race = facts.playoff_race
    assert race is not None and race.median and (race.weeks_left, race.games_left, race.endings) == (1, 2, 12)


def test_median_league_statuses_count_two_wins_a_week():
    """Posted 2026-12-07 in a real league: 14-10 "clinched" over a 10-14 team with two weeks left, and 8-16
    "eliminated" two wins behind the last spot. A median league plays twice a week, so 4 wins were still open.
    Here, after week 1 (Jesse and Norman 2-0, Jason and Dana 0-2) with one week left: Dana can still reach 2 wins
    and tie, so nobody has clinched, whatever the quick check thinks."""
    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 3, "league_average_match": 1})
    week2 = [make_matchup(1, 1, [], {}), make_matchup(3, 1, [], {}), make_matchup(2, 2, [], {}), make_matchup(4, 2, [], {})]
    facts = compute_week_facts(league, users, rosters, {**matchups, 2: week2}, [], players, [], [], week=1, next_week=2,
                               state=make_state())
    assert [(r.roster_id, r.record.text) for r in facts.standings][:2] == [(1, "2-0"), (3, "2-0")]
    assert "clinched" not in {r.playoff_status for r in facts.standings}
    assert "Clinched" not in facts.playoff_note

def test_playoff_picture_late_season_clinch_and_elimination():
    league, users, rosters, _, players = four_team_week_one()
    # A possible season: 26 games, 26 wins. (The old fixture claimed 11+8+7+2 = 28 through roster totals, which the
    # standings used to read; they now come from the games themselves.)
    weeks = season_with_records({1: 11, 3: 7, 4: 6, 2: 2}, weeks=13)
    facts = compute_week_facts(league, users, rosters, weeks, [], players, [], [], week=13, next_week=14, state=make_state(week=14))

    assert [(r.roster_id, r.record.text) for r in facts.standings] == [(1, "11-2"), (3, "7-6"), (4, "6-7"), (2, "2-11")]
    # One week left: 11 wins cannot be caught by 3rd place (max 7); 6-7 is within a game of 2nd; 2 wins cannot catch 7.
    assert facts.weeks_left_in_regular_season == 1
    assert [(r.roster_id, r.playoff_status) for r in facts.standings] == [(1, "clinched"), (3, "in"), (4, "bubble"), (2, "eliminated")]
    assert facts.playoff_note == "2 of 4 teams make the playoffs. 1 week left in the regular season. Clinched: Jesse. Eliminated: Jason."


def test_median_league_adds_a_second_result_per_team():
    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 15, "league_average_match": 1})
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    assert facts.is_median_league
    # Scores 142.56, 101.0, 99.5, 98.1 -> median is the mean of the middle two: 100.25
    assert {(m.roster_id, m.beat_median) for m in facts.median_results} == {(1, True), (3, True), (4, False), (2, False)}
    assert facts.median_results[0].median == 100.25


def test_a_sub_tenth_margin_never_renders_as_a_tie():
    """Sleeper scores to two decimals (pass_yd 0.04 makes one passing yard worth 0.04), so rounding to
    one decimal turned a real 0.04 win into '101.0-101.0, a margin of 0.0'."""
    league = make_league()
    users = [make_user("u1", "Jesse"), make_user("u2", "Jason")]
    rosters = [make_roster(1, "u1", ["qb1"], ["qb1"], wins=1, fpts=101, fpts_decimal=2),
               make_roster(2, "u2", ["qb2"], ["qb2"], losses=1, fpts=100, fpts_decimal=98)]
    matchups = {1: [make_matchup(1, 1, ["qb1"], {"qb1": 101.02}), make_matchup(2, 1, ["qb2"], {"qb2": 100.98})]}
    facts = compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2, state=make_state())

    m = facts.matchups[0]
    assert m.is_tie is False and m.winner_roster_id == 1
    assert (m.winner_score, m.loser_score) == ("101.02", "100.98")
    assert m.score_line == "101.02-100.98" and m.winner_score != m.loser_score
    assert m.margin == 0.04


def test_a_duplicate_matchup_row_refuses_instead_of_silently_dropping_the_game():
    """Sleeper can return a stale extra row around stat corrections. Dropping the group silently
    deleted a whole game from the issue and retargeted the awards, which is false data."""
    from commish.stats.facts import MalformedWeekError

    league = make_league()
    users = [make_user("u1", "Jesse"), make_user("u2", "Jason")]
    rosters = [make_roster(1, "u1", ["qb1"], ["qb1"], wins=1), make_roster(2, "u2", ["qb2"], ["qb2"], losses=1)]
    matchups = {1: [make_matchup(1, 1, ["qb1"], {"qb1": 100.0}), make_matchup(2, 1, ["qb2"], {"qb2": 90.0}),
                    make_matchup(2, 1, ["qb2"], {"qb2": 91.0})]}
    with pytest.raises(MalformedWeekError) as excinfo:
        compute_week_facts(league, users, rosters, matchups, [], PLAYERS, [], [], week=1, next_week=2, state=make_state())
    assert "1" in str(excinfo.value)


def test_a_favorite_is_only_named_when_every_playing_starter_is_projected():
    """A partial sum used to become a real-looking favorite that the validator then forced the
    writer to predict."""
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out")
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    partial = [make_stat("qb1", 2, {"pass_yd": 300, "pass_td": 2})]  # one starter of eight projected
    facts = compute_week_facts(league, users, rosters, matchups, [], players, partial, [], week=1, next_week=2, state=make_state())

    preview = facts.previews[0]
    assert preview.favorite_roster_id is None and preview.projected_margin is None
    assert preview.projected_a is None and preview.projected_b is None


def test_a_favorite_is_named_when_every_playing_starter_is_projected():
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out")  # absent, needs no projection
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    full = [make_stat(pid, 2, {"pts_ppr": pts}) for pid, pts in
            [("qb1", 20.0), ("rb1", 19.0), ("wr1", 21.0), ("qb3", 14.0), ("rb3", 16.0), ("wr5", 9.0), ("wr6", 5.0)]]
    facts = compute_week_facts(league, users, rosters, matchups, [], players, full, [], week=1, next_week=2, state=make_state())

    preview = facts.previews[0]
    assert (preview.projected_a, preview.projected_b) == (60.0, 44.0)
    assert preview.favorite_roster_id == 1 and preview.projected_margin == 16.0


def test_a_forgotten_bye_starter_counts_as_zero_and_does_not_suppress_the_projection():
    """Managers routinely leave a player in during his bye. Sleeper returns a row for him with a null
    game_id, which is how "no NFL game this week" is told apart from "projection missing"."""
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    proj = [make_stat(p, 2, {"pts_ppr": 15.0}) for p in ("qb1", "rb1", "wr1", "qb3", "rb3", "wr5", "wr6")]
    proj.append(make_stat("wr2", 2, {}, team="LAR", bye=True))  # left in the lineup on his bye

    facts = compute_week_facts(league, users, rosters, matchups, [], players, proj, [], week=1, next_week=2, state=make_state())

    preview = facts.previews[0]
    assert preview.projected_a == 45.0, "three playing starters at 15.0, the bye starter contributes nothing"
    assert preview.projected_b == 60.0
    assert preview.favorite_roster_id == 3 and preview.projected_margin == 15.0


def test_a_starter_who_is_playing_but_unprojected_still_suppresses_the_projection():
    """The suppression this rule exists for must survive: a real game with no projection is missing data."""
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    proj = [make_stat(p, 2, {"pts_ppr": 15.0}) for p in ("qb1", "rb1", "wr1", "qb3", "rb3", "wr5", "wr6")]
    # wr2 has a real game (game_id set) but no usable projection.
    proj.append(make_stat("wr2", 2, {"adp_dd_ppr": 1000.0}, team="LAR"))

    facts = compute_week_facts(league, users, rosters, matchups, [], players, proj, [], week=1, next_week=2, state=make_state())
    assert facts.previews[0].projected_a is None and facts.previews[0].favorite_roster_id is None


def test_starters_with_no_game_are_named_so_the_writer_can_say_so():
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    proj = [make_stat(p, 2, {"pts_ppr": 15.0}) for p in ("qb1", "rb1", "wr1", "qb3", "rb3", "wr5", "wr6")]
    proj.append(make_stat("wr2", 2, {}, team="LAR", bye=True))

    facts = compute_week_facts(league, users, rosters, matchups, [], players, proj, [], week=1, next_week=2, state=make_state())

    preview = facts.previews[0]
    assert preview.idle_starters_a == ["Puka Nacua"] and preview.idle_starters_b == []


# --- Q17: all-play power rankings, luck, Team Score as a second opinion; Q18: the eye test ---

def all_play_week():
    """Jesse beats Jason 90-80 and Norman beats Dana 120-110, so Dana lost while outscoring a winner.
    All-play against the other three: Norman 3-0, Dana 2-1, Jesse 1-2, Jason 0-3."""
    league, users, rosters, matchups, players = four_team_week_one()
    rosters = [
        make_roster(1, "u1", ["qb1"], ["qb1"], wins=1, fpts=90), make_roster(2, "u2", ["qb2"], ["qb2"], losses=1, fpts=80),
        make_roster(3, "u3", ["qb3"], ["qb3"], wins=1, fpts=120), make_roster(4, "u4", ["qb4"], ["qb4"], losses=1, fpts=110),
    ]
    matchups = {1: [make_matchup(1, 1, ["qb1"], {"qb1": 90.0}), make_matchup(2, 1, ["qb2"], {"qb2": 80.0}),
                    make_matchup(3, 2, ["qb3"], {"qb3": 120.0}), make_matchup(4, 2, ["qb4"], {"qb4": 110.0})]}
    return league, users, rosters, matchups, players


def test_all_play_ranks_a_high_scoring_loser_above_a_low_scoring_winner():
    league, users, rosters, matchups, players = all_play_week()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    by_roster = {r.roster_id: r for r in facts.power_rankings}
    assert {rid: r.all_play for rid, r in by_roster.items()} == {3: "3-0-0", 4: "2-1-0", 1: "1-2-0", 2: "0-3-0"}
    assert [(r.rank, r.roster_id) for r in facts.power_rankings] == [(1, 3), (2, 4), (3, 1), (4, 2)]
    # Luck is actual win pct minus all-play win pct: Jesse won with the third best score, Dana lost with the second best.
    assert by_roster[1].luck == 0.667 and by_roster[4].luck == -0.667
    assert by_roster[3].luck == 0.0 and by_roster[2].luck == 0.0
    assert round(sum(r.luck for r in facts.power_rankings), 3) == 0.0


def test_team_score_follows_the_published_formula():
    """leeger: (AWAL / games) * 100 + scoring share (percent) * 2 + (max + min) * 0.05.
    Norman: 100 + 30 * 2 + 240 * 0.05 = 172.0 of a 400-point week."""
    league, users, rosters, matchups, players = all_play_week()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())
    by_roster = {r.roster_id: r for r in facts.power_rankings}
    assert by_roster[3].team_score == 172.0 and by_roster[3].team_score_rank == 1
    assert by_roster[4].team_score == 132.667 and by_roster[2].team_score == 48.0
    assert facts.ranking_disagreement is None, "both metrics agree this week, so nothing is said"


def test_the_two_rankings_are_compared_only_when_they_disagree_by_two_places_or_more():
    from commish.stats.rankings import ranking_disagreement

    names = {1: "Jesse", 2: "Jason", 3: "Norman", 4: "Dana"}
    assert ranking_disagreement({1: 1, 2: 2, 3: 3, 4: 4}, {1: 2, 2: 1, 3: 3, 4: 4}, names) is None
    sentence = ranking_disagreement({1: 1, 2: 2, 3: 3, 4: 4}, {1: 3, 2: 1, 3: 2, 4: 4}, names)
    assert sentence == "The two rankings disagree most about Jesse: first by all-play, third by Team Score."


def test_the_commissioner_note_is_carried_verbatim_and_defaults_to_none():
    league, users, rosters, matchups, players = all_play_week()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())
    assert facts.commissioner_note is None
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state(),
                               commissioner_note="Dana's roster is better than her record.")
    assert facts.commissioner_note == "Dana's roster is better than her record."


def test_a_league_with_divisions_refuses_to_assert_clinches():
    """Audit def-1: seeding with divisions was computed from one wins-ordered table and printed as fact."""
    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 15, "num_teams": 4, "divisions": 2})
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())
    assert all(row.playoff_status is None for row in facts.standings)
    assert "division" in facts.playoff_note.lower() and "clinch" not in facts.playoff_note.lower()


def test_the_commissioner_note_never_reaches_the_model():
    """It is an opinion printed by code; if the model saw it, it could restate it as a fact."""
    league, users, rosters, matchups, players = all_play_week()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state(),
                               commissioner_note="Dana's roster is better than her record.")
    assert "better than her record" not in facts.prompt_json()
    assert "3-0-0" in facts.prompt_json(), "the all-play record is a fact and the writer may use it"


def test_last_place_line_names_the_bottom_manager_and_the_gap_to_safety():
    """Q37: a standing line every week, titled after the league's punishment."""
    league, users, rosters, matchups, players = four_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state(),
                               last_place_title="Sacko watch")
    lp = facts.last_place
    assert (lp.title, lp.roster_id, lp.record, lp.points_for) == ("Sacko watch", 2, "0-1", 98.1)
    assert lp.next_roster_id == 4 and lp.points_behind_next == 1.4  # Dana 99.5 above Jason 98.1
    assert lp.games_behind_next == 0  # same record; separated on points only


def test_score_changes_between_two_fact_sheets_and_the_computed_correction_note():
    """Q23: Thursday compares the posted fact sheet with a fresh pull; the note is computed, never written."""
    from commish.stats.corrections import correction_note, score_changes

    league, users, rosters, matchups, players = four_team_week_one()
    before = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())
    corrected = {1: list(matchups[1])}
    corrected[1][0] = make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.30, "wr1": 42.0, "wr2": 30.0, "bn1": 12.0})
    corrected[1][3] = make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {"qb4": 30.0, "rb4": 25.0, "wr7": 24.5, "wr8": 20.6, "bn4": 45.0})
    after = compute_week_facts(league, users, rosters, corrected, [], players, [], [], week=1, next_week=2, state=make_state())

    changes = score_changes(before, after)
    assert [(c.roster_id, c.before, c.after) for c in changes] == [(1, 142.56, 142.8), (4, 99.5, 100.1)]
    assert correction_note(changes, after) == "Stat corrections: Jesse 142.56 to 142.80, Dana 99.50 to 100.10."
    assert score_changes(before, before) == []


def playoff_bracket_rows():
    """Sleeper's winners_bracket shape for four teams: two semifinals played, final and third-place game next."""
    from commish.sleeper.models import BracketMatch

    return [BracketMatch(r=1, m=1, t1=1, t2=2, w=1, l=2), BracketMatch(r=1, m=2, t1=3, t2=4, w=3, l=4),
            BracketMatch(r=2, m=3, p=1, t1_from={"w": 1}, t2_from={"w": 2}),
            BracketMatch(r=2, m=4, p=3, t1_from={"l": 1}, t2_from={"l": 2})]


def playoff_league():
    return make_league(total_rosters=4, settings={"playoff_teams": 4, "playoff_week_start": 1, "num_teams": 4})


def test_playoff_weeks_carry_the_bracket_with_labels_from_the_league_settings():
    """Q33: coverage follows each league's playoff_week_start and playoff_teams; the labels are computed."""
    league, users, rosters, matchups, players = four_team_week_one()
    facts = compute_week_facts(playoff_league(), users, rosters, matchups, [], players, [], [], week=1, next_week=2,
                               state=make_state(), winners_bracket=playoff_bracket_rows(), losers_bracket=[])
    po = facts.playoffs
    assert po is not None and (po.round, po.total_rounds, po.week_start, po.teams) == (1, 2, 1, 4)
    assert [(g.label, g.roster_a, g.roster_b, g.winner_roster_id, g.matchup_id) for g in po.this_week] == [
        ("Semifinal", 1, 2, 1, 1), ("Semifinal", 3, 4, 3, 2)]
    assert [(g.label, g.roster_a, g.roster_b, g.place) for g in po.next_week] == [("Championship", 1, 3, 1), ("Third place", 2, 4, 3)]
    assert po.champion_roster_id is None
    assert facts.playoff_note == "Playoffs, round 1 of 2. 4 teams in the title bracket."
    assert all(r.playoff_status is None for r in facts.standings), "clinch maths mean nothing once the bracket is set"


def test_regular_season_weeks_carry_no_bracket_whatever_the_endpoint_returns():
    league, users, rosters, matchups, players = four_team_week_one()
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state(),
                               winners_bracket=playoff_bracket_rows(), losers_bracket=[])
    assert facts.playoffs is None and facts.standings[0].playoff_status == "in"


def test_consolation_games_get_ink_and_the_champion_is_named_after_the_final():
    """Q33: "both winners and consolation"; the toilet bowl is covered, never confused with the title."""
    from commish.sleeper.models import BracketMatch

    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 1, "num_teams": 4})
    winners = [BracketMatch(r=1, m=1, p=1, t1=1, t2=2, w=1, l=2)]
    losers = [BracketMatch(r=1, m=1, p=1, t1=3, t2=4, w=3, l=4)]
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state(),
                               winners_bracket=winners, losers_bracket=losers)
    po = facts.playoffs
    assert [(g.bracket, g.label, g.winner_roster_id, g.matchup_id) for g in po.this_week] == [
        ("winners", "Championship", 1, 1), ("losers", "Consolation final", 3, 2)]
    assert po.champion_roster_id == 1 and po.next_week == []
    assert po.consolation_winner_roster_id == 3
    assert facts.playoff_note == ("Playoffs, round 1 of 1. 2 teams in the title bracket, 2 in the consolation bracket. "
                                  "Champion: Jesse. Consolation winner: Norman.")


def test_bracket_rounds_map_to_weeks_by_playoff_type():
    """Sleeper playoff_type: 0 one week per round, 1 two-week championship, 2 two weeks per round."""
    from commish.stats.playoffs import round_weeks

    assert round_weeks(week_start=15, total_rounds=3, playoff_type=0) == {1: [15], 2: [16], 3: [17]}
    assert round_weeks(week_start=15, total_rounds=3, playoff_type=1) == {1: [15], 2: [16], 3: [17, 18]}
    assert round_weeks(week_start=14, total_rounds=2, playoff_type=2) == {1: [14, 15], 2: [16, 17]}


def test_a_league_without_playoffs_has_no_bracket_and_no_clinch_maths():
    """Some leagues play the standings straight through; Sleeper then reports no playoff spots."""
    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 0, "playoff_week_start": None, "num_teams": 4})
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state(),
                               winners_bracket=playoff_bracket_rows(), losers_bracket=[])
    assert facts.playoffs is None and all(r.playoff_status is None for r in facts.standings)
    assert facts.playoff_note == "This league has no playoff bracket; the standings decide everything."
    assert facts.weeks_left_in_regular_season == 16  # the season runs through week 17
    assert facts.last_place is not None and facts.last_place.final is False


def finale_facts():
    """Week 1 is the regular season; week 2 the semifinals (the week-1 scores again: Jesse 142.56-98.10 over Jason,
    Norman 101.0-99.5 over Dana); week 3 the final: Jesse beat Norman 120.5-110.0, and Jason took third over Dana.
    (Playoffs used to start in week 1 here, a league with no regular season and so no last place.)"""
    from commish.sleeper.models import BracketMatch

    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = list(matchups[1])
    matchups[3] = [make_matchup(1, 1, ["qb1"], {"qb1": 120.5}), make_matchup(3, 1, ["qb3"], {"qb3": 110.0}),
                   make_matchup(2, 2, ["qb2"], {"qb2": 90.0}), make_matchup(4, 2, ["qb4"], {"qb4": 80.0})]
    matchups[4] = [make_matchup(1, 1, ["qb1"], {}), make_matchup(2, 1, ["qb2"], {}), make_matchup(3, 2, ["qb3"], {}),
                   make_matchup(4, 2, ["qb4"], {})]
    winners = [BracketMatch(r=1, m=1, t1=1, t2=2, w=1, l=2), BracketMatch(r=1, m=2, t1=3, t2=4, w=3, l=4),
               BracketMatch(r=2, m=3, p=1, t1_from={"w": 1}, t2_from={"w": 2}, w=1, l=3),
               BracketMatch(r=2, m=4, p=3, t1_from={"l": 1}, t2_from={"l": 2}, w=2, l=4)]
    league = make_league(total_rosters=4, settings={"playoff_teams": 4, "playoff_week_start": 2, "num_teams": 4})
    return compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=3, next_week=4,
                              state=make_state(week=4), winners_bracket=winners, losers_bracket=[])


def test_the_final_names_the_champion_with_the_run_that_won_it():
    """A proper league-winner announcement: champion, every playoff game they won, all computed."""
    facts = finale_facts()
    po = facts.playoffs
    assert po.champion_roster_id == 1 and po.round == 2 and po.next_week == []
    assert po.champion_run == ["Semifinal (week 2): Jesse 142.56, Jason 98.10", "Championship (week 3): Jesse 120.50, Norman 110.00"]
    assert po.consolation_winner_roster_id is None
    assert facts.playoff_note == "Playoffs, round 2 of 2. 4 teams in the title bracket. Champion: Jesse."
    assert facts.last_place.final is True, "the regular season is over, so last place is settled"


def two_week_final(week: int, *, stamped: bool):
    """playoff_type 1: round 1 is week 1, the championship spans weeks 2 and 3."""
    from commish.sleeper.models import BracketMatch

    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 4, "playoff_week_start": 1, "num_teams": 4,
                                                    "playoff_type": 1})
    winners = [BracketMatch(r=1, m=1, t1=1, t2=2, w=1, l=2), BracketMatch(r=1, m=2, t1=3, t2=4, w=3, l=4),
               BracketMatch(r=2, m=3, p=1, t1=1, t2=3, w=3 if stamped else None, l=1 if stamped else None)]
    # Jesse leads the first leg by 10.5; Norman takes the second by 40.
    matchups[2] = [make_matchup(1, 1, ["qb1"], {"qb1": 120.5}), make_matchup(3, 1, ["qb3"], {"qb3": 110.0}),
                   make_matchup(2, 2, ["qb2"], {"qb2": 90.0}), make_matchup(4, 2, ["qb4"], {"qb4": 80.0})]
    matchups[3] = [make_matchup(1, 1, ["qb1"], {"qb1": 80.0}), make_matchup(3, 1, ["qb3"], {"qb3": 120.0}),
                   make_matchup(2, 2, ["qb2"], {"qb2": 70.0}), make_matchup(4, 2, ["qb4"], {"qb4": 75.0})]
    return compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=week,
                              next_week=week + 1 if week < 3 else None, state=make_state(week=week + 1),
                              winners_bracket=winners, losers_bracket=[])


def test_the_first_leg_of_a_two_week_final_crowns_nobody():
    """playoff_type 1 gives a two-week championship. Taking the winner from the first week publishes a champion
    who may lose the tie on aggregate, which is exactly the false data this project exists to prevent."""
    facts = two_week_final(2, stamped=False)
    po = facts.playoffs
    final = next(g for g in po.games if g.label == "Championship")
    assert final.weeks == [2, 3], "the final spans both weeks"
    assert final.winner_roster_id is None, "week 2 is half the final, not the result"
    assert po.champion_roster_id is None and po.champion_run == []


def test_the_two_week_final_is_settled_when_sleeper_stamps_the_bracket():
    """Aggregate: Jesse 120.50 + 80.00 = 200.50, Norman 110.00 + 120.00 = 230.00, so Norman wins."""
    facts = two_week_final(3, stamped=True)
    po = facts.playoffs
    assert po.champion_roster_id == 3
    assert po.champion_run == ["Semifinal (week 1): Norman 101.00, Dana 99.50",
                               "Championship (weeks 2-3): Norman 230.00, Jesse 200.50"]


def test_last_place_never_reports_a_negative_points_gap():
    """Standings order by wins first, so the team directly above can have fewer points than last place.
    "sits last, -30.00 points behind" is nonsense, and a model could turn it into a false "30 points behind"."""
    from commish.render.markdown import last_place_line

    league, users, rosters, _, players = four_team_week_one()
    # week 1: Jesse 110 beat Jason 100, Dana 10 beat Norman 5; week 2: Norman 60 beat Jesse 50, Dana 30 beat Jason 20
    # -> Dana 2-0 40, Jesse 1-1 160, Norman 1-1 65, Jason 0-2 120: last place has 55 more points than the team above.
    weeks = {1: [make_matchup(1, 1, [], {}, custom_points=110.0), make_matchup(2, 1, [], {}, custom_points=100.0),
                 make_matchup(3, 2, [], {}, custom_points=5.0), make_matchup(4, 2, [], {}, custom_points=10.0)],
             2: [make_matchup(1, 1, [], {}, custom_points=50.0), make_matchup(3, 1, [], {}, custom_points=60.0),
                 make_matchup(2, 2, [], {}, custom_points=20.0), make_matchup(4, 2, [], {}, custom_points=30.0)]}
    facts = compute_week_facts(league, users, rosters, weeks, [], players, [], [], week=2, next_week=None, state=make_state(week=3))
    lp = facts.last_place
    assert (lp.roster_id, lp.next_roster_id, lp.games_behind_next) == (2, 3, 1)
    assert lp.points_behind_next is None, "Jason has more points than Norman; there is no points gap to report"
    assert last_place_line(facts) == "**Last place watch:** Jason (0-2) sits last, 1 game behind Norman."


def test_last_place_is_only_called_final_once_the_whole_season_is_decided():
    """A league with a bracket keeps playing after the regular season, so "finished last" on the last
    regular-season week claimed a settled result a few weeks early. It is final once the champion is known."""
    league, users, rosters, matchups, players = four_team_week_one()
    playoff_league_14 = make_league(total_rosters=4, settings={"playoff_teams": 2, "playoff_week_start": 2, "num_teams": 4})
    end_of_regular_season = compute_week_facts(playoff_league_14, users, rosters, matchups, [], players, [], [], week=1,
                                               next_week=2, state=make_state())
    assert end_of_regular_season.last_place.final is False
    assert finale_facts().last_place.final is True


def test_a_four_round_two_week_bracket_labels_every_game_and_describes_undecided_slots():
    """Q33: labels and weeks come from the league's own settings. A 4-round bracket with two weeks per round
    (playoff_type 2) starting in week 15: Round 1 in weeks 15-16, Quarterfinal 17-18, Semifinal 19-20, the
    Championship 21-22. A slot fed by an unplayed game names that game and, once known, who is in it; a slot
    fed by a game Sleeper has not listed says nothing rather than guess."""
    from commish.sleeper.models import BracketMatch

    league, users, rosters, matchups, players = four_team_week_one()
    league = make_league(total_rosters=4, settings={"playoff_teams": 4, "playoff_week_start": 15, "num_teams": 4,
                                                    "playoff_type": 2})
    winners = [BracketMatch(r=1, m=1, t1=1, t2=2), BracketMatch(r=1, m=2, t1=3, t2=4),
               BracketMatch(r=2, m=5, t1_from={"w": 1}, t2_from={"w": 2}),
               BracketMatch(r=3, m=7, t1_from={"w": 5}, t2_from={"l": 2}),
               BracketMatch(r=4, m=8, p=1, t1_from={"w": 7}, t2_from={"w": 99}),
               BracketMatch(r=4, m=9, p=5, t1=3, t2=4)]
    losers = [BracketMatch(r=1, m=1, t1=3, t2=4), BracketMatch(r=2, m=2, p=3, t1=3, t2=4),
              BracketMatch(r=2, m=3, p=1, t1=1, t2=2), BracketMatch(r=2, m=4, t1=1, t2=3)]
    facts = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=15, next_week=16,
                               state=make_state(week=16), winners_bracket=winners, losers_bracket=losers)

    po = facts.playoffs
    assert (po.week_start, po.round, po.total_rounds) == (15, 1, 4)
    assert [(g.bracket, g.match, g.label, g.weeks, g.roster_a, g.roster_b, g.source_a, g.source_b) for g in po.games] == [
        ("winners", 1, "Round 1", [15, 16], 1, 2, None, None),
        ("winners", 2, "Round 1", [15, 16], 3, 4, None, None),
        ("winners", 5, "Quarterfinal", [17, 18], None, None,
         "winner of the Round 1 (Jesse vs Jason)", "winner of the Round 1 (Norman vs Dana)"),
        ("winners", 7, "Semifinal", [19, 20], None, None, "winner of the Quarterfinal", "loser of the Round 1 (Norman vs Dana)"),
        ("winners", 8, "Championship", [21, 22], None, None, "winner of the Semifinal", None),
        ("winners", 9, "5th place", [21, 22], 3, 4, None, None),
        ("losers", 1, "Consolation round 1", [15, 16], 3, 4, None, None),
        ("losers", 2, "Consolation 3rd place", [17, 18], 3, 4, None, None),
        ("losers", 3, "Consolation final", [17, 18], 1, 2, None, None),
        ("losers", 4, "Consolation final", [17, 18], 1, 3, None, None),
    ]
    assert [g.match for g in po.this_week] == [1, 2, 1]


def test_a_team_well_behind_but_not_eliminated_is_chasing_not_out():
    """B3, decided 2026-11-24: "out" in the status column read as eliminated, next to a note saying nobody was.
    After week 7 of 14 with two playoff spots: 6-1 and 5-2 hold them; 2-5 and 1-6 are more than a win back
    (so not the bubble) but can still reach 5 wins (so not eliminated)."""
    from commish.render.markdown import standings_table

    league, users, rosters, _, players = four_team_week_one()
    weeks = season_with_records({1: 6, 3: 5, 4: 2, 2: 1}, weeks=7)
    facts = compute_week_facts(league, users, rosters, weeks, [], players, [], [], week=7, next_week=None, state=make_state(week=8))

    assert [(r.roster_id, r.record.text, r.playoff_status) for r in facts.standings] == [
        (1, "6-1", "in"), (3, "5-2", "in"), (4, "2-5", "chasing"), (2, "1-6", "chasing")]
    assert "chasing" in standings_table(facts.standings, facts) and " out" not in standings_table(facts.standings, facts)


# --- Playoff race (asked for 2026-11-25): every way the remaining games can go, counted exactly ---

def _rows(wins: dict[int, int], played: int) -> list:
    from commish.stats.models import Record, StandingRow

    order = sorted(wins, key=lambda r: (-wins[r], r))
    return [StandingRow(rank=i + 1, roster_id=r, record=Record(wins=wins[r], losses=played - wins[r]), points_for=100.0 - r,
                        points_against=0.0, streak="-") for i, r in enumerate(order)]


def _outcomes(row) -> list[tuple[int, int, int, int, int]]:
    return [(o.wins, o.endings, o.made_it, o.on_points, o.missed) for o in row.outcomes]


def test_the_race_counts_every_ending_and_sorts_teams_by_what_can_still_happen():
    """Two spots, one week left, games 1 v 4 and 2 v 3, wins 1:3 2:2 3:2 4:1. Four endings, by hand:
    1 makes it however it goes (4 wins, or 3 tied with one other for two spots): clinched.
    2 at 1-0 has 3 wins, nobody above it but possibly 1, so it is in both times; at 0-1 its opponent 3 reaches 3
    and 1 has at least 3, two teams above: out both times. 3 is the mirror image. 4 at 1-0 has 2 wins with 1 and
    the 2 v 3 winner on 3 above it: out; at 0-1, out: eliminated."""
    from commish.stats.race import playoff_race

    race = playoff_race(_rows({1: 3, 2: 2, 3: 2, 4: 1}, 4), [(1, 4), (2, 3)], spots=2, weeks_left=1)

    assert (race.games_left, race.endings, race.spots, race.teams) == (2, 4, 2, 4)
    assert race.clinched == [1] and race.eliminated == [4] and race.tiebreak_only == []
    rows = {r.roster_id: r for r in race.rows}
    assert list(rows) == [2, 3] and rows[2].record == "2-2"
    assert _outcomes(rows[2]) == [(1, 2, 2, 0, 0), (0, 2, 0, 0, 2)]
    assert _outcomes(rows[3]) == [(1, 2, 2, 0, 0), (0, 2, 0, 0, 2)]


def test_a_tie_on_wins_for_the_last_spot_is_on_points_not_in_or_out():
    """Two spots, one week left, games 1 v 3 and 2 v 4, wins 1:2 2:2 3:1 4:1. By hand:
    1 and 4 win: 1 on 3 alone, 2 and 4 level on 2 for the second spot. 3 and 4 win: all four level on 2.
    So 1 is in at 1-0 and on points at 0-1, never out: only a points tiebreak can stop it. Same for 2.
    3 at 1-0 is on points both times (level with 1, or with everyone); at 0-1 it is out both times."""
    from commish.stats.race import playoff_race

    race = playoff_race(_rows({1: 2, 2: 2, 3: 1, 4: 1}, 3), [(1, 3), (2, 4)], spots=2, weeks_left=1)

    assert race.clinched == [] and race.eliminated == [] and race.tiebreak_only == [1, 2]
    rows = {r.roster_id: r for r in race.rows}
    assert list(rows) == [3, 4]
    assert _outcomes(rows[3]) == [(1, 2, 0, 2, 0), (0, 2, 0, 0, 2)]


def test_the_race_sets_the_status_column_so_the_issue_never_contradicts_itself():
    """The cautious status maths would call team 1 "in" (3 wins is not more than 2 + 1 for the first team out);
    counting every ending shows it has clinched, and that 4 is eliminated."""
    from commish.stats.race import playoff_race, with_race_statuses
    from commish.stats.rankings import playoff_statuses

    table = playoff_statuses(_rows({1: 3, 2: 2, 3: 2, 4: 1}, 4), 2, 1)
    assert [r.playoff_status for r in table] == ["in", "in", "bubble", "bubble"]
    race = playoff_race(table, [(1, 4), (2, 3)], spots=2, weeks_left=1)
    assert [r.playoff_status for r in with_race_statuses(table, race)] == ["clinched", "in", "bubble", "eliminated"]


def test_the_weekly_facts_carry_the_race_only_in_the_last_three_weeks():
    """The four-team league with its regular season ending in week 2: after week 1, Jesse v Norman and Jason v Dana
    are all that is left. Jesse and Norman (1-0) can only be caught on points; Jason and Dana (0-1) are still alive."""
    league, users, rosters, matchups, players = four_team_week_one()
    week2 = {1: [make_matchup(1, 1, [], {}), make_matchup(3, 1, [], {}), make_matchup(2, 2, [], {}), make_matchup(4, 2, [], {})]}
    short = league.model_copy(update={"settings": league.settings.model_copy(update={"playoff_week_start": 3})})

    facts = compute_week_facts(short, users, rosters, {**matchups, 2: week2[1]}, [], players, [], [], week=1, next_week=2,
                               state=make_state())
    race = facts.playoff_race
    assert race is not None and (race.weeks_left, race.games_left, race.endings) == (1, 2, 4)
    assert race.tiebreak_only == [1, 3]
    assert [r.roster_id for r in race.rows] == [4, 2], "standings order: 99.50 points put Dana above Jason's 98.10"
    dana = next(r for r in race.rows if r.roster_id == 4)
    assert _outcomes(dana) == [(1, 2, 0, 2, 0), (0, 2, 0, 0, 2)]  # beat Jason: level on 1 win; lose: 0 wins, out

    long = compute_week_facts(league, users, rosters, {**matchups, 2: week2[1]}, [], players, [], [], week=1, next_week=2,
                              state=make_state())
    assert long.playoff_race is None, "13 weeks left: too many endings to mean anything"


def test_basketball_weeks_leave_out_the_bench_maths_and_say_points_not_ppr():
    """B6 tier 1: Sleeper shows one weekly set of starters for an NBA league whose lineups can change daily, so a
    benched player's points cannot be called points left on the bench. Those numbers, and the two awards built on
    them, are left out rather than guessed. Scores, standings, records and all-play are the same as in football."""
    league, users, rosters, matchups, players = four_team_week_one()
    hoops = league.model_copy(update={"sport": "nba", "scoring_settings": {"pts": 1.0, "reb": 1.2, "ast": 1.5}})

    facts = compute_week_facts(hoops, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    assert facts.scoring_label == "Points"
    teams = [t for m in facts.matchups for t in (m.a, m.b)]
    assert all(t.bench_points is None and t.optimal_points is None and t.points_left_on_bench is None
               and t.best_bench_player is None for t in teams)
    keys = {a.key for a in facts.awards}
    assert "bench_blunder" not in keys and "most_forgotten" not in keys
    assert {"top_scorer", "closest_game", "biggest_blowout"} <= keys
    assert facts.matchups[0].score_line == "142.56-98.10"


def test_basketball_day_to_day_and_game_time_designations_are_reported():
    """Sleeper's NBA statuses on 2026-11-25: Out 73, DTD 35, GTD 13, IR 4. The football-only list dropped every
    day-to-day and game-time-decision starter from the report without a word."""
    league, users, rosters, matchups, players = four_team_week_one()
    hoops = league.model_copy(update={"sport": "nba"})
    players["wr2"] = make_player("wr2", "Ja Morant", "PG", "MEM", injury_status="DTD", injury_body_part="Hamstring")
    players["qb3"] = make_player("qb3", "Jalen Duren", "C", "DET", injury_status="GTD")

    facts = compute_week_facts(hoops, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())

    assert [(i.roster_id, i.player.name, i.status) for i in facts.injuries] == [(1, "Ja Morant", "DTD"), (3, "Jalen Duren", "GTD")]
