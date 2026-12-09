"""Stat corrections: what moved between the fact sheet an issue was posted with and a fresh pull.
The note is computed here so a corrected issue never carries a written guess about what changed."""

from __future__ import annotations

from dataclasses import dataclass

from commish.stats.models import WeekFacts, fmt_points


@dataclass(frozen=True)
class ScoreChange:
    roster_id: int
    before: float
    after: float


def _points_by_roster(facts: WeekFacts) -> dict[int, float]:
    points: dict[int, float] = {}
    for m in facts.matchups:
        for team in (m.a, m.b):
            points[team.roster_id] = round(team.points, 2)
    return points


def score_changes(before: WeekFacts, after: WeekFacts) -> list[ScoreChange]:
    """Rosters whose weekly total differs between the two sheets, in matchup order."""
    old, new = _points_by_roster(before), _points_by_roster(after)
    return [ScoreChange(rid, old[rid], new[rid]) for rid in old if rid in new and old[rid] != new[rid]]


def correction_note(changes: list[ScoreChange], facts: WeekFacts) -> str:
    names = {m.roster_id: m.name for m in facts.managers}
    parts = [f"{names.get(c.roster_id, f'Roster {c.roster_id}')} {fmt_points(c.before)} to {fmt_points(c.after)}" for c in changes]
    return "Stat corrections: " + ", ".join(parts) + "."
