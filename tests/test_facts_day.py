"""Seam: commish.stats.facts.compute_day_facts (pure). Expected values are hand-computed."""

from commish.stats.facts import compute_day_facts
from tests.conftest import make_matchup, make_player, make_transaction
from tests.test_facts_week import four_team_week_one


def with_designations(players):
    players = dict(players)
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out", injury_body_part="Knee", practice_participation="DNP")
    players["qb3"] = make_player("qb3", "Jalen Hurts", "QB", "PHI", injury_status="Questionable", practice_participation="Limited")
    players["bn1"] = make_player("bn1", "Rico Dowdle", "RB", "CAR", injury_status="Doubtful")
    players["fa1"] = make_player("fa1", "Tank Bigsby", "RB", "JAX")
    return players


def test_injury_changes_lineup_alerts_and_trending():
    league, users, rosters, matchups, players = four_team_week_one()
    players = with_designations(players)
    previous = {"wr2": None, "qb3": "Questionable", "rb1": "Out"}  # rb1 was Out last time and is healthy now
    day = compute_day_facts(league, users, rosters, players, week=2, edition="fri",
                            transactions=[make_transaction("t1", "free_agent", [2], adds={"fa1": 2})],
                            trending=[{"player_id": "fa1", "count": 120}, {"player_id": "bn2", "count": 50}],
                            previous_injury_statuses=previous, names={"u1": "Jesse", "u2": "Jason"})

    changes = [(c.roster_id, c.player.name, c.old_status, c.new_status, c.is_starter) for c in day.injury_changes]
    assert changes == [(1, "Bijan Robinson", "Out", None, True), (1, "Puka Nacua", None, "Out", True), (1, "Rico Dowdle", None, "Doubtful", False)]
    assert [(a.roster_id, a.player.name, a.status) for a in day.lineup_alerts] == [(1, "Puka Nacua", "Out"), (3, "Jalen Hurts", "Questionable")]
    assert [t.summary for t in day.transactions] == ["Jason added Tank Bigsby (RB, JAX)"]
    assert [(t.player_name, t.add_count, t.rostered_by) for t in day.trending] == [("Tank Bigsby", 120, None), ("Zack Moss", 50, 2)]
    assert day.open_matchups == [] and not day.is_quiet
    assert day.edition == "fri" and day.week == 2 and day.managers[0].name == "Jesse"


def test_monday_open_matchups_list_starters_still_to_play():
    league, users, rosters, matchups, players = four_team_week_one()
    current = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.06}),
               make_matchup(2, 1, ["qb2", "rb2", "wr3", "wr4"], {"qb2": 25.1, "rb2": 30.0, "wr3": 23.0, "wr4": 20.0}),
               make_matchup(3, 2, ["qb3", "rb3", "wr5", "wr6"], {"qb3": 28.0, "rb3": 31.0, "wr5": 22.0, "wr6": 20.0}),
               make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {"qb4": 30.0, "rb4": 25.0, "wr7": 24.5, "wr8": 20.0})]
    day = compute_day_facts(league, users, rosters, players, week=2, edition="mon", transactions=[], trending=[],
                            matchups_by_week={2: current}, previous_injury_statuses={})

    assert len(day.open_matchups) == 1
    om = day.open_matchups[0]
    assert (om.roster_a, om.roster_b, om.points_a, om.points_b) == (1, 2, 70.56, 98.1)
    assert (om.starters_remaining_a, om.starters_remaining_b) == (["Ja'Marr Chase", "Puka Nacua"], [])


def test_quiet_day_when_nothing_changed():
    league, users, rosters, matchups, players = four_team_week_one()
    day = compute_day_facts(league, users, rosters, players, week=2, edition="wed", transactions=[], trending=[],
                            previous_injury_statuses={})
    assert day.is_quiet and day.trending == []


def test_lineup_alerts_carry_the_game_day_so_a_thursday_player_is_flagged_early():
    """Q34: games are not only on Sunday; the alert says which day the designated starter plays."""
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    players = with_designations(players)
    projections = [make_stat("wr2", 2, {"pts_ppr": 11.0}, team="LAR")]
    projections[0] = projections[0].model_copy(update={"date": "2026-09-17"})  # a Thursday
    day = compute_day_facts(league, users, rosters, players, week=2, edition="wed", transactions=[], trending=[],
                            previous_injury_statuses={}, projections=projections)
    nacua = next(a for a in day.lineup_alerts if a.player.name == "Puka Nacua")
    assert nacua.game_day == "Thu"
    hurts = next(a for a in day.lineup_alerts if a.player.name == "Jalen Hurts")
    assert hurts.game_day is None  # no projection row, so no day is claimed


def test_notebook_previews_pair_this_weeks_matchups_with_records_streaks_and_favorites():
    """Q36: each notebook opens with one manager-versus-manager item per matchup; every figure is computed here."""
    from tests.conftest import make_stat

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out")
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    full = [make_stat(pid, 2, {"pts_ppr": pts}) for pid, pts in
            [("qb1", 20.0), ("rb1", 19.0), ("wr1", 21.0), ("qb3", 14.0), ("rb3", 16.0), ("wr5", 9.0), ("wr6", 5.0)]]
    day = compute_day_facts(league, users, rosters, players, week=2, edition="wed", transactions=[], trending=[],
                            matchups_by_week=matchups, projections=full, previous_injury_statuses={"wr2": "Out"})

    assert [(p.roster_a, p.roster_b) for p in day.previews] == [(1, 3), (2, 4)]
    p1, p2 = day.previews
    assert (p1.record_a, p1.record_b, p1.streak_a, p1.streak_b) == ("1-0", "1-0", "W1", "W1")
    assert (p1.projected_a, p1.projected_b, p1.favorite_roster_id, p1.projected_margin) == (60.0, 44.0, 1, 16.0)
    assert [a.player.name for a in p1.key_absences] == ["Puka Nacua"]
    assert (p2.record_a, p2.record_b, p2.streak_a, p2.streak_b) == ("0-1", "0-1", "L1", "L1")
    assert p2.favorite_roster_id is None  # nobody on either side is projected, so no favorite is claimed
    assert day.is_quiet, "previews alone do not make a day worth posting; a quiet day still posts nothing"


def test_the_notebook_names_the_earlier_notebook_its_changes_are_measured_against():
    """Q34: Sunday leads with what changed since Friday, so the fact sheet carries that baseline."""
    league, users, rosters, matchups, players = four_team_week_one()
    day = compute_day_facts(league, users, rosters, players, week=2, edition="sun", transactions=[], trending=[],
                            previous_injury_statuses={}, changes_since="Friday")
    assert day.changes_since == "Friday" and '"changes_since": "Friday"' in day.prompt_json()
