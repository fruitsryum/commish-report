"""Playoff brackets, both sides, from Sleeper's bracket rows. Labels and the round-to-week mapping come from
the league's own settings, so a league whose playoffs run weeks 14 to 17 reads as well as one starting in 15."""

from __future__ import annotations

import math

from commish.sleeper.models import BracketMatch, League, Matchup
from commish.stats.models import BracketGame, MatchupFact, PlayoffFacts, fmt_points

Bracket = str  # "winners" | "losers"


def round_weeks(*, week_start: int, total_rounds: int, playoff_type: int | None) -> dict[int, list[int]]:
    """Sleeper playoff_type: 0 one week per round, 1 two-week championship, 2 two weeks per round."""
    weeks: dict[int, list[int]] = {}
    week = week_start
    for r in range(1, total_rounds + 1):
        span = 2 if playoff_type == 2 or (playoff_type == 1 and r == total_rounds) else 1
        weeks[r] = [week + i for i in range(span)]
        week += span
    return weeks


def final_week(league: League) -> int:
    """The last week the league plays: its final, from its own playoff settings (one round per halving of the field,
    so six teams from week 15 play three rounds and finish in week 17), or the last regular-season week."""
    if not league.has_playoffs or league.playoff_spots < 2:
        return league.regular_season_end
    rounds = math.ceil(math.log2(league.playoff_spots))
    weeks = round_weeks(week_start=league.regular_season_end + 1, total_rounds=rounds, playoff_type=league.settings.playoff_type)
    return max(weeks[rounds])


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _label(bracket: Bracket, row: BracketMatch, total_rounds: int) -> str:
    if bracket == "winners":
        if row.p == 1:
            return "Championship"
        if row.p == 3:
            return "Third place"
        if row.p:
            return f"{_ordinal(row.p)} place"
        if row.r == total_rounds:
            return "Championship"
        if row.r == total_rounds - 1:
            return "Semifinal"
        if row.r == total_rounds - 2:
            return "Quarterfinal"
        return f"Round {row.r}"
    if row.p == 1 or row.r == total_rounds and not row.p:
        return "Consolation final"
    if row.p:
        return f"Consolation {_ordinal(row.p)} place"
    return f"Consolation round {row.r}"


def _resolve(ref: dict[str, int] | None, rows: dict[int, BracketMatch], labels: dict[int, str],
             names: dict[int, str]) -> tuple[int | None, str | None]:
    """A slot fed by an earlier game: the roster once that game has a result, else a description of it."""
    if not ref:
        return None, None
    key, match = next(iter(ref.items()))
    source = rows.get(match)
    if source is None:
        return None, None
    roster = source.w if key == "w" else source.l
    if roster is not None:
        return roster, None
    who = "winner" if key == "w" else "loser"
    label = labels.get(match, f"match {match}")
    if source.t1 is not None and source.t2 is not None:
        return None, f"{who} of the {label} ({names.get(source.t1, f'Roster {source.t1}')} vs {names.get(source.t2, f'Roster {source.t2}')})"
    return None, f"{who} of the {label}"


def bracket_games(bracket: Bracket, rows: list[BracketMatch], *, league: League, names: dict[int, str],
                  weeks: dict[int, list[int]] | None = None) -> list[BracketGame]:
    if not rows:
        return []
    total_rounds = max(r.r for r in rows)
    if weeks is None:
        weeks = round_weeks(week_start=league.settings.playoff_week_start, total_rounds=total_rounds,
                            playoff_type=league.settings.playoff_type)
    by_match = {r.m: r for r in rows}
    labels = {r.m: _label(bracket, r, total_rounds) for r in rows}
    games: list[BracketGame] = []
    for row in sorted(rows, key=lambda r: (r.r, r.m)):
        a, source_a = (row.t1, None) if row.t1 is not None else _resolve(row.t1_from, by_match, labels, names)
        b, source_b = (row.t2, None) if row.t2 is not None else _resolve(row.t2_from, by_match, labels, names)
        games.append(BracketGame(
            bracket=bracket, round=row.r, match=row.m, label=labels[row.m], weeks=weeks.get(row.r, []),
            roster_a=a, roster_b=b, source_a=source_a, source_b=source_b,
            winner_roster_id=row.w, loser_roster_id=row.l, place=row.p,
        ))
    return games


def _attach_matchups(games: list[BracketGame], matchups: list[MatchupFact], week: int) -> list[BracketGame]:
    """Link each game played this week to the recapped matchup with the same two rosters, and take the
    winner from the matchup when Sleeper has not stamped the bracket row yet."""
    by_pair = {frozenset((m.a.roster_id, m.b.roster_id)): m for m in matchups}
    linked: list[BracketGame] = []
    for g in games:
        if week in g.weeks and g.roster_a is not None and g.roster_b is not None:
            m = by_pair.get(frozenset((g.roster_a, g.roster_b)))
            if m is not None:
                update = {"matchup_id": m.matchup_id}
                # Only a single-week round is settled by the week being recapped. A two-week round
                # (playoff_type 1 or 2) is decided on aggregate, which only Sleeper's stamped bracket
                # row can tell us: taking the first leg's winner would crown the wrong manager.
                if g.winner_roster_id is None and not m.is_tie and len(g.weeks) == 1:
                    update.update(winner_roster_id=m.winner_roster_id, loser_roster_id=m.loser_roster_id)
                g = g.model_copy(update=update)
        linked.append(g)
    return linked


def _run_line(game: BracketGame, roster: int, matchups_by_week: dict[int, list[Matchup]], names: dict[int, str]) -> str | None:
    """One line for a playoff game the roster won, with both totals from that week's matchup rows (summed over a
    two-week round). None when the rows are not there, rather than a line with a guessed score."""
    opponent = game.roster_b if game.roster_a == roster else game.roster_a
    if opponent is None or not game.weeks:
        return None
    mine = theirs = 0.0
    for week in game.weeks:
        rows = {m.roster_id: m for m in matchups_by_week.get(week, [])}
        if roster not in rows or opponent not in rows:
            return None
        mine += rows[roster].effective_points
        theirs += rows[opponent].effective_points
    when = f"week {game.weeks[0]}" if len(game.weeks) == 1 else f"weeks {game.weeks[0]}-{game.weeks[-1]}"
    return f"{game.label} ({when}): {names.get(roster, f'Roster {roster}')} {fmt_points(mine)}, {names.get(opponent, f'Roster {opponent}')} {fmt_points(theirs)}"


def playoff_facts(league: League, winners: list[BracketMatch], losers: list[BracketMatch], matchups: list[MatchupFact],
                  *, week: int, next_week: int | None, names: dict[int, str],
                  matchups_by_week: dict[int, list[Matchup]] | None = None) -> PlayoffFacts | None:
    """None for a league without playoffs, outside the playoffs, or before Sleeper has generated the bracket."""
    if not league.has_playoffs or not winners:
        return None
    start = league.regular_season_end + 1
    if week < start:
        return None
    total_rounds = max(r.r for r in winners)
    weeks = round_weeks(week_start=start, total_rounds=total_rounds, playoff_type=league.settings.playoff_type)
    current = next((r for r, ws in weeks.items() if week in ws), None)
    if current is None:
        return None
    games = (bracket_games("winners", winners, league=league, names=names, weeks=weeks)
             + bracket_games("losers", losers, league=league, names=names, weeks=weeks))
    games = _attach_matchups(games, matchups, week)
    champion = next((g.winner_roster_id for g in games if g.bracket == "winners" and g.place == 1 and g.winner_roster_id), None)
    third = next((g.winner_roster_id for g in games if g.bracket == "winners" and g.place == 3 and g.winner_roster_id), None)
    consolation = next((g.winner_roster_id for g in games if g.bracket == "losers" and g.place == 1 and g.winner_roster_id), None)
    run: list[str] = []
    if champion is not None:
        for g in sorted((g for g in games if g.bracket == "winners" and g.winner_roster_id == champion), key=lambda g: g.round):
            line = _run_line(g, champion, matchups_by_week or {}, names)
            if line:
                run.append(line)
    teams = min(league.playoff_spots, league.total_rosters)
    return PlayoffFacts(
        week_start=start, teams=teams, consolation_teams=league.total_rosters - teams if losers else 0,
        round=current, total_rounds=total_rounds, games=games,
        this_week=[g for g in games if week in g.weeks],
        next_week=[g for g in games if next_week is not None and next_week in g.weeks],
        champion_roster_id=champion, champion_run=run, third_place_roster_id=third, consolation_winner_roster_id=consolation,
    )


def playoff_bracket_note(po: PlayoffFacts, names: dict[int, str]) -> str:
    parts = [f"Playoffs, round {po.round} of {po.total_rounds}.",
             f"{po.teams} teams in the title bracket" + (f", {po.consolation_teams} in the consolation bracket." if po.consolation_teams else ".")]
    if po.champion_roster_id is not None:
        parts.append(f"Champion: {names.get(po.champion_roster_id, f'Roster {po.champion_roster_id}')}.")
    if po.consolation_winner_roster_id is not None:
        parts.append(f"Consolation winner: {names.get(po.consolation_winner_roster_id, f'Roster {po.consolation_winner_roster_id}')}.")
    return " ".join(parts)
