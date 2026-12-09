"""Power rankings, playoff picture and median-league results, all computed from standings and matchups."""

from __future__ import annotations

from collections import defaultdict

from commish.sleeper.models import League, Matchup
from commish.stats.models import MatchupFact, MedianResult, PlayoffStatus, PowerRankRow, StandingRow


def _rank_norm(values: dict[int, float]) -> dict[int, float]:
    """1.0 for the best value, 0.0 for the worst, evenly spaced by rank."""
    if not values:
        return {}
    ordered = sorted(values.items(), key=lambda kv: (-kv[1], kv[0]))
    n = len(ordered)
    if n == 1:
        return {ordered[0][0]: 1.0}
    return {rid: (n - 1 - i) / (n - 1) for i, (rid, _) in enumerate(ordered)}


ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
            "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth",
            "eighteenth", "nineteenth", "twentieth")


def _ordinal(n: int) -> str:
    return ORDINALS[n - 1] if 1 <= n <= len(ORDINALS) else f"{n}th"


def _weekly_scores(matchups_by_week: dict[int, list[Matchup]], through_week: int) -> dict[int, dict[int, float]]:
    """week -> roster_id -> points, for rosters that actually played (byes excluded)."""
    out: dict[int, dict[int, float]] = {}
    for week in sorted(w for w in matchups_by_week if w <= through_week):
        scores = {m.roster_id: m.effective_points for m in matchups_by_week[week] if m.matchup_id is not None}
        if len(scores) >= 2:
            out[week] = scores
    return out


def all_play_record(matchups_by_week: dict[int, list[Matchup]], through_week: int) -> dict[int, tuple[int, int, int]]:
    """Each roster scored against every other roster, every week: the de facto luck-adjusted standard."""
    record: dict[int, list[int]] = defaultdict(lambda: [0, 0, 0])
    for scores in _weekly_scores(matchups_by_week, through_week).values():
        for rid, pts in scores.items():
            for other, other_pts in scores.items():
                if other == rid:
                    continue
                if pts > other_pts:
                    record[rid][0] += 1
                elif pts < other_pts:
                    record[rid][1] += 1
                else:
                    record[rid][2] += 1
    return {rid: (w, l, t) for rid, (w, l, t) in record.items()}


def luck_verdict(luck: float) -> str:
    """What the gap between the record and all-play says: within 0.05 the record was earned; 0.10 or more
    (a win in ten games) is plain luck either way."""
    size = abs(luck)
    if size < 0.05:
        return "earned it"
    side = "lucky" if luck > 0 else "unlucky"
    return side if size >= 0.10 else f"a little {side}"


def all_play_win_pct(record: tuple[int, int, int]) -> float:
    w, l, t = record
    games = w + l + t
    return (w + 0.5 * t) / games if games else 0.0


def awal(matchups_by_week: dict[int, list[Matchup]], through_week: int) -> dict[int, float]:
    """leeger's Adjusted Wins Against the League: per week, (teams outscored + half the ties) / opponents."""
    totals: dict[int, float] = defaultdict(float)
    for scores in _weekly_scores(matchups_by_week, through_week).values():
        opponents = len(scores) - 1
        for rid, pts in scores.items():
            beaten = sum(1 for o, op in scores.items() if o != rid and pts > op)
            tied = sum(1 for o, op in scores.items() if o != rid and pts == op)
            totals[rid] += (beaten + 0.5 * tied) / opponents
    return dict(totals)


def team_score(matchups_by_week: dict[int, list[Matchup]], through_week: int) -> dict[int, float]:
    """leeger's Team Score: (AWAL / games) * 100 + scoring share (percent) * 2 + (max + min) * 0.05.
    Its own docs call the multipliers magic numbers; it is offered as a second opinion, not the ranking."""
    weeks = _weekly_scores(matchups_by_week, through_week)
    if not weeks:
        return {}
    league_total = sum(sum(s.values()) for s in weeks.values())
    per_roster: dict[int, list[float]] = defaultdict(list)
    for scores in weeks.values():
        for rid, pts in scores.items():
            per_roster[rid].append(pts)
    adjusted = awal(matchups_by_week, through_week)
    out: dict[int, float] = {}
    for rid, pts in per_roster.items():
        share = (sum(pts) / league_total * 100) if league_total else 0.0
        out[rid] = round((adjusted.get(rid, 0.0) / len(pts)) * 100 + share * 2 + (max(pts) + min(pts)) * 0.05, 3)
    return out


def ranking_disagreement(power_ranks: dict[int, int], score_ranks: dict[int, int], names: dict[int, str]) -> str | None:
    """One sentence about the manager the two rankings disagree on most, only when the gap is 2 places or more."""
    gaps = {rid: abs(power_ranks[rid] - score_ranks[rid]) for rid in power_ranks if rid in score_ranks}
    if not gaps:
        return None
    rid = max(gaps, key=lambda r: (gaps[r], -r))
    if gaps[rid] < 2:
        return None
    return (f"The two rankings disagree most about {names.get(rid, f'Team {rid}')}: "
            f"{_ordinal(power_ranks[rid])} by all-play, {_ordinal(score_ranks[rid])} by Team Score.")


def power_rankings(standings: list[StandingRow], matchups_by_week: dict[int, list[Matchup]], week: int,
                   previous: dict[int, int] | None = None) -> list[PowerRankRow]:
    """score = 0.7 * all-play win pct + 0.3 * points-for rank (normalized 0..1). All-play appears
    independently in leeger, the Fantasy Football Metrics Weekly Report, ffwrapped and power_ranker,
    and natively in MyFantasyLeague and Fleaflicker, which is why it is the ranking and not an invention."""
    if not standings:
        return []
    records = all_play_record(matchups_by_week, week)
    ap_pct = {row.roster_id: all_play_win_pct(records.get(row.roster_id, (0, 0, 0))) for row in standings}
    pf_norm = _rank_norm({row.roster_id: row.points_for for row in standings})
    scored = {row.roster_id: round(0.7 * ap_pct[row.roster_id] + 0.3 * pf_norm[row.roster_id], 4) for row in standings}
    by_id = {row.roster_id: row for row in standings}
    ordered = sorted(scored, key=lambda rid: (-scored[rid], -by_id[rid].record.wins, -by_id[rid].points_for, rid))
    scores = team_score(matchups_by_week, week)
    score_order = sorted(scored, key=lambda rid: (-scores.get(rid, 0.0), rid))
    score_rank = {rid: i for i, rid in enumerate(score_order, start=1)}
    rows: list[PowerRankRow] = []
    for rank, rid in enumerate(ordered, start=1):
        row = by_id[rid]
        games = row.record.wins + row.record.losses + row.record.ties
        actual = (row.record.wins + 0.5 * row.record.ties) / games if games else 0.0
        w, l, t = records.get(rid, (0, 0, 0))
        prev = previous.get(rid) if previous else None
        rows.append(PowerRankRow(
            rank=rank, roster_id=rid, score=scored[rid], previous_rank=prev, trend=(prev - rank) if prev is not None else 0,
            all_play=f"{w}-{l}-{t}", luck=round(actual - ap_pct[rid], 3), team_score=scores.get(rid, 0.0),
            team_score_rank=score_rank[rid],
        ))
    return rows


def playoff_statuses(standings: list[StandingRow], spots: int, weeks_left: int) -> list[StandingRow]:
    """`weeks_left` is really wins still open per team: a median league passes two per week."""
    if not standings or spots <= 0:
        return standings
    n = len(standings)
    spots = min(spots, n)
    last_in = standings[spots - 1]
    first_out = standings[spots] if spots < n else None
    updated: list[StandingRow] = []
    for row in standings:
        max_wins = row.record.wins + weeks_left
        status: PlayoffStatus
        if row.rank <= spots:
            status = "clinched" if first_out is None or row.record.wins > first_out.record.wins + weeks_left else "in"
        elif max_wins < last_in.record.wins:
            status = "eliminated"
        elif row.record.wins >= last_in.record.wins - 1:
            status = "bubble"
        else:
            status = "chasing"
        updated.append(row.model_copy(update={"playoff_status": status}))
    return updated


def playoff_note(standings: list[StandingRow], spots: int, weeks_left: int, names: dict[int, str]) -> str:
    n = len(standings)
    weeks = f"{weeks_left} week{'' if weeks_left == 1 else 's'} left in the regular season"
    clinched = [names[r.roster_id] for r in standings if r.playoff_status == "clinched"]
    eliminated = [names[r.roster_id] for r in standings if r.playoff_status == "eliminated"]
    parts = [f"{min(spots, n)} of {n} teams make the playoffs.", f"{weeks}."]
    if not clinched and not eliminated:
        parts.append("Nobody has clinched or been eliminated.")
    if clinched:
        parts.append("Clinched: " + ", ".join(clinched) + ".")
    if eliminated:
        parts.append("Eliminated: " + ", ".join(eliminated) + ".")
    return " ".join(parts)


def week_median(scores: list[float]) -> float:
    """The week's median score, to two decimals: the mean of the middle two when the count is even. One rule for
    the printed median line and for the median wins in the standings, so the two can never disagree."""
    ordered = sorted(scores)
    mid = len(ordered) // 2
    return round((ordered[mid - 1] + ordered[mid]) / 2 if len(ordered) % 2 == 0 else ordered[mid], 2)


def median_results(league: League, matchups: list[MatchupFact]) -> list[MedianResult]:
    if not league.is_median_league:
        return []
    teams = [t for m in matchups for t in (m.a, m.b)]
    if len(teams) < 2:
        return []
    median = week_median([t.points for t in teams])
    return [MedianResult(roster_id=t.roster_id, points=t.points, median=median, beat_median=t.points > median)
            for t in sorted(teams, key=lambda t: t.roster_id)]
