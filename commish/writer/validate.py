"""Fact-sheet validation of model output. Structured mirrors are checked first (ids, scores, ranks),
then prose is scanned for figures, player names, and quotations that the fact sheet cannot back up."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from commish.stats.models import DayFacts, PlayerLine, WeekFacts, fmt_points
from commish.writer.schema import Newsletter, NotebookIssue


@dataclass(frozen=True)
class Violation:
    section: str
    message: str
    excerpt: str | None = None


# "142.6-98.1", "5-2", "5-2-1"; never part of a longer digit run and never a 4-digit year.
# Each number pattern refuses a following digit or ".digit" (the number goes on) but not a bare full stop:
# "(?![\d.])" made every figure that ended a sentence invisible, so "scored 777.77." was never checked.
SCORE_TOKEN_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,2})?-\d{1,3}(?:\.\d{1,2})?(?:-\d{1,3})?)(?!\d|\.\d)")
SCORE_SUFFIX_RE = re.compile(r"-(game|week|win|team|year|round|seed|point|man|time|yard)", re.IGNORECASE)
DECIMAL_RE = re.compile(r"(?<![\d.])(\d+\.\d+)(?!\d|\.\d)")
DOUBLE_QUOTE_RE = re.compile(r'"([^"]+)"|“([^”]+)”')
# An integer immediately before a stat word is a claim about a box score, so it must come from a
# stat line in the fact sheet. Numbers with no stat word after them (weeks, ranks, counts of
# managers) are not stat claims and are left alone.
STAT_FIGURE_RE = re.compile(
    r"(?<![\d.])(\d{1,4})\s+(yards?|yds?|touchdowns?|tds?|receptions?|recs?|catches|targets?|"
    r"carries|carry|attempts?|completions?|sacks?|interceptions?|ints?|field goals?|fgs?)\b",
    re.IGNORECASE,
)
# Quotation marks next to one of these verbs are reporting speech, however short the span.
ATTRIBUTION_RE = re.compile(
    r"\b(said|says|wrote|writes|posted|posts|replied|replies|asked|asks|added|adds|joked|jokes|"
    r"declared|declares|put it|according to|texted|messaged)\b",
    re.IGNORECASE,
)
ATTRIBUTION_LOOKBEHIND = 60
ATTRIBUTION_LOOKAHEAD = 30

# Bare integers: point totals, margins, FAAB bids, streak lengths, counts. Checked against the same
# fact-sheet values as decimals, because "Jesse scored 300 points" is as false as "300.4".
INTEGER_RE = re.compile(r"(?<![\d.\-])(\d{1,4})(?!\d|\.\d|-\d)")
# The style guide asks for spelled-out counts ("seventh straight win"), so words must be checked too.
WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
    "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13,
    "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
    "nineteenth": 19, "twentieth": 20,
}
WORD_NUMBER_RE = re.compile(r"\b(" + "|".join(WORD_NUMBERS) + r")\b", re.IGNORECASE)
_COUNT = r"(\d{1,3}|" + "|".join(WORD_NUMBERS) + r")"
# A streak claim is checked against the standings, not just against every number in the fact sheet:
# the length is often a point value somewhere, which would let a wrong streak through.
STREAK_RE = re.compile(_COUNT + r"[\s-]+(?:straight|consecutive|in a row|game (?:winning|losing) streak)", re.IGNORECASE)
STREAK_TEXT_RE = re.compile(r"^([WLT])(\d+)$")
# Likewise a count of roster moves is checked against the transactions the fact sheet actually holds.
TRANSACTION_COUNT_RE = re.compile(
    _COUNT + r"\s+(?:waiver claims?|roster moves?|moves?|trades?|pickups?|adds?|drops?|transactions?)", re.IGNORECASE)
# Injury wording may only use words the fact sheet supplies. Anything else is invented medical news
# about a real person.
INJURY_WORD_RE = re.compile(
    r"\b(tore|torn|ruptured?|fractured?|broke|broken|sprained?|strained?|dislocated?|concussions?|"
    r"surgery|acl|mcl|pcl|achilles|hamstrings?|groins?|quads?|calves|calf|labrum|meniscus|"
    r"season-ending|career-ending)\b", re.IGNORECASE)
# An invented person is caught by the strongest available signal: a capitalised word acting like a
# manager. Flagging every unknown capitalised word instead would block issues over ordinary prose.
MANAGER_VERBS = (
    "leads|led|beat|beats|won|wins|lost|loses|scored|scores|benched|benches|started|starts|sits|sat|"
    "trails|faces|hosts|travels|claimed|claims|dropped|drops|traded|trades|added|adds|picked|picks|"
    "rolled|rolls|survived|survives|edged|edges|routed|routs|crushed|crushes|held|holds|needs|needed"
)
NAMED_ACTOR_RE = re.compile(r"\b([A-Z][a-zA-Z'\-]+)\s+(?:" + MANAGER_VERBS + r")\b")
# Capitalised words a newsletter legitimately uses that are not people.
NAME_STOPWORDS = {
    "the", "and", "but", "for", "with", "from", "week", "weeks", "game", "games", "day", "night",
    "season", "playoffs", "playoff", "bench", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday", "january", "february", "march", "april", "june", "july",
    "august", "september", "october", "november", "december", "nfl", "sleeper", "discord",
    "commish", "report", "league", "out", "doubtful", "questionable", "faab", "waiver", "waivers",
    "trade", "top", "next", "this", "last", "his", "her", "their", "that", "there", "here",
    "after", "before", "back", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "both", "all", "every", "still", "now", "then", "when", "while", "meanwhile",
    "instead", "not", "never", "starting", "start", "win", "wins", "won", "loss", "losses", "lost",
    "points", "point", "quarterback", "running", "wide", "receiver", "tight", "end", "kicker",
    "defense", "flex", "commissioner", "manager", "managers", "owner", "team", "teams",
    "standings", "rankings", "power", "award", "awards", "injury", "notebook", "correction",
    "corrected", "pick", "picks", "matchup", "matchups", "preview", "recap", "closing", "data",
    "provisional", "median", "division", "streak", "bye", "his", "she", "they", "you", "everyone",
}
DIGIT_RE = re.compile(r"\d")

DECIMAL_TOLERANCE = 0.05
QUOTE_MIN_WORDS = 5  # an unattributed span this long reads as a quotation even without a verb
MIN_NAME_LENGTH = 4
EXCERPT_WIDTH = 40


# ----- helpers -----


def _excerpt(text: str, needle: str) -> str:
    index = text.find(needle)
    if index < 0:
        return text[:EXCERPT_WIDTH]
    start = max(0, index - EXCERPT_WIDTH // 2)
    end = min(len(text), index + len(needle) + EXCERPT_WIDTH // 2)
    return text[start:end].strip()


def _walk_strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


def _walk_numbers(value: object) -> Iterable[float]:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        yield float(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_numbers(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_numbers(item)


def _score_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in SCORE_TOKEN_RE.finditer(text):
        if SCORE_SUFFIX_RE.match(text, match.end()):
            continue
        tokens.append(match.group(1))
    return tokens


def _strip_decimals(text: str) -> str:
    return DECIMAL_RE.sub(" ", text)


def _strip_score_tokens(text: str) -> str:
    return SCORE_TOKEN_RE.sub(" ", text)


def _has_word_boundary_match(name: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None


@dataclass
class _Facts:
    """Everything the prose checks need, precomputed once per validation."""

    allowed_score_tokens: set[str]
    allowed_values: list[float]
    rostered_player_names: set[str]
    manager_names: set[str]
    quote_texts: list[str]
    stat_figures: set[int]
    streak_lengths: set[int]
    transaction_counts: set[int]
    injury_words: set[str]
    known_name_words: set[str]
    values_by_manager: dict[str, set[float]]


def _reversed_line(line: str) -> str:
    parts = line.split("-")
    return "-".join(reversed(parts)) if len(parts) == 2 else line


def _player_names(lines: Iterable[PlayerLine | None]) -> set[str]:
    return {line.name for line in lines if line is not None}


def _nfl_teams(dump: object) -> set[str]:
    """Every nfl_team abbreviation the fact sheet mentions, so 'CIN' and 'Bengals' are not invented."""
    teams: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, dict):
            team = value.get("nfl_team")
            if isinstance(team, str) and team:
                teams.add(team)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(dump)
    return teams


def _stat_figures(dump: object) -> set[int]:
    """Every integer appearing in a stat_line, the only box-score figures the writer may repeat."""
    figures: set[int] = set()
    for line in _walk_stat_lines(dump):
        figures.update(int(n) for n in re.findall(r"\d+", line))
    return figures


def _walk_stat_lines(value: object) -> Iterable[str]:
    if isinstance(value, dict):
        text = value.get("stat_line")
        if isinstance(text, str) and text:
            yield text
        for item in value.values():
            yield from _walk_stat_lines(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_stat_lines(item)


def _season_years(season: str) -> list[float]:
    """The season as a number, plus the calendar year the season rolls into."""
    if not season.isdigit():
        return []
    year = int(season)
    return [float(year), float(year + 1)]



# Split only where a period is followed by space, so "101.00" stays one number.
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
SCORE_LIKE_MIN = 50.0  # below this a number is a week, a rank or a count, not a fantasy score


def _manager_values(facts) -> dict[str, set[float]]:
    """Point totals that belong to each manager, so a real score cannot be pinned on the wrong one."""
    out: dict[str, set[float]] = {m.name: set() for m in facts.managers}
    by_id = {m.roster_id: m.name for m in facts.managers}
    for m in facts.matchups:
        for team in (m.a, m.b):
            name = by_id.get(team.roster_id)
            if name is None:
                continue
            out[name].update(v for v in (team.points, team.bench_points, team.optimal_points, team.points_left_on_bench,
                                         m.margin) if v is not None)
            out[name].update(p.points for p in team.starters)
            out[name].update(p.points for p in (team.worst_starter, team.best_bench_player) if p)
    for row in facts.standings:
        name = by_id.get(row.roster_id)
        if name:
            out[name].update({row.points_for, row.points_against})
    for p in facts.previews:
        for rid, proj in ((p.roster_a, p.projected_a), (p.roster_b, p.projected_b)):
            name = by_id.get(rid)
            if name and proj is not None:
                out[name].add(proj)
    for r in getattr(facts, "median_results", []) or []:  # the median is league-wide, so it belongs to everyone
        name = by_id.get(r.roster_id)
        if name:
            out[name].update({r.points, r.median})
    lp = getattr(facts, "last_place", None)
    if lp is not None:  # the gap is a fact about both ends of it
        for rid in (lp.roster_id, lp.next_roster_id):
            name = by_id.get(rid)
            if name:
                out[name].add(lp.points_for)
                if lp.points_behind_next is not None:
                    out[name].add(lp.points_behind_next)
    return out


def _day_manager_values(day) -> dict[str, set[float]]:
    """The notebook's per-manager numbers: projections and margins from the previews, and live points from the
    Monday open matchups. An empty set here rejected every true projection in a one-manager sentence."""
    out: dict[str, set[float]] = {m.name: set() for m in day.managers}
    by_id = {m.roster_id: m.name for m in day.managers}
    for p in day.previews:
        for rid, proj in ((p.roster_a, p.projected_a), (p.roster_b, p.projected_b)):
            name = by_id.get(rid)
            if name is None:
                continue
            if proj is not None:
                out[name].add(proj)
            if p.projected_margin is not None:
                out[name].add(p.projected_margin)
    for om in day.open_matchups:
        for rid, pts in ((om.roster_a, om.points_a), (om.roster_b, om.points_b)):
            name = by_id.get(rid)
            if name:
                out[name].add(pts)
    return out


def _check_manager_attribution(section: str, text: str, index: _Facts) -> list[Violation]:
    out: list[Violation] = []
    for sentence in SENTENCE_SPLIT_RE.split(text):
        named = [n for n in index.values_by_manager if re.search(rf"\b{re.escape(n)}\b", sentence)]
        if len(named) != 1:
            continue
        name = named[0]
        owned = index.values_by_manager[name]
        for raw in DECIMAL_RE.findall(_strip_score_tokens(sentence)):
            value = float(raw)
            if value >= SCORE_LIKE_MIN and not any(abs(value - v) <= DECIMAL_TOLERANCE for v in owned):
                out.append(Violation(section, f"figure {raw} is not one of {name}'s numbers in the fact sheet",
                                     _excerpt(text, raw)))
    return out


def _streak_lengths(rows) -> set[int]:
    lengths = {0, 1}  # "first straight win" and "no streak" are always sayable
    for row in rows:
        m = STREAK_TEXT_RE.match(row.streak or "")
        if m:
            lengths.add(int(m.group(2)))
    return lengths


def _transaction_counts(transactions) -> set[int]:
    per_roster: dict[int, int] = {}
    for t in transactions:
        for rid in t.roster_ids:
            per_roster[rid] = per_roster.get(rid, 0) + 1
    return {0, len(transactions)} | set(per_roster.values())


def _words(*texts) -> set[str]:
    out: set[str] = set()
    for text in texts:
        if text:
            out.update(re.findall(r"[A-Za-z]+", str(text).lower()))
    return out


def _injury_words(injuries) -> set[str]:
    out: set[str] = set()
    for i in injuries:
        out |= _words(i.status, i.body_part, i.practice, i.note, i.player.injury_status)
    return out


def _name_words(names) -> set[str]:
    out: set[str] = set()
    for name in names:
        out.update(part for part in re.findall(r"[A-Za-z']+", name or "") if len(part) > 2)
    return out


def _week_index(facts: WeekFacts) -> _Facts:
    # What the prompt shows is what may be cited: the fetch time and the eye test are not facts, and a figure that
    # matched the clock (built at 09:44:47.003, an invented "$47" passed) or the commissioner's opinion is no proof.
    dump = facts.model_dump(mode="json", exclude={"data_as_of", "commissioner_note"})
    tokens: set[str] = set()
    values = list(_walk_numbers(dump)) + _season_years(facts.season)
    for text in _walk_strings(dump):
        tokens.update(_score_tokens(text))
        values.extend(float(d) for d in DECIMAL_RE.findall(text))
    for m in facts.matchups:
        tokens.add(m.score_line)
        tokens.add(_reversed_line(m.score_line))
        tokens.add(f"{m.winner_score}-{m.loser_score}")
        tokens.add(f"{m.loser_score}-{m.winner_score}")
    for row in facts.standings:
        tokens.add(row.record.text)
    for p in facts.previews:
        tokens.add(p.record_a)
        tokens.add(p.record_b)

    names: set[str] = set()
    for m in facts.matchups:
        for team in (m.a, m.b):
            names |= _player_names(team.starters)
            names |= _player_names(team.top_performers)
            names |= _player_names([team.worst_starter, team.best_bench_player])
    names |= _player_names(i.player for i in facts.injuries)
    for t in facts.transactions:
        names |= {mv.player_name for mv in t.adds} | {mv.player_name for mv in t.drops}
    for p in facts.previews:
        names |= _player_names(i.player for i in p.key_absences)

    return _Facts(
        allowed_score_tokens=tokens,
        allowed_values=values,
        rostered_player_names=names,
        manager_names={m.name for m in facts.managers},
        quote_texts=[q.text for q in facts.quotes],
        stat_figures=_stat_figures(dump),
        streak_lengths=_streak_lengths(facts.standings),
        transaction_counts=_transaction_counts(facts.transactions),
        injury_words=_injury_words(facts.injuries),
        values_by_manager=_manager_values(facts),
        known_name_words=_name_words(names | {m.name for m in facts.managers} | {m.team_name for m in facts.managers}
                                     | {t for t in _nfl_teams(dump)}),
    )


def _day_index(day: DayFacts) -> _Facts:
    dump = day.model_dump(mode="json", exclude={"data_as_of"})  # the fetch time is not a fact (see _week_index)
    tokens: set[str] = set()
    values = list(_walk_numbers(dump)) + _season_years(day.season)
    for text in _walk_strings(dump):
        tokens.update(_score_tokens(text))
        values.extend(float(d) for d in DECIMAL_RE.findall(text))
    for om in day.open_matchups:
        line = f"{fmt_points(om.points_a)}-{fmt_points(om.points_b)}"
        tokens.add(line)
        tokens.add(_reversed_line(line))

    names: set[str] = set()
    names |= _player_names(c.player for c in day.injury_changes)
    names |= _player_names(a.player for a in day.lineup_alerts)
    for t in day.transactions:
        names |= {mv.player_name for mv in t.adds} | {mv.player_name for mv in t.drops}
    names |= {t.player_name for t in day.trending}
    for om in day.open_matchups:
        names |= set(om.starters_remaining_a) | set(om.starters_remaining_b)

    return _Facts(
        allowed_score_tokens=tokens,
        allowed_values=values,
        rostered_player_names=names,
        manager_names={m.name for m in day.managers},
        quote_texts=[q.text for q in day.quotes],
        stat_figures=_stat_figures(dump),
        streak_lengths=set(range(0, 19)),  # a notebook has no standings to check a streak against
        transaction_counts=_transaction_counts(day.transactions),
        injury_words=_injury_words(day.lineup_alerts) | {c.new_status.lower() for c in day.injury_changes if c.new_status},
        values_by_manager=_day_manager_values(day),
        known_name_words=_name_words(names | {m.name for m in day.managers} | {m.team_name for m in day.managers}
                                     | {t for t in _nfl_teams(dump)}),
    )


# ----- prose checks -----


def _known_value(value: float, index: _Facts) -> bool:
    if any(abs(value - allowed) <= DECIMAL_TOLERANCE for allowed in index.allowed_values):
        return True
    return value.is_integer() and int(value) in index.stat_figures


def _check_numbers(section: str, text: str, index: _Facts) -> list[Violation]:
    out: list[Violation] = []
    for token in _score_tokens(text):
        if token not in index.allowed_score_tokens:
            out.append(Violation(section, f"score-like figure {token!r} is not a fact-sheet score line or record", _excerpt(text, token)))
    remainder = _strip_score_tokens(text)
    for raw in DECIMAL_RE.findall(remainder):
        if not _known_value(float(raw), index):
            out.append(Violation(section, f"figure {raw} does not appear in the fact sheet", _excerpt(text, raw)))
    for raw in INTEGER_RE.findall(_strip_decimals(remainder)):
        if not _known_value(float(raw), index):
            out.append(Violation(section, f"figure {raw} does not appear in the fact sheet", _excerpt(text, raw)))
    for word in WORD_NUMBER_RE.findall(remainder):
        if not _known_value(float(WORD_NUMBERS[word.lower()]), index):
            out.append(Violation(section, f"count {word!r} ({WORD_NUMBERS[word.lower()]}) does not appear in the fact sheet",
                                 _excerpt(text, word)))
    return out


def _check_player_names(section: str, text: str, index: _Facts, known_player_names: set[str]) -> list[Violation]:
    out: list[Violation] = []
    for name in known_player_names:
        if len(name) < MIN_NAME_LENGTH or name in index.rostered_player_names or name in index.manager_names:
            continue
        if name in text and _has_word_boundary_match(name, text):
            out.append(Violation(section, f"player {name!r} is not on a league roster in the fact sheet", _excerpt(text, name)))
    return out


def _is_attributed(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - ATTRIBUTION_LOOKBEHIND):start]
    after = text[end:end + ATTRIBUTION_LOOKAHEAD]
    return bool(ATTRIBUTION_RE.search(before) or ATTRIBUTION_RE.search(after))


def _as_count(raw: str) -> int | None:
    if raw.isdigit():
        return int(raw)
    return WORD_NUMBERS.get(raw.lower())


def _check_streaks(section: str, text: str, index: _Facts) -> list[Violation]:
    out: list[Violation] = []
    for raw in STREAK_RE.findall(text):
        count = _as_count(raw)
        if count is not None and count not in index.streak_lengths:
            out.append(Violation(section, f"streak of {count} does not match any streak in the standings", _excerpt(text, raw)))
    return out


def _check_transaction_counts(section: str, text: str, index: _Facts) -> list[Violation]:
    out: list[Violation] = []
    for raw in TRANSACTION_COUNT_RE.findall(text):
        count = _as_count(raw)
        if count is not None and count not in index.transaction_counts:
            out.append(Violation(section, f"count of {count} transactions does not match the fact sheet's moves", _excerpt(text, raw)))
    return out


def _check_injury_words(section: str, text: str, index: _Facts) -> list[Violation]:
    out: list[Violation] = []
    for word in INJURY_WORD_RE.findall(text):
        if word.lower() not in index.injury_words:
            out.append(Violation(section, f"injury wording {word!r} does not appear in the fact sheet", _excerpt(text, word)))
    return out


def _check_unknown_names(section: str, text: str, index: _Facts) -> list[Violation]:
    """A capitalised word that is not a manager, a rostered player, an NFL team or ordinary newsletter
    vocabulary is an invented person."""
    out: list[Violation] = []
    for word in NAMED_ACTOR_RE.findall(text):
        if word.lower() in NAME_STOPWORDS or word in index.known_name_words:
            continue
        out.append(Violation(section, f"{word!r} acts like a manager but is not one in the fact sheet", _excerpt(text, word)))
    return out


def _check_stat_figures(section: str, text: str, index: _Facts) -> list[Violation]:
    out: list[Violation] = []
    for match in STAT_FIGURE_RE.finditer(text):
        figure = int(match.group(1))
        if figure not in index.stat_figures:
            out.append(Violation(section, f"box-score figure {match.group(0)!r} does not appear in any stat line in the fact sheet",
                                 _excerpt(text, match.group(0))))
    return out


def quote_appears(text: str, quote: str) -> bool:
    """True when `text` quotes any part of `quote`, by the same rule the validator accepts one: a quoted
    span that is a substring of a stored reply, and either attributed or long enough to read as a quotation.
    A veto has to use this, not an exact search, or a quoted fragment survives being withdrawn."""
    for match in DOUBLE_QUOTE_RE.finditer(text):
        quoted = (match.group(1) or match.group(2) or "").strip()
        if not quoted:
            continue
        if len(quoted.split()) < QUOTE_MIN_WORDS and not _is_attributed(text, match.start(), match.end()):
            continue
        if quoted in quote:
            return True
    return False


def _check_quotes(section: str, text: str, index: _Facts) -> list[Violation]:
    out: list[Violation] = []
    for match in DOUBLE_QUOTE_RE.finditer(text):
        quoted = (match.group(1) or match.group(2) or "").strip()
        if len(quoted.split()) < QUOTE_MIN_WORDS and not _is_attributed(text, match.start(), match.end()):
            continue
        if not any(quoted in q for q in index.quote_texts):
            out.append(Violation(section, "quotation is not verbatim from the fact sheet's quotes", quoted[:EXCERPT_WIDTH * 2]))
    return out


def _check_prose(section: str, text: str, index: _Facts, known_player_names: set[str]) -> list[Violation]:
    return (
        _check_numbers(section, text, index)
        + _check_stat_figures(section, text, index)
        + _check_streaks(section, text, index)
        + _check_transaction_counts(section, text, index)
        + _check_injury_words(section, text, index)
        + _check_unknown_names(section, text, index)
        + _check_manager_attribution(section, text, index)
        + _check_player_names(section, text, index, known_player_names)
        + _check_quotes(section, text, index)
    )


def _check_storylines(section: str, storylines: list[str], index: _Facts, known_player_names: set[str]) -> list[Violation]:
    out: list[Violation] = []
    for line in storylines:
        if DIGIT_RE.search(line):
            out.append(Violation(section, "storylines must contain no digits", line[:EXCERPT_WIDTH]))
        out.extend(_check_player_names(section, line, index, known_player_names))
    return out


# ----- weekly structured checks -----


def _check_matchups(n: Newsletter, facts: WeekFacts) -> list[Violation]:
    out: list[Violation] = []
    by_id = {m.matchup_id: m for m in facts.matchups}
    seen: dict[int, int] = {}
    for recap in n.matchups:
        section = f"matchups[{recap.matchup_id}]"
        seen[recap.matchup_id] = seen.get(recap.matchup_id, 0) + 1
        fact = by_id.get(recap.matchup_id)
        if fact is None:
            out.append(Violation(section, f"matchup_id {recap.matchup_id} is not in the fact sheet"))
            continue
        if recap.winner_roster_id != fact.winner_roster_id:
            out.append(Violation(section, f"winner_roster_id must be {fact.winner_roster_id}"))
        if recap.loser_roster_id != fact.loser_roster_id:
            out.append(Violation(section, f"loser_roster_id must be {fact.loser_roster_id}"))
        if recap.winner_score != fact.winner_score:
            out.append(Violation(section, f"winner_score must be {fact.winner_score!r}", recap.winner_score))
        if recap.loser_score != fact.loser_score:
            out.append(Violation(section, f"loser_score must be {fact.loser_score!r}", recap.loser_score))
        has_line = fact.score_line in recap.recap
        has_both = fact.winner_score in recap.recap and fact.loser_score in recap.recap
        if not (has_line or has_both):
            out.append(Violation(section, f"recap must contain the score line {fact.score_line!r}", recap.recap[:EXCERPT_WIDTH]))
    for matchup_id, count in seen.items():
        if count > 1 and matchup_id in by_id:
            out.append(Violation("matchups", f"matchup_id {matchup_id} appears {count} times; expected once"))
    for matchup_id in by_id:
        if matchup_id not in seen:
            out.append(Violation("matchups", f"matchup_id {matchup_id} is missing"))
    if n.game_of_week_matchup_id not in by_id:
        out.append(Violation("game_of_week_matchup_id", f"matchup_id {n.game_of_week_matchup_id} is not in the fact sheet"))
    return out


def _check_power_rankings(n: Newsletter, facts: WeekFacts) -> list[Violation]:
    expected = sorted((row.rank, row.roster_id) for row in facts.power_rankings)
    actual = sorted((entry.rank, entry.roster_id) for entry in n.power_rankings)
    if expected == actual:
        return []
    missing = [pair for pair in expected if pair not in actual]
    extra = [pair for pair in actual if pair not in expected]
    parts = []
    if missing:
        parts.append("missing " + ", ".join(f"rank {r} roster {rid}" for r, rid in missing))
    if extra:
        parts.append("unexpected " + ", ".join(f"rank {r} roster {rid}" for r, rid in extra))
    return [Violation("power_rankings", "ranks and roster_ids must match the fact sheet: " + "; ".join(parts))]


def _check_awards(n: Newsletter, facts: WeekFacts) -> list[Violation]:
    out: list[Violation] = []
    expected = {a.key: a.roster_id for a in facts.awards}
    seen: dict[str, int] = {}
    for entry in n.awards:
        section = f"awards[{entry.key}]"
        seen[entry.key] = seen.get(entry.key, 0) + 1
        if entry.key not in expected:
            out.append(Violation(section, f"award key {entry.key!r} is not in the fact sheet"))
        elif entry.roster_id != expected[entry.key]:
            out.append(Violation(section, f"roster_id must be {expected[entry.key]}"))
    for key, count in seen.items():
        if count > 1 and key in expected:
            out.append(Violation("awards", f"award {key!r} appears {count} times; expected once"))
    for key in expected:
        if key not in seen:
            out.append(Violation("awards", f"award {key!r} is missing"))
    return out


def _check_injury_notes(n: Newsletter, facts: WeekFacts) -> list[Violation]:
    out: list[Violation] = []
    by_key = {(i.roster_id, i.player.name): i for i in facts.injuries}
    for note in n.injury_notes:
        section = f"injury_notes[{note.player_name}]"
        fact = by_key.get((note.roster_id, note.player_name))
        if fact is None:
            out.append(Violation(section, f"no injury for roster {note.roster_id} and player {note.player_name!r} in the fact sheet"))
            continue
        if note.status != fact.status:
            out.append(Violation(section, f"status must be {fact.status!r}", note.status))
    covered = {(note.roster_id, note.player_name) for note in n.injury_notes}
    for injury in facts.injuries:
        if injury.is_starter and (injury.roster_id, injury.player.name) not in covered:
            out.append(Violation("injury_notes", f"missing note for {injury.player.name!r} ({injury.status}) on roster {injury.roster_id}"))
    return out


def _check_previews(n: Newsletter, facts: WeekFacts) -> list[Violation]:
    out: list[Violation] = []
    by_id = {p.matchup_id: p for p in facts.previews}
    seen: dict[int, int] = {}
    for preview in n.previews:
        section = f"previews[{preview.matchup_id}]"
        seen[preview.matchup_id] = seen.get(preview.matchup_id, 0) + 1
        fact = by_id.get(preview.matchup_id)
        if fact is None:
            out.append(Violation(section, f"preview matchup_id {preview.matchup_id} is not in the fact sheet"))
            continue
        if preview.predicted_winner_roster_id not in (fact.roster_a, fact.roster_b):
            out.append(Violation(section, f"predicted_winner_roster_id must be {fact.roster_a} or {fact.roster_b}"))
            continue
        favorite = fact.favorite_roster_id
        has_reason = bool(preview.upset_reason and preview.upset_reason.strip())
        if favorite is not None and preview.predicted_winner_roster_id != favorite and not has_reason:
            out.append(Violation(section, f"predicted winner differs from favorite {favorite} without an upset_reason"))
    for matchup_id, count in seen.items():
        if count > 1 and matchup_id in by_id:
            out.append(Violation("previews", f"preview {matchup_id} appears {count} times; expected once"))
    for matchup_id in by_id:
        if matchup_id not in seen:
            out.append(Violation("previews", f"preview for matchup_id {matchup_id} is missing"))
    return out


def _weekly_prose_fields(n: Newsletter) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = [("headline", n.headline), ("lede", n.lede)]
    for recap in n.matchups:
        fields.append((f"matchups[{recap.matchup_id}].headline", recap.headline))
        fields.append((f"matchups[{recap.matchup_id}].recap", recap.recap))
    fields.append(("standings_note", n.standings_note))
    for entry in n.power_rankings:
        fields.append((f"power_rankings[{entry.rank}]", entry.blurb))
    for award in n.awards:
        fields.append((f"awards[{award.key}]", award.line))
    fields.append(("transactions_note", n.transactions_note))
    for note in n.injury_notes:
        fields.append((f"injury_notes[{note.player_name}]", note.note))
    for preview in n.previews:
        fields.append((f"previews[{preview.matchup_id}].storyline", preview.storyline))
        if preview.upset_reason:
            fields.append((f"previews[{preview.matchup_id}].upset_reason", preview.upset_reason))
    fields.append(("closing", n.closing))
    return fields


def validate_newsletter(n: Newsletter, facts: WeekFacts, known_player_names: set[str]) -> list[Violation]:
    violations: list[Violation] = []
    violations += _check_matchups(n, facts)
    violations += _check_power_rankings(n, facts)
    violations += _check_awards(n, facts)
    violations += _check_injury_notes(n, facts)
    violations += _check_previews(n, facts)
    index = _week_index(facts)
    for section, text in _weekly_prose_fields(n):
        violations += _check_prose(section, text, index, known_player_names)
    violations += _check_storylines("storylines_for_next_issue", n.storylines_for_next_issue, index, known_player_names)
    return violations


# ----- notebook -----


def validate_notebook(n: NotebookIssue, day: DayFacts, known_player_names: set[str]) -> list[Violation]:
    violations: list[Violation] = []
    roster_ids = {m.roster_id for m in day.managers}
    preview_ids = {p.matchup_id for p in day.previews}
    index = _day_index(day)
    violations += _check_prose("headline", n.headline, index, known_player_names)
    for position, item in enumerate(n.items):
        section = f"items[{position}]"
        for roster_id in item.roster_ids:
            if roster_id not in roster_ids:
                violations.append(Violation(section, f"roster_id {roster_id} does not exist in this league", item.subhead))
        if item.matchup_id is not None and item.matchup_id not in preview_ids:
            violations.append(Violation(section, f"matchup_id {item.matchup_id} is not in previews", item.subhead))
        violations += _check_prose(f"{section}.subhead", item.subhead, index, known_player_names)
        violations += _check_prose(f"{section}.body", item.body, index, known_player_names)
    violations += _check_storylines("storylines_for_next_issue", n.storylines_for_next_issue, index, known_player_names)
    return violations
