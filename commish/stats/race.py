"""The playoff race: every way the remaining regular-season games can go, counted, not estimated.

Ten teams with three weeks left is 15 games and 32,768 endings, few enough to walk through one by one. Each game
is treated as a coin flip, so a percentage here means "of the ways the other results can fall", not a forecast.
A team finishing level on wins for the last spot is "on points": the standings break that tie on points for,
which nobody can count in advance.

A median league adds a second result each week: beating the week's median. That is not a separate coin flip, since
whoever wins a game outscored its loser. So every order of the week's scores counts as equally likely instead: the
top half is any half of the league, and a game inside either half is a coin flip. Endings then carry weights (the
orderings each one covers), and the shares are of orderings.
"""

from __future__ import annotations

import itertools
from collections import Counter

from commish.sleeper.models import Matchup
from commish.stats.models import PlayoffRace, RaceOutcome, RaceRow, StandingRow

MAX_RACE_WEEKS = 3
MAX_RACE_ENDINGS = 65_536  # 16 games; a 12-team league waits for two weeks left, a median league for its last week

Week = list[tuple[dict[int, int], int]]  # each way one week can end: (wins gained per team, weight)


def _plain_week(pairs: list[tuple[int, int]]) -> Week:
    """One result per team, each game a coin flip: 2 ** games endings of equal weight."""
    ends: Week = []
    for flips in itertools.product((0, 1), repeat=len(pairs)):
        gains = {}
        for (a, b), b_won in zip(pairs, flips):
            gains[a], gains[b] = 1 - b_won, b_won
        ends.append((gains, 1))
    return ends


def _median_week(pairs: list[tuple[int, int]]) -> Week:
    """Two results per team: the game (winner 1) and the median (top half 1). A pair split across the halves is
    decided (the top-half team won); a pair inside one half is a coin flip, so its ending covers half as many
    orderings: weight 2 ** (split pairs)."""
    teams = sorted(t for pair in pairs for t in pair)
    ends: Week = []
    for top in map(set, itertools.combinations(teams, len(teams) // 2)):
        fixed: dict[int, int] = {}
        open_pairs = []
        for a, b in pairs:
            if (a in top) != (b in top):
                fixed.update({a: 2 * (a in top), b: 2 * (b in top)})
            else:
                open_pairs.append((a, b, int(a in top)))
        for flips in itertools.product((0, 1), repeat=len(open_pairs)):
            gains = dict(fixed)
            for (a, b, base), b_won in zip(open_pairs, flips):
                gains[a], gains[b] = base + 1 - b_won, base + b_won
            ends.append((gains, 2 ** (len(pairs) - len(open_pairs))))
    return ends


def _weeks(games: list[tuple[int, int]], teams: int, median: bool) -> list[Week]:
    per_week = teams // 2
    chunks = [games[i:i + per_week] for i in range(0, len(games), per_week)]
    return [(_median_week if median else _plain_week)(chunk) for chunk in chunks]


def race_endings(games: list[tuple[int, int]], teams: int, *, median: bool = False) -> int:
    """How many distinct endings the race would walk through, without walking them."""
    if not median:
        return 2 ** len(games)
    total = 1
    for week in _weeks(games, teams, median=True):
        total *= len(week)
    return total


def remaining_games(matchups_by_week: dict[int, list[Matchup]], weeks: range, roster_ids: set[int]) -> list[tuple[int, int]] | None:
    """The scheduled pairs for `weeks`, or None unless every week pairs every team exactly once."""
    games: list[tuple[int, int]] = []
    for week in weeks:
        by_id: dict[int, list[int]] = {}
        for m in matchups_by_week.get(week, []):
            if m.matchup_id is not None:
                by_id.setdefault(m.matchup_id, []).append(m.roster_id)
        pairs = list(by_id.values())
        if any(len(p) != 2 for p in pairs) or sorted(r for p in pairs for r in p) != sorted(roster_ids):
            return None
        games += [(a, b) for a, b in pairs]
    return games


def playoff_race(standings: list[StandingRow], games: list[tuple[int, int]], *, spots: int, weeks_left: int,
                 median: bool = False) -> PlayoffRace:
    """`games` lists the remaining pairs week by week, every team once a week (`remaining_games`)."""
    wins = {row.roster_id: row.record.wins for row in standings}
    weeks = _weeks(games, len(wins), median)
    # tallies[team][wins from here] = [weight, made_it, on_points, missed]
    tallies: dict[int, dict[int, list[int]]] = {t: {} for t in wins}
    endings = 0
    for ending in itertools.product(*weeks):
        endings += 1
        gained = dict.fromkeys(wins, 0)
        weight = 1
        for week_gains, week_weight in ending:
            weight *= week_weight
            for team, n in week_gains.items():
                gained[team] += n
        final = {t: wins[t] + gained[t] for t in wins}
        counts = Counter(final.values())
        for team, total in final.items():
            above = sum(n for w, n in counts.items() if w > total)
            level = counts[total] - 1
            tally = tallies[team].setdefault(gained[team], [0, 0, 0, 0])
            tally[0] += weight
            if above + level < spots:
                tally[1] += weight
            elif above >= spots:
                tally[3] += weight
            else:
                tally[2] += weight

    rows: list[RaceRow] = []
    clinched: list[int] = []
    tiebreak_only: list[int] = []
    eliminated: list[int] = []
    for row in standings:
        team = row.roster_id
        played = sum(1 for g in games if team in g) * (2 if median else 1)
        outcomes = [RaceOutcome(wins=w, losses=played - w, endings=t[0], made_it=t[1], on_points=t[2], missed=t[3])
                    for w, t in sorted(tallies[team].items(), reverse=True)]
        if all(o.made_it == o.endings for o in outcomes):
            clinched.append(team)
        elif all(o.missed == o.endings for o in outcomes):
            eliminated.append(team)
        elif all(o.missed == 0 for o in outcomes):
            tiebreak_only.append(team)
        else:
            rows.append(RaceRow(roster_id=team, record=row.record.text, outcomes=outcomes))
    return PlayoffRace(weeks_left=weeks_left, games_left=len(games), endings=endings, spots=spots,
                       teams=len(standings), rows=rows, clinched=clinched, tiebreak_only=tiebreak_only,
                       eliminated=eliminated, median=median)


def with_race_statuses(standings: list[StandingRow], race: PlayoffRace) -> list[StandingRow]:
    """The exact count outranks the cautious status maths: a team the race calls clinched or eliminated is
    labelled so in the standings too, or the same issue would say two things."""
    status = {**dict.fromkeys(race.clinched, "clinched"), **dict.fromkeys(race.eliminated, "eliminated")}
    return [row.model_copy(update={"playoff_status": status[row.roster_id]}) if row.roster_id in status else row
            for row in standings]
