"""Prompt assembly. Stable text (style guide, grounding rules) is separated from the per-issue tone block
so providers can cache it. Same facts plus same tone must produce a byte-identical Prompt."""

from __future__ import annotations

from pathlib import Path

from commish.llm.base import Prompt, Turn
from commish.stats.models import DayFacts, WeekFacts
from commish.writer.tones import ResolvedTone, tone_block
from commish.writer.validate import Violation

STYLE_GUIDE: str = Path(__file__).with_name("style_guide.md").read_text(encoding="utf-8")

GROUNDING_RULES: str = """# Grounding rules

- Use only the content of <fact_sheet>. It is the complete record of the week.
- A validator checks the output against the fact sheet and rejects any score, record, stat, transaction,
  injury, quote, or player name it cannot verify. Copy canonical strings (scores, score lines, records,
  player names, injury designations, award values) exactly as they appear.
- Every id (matchup_id, roster_id, award key) is copied from the fact sheet, never invented.
- Every score-like figure in prose must be a fact-sheet score line or record. Every decimal figure in prose
  must be a value from the fact sheet.
- Name only players who appear in the fact sheet. Do not mention other NFL players.
- Quote only entries from the quotes list, word for word, attributed with "said". No other quotation marks
  around speech.
- The predicted winner of each preview is the projection favorite unless upset_reason gives a concrete
  reason from the fact sheet (absences, streaks). When there is no favorite, either manager may be picked.
- storylines_for_next_issue contains no digits.
- <previous_storylines> and <previous_headline> are narrative context only. They are not facts and must
  not be treated as sources for any figure."""

WEEKLY_CLOSING: str = (
    "Write this week's edition as a single Newsletter JSON object matching the output schema: headline, lede, "
    "matchups (exactly one per fact-sheet matchup), game_of_week_matchup_id, standings_note, power_rankings "
    "(ranks and roster_ids copied from the fact sheet), awards (one per fact-sheet award), transactions_note, "
    "injury_notes (one per injured starter), previews (exactly one per fact-sheet preview), closing, and "
    "storylines_for_next_issue. Every id, player name, injury designation, and canonical score string is "
    "copied from the fact sheet exactly."
)

NOTEBOOK_CLOSING: str = (
    "Write the {edition} notebook as a single NotebookIssue JSON object matching the output schema. Items, in order: "
    "{lead}one item per entry in previews, most interesting first, each carrying that entry's matchup_id and both "
    "roster_ids and covering records, streaks, absences and the projected favorite and margin (when favorite_roster_id "
    "is null, say no projection is available rather than guessing); then the day's changes (injury_changes, "
    "transactions, trending, open_matchups); last, an item subheaded 'Commish recap' on what managers still need to do. "
    "Every roster_id, player name, injury designation, and figure is copied from the fact sheet exactly. On a quiet "
    "day, say so briefly."
)
CHANGES_LEAD: str = (
    "an item subheaded 'Changed since {since}' covering injury_changes only, with unchanged designations left out; then "
)

EDITION_LABELS: dict[str, str] = {
    "wed": "Wednesday",
    "thu": "Thursday",
    "fri": "Friday",
    "sat": "Saturday",
    "sun": "Sunday",
    "mon": "Monday",
}

RETRY_INSTRUCTION = "Fix only these violations; keep everything else identical."


def stable_instructions() -> str:
    return STYLE_GUIDE.rstrip("\n") + "\n\n" + GROUNDING_RULES


def _storylines_block(previous_storylines: list[str]) -> str:
    body = "\n".join(f"- {line}" for line in previous_storylines)
    return f"<previous_storylines>\n{body}\n</previous_storylines>" if body else "<previous_storylines>\n</previous_storylines>"

PLAYOFF_CLOSING: str = (
    "This is a playoff week: standings_note covers the bracket (who advanced, who is out of the title race, "
    "next week's games) using only the playoffs entry of the fact sheet. Fill power_rankings from the fact sheet "
    "as usual; they are not printed this week."
)

FINALE_CLOSING: str = (
    "The championship is decided (playoffs.champion_roster_id): the closing is the season's send-off and congratulates "
    "the champion by name; the headline may crown them too."
)


def _headline_block(previous_headline: str | None) -> str:
    return f"<previous_headline>{previous_headline or ''}</previous_headline>"


def _fact_sheet_block(json_text: str) -> str:
    return f"<fact_sheet>\n{json_text}\n</fact_sheet>"


def build_weekly_prompt(
    facts: WeekFacts,
    tone: ResolvedTone,
    previous_storylines: list[str],
    previous_headline: str | None,
) -> Prompt:
    user_text = "\n".join(
        [
            _storylines_block(previous_storylines),
            _headline_block(previous_headline),
            _fact_sheet_block(facts.prompt_json()),
            "",
            WEEKLY_CLOSING + (" " + PLAYOFF_CLOSING if facts.playoffs is not None else "")
            + (" " + FINALE_CLOSING if facts.playoffs is not None and facts.playoffs.champion_roster_id is not None else ""),
        ]
    )
    return Prompt(
        stable_instructions=stable_instructions(),
        volatile_instructions=tone_block(tone),
        turns=(Turn(role="user", text=user_text),),
    )


def build_notebook_prompt(day: DayFacts, tone: ResolvedTone, previous_storylines: list[str]) -> Prompt:
    label = EDITION_LABELS.get(day.edition, day.edition)
    lead = CHANGES_LEAD.format(since=day.changes_since) if day.changes_since else ""
    user_text = "\n".join(
        [
            _storylines_block(previous_storylines),
            _fact_sheet_block(day.prompt_json()),
            "",
            NOTEBOOK_CLOSING.format(edition=label, lead=lead),
        ]
    )
    return Prompt(
        stable_instructions=stable_instructions(),
        volatile_instructions=tone_block(tone),
        turns=(Turn(role="user", text=user_text),),
    )


def format_violations(violations: list[Violation]) -> str:
    lines: list[str] = []
    for v in violations:
        excerpt = f' (near: "{v.excerpt}")' if v.excerpt else ""
        lines.append(f"- [{v.section}] {v.message}{excerpt}")
    return "\n".join(lines)


def retry_prompt(prompt: Prompt, previous_json: str, violations: list[Violation]) -> Prompt:
    """Append the model's previous answer and the violations to fix, keeping the cached prefix intact."""
    fix_text = f"{RETRY_INSTRUCTION}\n{format_violations(violations)}"
    turns = prompt.turns + (Turn(role="assistant", text=previous_json), Turn(role="user", text=fix_text))
    return Prompt(
        stable_instructions=prompt.stable_instructions,
        volatile_instructions=prompt.volatile_instructions,
        turns=turns,
    )
