"""Tone menu, tone mixing from poll votes or a spec string, and the per-issue tone block."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

ACCENT_THRESHOLD = 0.30
MIN_HEAT = 0
MAX_HEAT = 3
DEFAULT_HEAT = 1


class Tone(StrEnum):
    broadcast = "broadcast"
    hype = "hype"
    mock_epic = "mock_epic"
    roast = "roast"


@dataclass(frozen=True)
class ToneMix:
    weights: dict[Tone, float]


@dataclass(frozen=True)
class ResolvedTone:
    primary: Tone
    accent: Tone | None
    heat: int


_TONE_ORDER = {tone: index for index, tone in enumerate(Tone)}

TONE_DESCRIPTIONS: dict[Tone, str] = {
    Tone.broadcast: (
        "Broadcast: the beat writer telling it straight. Restrained, factual, no commentary adjectives. "
        "Let the score and the stat line carry the story."
    ),
    Tone.hype: (
        "Hype: pregame-show energy. Strong verbs, short punchy sentences, rhetorical questions, "
        "momentum and stakes in every paragraph."
    ),
    Tone.mock_epic: (
        "Mock-epic: mock-heroic register, epic diction on small stakes. Managers are lords and generals, "
        "players are champions and warriors, a waiver claim is a levy raised. Injuries are described "
        "gravely and never mocked."
    ),
    Tone.roast: (
        "Roast: friends roasting friends. Specific about fantasy decisions (bench blunders, bad trades, "
        "lineup errors) and never about real players' injuries or anyone's personal life."
    ),
}

# Register examples only. They carry no names and no figures on purpose: anything concrete here would
# be an invented fact about a real person sitting in the prompt on every call, and a fabricated
# sentence with no digits in it would pass the validator untouched. Every name and number in the
# issue comes from the fact sheet.
TONE_EXAMPLES: dict[Tone, tuple[str, ...]] = {
    Tone.broadcast: (
        "The leader won again on Sunday and takes the longest streak in the league into a meeting with "
        "the second seed, without his starting quarterback, who is Out with a knee injury.",
        "The second seed holds his place with a month of the regular season left.",
        "The loser left more points on his bench than anyone else in the league this week.",
    ),
    Tone.hype: (
        "Another one. The leader ran the challenger off the field and now turns to the second seed. But "
        "the streak is in danger: his quarterback is Out.",
        "The second seed is rolling. Who stops him? Nobody on this week's schedule, if the projections hold.",
        "All those points on the bench. He had the roster to win and never sent it in.",
    ),
    Tone.mock_epic: (
        "Long has the leader's banner flown unbeaten, and the challenger's host was scattered before it. "
        "Now the second seed waits at the gates, and the leader's champion lies wounded.",
        "The second lord, many times victorious and twice humbled, holds his seat at the table with a "
        "month of campaigning left.",
        "His mightiest warriors sat idle in the tents while the battle was lost, their valor unspent.",
    ),
    Tone.roast: (
        "He lost with most of his points on the bench, which is a choice. The leader didn't beat him so "
        "much as watch him lose.",
        "The second seed is climbing, which is what happens when the waiver wire does your scouting for you.",
        "That streak came against a lineup his opponent apparently set from memory.",
    ),
}


HEAT_LINES: dict[int, str] = {
    0: "Heat 0 (gentle): kind to everyone; no jabs, no teasing.",
    1: "Heat 1 (playful): light teasing about fantasy decisions, always with a wink.",
    2: "Heat 2 (pointed): direct about bad fantasy decisions, still recognizably friendly.",
    3: "Heat 3 (merciless): no mercy for fantasy decisions, and only for fantasy decisions.",
}

PRIMARY_SECTIONS = "lede, matchup recaps, standings note, injury notes, previews"
ACCENT_SECTIONS = "awards, power-ranking blurbs, closing"

TONE_OVERRIDES: dict[Tone, str] = {
    Tone.broadcast: "Broadcast overrides nothing: no commentary adjectives at all.",
    Tone.hype: (
        "Hype may override the commentary-adjective rule about managers' decisions and results "
        "(a big win, a bold lineup call). It may use sentence fragments and rhetorical questions."
    ),
    Tone.mock_epic: (
        "Mock-epic may override plain diction with epic diction, honorifics, and extended metaphor. "
        "It may not use commentary adjectives about managers' decisions and never jokes about injuries."
    ),
    Tone.roast: (
        "Roast may override the commentary-adjective rule about managers' fantasy decisions only "
        "(bench blunders, bad trades, lineup errors). Never about injuries or anyone's personal life."
    ),
}


def clamp_heat(heat: int) -> int:
    return max(MIN_HEAT, min(MAX_HEAT, int(heat)))


def _normalize(weights: dict[Tone, float]) -> dict[Tone, float]:
    positive = {tone: float(w) for tone, w in weights.items() if w > 0}
    total = sum(positive.values())
    if total <= 0:
        return {Tone.broadcast: 1.0}
    return {tone: w / total for tone, w in positive.items()}


def _ranked(weights: dict[Tone, float]) -> list[tuple[Tone, float]]:
    """Tones by descending weight; ties break by menu order so results are deterministic."""
    return sorted(weights.items(), key=lambda item: (-item[1], _TONE_ORDER[item[0]]))


def resolve(mix: ToneMix, heat: int = DEFAULT_HEAT) -> ResolvedTone:
    ranked = _ranked(_normalize(mix.weights))
    primary = ranked[0][0]
    accent: Tone | None = None
    if len(ranked) > 1 and ranked[1][1] >= ACCENT_THRESHOLD:
        accent = ranked[1][0]
    return ResolvedTone(primary=primary, accent=accent, heat=clamp_heat(heat))


def parse_tone(name: str) -> Tone:
    key = name.strip().lower().replace("-", "_").replace(" ", "_")
    try:
        return Tone(key)
    except ValueError as exc:
        allowed = ", ".join(t.value for t in Tone)
        raise ValueError(f"unknown tone {name!r}; allowed: {allowed}") from exc


def parse_tone_spec(spec: str) -> ToneMix:
    """Parse "hype:0.6,roast:0.4" or "hype" into a ToneMix. Weights default to 1.0 when omitted."""
    weights: dict[Tone, float] = {}
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        name, _, raw_weight = part.partition(":")
        tone = parse_tone(name)
        weight = 1.0
        if raw_weight.strip():
            try:
                weight = float(raw_weight)
            except ValueError as exc:
                raise ValueError(f"bad weight {raw_weight!r} for tone {name!r}") from exc
            if weight < 0:
                raise ValueError(f"negative weight for tone {name!r}")
        weights[tone] = weights.get(tone, 0.0) + weight
    if not weights:
        raise ValueError("empty tone spec")
    return ToneMix(weights=weights)


def mix_from_votes(counts: dict[Tone, int], multi_select_mix: bool) -> ToneMix:
    """Poll results to a mix. Multi-select polls blend by vote share; single-select is winner-take-all."""
    positive = {tone: float(n) for tone, n in counts.items() if n > 0}
    if not positive:
        return ToneMix(weights={Tone.broadcast: 1.0})
    if multi_select_mix:
        return ToneMix(weights=_normalize(positive))
    winner = _ranked(positive)[0][0]
    return ToneMix(weights={winner: 1.0})


def _examples(tone: Tone) -> str:
    return "\n".join(f"  - {example}" for example in TONE_EXAMPLES[tone])


def tone_block(t: ResolvedTone) -> str:
    lines: list[str] = ["# Tone for this issue", "", f"Primary tone: {TONE_DESCRIPTIONS[t.primary]}"]
    lines.append("Examples of the primary tone. These are register only, not facts: they name nobody and "
                 "state no figure. Every name and number you write comes from the fact sheet.")
    lines.append(_examples(t.primary))
    lines.append("")
    if t.accent is not None:
        lines.append(f"Accent tone: {TONE_DESCRIPTIONS[t.accent]}")
        lines.append("Examples of the accent tone, register only:")
        lines.append(_examples(t.accent))
        lines.append("")
    lines.append(HEAT_LINES[clamp_heat(t.heat)])
    lines.append("")
    if t.accent is not None:
        lines.append(f"Section assignment: the primary tone writes the {PRIMARY_SECTIONS}. "
                     f"The accent tone writes the {ACCENT_SECTIONS}.")
    else:
        lines.append(f"Section assignment: the primary tone writes every section ({PRIMARY_SECTIONS}, "
                     f"{ACCENT_SECTIONS}).")
    lines.append("")
    lines.append("Style-guide overrides:")
    lines.append(f"  - {TONE_OVERRIDES[t.primary]}")
    if t.accent is not None and t.accent != t.primary:
        lines.append(f"  - {TONE_OVERRIDES[t.accent]}")
    lines.append("")
    lines.append("Vary phrasing and structure from the previous issue.")
    return "\n".join(lines)
