"""Discord Markdown renderer. Every number on the page comes from the fact sheet; the model supplies prose only."""

from __future__ import annotations

from commish.stats.models import (
    Award,
    DayFacts,
    InjuryFact,
    MatchupFact,
    PreviewFact,
    RaceOutcome,
    RaceRow,
    StandingRow,
    WeekFacts,
    fmt_points,
)
from commish.writer.schema import (
    AwardEntry,
    InjuryNote,
    MatchupRecap,
    Newsletter,
    NotebookIssue,
    PowerRankingEntry,
    Preview,
)

FOOTER = "-# Data: Sleeper as of {as_of}; provisional until stat corrections"
GAME_OF_WEEK_MARKER = " (Game of the Week)"
EDITION_LABELS = {
    "wed": "Wednesday",
    "thu": "Thursday",
    "fri": "Friday",
    "sat": "Saturday",
    "sun": "Sunday",
    "mon": "Monday",
}


def render_weekly(n: Newsletter, facts: WeekFacts) -> str:
    sections: list[str] = [f"# {n.headline.strip()}", n.lede.strip()]
    if facts.playoffs is not None and facts.playoffs.champion_roster_id is not None:
        sections.append(_champion_section(facts))
    sections.append(_review_section(n, facts))
    if facts.playoffs is not None:
        sections.append(_playoffs_section(n, facts))
    else:
        sections.append(_standings_section(n, facts))
        if facts.playoff_race is not None:
            sections.append(_race_section(facts))
        sections.append(_power_section(n, facts))
    sections.append(_awards_section(n, facts))
    sections.append(_transactions_section(n, facts))
    sections.append(_injury_section(n, facts))
    preview = _preview_section(n, facts)
    if preview:
        sections.append(preview)
    if n.closing.strip():
        sections.append(n.closing.strip())
    sections.append(FOOTER.format(as_of=facts.data_as_of))
    return _join_sections(sections)


FACTS_ONLY_NOTE = "Facts only: every number below is computed from Sleeper; the writing is left out."
NUMBERS_ONLY_LEDE = "Numbers only this week: every figure comes straight from Sleeper."


def render_fact_check(facts: WeekFacts) -> str:
    """The weekly issue's own layout and code-built numbers with every prose field left empty, so the figures can
    be checked against the Sleeper app before there is a model to write anything (or without paying for one)."""
    return render_weekly(numbers_only_newsletter(facts, headline=f"Week {facts.week} fact check", lede=FACTS_ONLY_NOTE), facts)


def numbers_only_newsletter(facts: WeekFacts, *, headline: str, lede: str) -> Newsletter:
    """A Newsletter with every prose field empty. Previews carry no pick: the margin bucket is the writer's call,
    and with no writer it would be invented."""
    return Newsletter(
        headline=headline,
        lede=lede,
        matchups=[MatchupRecap(matchup_id=m.matchup_id, winner_roster_id=m.winner_roster_id, loser_roster_id=m.loser_roster_id,
                               winner_score=m.winner_score, loser_score=m.loser_score, headline="", recap="")
                  for m in facts.matchups],
        game_of_week_matchup_id=next((m.matchup_id for m in facts.matchups if m.is_closest), 0),
        standings_note="",
        power_rankings=[PowerRankingEntry(rank=r.rank, roster_id=r.roster_id, blurb="") for r in facts.power_rankings],
        awards=[AwardEntry(key=a.key, roster_id=a.roster_id, line="") for a in facts.awards],
        transactions_note="",
        injury_notes=[InjuryNote(roster_id=i.roster_id, player_name=i.player.name, status=i.status, note="")
                      for i in facts.injuries],
        previews=[],
        closing="",
        storylines_for_next_issue=[],
    )


def render_notebook(n: NotebookIssue, day: DayFacts) -> str:
    label = EDITION_LABELS.get(day.edition, day.edition)
    sections: list[str] = [
        f"# {n.headline.strip()}",
        f"-# {day.league_name} notebook, Week {day.week}, {label}",
    ]
    previews = {p.matchup_id: p for p in day.previews}
    for item in n.items:
        head = f"## {item.subhead.strip()}"
        preview = previews.get(item.matchup_id) if item.matchup_id is not None else None
        if preview is not None:
            head += "\n" + preview_line(preview, day)
        sections.append(f"{head}\n\n{item.body.strip()}")
    sections.append(FOOTER.format(as_of=day.data_as_of))
    return _join_sections(sections)


# ----- helpers shared by sections -----


def _join_sections(sections: list[str]) -> str:
    return "\n\n".join(s for s in sections if s) + "\n"


def _name(facts: WeekFacts | DayFacts, roster_id: int | None) -> str:
    if roster_id is None:
        return "nobody"
    for m in facts.managers:
        if m.roster_id == roster_id:
            return m.name
    return f"Roster {roster_id}"


def score_line(m: MatchupFact, facts: WeekFacts) -> str:
    """Bold score line built only from the fact sheet, e.g. **Jesse 142.6, Jason 98.1**."""
    if m.is_tie or m.winner_roster_id is None or m.loser_roster_id is None:
        a, b = _name(facts, m.a.roster_id), _name(facts, m.b.roster_id)
        return f"**{a} {m.winner_score}, {b} {m.loser_score} (tie)**"
    winner, loser = _name(facts, m.winner_roster_id), _name(facts, m.loser_roster_id)
    return f"**{winner} {m.winner_score}, {loser} {m.loser_score}**"


def preview_line(p: PreviewFact, facts: WeekFacts | DayFacts) -> str:
    """Small-text line of computed facts for one matchup: records, streaks, projection, absences, idle starters."""
    a, b = _name(facts, p.roster_a), _name(facts, p.roster_b)
    parts = [f"{a} ({_record_streak(p.record_a, p.streak_a)}) vs {b} ({_record_streak(p.record_b, p.streak_b)})."]
    if p.projected_a is None or p.projected_b is None:
        parts.append("No projection yet.")
    elif p.favorite_roster_id is None or p.projected_margin is None:
        parts.append(f"Projected: {a} {fmt_points(p.projected_a)}, {b} {fmt_points(p.projected_b)}, even.")
    else:
        parts.append(f"Projected: {a} {fmt_points(p.projected_a)}, {b} {fmt_points(p.projected_b)}, "
                     f"{_name(facts, p.favorite_roster_id)} by {fmt_points(p.projected_margin)}.")
    by_status: dict[str, list[str]] = {}
    for absence in p.key_absences:
        by_status.setdefault(absence.status, []).append(f"{absence.player.name} ({_name(facts, absence.roster_id)})")
    for status, names in by_status.items():
        parts.append(f"{status}: {', '.join(names)}.")
    idle = [f"{name} ({a})" for name in p.idle_starters_a] + [f"{name} ({b})" for name in p.idle_starters_b]
    if idle:
        parts.append(f"Idle: {', '.join(idle)}.")
    return "-# " + " ".join(parts)


def _record_streak(record: str, streak: str) -> str:
    return record if streak in ("-", "") else f"{record}, {streak}"


# ----- weekly sections -----


def _review_section(n: Newsletter, facts: WeekFacts) -> str:
    recaps: dict[int, MatchupRecap] = {r.matchup_id: r for r in n.matchups}
    blocks = [f"## Week {facts.week} in review"]
    for m in facts.matchups:
        line = score_line(m, facts)
        if m.matchup_id == n.game_of_week_matchup_id:
            line += GAME_OF_WEEK_MARKER
        lines = [line]
        recap = recaps.get(m.matchup_id)
        if recap is not None:
            if recap.headline.strip():
                lines.append(f"**{recap.headline.strip()}**")
            if recap.recap.strip():
                lines.append(recap.recap.strip())
        blocks.append("\n".join(lines))
    median = _median_line(facts)
    if median:
        blocks.append(median)
    return "\n\n".join(blocks)


def _median_line(facts: WeekFacts) -> str | None:
    if not facts.is_median_league or not facts.median_results:
        return None
    median = fmt_points(facts.median_results[0].median)
    above = [_name(facts, r.roster_id) for r in facts.median_results if r.beat_median]
    below = [_name(facts, r.roster_id) for r in facts.median_results if not r.beat_median]
    parts = [f"League median: {median}."]
    if above:
        parts.append(f"Above it: {', '.join(above)}.")
    if below:
        parts.append(f"Below it: {', '.join(below)}.")
    return " ".join(parts)


def _standings_section(n: Newsletter, facts: WeekFacts) -> str:
    blocks = ["## Standings"]
    if facts.standings:
        blocks.append("```\n" + standings_table(facts.standings, facts) + "\n```")
    if (line := last_place_line(facts)):
        blocks.append(line)
    if n.standings_note.strip():
        blocks.append(n.standings_note.strip())
    return "\n\n".join(blocks)


def standings_table(rows: list[StandingRow], facts: WeekFacts) -> str:
    """Fixed-width table for a code block (Discord has no Markdown tables)."""
    header = ("#", "Manager", "W-L", "PF", "Strk", "Status")
    table = [header]
    for row in rows:
        table.append(
            (
                str(row.rank),
                _name(facts, row.roster_id),
                row.record.text,
                fmt_points(row.points_for),
                row.streak,
                row.playoff_status or "",
            )
        )
    widths = [max(len(r[i]) for r in table) for i in range(len(header))]
    lines = []
    for r in table:
        cells = [r[0].rjust(widths[0])] + [r[i].ljust(widths[i]) for i in range(1, len(header))]
        lines.append("  ".join(cells).rstrip())
    return "\n".join(lines)


def last_place_line(facts: WeekFacts) -> str | None:
    lp = facts.last_place
    if lp is None or lp.next_roster_id is None:
        return None
    parts = []
    if lp.games_behind_next:
        parts.append(f"{lp.games_behind_next} game{'' if lp.games_behind_next == 1 else 's'}")
    if lp.points_behind_next is not None:
        parts.append(f"{lp.points_behind_next:.2f} points")
    gap = " and ".join(parts) if parts else "just"
    verb = "finished" if lp.final else "sits"
    return f"**{lp.title}:** {_name(facts, lp.roster_id)} ({lp.record}) {verb} last, {gap} behind {_name(facts, lp.next_roster_id)}."


def _playoffs_section(n: Newsletter, facts: WeekFacts) -> str:
    """Both brackets, this week's games with scores from the matchups, next week's games, the champion."""
    po = facts.playoffs
    assert po is not None
    by_id = {m.matchup_id: m for m in facts.matchups}
    lines = ["## Playoffs", "", facts.playoff_note, ""]
    for g in po.this_week:
        m = by_id.get(g.matchup_id) if g.matchup_id is not None else None
        label = g.label
        if len(g.weeks) > 1:  # a two-week round: say which leg, so a half-time score never reads as the result
            label = f"{label}, week {g.weeks.index(facts.week) + 1} of {len(g.weeks)}"
        if m is not None:
            lines.append(f"**{label}:** {score_line(m, facts).strip('*')}.")
        else:
            lines.append(f"**{label}:** {_side(facts, g.roster_a, g.source_a)} vs {_side(facts, g.roster_b, g.source_b)}.")
    if po.next_week:
        games = "; ".join(f"{g.label}, {_side(facts, g.roster_a, g.source_a)} vs {_side(facts, g.roster_b, g.source_b)}" for g in po.next_week)
        lines.extend(["", f"Next week: {games}."])
    if (last := last_place_line(facts)):
        lines.extend(["", last])
    if facts.commissioner_note and po.champion_roster_id is None:  # the finale prints it under the champion instead
        lines.extend(["", f"**Commissioner's note:** {facts.commissioner_note}"])
    if n.standings_note.strip():
        lines.extend(["", n.standings_note.strip()])
    return "\n".join(lines)


def _champion_section(facts: WeekFacts) -> str:
    """The league-winner announcement: champion, the run that won it, the other placings, the commissioner's word."""
    po = facts.playoffs
    assert po is not None and po.champion_roster_id is not None
    lines = ["## \U0001F3C6 Champion", "",
             f"**{_name(facts, po.champion_roster_id)}** wins the {facts.season} {facts.league_name} championship."]
    if po.champion_run:
        lines.extend([""] + po.champion_run)
    placings = []
    if po.third_place_roster_id is not None:
        placings.append(f"Third place: {_name(facts, po.third_place_roster_id)}.")
    if po.consolation_winner_roster_id is not None:
        placings.append(f"Consolation winner: {_name(facts, po.consolation_winner_roster_id)}.")
    if placings:
        lines.extend(["", " ".join(placings)])
    if facts.commissioner_note:
        lines.extend(["", f"**Commissioner's note:** {facts.commissioner_note}"])
    return "\n".join(lines)


def _side(facts: WeekFacts, roster_id: int | None, source: str | None) -> str:
    return _name(facts, roster_id) if roster_id is not None else (source or "to be decided")


def _share(count: int, total: int) -> str:
    """A percentage that never claims certainty it lacks: 998 of 1,000 is ">99%", not "100%"."""
    share = 100 * count / total
    if share < 1:
        return "<1%"
    if share > 99:
        return ">99%"
    return f"{round(share)}%"


def _race_outcome(o: RaceOutcome) -> str:
    if o.made_it == o.endings:
        return "in"
    if o.missed == o.endings:
        return "out"
    return ", ".join(f"{label} {_share(count, o.endings)}"
                     for label, count in (("in", o.made_it), ("on points", o.on_points), ("out", o.missed)) if count)


def _race_line(row: RaceRow) -> str:
    """Best record first. Certain-in records at the top merge into "2-1 or better: in", certain-out records at
    the bottom into "1-2 or worse: out", and a team only its best record can save gets one clause."""
    outs = row.outcomes

    def rec(o: RaceOutcome) -> str:
        return f"{o.wins}-{o.losses}"

    alive = [o for o in outs if o.missed < o.endings]
    if len(alive) == 1 and alive[0] is outs[0] and len(outs) > 1:
        top = outs[0]
        return f"only {rec(top)} gets in." if top.made_it == top.endings else f"only {rec(top)} keeps it alive: {_race_outcome(top)}."
    lead = 0
    while lead < len(outs) and outs[lead].made_it == outs[lead].endings:
        lead += 1
    tail = len(outs)
    while tail > lead and outs[tail - 1].missed == outs[tail - 1].endings:
        tail -= 1
    sentences = []
    if lead:
        sentences.append(f"{rec(outs[lead - 1])}{' or better' if lead > 1 else ''}: in.")
    sentences += [f"{rec(o)}: {_race_outcome(o)}." for o in outs[lead:tail]]
    if tail < len(outs):
        sentences.append(f"{rec(outs[tail])}{' or worse' if len(outs) - tail > 1 else ''}: out.")
    return " ".join(sentences)


def _race_section(facts: WeekFacts) -> str:
    race = facts.playoff_race
    assert race is not None
    weeks = f"{race.weeks_left} week{'' if race.weeks_left == 1 else 's'} left"
    lines = ["## Playoff race",
             f"-# {weeks}, {race.spots} of {race.teams} make it. Every way the last {race.games_left} games "
             + (f"and the median can go, all {race.endings:,} of them, with every order of each week's scores equally "
                "likely." if race.median else f"can go, all {race.endings:,} of them, each game a coin flip.")
             + " \"On points\" means level on wins for the last spot, settled by points for.",
             ""]
    lines += [f"**{_name(facts, row.roster_id)} ({row.record}):** {_race_line(row)}" for row in race.rows]
    settled = [(label, ids) for label, ids in (("Clinched", race.clinched),
                                                ("Safe unless it comes down to points", race.tiebreak_only),
                                                ("Eliminated", race.eliminated)) if ids]
    if settled:
        lines += ["", "-# " + " ".join(f"{label}: {', '.join(_name(facts, r) for r in ids)}." for label, ids in settled)]
    return "\n".join(lines)


def _power_section(n: Newsletter, facts: WeekFacts) -> str:
    from commish.stats.rankings import luck_verdict

    entries: dict[int, PowerRankingEntry] = {e.roster_id: e for e in n.power_rankings}
    records = {row.roster_id: row.record.text for row in facts.standings}
    lines = ["## Power rankings", ""]
    for row in sorted(facts.power_rankings, key=lambda r: r.rank):
        if row.previous_rank is None:
            move = ""
        elif row.trend > 0:
            move = f" (up {row.trend})"
        elif row.trend < 0:
            move = f" (down {-row.trend})"
        else:
            move = " (same)"
        entry = entries.get(row.roster_id)
        blurb = f" {entry.blurb.strip()}" if entry is not None and entry.blurb.strip() else ""
        record = f", {records[row.roster_id]}" if row.roster_id in records else ""
        all_play = f", all-play {row.all_play}: {luck_verdict(row.luck)}" if row.all_play else ""
        if all_play and blurb:
            blurb = "." + blurb
        lines.append(f"{row.rank}. **{_name(facts, row.roster_id)}**{move}{record}{all_play}{blurb}")
    if facts.ranking_disagreement:
        lines.extend(["", facts.ranking_disagreement])
    if facts.commissioner_note:
        lines.extend(["", f"**Commissioner's eye test:** {facts.commissioner_note}"])
    return "\n".join(lines)


def _awards_section(n: Newsletter, facts: WeekFacts) -> str:
    entries: dict[str, AwardEntry] = {e.key: e for e in n.awards}
    lines = ["## Awards", ""]
    for award in facts.awards:
        lines.append(f"- **{award.title}**: {_award_line(award, entries.get(award.key))}")
    if not facts.awards:
        lines.append("No awards this week.")
    return "\n".join(lines)


def _award_line(award: Award, entry: AwardEntry | None) -> str:
    if entry is not None and entry.line.strip():
        return entry.line.strip()
    return award.detail or award.value


def _transactions_section(n: Newsletter, facts: WeekFacts) -> str:
    blocks = ["## Transactions"]
    if facts.transactions:
        blocks.append("\n".join(f"- {t.summary}" for t in facts.transactions))
    if n.transactions_note.strip():
        blocks.append(n.transactions_note.strip())
    elif not facts.transactions:
        blocks.append("No moves this week.")
    return "\n\n".join(blocks)


def _injury_section(n: Newsletter, facts: WeekFacts) -> str:
    notes: dict[tuple[int, str], InjuryNote] = {(i.roster_id, i.player_name.strip().lower()): i for i in n.injury_notes}
    lines = ["## Injury report", ""]
    for inj in facts.injuries:
        note = notes.get((inj.roster_id, inj.player.name.strip().lower()))
        lines.append(f"- {injury_line(inj, facts)}" + (f" {note.note.strip()}" if note and note.note.strip() else ""))
    if not facts.injuries:
        lines.append("No injuries to report.")
    return "\n".join(lines)


def injury_line(inj: InjuryFact, facts: WeekFacts | DayFacts) -> str:
    details = ", ".join(part for part in (inj.status, inj.body_part, inj.practice) if part)
    return f"**{inj.player.name}** ({_name(facts, inj.roster_id)}): {details}."


def _preview_section(n: Newsletter, facts: WeekFacts) -> str | None:
    if not facts.previews:
        return None
    title = f"## Week {facts.next_week} preview" if facts.next_week is not None else "## Next week preview"
    previews: dict[int, Preview] = {p.matchup_id: p for p in n.previews}
    blocks = [title]
    for p in facts.previews:
        blocks.append(_preview_block(p, previews.get(p.matchup_id), facts))
    return "\n\n".join(blocks)


def _preview_block(p: PreviewFact, entry: Preview | None, facts: WeekFacts) -> str:
    a, b = _name(facts, p.roster_a), _name(facts, p.roster_b)
    lines = [f"**{a} ({p.record_a}) vs {b} ({p.record_b})**"]
    projected = _projected_line(p, a, b, facts)
    if projected:
        lines.append(projected)
    if entry is not None:
        if entry.storyline.strip():
            lines.append(entry.storyline.strip())
        pick = f"Pick: {_name(facts, entry.predicted_winner_roster_id)} ({entry.margin_bucket})"
        if entry.upset_reason and entry.upset_reason.strip():
            pick += f". {entry.upset_reason.strip()}"
        lines.append(pick)
    return "\n".join(lines)


def _projected_line(p: PreviewFact, a: str, b: str, facts: WeekFacts) -> str | None:
    if p.projected_a is None or p.projected_b is None:
        return None
    line = f"Projected: {a} {fmt_points(p.projected_a)}, {b} {fmt_points(p.projected_b)}"
    if p.favorite_roster_id is not None and p.projected_margin is not None:
        line += f" ({_name(facts, p.favorite_roster_id)} by {fmt_points(p.projected_margin)})"
    return line
