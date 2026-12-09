"""Discord delivery helpers: message-sized chunking of Markdown and the headline embed."""

from __future__ import annotations

import re

from commish.stats.models import WeekFacts, fmt_points
from commish.writer.schema import Newsletter

DEFAULT_LIMIT = 1900
EMBED_TITLE_LIMIT = 256
EMBED_DESCRIPTION_LIMIT = 4000
FENCE = "```"
BOLD = "**"

_HEADER_RE = re.compile(r"^#{1,3} ")
_SENTENCE_END_RE = re.compile(r"[.!?]['\")\]]*\s+")
_WHITESPACE_RE = re.compile(r"\s+")


def chunk_markdown(md: str, limit: int = DEFAULT_LIMIT) -> list[str]:
    """Split Markdown into chunks of at most `limit` characters.

    Splits at blank lines, keeps headers attached to what follows, never splits inside a
    code fence or a **bold** pair, and hard-wraps oversize paragraphs at sentence boundaries.
    """
    if limit < 32:
        raise ValueError("limit must be at least 32 characters")
    blocks = _blocks(md)
    reserve = min(limit // 2, _header_reserve(blocks))
    units: list[str] = []
    for block in blocks:
        if len(block) <= limit:
            units.append(block)
        elif block.startswith(FENCE):
            units.extend(_split_fence(block, limit))
        else:
            units.extend(_split_paragraph(block, limit, reserve))
    return [c for c in _pack(units, limit, "\n\n") if c.strip()]


def headline_embed(n: Newsletter, facts: WeekFacts) -> dict[str, str]:
    """Embed for the headline message: the lede plus a short standings snapshot."""
    title = _truncate(n.headline.strip(), EMBED_TITLE_LIMIT)
    lede = n.lede.strip()
    po = facts.playoffs
    if po is not None and po.champion_roster_id is not None:  # the league-winner announcement outranks the headline
        champion = next((m.name for m in facts.managers if m.roster_id == po.champion_roster_id), f"Roster {po.champion_roster_id}")
        title = _truncate(f"\U0001F3C6 {champion} wins the {facts.season} {facts.league_name} championship", EMBED_TITLE_LIMIT)
        lede = f"**{n.headline.strip()}**\n\n{lede}" if lede else f"**{n.headline.strip()}**"
    snapshot_lines = _standings_snapshot(facts)
    description = _fit_description(lede, snapshot_lines, EMBED_DESCRIPTION_LIMIT)
    return {"title": title, "description": description}


# ----- block splitting -----


def _blocks(md: str) -> list[str]:
    """Paragraph blocks (blank-line separated) with code fences intact and headers merged into the next block."""
    raw: list[str] = []
    current: list[str] = []
    in_fence = False

    def flush() -> None:
        if current:
            raw.append("\n".join(current))
            current.clear()

    for line in md.replace("\r\n", "\n").split("\n"):
        if line.startswith(FENCE):
            if in_fence:
                current.append(line)
                in_fence = False
                flush()
            else:
                flush()
                in_fence = True
                current.append(line)
            continue
        if in_fence:
            current.append(line)
        elif line.strip():
            current.append(line.rstrip())
        else:
            flush()
    flush()
    return _attach_headers(raw)


def _attach_headers(blocks: list[str]) -> list[str]:
    merged: list[str] = []
    pending: str | None = None
    for block in blocks:
        if _is_header_only(block):
            pending = block if pending is None else f"{pending}\n\n{block}"
            continue
        merged.append(block if pending is None else f"{pending}\n\n{block}")
        pending = None
    if pending is not None:
        merged.append(pending)
    return merged


def _is_header_only(text: str) -> bool:
    """Headings, optionally followed by "-#" subtext. A notebook item is "## subhead", then its fact line, then
    the body; treating the first two as anything but a heading let a message end on them, stranded."""
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines or not _HEADER_RE.match(lines[0]):
        return False
    return all(_HEADER_RE.match(line) or line.startswith("-# ") for line in lines)


def _is_sticky(text: str) -> bool:
    return not text.strip() or _is_header_only(text)


def _header_reserve(blocks: list[str]) -> int:
    longest = 0
    for block in blocks:
        for line in block.split("\n"):
            if _HEADER_RE.match(line):
                longest = max(longest, len(line))
    return longest + 2 if longest else 0


# ----- oversize handling -----


def _split_paragraph(block: str, limit: int, reserve: int) -> list[str]:
    pieces: list[str] = []
    for line in block.split("\n"):
        budget = limit if _HEADER_RE.match(line) else limit - reserve
        pieces.extend(_split_line(line, budget) if len(line) > budget else [line])
    return _pack(pieces, limit, "\n")


def _split_line(line: str, budget: int) -> list[str]:
    pieces: list[str] = []
    rest = line
    while len(rest) > budget:
        cut = _find_cut(rest, budget)
        head, rest = rest[:cut].rstrip(), rest[cut:].lstrip()
        if head.count(BOLD) % 2 == 1:
            head += BOLD
            rest = BOLD + rest
        pieces.append(head)
    if rest:
        pieces.append(rest)
    return pieces


def _find_cut(text: str, budget: int) -> int:
    """Best cut position <= budget: sentence end, then whitespace, then a hard cut; balanced bold preferred."""
    sentence_ends = [m.end() for m in _SENTENCE_END_RE.finditer(text) if 0 < m.end() <= budget]
    whitespace = [m.start() for m in _WHITESPACE_RE.finditer(text) if 0 < m.start() <= budget]
    for candidates in (sentence_ends, whitespace):
        balanced = [pos for pos in candidates if text[:pos].count(BOLD) % 2 == 0]
        if balanced:
            return balanced[-1]
    for candidates in (sentence_ends, whitespace):
        if candidates:
            return candidates[-1]
    cut = budget
    if text[cut - 1] == "*" and cut < len(text) and text[cut] == "*":
        cut -= 1
    return max(cut, 1)


def _split_fence(block: str, limit: int) -> list[str]:
    lines = block.split("\n")
    opener = lines[0]
    body = lines[1:-1] if len(lines) > 1 and lines[-1].strip() == FENCE else lines[1:]
    overhead = len(opener) + len(FENCE) + 2
    width = max(limit - overhead, 1)
    pieces: list[str] = []
    current: list[str] = []
    for line in _wrap_code_lines(body, width):
        if current and overhead + len("\n".join(current + [line])) > limit:
            pieces.append(f"{opener}\n" + "\n".join(current) + f"\n{FENCE}")
            current = []
        current.append(line)
    if current:
        pieces.append(f"{opener}\n" + "\n".join(current) + f"\n{FENCE}")
    return pieces


def _wrap_code_lines(lines: list[str], width: int) -> list[str]:
    wrapped: list[str] = []
    for line in lines:
        while len(line) > width:
            wrapped.append(line[:width])
            line = line[width:]
        wrapped.append(line)
    return wrapped


def _pack(units: list[str], limit: int, sep: str) -> list[str]:
    """Greedy packing; a chunk never ends on a header (it carries into the next chunk when it fits)."""
    chunks: list[str] = []
    current: list[str] = []
    for unit in units:
        if len(unit) > limit:
            unit = _hard_cut(unit, limit, chunks, current, sep)
        candidate = sep.join(current + [unit]) if current else unit
        if len(candidate) <= limit:
            current.append(unit)
            continue
        carry: list[str] = []
        while current and _is_sticky(current[-1]):
            carry.insert(0, current.pop())
        if current:
            chunks.append(sep.join(current))
        current = carry + [unit]
        if len(sep.join(current)) > limit:
            if carry:
                chunks.append(sep.join(carry))
            current = [unit]
    if current:
        chunks.append(sep.join(current))
    return chunks


def _hard_cut(unit: str, limit: int, chunks: list[str], current: list[str], sep: str) -> str:
    """Last resort for a unit longer than the limit: flush the head pieces, return the tail."""
    if current:
        chunks.append(sep.join(current))
        current.clear()
    pieces = _split_line(unit, limit)
    chunks.extend(pieces[:-1])
    return pieces[-1]


# ----- embed helpers -----


def _standings_snapshot(facts: WeekFacts) -> list[str]:
    if not facts.standings:
        return []
    lines = ["**Standings**"]
    for row in sorted(facts.standings, key=lambda r: r.rank):
        name = next((m.name for m in facts.managers if m.roster_id == row.roster_id), f"Roster {row.roster_id}")
        lines.append(f"{row.rank}. {name} {row.record.text}, {fmt_points(row.points_for)} PF")
    return lines


def _fit_description(lede: str, snapshot: list[str], limit: int) -> str:
    if len(lede) > limit:
        return _truncate(lede, limit)
    rows = list(snapshot)
    while rows:
        description = f"{lede}\n\n" + "\n".join(rows) if lede else "\n".join(rows)
        if len(description) <= limit:
            return description
        rows.pop()
    return lede


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."
