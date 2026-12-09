"""Builds the fact sheet (WeekFacts / DayFacts). Pure `compute_*` functions take fetched payloads so tests
need no network; `build_*` functions fetch from Sleeper and delegate."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

from commish.sleeper.client import SleeperClient, SleeperError
from commish.sleeper.models import BracketMatch, League, LeagueUser, Matchup, NflState, Player, Roster, StatEntry, Transaction
from commish.stats.playoffs import final_week, playoff_bracket_note, playoff_facts
from commish.stats.race import MAX_RACE_ENDINGS, MAX_RACE_WEEKS, playoff_race, race_endings, remaining_games, with_race_statuses
from commish.stats.models import (
    DayFacts,
    LastPlaceFact,
    InjuryChange,
    InjuryFact,
    NotebookEdition,
    OpenMatchup,
    TrendingFact,
    MatchupFact,
    PreviewFact,
    PlayerMove,
    TransactionFact,
    PlayerLine,
    QuoteFact,
    Record,
    StandingRow,
    TeamWeek,
    WeekFacts,
    fmt_points,
)
from commish.stats.awards import compute_awards, flag_closest_and_blowout
from commish.stats.lineup import optimal_lineup
from commish.stats.names import manager_refs, name_lookup


class MalformedWeekError(RuntimeError):
    """Sleeper returned a week we refuse to write about, rather than quietly writing a wrong one."""
from commish.stats.rankings import median_results, playoff_note, playoff_statuses, power_rankings, ranking_disagreement, week_median
from commish.stats.statlines import render_stat_line


def scoring_label(league: League) -> str:
    if league.sport != "nfl":
        return "Points"
    rec = float(league.scoring_settings.get("rec", 0) or 0)
    if rec >= 1:
        return "PPR"
    if rec > 0:
        return "Half PPR"
    return "Standard"


def _player_line(player_id: str, points: float, players: dict[str, Player], slot: str | None,
                 stats: dict[str, StatEntry] | None = None) -> PlayerLine:
    p = players.get(player_id)
    row = stats.get(player_id) if stats else None
    position = p.position if p and p.position else "?"
    return PlayerLine(
        player_id=player_id,
        name=p.display_name if p else player_id,
        position=position,
        nfl_team=p.team if p else None,
        points=points,
        stat_line=render_stat_line(position, row.stats) if row else None,
        injury_status=p.injury_status if p else None,
        slot=slot,
    )


def _team_week(league: League, m: Matchup, players: dict[str, Player], stats: dict[str, StatEntry]) -> TeamWeek:
    points_map = {pid: float(v) for pid, v in (m.players_points or {}).items()}
    slots = league.starting_slots
    starters: list[PlayerLine] = []
    for i, pid in enumerate(m.starters or []):
        if not pid or pid == "0":
            continue
        slot = slots[i] if i < len(slots) else None
        starters.append(_player_line(pid, points_map.get(pid, 0.0), players, slot, stats))
    starters_total = m.effective_points
    top = sorted(starters, key=lambda s: s.points, reverse=True)[:3]
    worst = min(starters, key=lambda s: s.points) if starters else None
    if league.sport != "nfl":  # daily lineups: no bench maths (see TeamWeek)
        return TeamWeek(roster_id=m.roster_id, points=starters_total, starters=starters, bench_points=None,
                        optimal_points=None, points_left_on_bench=None, top_performers=top, worst_starter=worst)
    bench_lines = [_player_line(pid, points_map.get(pid, 0.0), players, "BN", stats) for pid in m.bench]
    bench_points = round(sum(b.points for b in bench_lines), 2)
    eligible = {pid: players[pid].eligible_positions for pid in points_map if pid in players}
    optimal = optimal_lineup(league.roster_positions, points_map, eligible).total
    optimal_points = round(max(optimal, starters_total), 2)
    return TeamWeek(
        roster_id=m.roster_id,
        points=starters_total,
        starters=starters,
        bench_points=bench_points,
        optimal_points=optimal_points,
        points_left_on_bench=round(optimal_points - starters_total, 2),
        top_performers=top,
        worst_starter=worst,
        best_bench_player=max(bench_lines, key=lambda b: b.points) if bench_lines else None,
    )


def _matchup_facts(league: League, week_matchups: list[Matchup], players: dict[str, Player],
                   stats: dict[str, StatEntry]) -> list[MatchupFact]:
    groups: dict[int, list[Matchup]] = defaultdict(list)
    for m in week_matchups:
        if m.matchup_id is not None:
            groups[m.matchup_id].append(m)
    facts: list[MatchupFact] = []
    for matchup_id in sorted(groups):
        pair = sorted(groups[matchup_id], key=lambda m: m.roster_id)
        if len(pair) != 2:
            raise MalformedWeekError(
                f"matchup {matchup_id} has {len(pair)} roster rows, expected 2 "
                f"(rosters {[m.roster_id for m in pair]}); refusing to publish a week with a missing or duplicated game"
            )
        a, b = (_team_week(league, x, players, stats) for x in pair)
        if a.points == b.points:
            winner, loser, tie = None, None, True
            hi, lo = a.points, b.points
        else:
            tie = False
            winner, loser = (a.roster_id, b.roster_id) if a.points > b.points else (b.roster_id, a.roster_id)
            hi, lo = max(a.points, b.points), min(a.points, b.points)
        facts.append(MatchupFact(
            matchup_id=matchup_id, a=a, b=b, winner_roster_id=winner, loser_roster_id=loser, is_tie=tie,
            winner_score=fmt_points(hi), loser_score=fmt_points(lo), score_line=f"{fmt_points(hi)}-{fmt_points(lo)}",
            margin=round(hi - lo, 2),
        ))
    return facts


def _games(week_matchups: list[Matchup]) -> Iterator[tuple[Matchup, Matchup]]:
    """Each game played in a week, as its two roster rows (byes and incomplete games skipped). Streaks and records
    both come from here, so they can never count a week's games differently."""
    groups: dict[int, list[Matchup]] = defaultdict(list)
    for m in week_matchups:
        if m.matchup_id is not None:
            groups[m.matchup_id].append(m)
    for pair in groups.values():
        if len(pair) == 2:
            yield pair[0], pair[1]


def _result(mine: float, theirs: float) -> str:
    return "W" if mine > theirs else "L" if mine < theirs else "T"


def weekly_results(matchups_by_week: dict[int, list[Matchup]], through_week: int) -> dict[int, list[str]]:
    """Per roster, the sequence of W/L/T results for weeks 1..through_week (byes skipped)."""
    results: dict[int, list[str]] = defaultdict(list)
    for week in sorted(w for w in matchups_by_week if w <= through_week):
        for x, y in _games(matchups_by_week[week]):
            results[x.roster_id].append(_result(x.effective_points, y.effective_points))
            results[y.roster_id].append(_result(y.effective_points, x.effective_points))
    return results


def streak_text(results: list[str]) -> str:
    if not results:
        return "-"
    last = results[-1]
    n = 0
    for r in reversed(results):
        if r != last:
            break
        n += 1
    return f"{last}{n}"


@dataclass
class _Totals:
    wins: int = 0
    losses: int = 0
    ties: int = 0
    points_for: float = 0.0
    points_against: float = 0.0

    def add(self, result: str) -> None:
        if result == "W":
            self.wins += 1
        elif result == "L":
            self.losses += 1
        else:
            self.ties += 1

    @property
    def sort_key(self) -> tuple[float, ...]:
        return (-self.wins, -self.ties, -self.points_for, self.points_against)


def _regular_season_totals(league: League, matchups_by_week: dict[int, list[Matchup]],
                           through_week: int) -> dict[int, _Totals]:
    """Per roster record and points over the regular season up to `through_week`.

    Sleeper's own roster totals are today's: an issue about an earlier week printed today's records next to that
    week's streaks. Recomputed from the matchups, the totals match Sleeper's to the cent on the live league."""
    totals: dict[int, _Totals] = defaultdict(_Totals)
    for week in sorted(w for w in matchups_by_week if w <= min(through_week, league.regular_season_end)):
        for x, y in _games(matchups_by_week[week]):
            for me, them in ((x, y), (y, x)):
                row = totals[me.roster_id]
                row.points_for += me.effective_points
                row.points_against += them.effective_points
                row.add(_result(me.effective_points, them.effective_points))
        played = [m for m in matchups_by_week[week] if m.matchup_id is not None]
        if league.is_median_league and len(played) >= 2:
            median = week_median([m.effective_points for m in played])  # beating it is a win, anything else a loss
            for m in played:
                totals[m.roster_id].add("W" if m.effective_points > median else "L")
    return totals


def _standings(league: League, rosters: list[Roster], results: dict[int, list[str]],
               matchups_by_week: dict[int, list[Matchup]], through_week: int) -> list[StandingRow]:
    totals = _regular_season_totals(league, matchups_by_week, through_week)
    ordered = sorted(rosters, key=lambda r: totals[r.roster_id].sort_key)
    names = league.division_names
    rows: list[StandingRow] = []
    for rank, r in enumerate(ordered, start=1):
        t = totals[r.roster_id]
        rows.append(StandingRow(
            rank=rank, roster_id=r.roster_id,
            record=Record(wins=t.wins, losses=t.losses, ties=t.ties),
            points_for=round(t.points_for, 2), points_against=round(t.points_against, 2),
            streak=streak_text(results.get(r.roster_id, [])),
            division=r.settings.division, division_name=names.get(r.settings.division) if r.settings.division else None,
        ))
    return rows


TRANSACTION_KINDS = {"trade", "waiver", "free_agent", "commissioner"}


def _move(roster_id: int, player_id: str, players: dict[str, Player]) -> PlayerMove:
    p = players.get(player_id)
    return PlayerMove(roster_id=roster_id, player_id=player_id, player_name=p.display_name if p else player_id,
                      position=p.position if p else None)


def _labeled(move: PlayerMove, players: dict[str, Player]) -> str:
    p = players.get(move.player_id)
    parts = [x for x in (move.position, p.team if p else None) if x]
    return f"{move.player_name} ({', '.join(parts)})" if parts else move.player_name


def _pick_label(pick: dict) -> str:
    season, rnd = pick.get("season"), pick.get("round")
    return f"a {season} round {rnd} pick" if season and rnd else "a draft pick"


def _transaction_summary(t: Transaction, adds: list[PlayerMove], drops: list[PlayerMove], names: dict[int, str],
                         players: dict[str, Player]) -> str:
    def name(rid: int | None) -> str:
        return names.get(rid, f"Team {rid}") if rid is not None else "Someone"

    if t.type == "trade":
        legs: dict[tuple[int, int], list[str]] = defaultdict(list)
        added_to = {m.player_id: m.roster_id for m in adds}
        for d in drops:
            receiver = added_to.get(d.player_id)
            if receiver is not None:
                legs[(d.roster_id, receiver)].append(d.player_name)
        for pick in t.draft_picks or []:
            sender, receiver = pick.get("previous_owner_id"), pick.get("owner_id")
            if sender is not None and receiver is not None:
                legs[(int(sender), int(receiver))].append(_pick_label(pick))
        ordered = sorted(legs.items(), key=lambda kv: (t.roster_ids.index(kv[0][0]) if kv[0][0] in t.roster_ids else 99, kv[0]))
        return "Trade: " + "; ".join(f"{name(s)} sent {' and '.join(items)} to {name(r)}" for (s, r), items in ordered)

    actor = t.roster_ids[0] if t.roster_ids else (adds[0].roster_id if adds else drops[0].roster_id if drops else None)
    who = name(actor)
    if t.status != "complete":
        target = " and ".join(a.player_name for a in adds) or "a player"
        reason = t.metadata.get("notes") if t.metadata and isinstance(t.metadata.get("notes"), str) else None
        return f"{who}'s claim for {target} failed ({reason or 'reason not given'})"
    added = " and ".join(_labeled(a, players) for a in adds)
    dropped = " and ".join(d.player_name for d in drops)
    if t.type == "waiver":
        bid = f" for ${t.waiver_bid}" if t.waiver_bid is not None else ""
        text = f"{who} claimed {added}{bid}" if added else f"{who} dropped {dropped}"
    elif t.type == "commissioner":
        text = f"Commissioner move: {who} added {added}" if added else f"Commissioner move: {who} dropped {dropped}"
    else:
        text = f"{who} added {added}" if added else f"{who} dropped {dropped}"
    if added and dropped:
        text += f", dropping {dropped}"
    return text


def _transaction_facts(transactions: list[Transaction], players: dict[str, Player], names: dict[int, str]) -> list[TransactionFact]:
    facts: list[TransactionFact] = []
    for index, t in enumerate(sorted(transactions, key=lambda t: (t.created or 0, t.transaction_id))):
        adds = [_move(rid, pid, players) for pid, rid in sorted((t.adds or {}).items(), key=lambda kv: kv[0])]
        drops = [_move(rid, pid, players) for pid, rid in sorted((t.drops or {}).items(), key=lambda kv: kv[0])]
        kind = t.type if t.type in TRANSACTION_KINDS else "other"
        note = t.metadata.get("notes") if t.metadata and isinstance(t.metadata.get("notes"), str) else None
        facts.append(TransactionFact(
            index=index, kind=kind, status=t.status, roster_ids=list(t.roster_ids), adds=adds, drops=drops,
            faab_bid=t.waiver_bid, note=note, summary=_transaction_summary(t, adds, drops, names, players),
        ))
    return facts


def transactions_per_roster(facts: list[TransactionFact]) -> Counter[int]:
    counts: Counter[int] = Counter()
    for t in facts:
        if t.status == "complete":
            for rid in t.roster_ids:
                counts[rid] += 1
    return counts


INJURY_DESIGNATIONS = {"Out", "Doubtful", "Questionable", "IR", "PUP", "Sus", "NA", "COV", "DNR",
                       "DTD", "GTD"}  # the last two: basketball day-to-day and game-time decision


def injury_facts(rosters: list[Roster], players: dict[str, Player]) -> list[InjuryFact]:
    """Current starters and IR-slot players carrying a designation. Bench players are not reported."""
    facts: list[InjuryFact] = []
    for roster in sorted(rosters, key=lambda r: r.roster_id):
        starters = [pid for pid in (roster.starters or []) if pid and pid != "0"]
        for pid, is_starter in [(pid, True) for pid in starters] + [(pid, False) for pid in (roster.reserve or [])]:
            p = players.get(pid)
            if p is None or p.injury_status not in INJURY_DESIGNATIONS:
                continue
            line = PlayerLine(player_id=pid, name=p.display_name, position=p.position or "?", nfl_team=p.team,
                              points=0.0, injury_status=p.injury_status, slot=None if is_starter else "IR")
            facts.append(InjuryFact(roster_id=roster.roster_id, player=line, status=p.injury_status,
                                    body_part=p.injury_body_part, practice=p.practice_participation,
                                    note=p.injury_notes, is_starter=is_starter))
    return facts


ABSENT_STATUSES = {"Out", "IR", "PUP", "Sus", "DNR", "COV", "NA"}
POINTS_KEY_BY_LABEL = {"PPR": "pts_ppr", "Half PPR": "pts_half_ppr", "Standard": "pts_std"}


def projected_points(row: StatEntry, scoring: dict[str, float], label: str) -> float | None:
    """Per-stat projection x league scoring; falls back to Sleeper's pts_* when no stat keys are present."""
    keyed = [(k, v) for k, v in row.stats.items() if k in scoring and not k.startswith("pts_")]
    if keyed:
        return round(sum(float(v) * float(scoring[k]) for k, v in keyed), 2)
    value = row.stats.get(POINTS_KEY_BY_LABEL.get(label, "pts_ppr"))
    return round(float(value), 2) if value is not None else None


def idle_starters(starters: list[str | None], projections: dict[str, StatEntry], players: dict[str, Player]) -> list[str]:
    """Starters with no NFL game this week, named so the writer can say a manager is short-handed."""
    out: list[str] = []
    for pid in starters:
        if not pid or pid == "0":
            continue
        row = projections.get(pid)
        if row is not None and row.game_id is None:
            p = players.get(pid)
            out.append(p.display_name if p else pid)
    return out


def _team_projection(starters: list[str | None], projections: dict[str, StatEntry], players: dict[str, Player],
                     scoring: dict[str, float], label: str) -> float | None:
    """Total only when every starter who is playing has a projection.

    A partial sum looks like a real total, names a favorite, and the validator then forces the writer
    to predict it. Absent starters (Out, IR, PUP, suspended) count as zero and need no projection.
    """
    total = 0.0
    playing = 0
    for pid in starters:
        if not pid or pid == "0":
            continue
        p = players.get(pid)
        if p is not None and p.injury_status in ABSENT_STATUSES:
            continue
        row = projections.get(pid)
        if row is not None and row.game_id is None:
            # Sleeper returns a stub row with a null game_id when the player has no NFL game that
            # week: a bye, or a free agent left in the lineup. He scores nothing and needs no
            # projection, so he must not suppress the team the way missing data does.
            continue
        playing += 1
        if row is None:
            return None
        value = projected_points(row, scoring, label)
        if value is None:
            return None
        total += value
    return round(total, 2) if playing else None


def _head_to_head_note(a: int, b: int, matchups_by_week: dict[int, list[Matchup]], through_week: int,
                       names: dict[int, str]) -> str | None:
    notes: list[str] = []
    for week in sorted(w for w in matchups_by_week if w <= through_week):
        rows = {m.roster_id: m for m in matchups_by_week[week] if m.matchup_id is not None}
        x, y = rows.get(a), rows.get(b)
        if x is None or y is None or x.matchup_id != y.matchup_id:
            continue
        hi, lo = max(x.effective_points, y.effective_points), min(x.effective_points, y.effective_points)
        line = f"{fmt_points(hi)}-{fmt_points(lo)}"
        if x.effective_points == y.effective_points:
            notes.append(f"{names[a]} and {names[b]} tied {line} in Week {week}")
        else:
            w, l = (a, b) if x.effective_points > y.effective_points else (b, a)
            notes.append(f"{names[w]} beat {names[l]} {line} in Week {week}")
    return "; ".join(notes) or None


def preview_facts(league: League, matchups_by_week: dict[int, list[Matchup]], week: int, next_week: int | None,
                  standings: list[StandingRow], injuries: list[InjuryFact], projections_next: list[StatEntry],
                  players: dict[str, Player], names: dict[int, str]) -> list[PreviewFact]:
    if next_week is None or next_week not in matchups_by_week:
        return []
    by_roster = {row.roster_id: row for row in standings}
    proj = {row.player_id: row for row in projections_next}
    label = scoring_label(league)
    groups: dict[int, list[Matchup]] = defaultdict(list)
    for m in matchups_by_week[next_week]:
        if m.matchup_id is not None:
            groups[m.matchup_id].append(m)
    previews: list[PreviewFact] = []
    for matchup_id in sorted(groups):
        pair = sorted(groups[matchup_id], key=lambda m: m.roster_id)
        if len(pair) != 2:
            continue
        a, b = pair
        pa = _team_projection(a.starters or [], proj, players, league.scoring_settings, label)
        pb = _team_projection(b.starters or [], proj, players, league.scoring_settings, label)
        favorite = margin = None
        if pa is not None and pb is not None and pa != pb:
            favorite = a.roster_id if pa > pb else b.roster_id
            margin = round(abs(pa - pb), 2)
        ra, rb = by_roster.get(a.roster_id), by_roster.get(b.roster_id)
        previews.append(PreviewFact(
            matchup_id=matchup_id, roster_a=a.roster_id, roster_b=b.roster_id,
            record_a=ra.record.text if ra else "0-0", record_b=rb.record.text if rb else "0-0",
            streak_a=ra.streak if ra else "-", streak_b=rb.streak if rb else "-",
            projected_a=pa, projected_b=pb, favorite_roster_id=favorite, projected_margin=margin,
            idle_starters_a=idle_starters(a.starters or [], proj, players),
            idle_starters_b=idle_starters(b.starters or [], proj, players),
            key_absences=[i for i in injuries if i.roster_id in (a.roster_id, b.roster_id) and i.is_starter],
            head_to_head_note=_head_to_head_note(a.roster_id, b.roster_id, matchups_by_week, week, names),
        ))
    return previews


def last_place_fact(standings: list[StandingRow], title: str, *, final: bool = False) -> LastPlaceFact | None:
    """The bottom of the table and the gap to the team directly above it."""
    if len(standings) < 2:
        return None
    if not any(r.record.wins + r.record.losses + r.record.ties for r in standings):
        return None  # before a regular-season game, "sits last" would name whoever sorts last at 0-0
    last, above = standings[-1], standings[-2]
    return LastPlaceFact(
        title=title, roster_id=last.roster_id, record=last.record.text, points_for=last.points_for,
        # Standings order by wins first, so the team above can have fewer points. A negative gap is not a gap.
        next_roster_id=above.roster_id,
        points_behind_next=gap if (gap := round(above.points_for - last.points_for, 2)) > 0 else None,
        games_behind_next=max(above.record.wins - last.record.wins, 0), final=final,
    )


def compute_week_facts(
    league: League,
    users: list[LeagueUser],
    rosters: list[Roster],
    matchups_by_week: dict[int, list[Matchup]],
    transactions: list[Transaction],
    players: dict[str, Player],
    projections_next: list[StatEntry],
    stats_week: list[StatEntry],
    *,
    week: int,
    next_week: int | None,
    state: NflState,
    quotes: list[QuoteFact] | tuple[QuoteFact, ...] = (),
    names: dict[str, str] | None = None,
    previous_power_ranks: dict[int, int] | None = None,
    data_as_of: str | None = None,
    commissioner_note: str | None = None,
    last_place_title: str = "Last place watch",
    winners_bracket: list[BracketMatch] | tuple[BracketMatch, ...] = (),
    losers_bracket: list[BracketMatch] | tuple[BracketMatch, ...] = (),
) -> WeekFacts:
    managers = manager_refs(users, rosters, names or {})
    results = weekly_results(matchups_by_week, week)
    stats_by_player = {row.player_id: row for row in stats_week}
    matchups = flag_closest_and_blowout(_matchup_facts(league, matchups_by_week.get(week, []), players, stats_by_player))
    names_by_roster = name_lookup(managers)
    transaction_facts = _transaction_facts(transactions, players, names_by_roster)
    weeks_left = max(league.regular_season_end - week, 0)
    has_divisions = bool(league.settings.divisions and league.settings.divisions > 1)
    playoffs = playoff_facts(league, list(winners_bracket), list(losers_bracket), matchups, week=week, next_week=next_week,
                             names=names_by_roster, matchups_by_week=matchups_by_week)
    # With divisions, seeding is not one wins-ordered table; a clinch computed that way can be false,
    # so nothing is asserted until division-aware seeding exists. Once the bracket is set, clinch maths mean nothing.
    table = _standings(league, rosters, results, matchups_by_week, week)
    standings = (table if has_divisions or playoffs is not None or not league.has_playoffs
                 else playoff_statuses(table, league.playoff_spots, weeks_left * (2 if league.is_median_league else 1)))
    race = None
    # The same exclusions as the clinch maths. A median league is counted too, with its second result each week.
    median = league.is_median_league
    if (league.has_playoffs and not has_divisions and playoffs is None
            and 1 <= weeks_left <= MAX_RACE_WEEKS and league.playoff_spots < len(table)):
        games = remaining_games(matchups_by_week, range(week + 1, league.regular_season_end + 1),
                                {row.roster_id for row in table})
        if games is not None and race_endings(games, len(table), median=median) <= MAX_RACE_ENDINGS:
            race = playoff_race(standings, games, spots=league.playoff_spots, weeks_left=weeks_left, median=median)
            standings = with_race_statuses(standings, race)
    ranks = power_rankings(standings, matchups_by_week, week, previous_power_ranks)
    injuries = injury_facts(rosters, players)
    return WeekFacts(
        season=league.season,
        week=week,
        next_week=next_week,
        weeks_left_in_regular_season=weeks_left,
        league_name=league.name,
        scoring_label=scoring_label(league),
        is_median_league=league.is_median_league,
        managers=managers,
        matchups=matchups,
        median_results=median_results(league, matchups),
        standings=standings,
        power_rankings=ranks,
        awards=compute_awards(matchups, names_by_roster, transactions_per_roster(transaction_facts)),
        transactions=transaction_facts,
        injuries=injuries,
        previews=preview_facts(league, matchups_by_week, week, next_week, standings, injuries, projections_next,
                               players, names_by_roster),
        playoff_note=(playoff_bracket_note(playoffs, names_by_roster) if playoffs is not None else
                      "This league has no playoff bracket; the standings decide everything." if not league.has_playoffs else
                      f"This league seeds its playoffs by division ({league.settings.divisions} divisions); "
                      f"{weeks_left} week{'' if weeks_left == 1 else 's'} left in the regular season."
                      if has_divisions else
                      playoff_note(standings, league.playoff_spots, weeks_left, names_by_roster)),
        playoffs=playoffs,
        ranking_disagreement=ranking_disagreement({r.roster_id: r.rank for r in ranks},
                                                  {r.roster_id: r.team_score_rank for r in ranks}, names_by_roster),
        commissioner_note=commissioner_note.strip() if commissioner_note and commissioner_note.strip() else None,
        # Final only when nothing more can change it: the champion is known, or there is no bracket to play.
        last_place=last_place_fact(standings, last_place_title,
                                   final=(playoffs is not None and playoffs.champion_roster_id is not None)
                                   or (not league.has_playoffs and week >= league.regular_season_end)),
        playoff_race=race,
        quotes=list(quotes),
        data_as_of=data_as_of or datetime.now(UTC).isoformat(),
    )


# Sleeper's matchup data keeps one starter list per week and credits it with every game of the week. With NBA
# daily lineups that is not the score: on 2026-12-07 it gave 239.50 where the app showed 260.50, and records built
# from it disagreed with Sleeper's own standings (5-2 against an official 0-6). So basketball is refused outright.
DAILY_LINEUP_REFUSAL = (
    "Basketball can't be posted: with daily lineups, Sleeper's weekly matchup scores credit each team's final "
    "lineup with the whole week, so they don't match the app (week 7, 2026: 239.50 against 260.50) and records "
    "built from them are wrong. Nothing was read or posted.")


async def build_week_facts(
    client: SleeperClient, league_id: str, week: int, *, quotes: list[QuoteFact] | None = None,
    names: dict[str, str] | None = None, previous_power_ranks: dict[int, int] | None = None,
    commissioner_note: str | None = None, last_place_title: str = "Last place watch",
) -> WeekFacts:
    state = await client.get_state()
    league = await client.get_league(league_id)
    if league.sport != "nfl":
        raise SleeperError(DAILY_LINEUP_REFUSAL)
    users = await client.get_users(league_id)
    rosters = await client.get_rosters(league_id)
    players = await client.get_players()
    matchups_by_week = {w: await client.get_matchups(league_id, w) for w in range(1, week + 1)}
    next_week = week + 1 if week + 1 <= (18 if league.sport == "nfl" else final_week(league)) else None
    if next_week:
        matchups_by_week[next_week] = await client.get_matchups(league_id, next_week)
    if 1 <= league.regular_season_end - week <= MAX_RACE_WEEKS:  # the playoff race needs the rest of the schedule
        for later in range(week + 2, league.regular_season_end + 1):
            matchups_by_week[later] = await client.get_matchups(league_id, later)
    transactions = await client.get_transactions(league_id, week)
    # Basketball stats and projections come one row per game; weekly player lines were declined (B6, 2026-11-25).
    football = league.sport == "nfl"
    stats_week = await client.get_week_stats(league.season, week) if football else []
    projections_next = await client.get_week_projections(league.season, next_week) if football and next_week else []
    in_playoffs = league.has_playoffs and week >= league.regular_season_end + 1
    winners = await client.get_winners_bracket(league_id) if in_playoffs else []
    losers = await client.get_losers_bracket(league_id) if in_playoffs else []
    return compute_week_facts(
        league, users, rosters, matchups_by_week, transactions, players, projections_next, stats_week,
        week=week, next_week=next_week, state=state, quotes=quotes or [], names=names,
        previous_power_ranks=previous_power_ranks, commissioner_note=commissioner_note, last_place_title=last_place_title,
        winners_bracket=winners, losers_bracket=losers,
    )


def _injury_changes(rosters: list[Roster], players: dict[str, Player], previous: dict[str, str | None]) -> list[InjuryChange]:
    changes: list[InjuryChange] = []
    for roster in sorted(rosters, key=lambda r: r.roster_id):
        starters = [pid for pid in (roster.starters or []) if pid and pid != "0"]
        bench = [pid for pid in (roster.players or []) if pid not in starters]
        for pid in starters + bench:
            p = players.get(pid)
            if p is None:
                continue
            new = p.injury_status if p.injury_status in INJURY_DESIGNATIONS else None
            old = previous.get(pid)
            if old == new:
                continue
            line = PlayerLine(player_id=pid, name=p.display_name, position=p.position or "?", nfl_team=p.team,
                              points=0.0, injury_status=new, slot=None)
            changes.append(InjuryChange(roster_id=roster.roster_id, player=line, old_status=old, new_status=new,
                                        practice=p.practice_participation, is_starter=pid in starters))
    return changes


def _trending_facts(trending: list[dict], rosters: list[Roster], players: dict[str, Player]) -> list[TrendingFact]:
    owner = {pid: r.roster_id for r in rosters for pid in (r.players or [])}
    facts: list[TrendingFact] = []
    for row in trending:
        pid = str(row.get("player_id", ""))
        p = players.get(pid)
        if p is None:
            continue
        facts.append(TrendingFact(player_name=p.display_name, position=p.position, nfl_team=p.team,
                                  add_count=int(row.get("count", 0)), rostered_by=owner.get(pid)))
    return facts


def _open_matchups(current: list[Matchup], players: dict[str, Player]) -> list[OpenMatchup]:
    groups: dict[int, list[Matchup]] = defaultdict(list)
    for m in current:
        if m.matchup_id is not None:
            groups[m.matchup_id].append(m)

    def remaining(m: Matchup) -> list[str]:
        scored = m.players_points or {}
        return [players[pid].display_name if pid in players else pid
                for pid in (m.starters or []) if pid and pid != "0" and pid not in scored]

    result: list[OpenMatchup] = []
    for matchup_id in sorted(groups):
        pair = sorted(groups[matchup_id], key=lambda m: m.roster_id)
        if len(pair) != 2:
            continue
        a, b = pair
        ra, rb = remaining(a), remaining(b)
        if ra or rb:
            result.append(OpenMatchup(matchup_id=matchup_id, roster_a=a.roster_id, roster_b=b.roster_id,
                                      points_a=a.effective_points, points_b=b.effective_points,
                                      starters_remaining_a=ra, starters_remaining_b=rb))
    return result


def _weekday(iso_date: str | None) -> str | None:
    try:
        return datetime.fromisoformat(iso_date).strftime("%a") if iso_date else None
    except ValueError:
        return None


def _with_game_day(alert: InjuryFact, game_days: dict[str, str | None]) -> InjuryFact:
    day = game_days.get(alert.player.player_id)
    return alert.model_copy(update={"game_day": day}) if day else alert


def compute_day_facts(
    league: League,
    users: list[LeagueUser],
    rosters: list[Roster],
    players: dict[str, Player],
    *,
    week: int,
    edition: NotebookEdition,
    transactions: list[Transaction],
    trending: list[dict],
    matchups_by_week: dict[int, list[Matchup]] | None = None,
    previous_injury_statuses: dict[str, str | None] | None = None,
    quotes: list[QuoteFact] | tuple[QuoteFact, ...] = (),
    names: dict[str, str] | None = None,
    data_as_of: str | None = None,
    projections: list[StatEntry] | tuple[StatEntry, ...] = (),
    changes_since: str | None = None,
) -> DayFacts:
    managers = manager_refs(users, rosters, names or {})
    names_by_roster = name_lookup(managers)
    game_days = {row.player_id: _weekday(row.date) for row in projections if row.date}
    weeks = matchups_by_week or {}
    standings = _standings(league, rosters, weekly_results(weeks, week - 1), weeks, week - 1)
    alerts = [_with_game_day(i, game_days) for i in injury_facts(rosters, players) if i.is_starter]
    return DayFacts(
        season=league.season,
        week=week,
        edition=edition,
        league_name=league.name,
        managers=managers,
        injury_changes=_injury_changes(rosters, players, previous_injury_statuses or {}),
        lineup_alerts=alerts,
        transactions=_transaction_facts(transactions, players, names_by_roster),
        trending=_trending_facts(trending, rosters, players),
        open_matchups=_open_matchups(weeks.get(week, []), players) if edition == "mon" else [],
        previews=preview_facts(league, weeks, week - 1, week, standings, alerts, list(projections), players, names_by_roster),
        changes_since=changes_since,
        quotes=list(quotes),
        data_as_of=data_as_of or datetime.now(UTC).isoformat(),
    )


async def build_day_facts(
    client: SleeperClient, league_id: str, week: int, edition: NotebookEdition, *,
    previous_injury_statuses: dict[str, str | None] | None = None, quotes: list[QuoteFact] | None = None,
    names: dict[str, str] | None = None, changes_since: str | None = None,
) -> DayFacts:
    league = await client.get_league(league_id)
    users = await client.get_users(league_id)
    rosters = await client.get_rosters(league_id)
    players = await client.get_players()
    transactions = await client.get_transactions(league_id, week)
    trending = await client.get_trending("add", lookback_hours=24, limit=10)
    matchups_by_week = {w: await client.get_matchups(league_id, w) for w in range(1, week + 1)}
    projections = await client.get_week_projections(league.season, week)
    return compute_day_facts(league, users, rosters, players, week=week, edition=edition, transactions=transactions,
                             trending=trending, matchups_by_week=matchups_by_week, previous_injury_statuses=previous_injury_statuses,
                             quotes=quotes or [], names=names, projections=projections, changes_since=changes_since)
