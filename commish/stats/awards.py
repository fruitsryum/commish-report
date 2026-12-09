"""Weekly awards, computed from matchup facts. Values are canonical strings the writer must copy."""

from __future__ import annotations

from collections import Counter

from commish.stats.models import Award, MatchupFact, TeamWeek, fmt_points


def flag_closest_and_blowout(matchups: list[MatchupFact]) -> list[MatchupFact]:
    decided = [m for m in matchups if not m.is_tie]
    if not decided:
        return matchups
    closest = min(decided, key=lambda m: (m.margin, m.matchup_id))
    blowout = max(decided, key=lambda m: (m.margin, -m.matchup_id))
    return [
        m.model_copy(update={"is_closest": m is closest, "is_biggest_blowout": m is blowout})
        for m in matchups
    ]


def compute_awards(matchups: list[MatchupFact], names: dict[int, str], transactions_per_roster: Counter[int] | None = None) -> list[Award]:
    teams: list[TeamWeek] = [t for m in matchups for t in (m.a, m.b)]
    if not teams:
        return []
    awards: list[Award] = []

    top = max(teams, key=lambda t: (t.points, -t.roster_id))
    low = min(teams, key=lambda t: (t.points, t.roster_id))
    awards.append(Award(key="top_scorer", title="Top scorer", roster_id=top.roster_id, value=fmt_points(top.points),
                        detail=f"{names[top.roster_id]} led the league with {fmt_points(top.points)} points"))
    awards.append(Award(key="low_scorer", title="Low scorer", roster_id=low.roster_id, value=fmt_points(low.points),
                        detail=f"{names[low.roster_id]} brought up the rear with {fmt_points(low.points)} points"))

    decided = [m for m in matchups if not m.is_tie]
    if decided:
        closest = next(m for m in matchups if m.is_closest)
        blowout = next(m for m in matchups if m.is_biggest_blowout)
        awards.append(Award(
            key="closest_game", title="Closest game", roster_id=closest.winner_roster_id, value=fmt_points(closest.margin),
            detail=f"{names[closest.winner_roster_id]} edged {names[closest.loser_roster_id]} {closest.score_line}, "
                   f"a margin of {fmt_points(closest.margin)}"))
        awards.append(Award(
            key="biggest_blowout", title="Biggest blowout", roster_id=blowout.winner_roster_id, value=fmt_points(blowout.margin),
            detail=f"{names[blowout.winner_roster_id]} beat {names[blowout.loser_roster_id]} {blowout.score_line}, "
                   f"a margin of {fmt_points(blowout.margin)}"))

        winners = [m.a if m.winner_roster_id == m.a.roster_id else m.b for m in decided]
        losers = [m.b if m.winner_roster_id == m.a.roster_id else m.a for m in decided]
        lucky = min(winners, key=lambda t: (t.points, t.roster_id))
        unlucky = max(losers, key=lambda t: (t.points, -t.roster_id))
        awards.append(Award(key="luckiest", title="Luckiest win", roster_id=lucky.roster_id, value=fmt_points(lucky.points),
                            detail=f"{names[lucky.roster_id]} won with only {fmt_points(lucky.points)} points, the fewest of any winner"))
        awards.append(Award(key="unluckiest", title="Toughest loss", roster_id=unlucky.roster_id, value=fmt_points(unlucky.points),
                            detail=f"{names[unlucky.roster_id]} lost despite {fmt_points(unlucky.points)} points, the most of any loser"))

    with_bench = [t for t in teams if t.points_left_on_bench is not None]  # none in basketball
    blunder = max(with_bench, key=lambda t: (t.points_left_on_bench, -t.roster_id)) if with_bench else None
    if blunder is not None and blunder.points_left_on_bench > 0:
        awards.append(Award(
            key="bench_blunder", title="Bench blunder", roster_id=blunder.roster_id, value=fmt_points(blunder.points_left_on_bench),
            detail=f"{names[blunder.roster_id]} left {fmt_points(blunder.points_left_on_bench)} points on the bench "
                   f"(optimal lineup {fmt_points(blunder.optimal_points)})"))

    benched = [(t, t.best_bench_player) for t in teams if t.best_bench_player is not None]
    if benched:
        team, player = max(benched, key=lambda tp: (tp[1].points, -tp[0].roster_id))
        if player.points > 0:
            awards.append(Award(
                key="most_forgotten", title="Most forgotten player", roster_id=team.roster_id, value=fmt_points(player.points),
                detail=f"{player.name} ({player.position}) scored {fmt_points(player.points)} on {names[team.roster_id]}'s bench"))

    if transactions_per_roster:
        roster_id, count = max(transactions_per_roster.items(), key=lambda kv: (kv[1], -kv[0]))
        if count > 0:
            awards.append(Award(key="most_active", title="Most active manager", roster_id=roster_id, value=str(count),
                                detail=f"{names[roster_id]} made {count} roster moves this week"))
    return awards
