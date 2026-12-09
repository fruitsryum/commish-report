"""Builders for synthetic Sleeper payloads. Expected values in tests are hand-computed literals, never
recomputed from these builders."""

from __future__ import annotations

from commish.sleeper.models import League, LeagueUser, Matchup, NflState, Player, Roster, StatEntry, Transaction


def make_league(**overrides) -> League:
    data = {
        "league_id": "L1",
        "name": "Test League",
        "season": "2026",
        "season_type": "regular",
        "status": "in_season",
        "total_rosters": 2,
        "settings": {"playoff_teams": 2, "playoff_week_start": 15, "league_average_match": 0, "num_teams": 2},
        "scoring_settings": {"rec": 1.0, "pass_yd": 0.04, "pass_td": 4, "rush_yd": 0.1, "rush_td": 6, "rec_yd": 0.1, "rec_td": 6},
        "roster_positions": ["QB", "RB", "WR", "FLEX", "BN"],
    }
    data.update(overrides)
    return League.model_validate(data)


def make_user(user_id: str, display_name: str, team_name: str | None = None, is_owner: bool = False) -> LeagueUser:
    metadata = {"team_name": team_name} if team_name else {}
    return LeagueUser(user_id=user_id, display_name=display_name, is_owner=is_owner, metadata=metadata)


def make_roster(roster_id: int, owner_id: str, players: list[str], starters: list[str], *, wins=0, losses=0, ties=0,
                fpts=0, fpts_decimal=0, fpts_against=0, fpts_against_decimal=0, **settings) -> Roster:
    return Roster(
        roster_id=roster_id, owner_id=owner_id, league_id="L1", players=players, starters=starters,
        settings={"wins": wins, "losses": losses, "ties": ties, "fpts": fpts, "fpts_decimal": fpts_decimal,
                  "fpts_against": fpts_against, "fpts_against_decimal": fpts_against_decimal, **settings},
    )


def make_matchup(roster_id: int, matchup_id: int | None, starters: list[str], players_points: dict[str, float],
                 custom_points: float | None = None) -> Matchup:
    players = list(players_points)
    starters_points = [players_points.get(s, 0.0) for s in starters]
    return Matchup(roster_id=roster_id, matchup_id=matchup_id, points=round(sum(starters_points), 2),
                   custom_points=custom_points, starters=starters, players=players,
                   starters_points=starters_points, players_points=players_points)


def make_player(player_id: str, name: str, position: str, team: str | None = "KC", **extra) -> Player:
    first, _, last = name.partition(" ")
    return Player(player_id=player_id, first_name=first, last_name=last or None, full_name=name, position=position,
                  fantasy_positions=[position], team=team, **extra)


def make_stat(player_id: str, week: int, stats: dict[str, float], team: str = "KC", opponent: str = "LV",
              bye: bool = False) -> StatEntry:
    """A projection or stat row. A bye row is what Sleeper really returns for a player whose team is
    idle: a stub with a null game_id and a single sentinel stat, not an absent row."""
    if bye:
        return StatEntry(player_id=player_id, week=week, season="2026", season_type="regular", team=team,
                         opponent=None, game_id=None, stats={"adp_dd_ppr": 1000.0})
    return StatEntry(player_id=player_id, week=week, season="2026", season_type="regular", team=team,
                     opponent=opponent, game_id=f"2026{week:02d}{team}", stats=stats)


def make_transaction(transaction_id: str, kind: str, roster_ids: list[int], adds: dict[str, int] | None = None,
                     drops: dict[str, int] | None = None, status: str = "complete", **extra) -> Transaction:
    return Transaction(transaction_id=transaction_id, type=kind, status=status, roster_ids=roster_ids,
                       adds=adds, drops=drops, created=1_700_000_000_000, leg=1, **extra)


def make_state(week: int = 2, season: str = "2026") -> NflState:
    return NflState(week=week, leg=week, season=season, season_type="regular", season_start_date="2026-09-09")


import pytest  # noqa: E402


@pytest.fixture
def facts():
    """Four-team week one with Puka Nacua Out and next week's matchups scheduled (shared across seams)."""
    from commish.stats.facts import compute_week_facts
    from tests.test_facts_week import four_team_week_one

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out", injury_body_part="Knee")
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    return compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=1, next_week=2, state=make_state())
