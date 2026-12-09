"""Structured-output schemas the model must fill. Rules for API compatibility:
every field required (nullable via `| None`), extra="forbid", no numeric/string constraints
(length targets live in descriptions), no per-league enums (ids are checked in code)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MatchupRecap(_Out):
    matchup_id: int = Field(description="Copy from the fact sheet.")
    winner_roster_id: int | None = Field(description="Copy from the fact sheet; null on a tie.")
    loser_roster_id: int | None = Field(description="Copy from the fact sheet; null on a tie.")
    winner_score: str = Field(description="Copy the canonical string from the fact sheet exactly, e.g. '142.6'.")
    loser_score: str = Field(description="Copy the canonical string from the fact sheet exactly.")
    headline: str = Field(description="At most 12 words. Managers' names, not team names, unless the team name is funnier.")
    recap: str = Field(description="2-4 sentences, at most 90 words. Explain the result using only the fact sheet's stat lines.")


class PowerRankingEntry(_Out):
    rank: int
    roster_id: int
    blurb: str = Field(description="One sentence, at most 30 words.")


class AwardEntry(_Out):
    key: str = Field(description="Copy the award key from the fact sheet.")
    roster_id: int | None = Field(description="Copy from the fact sheet.")
    line: str = Field(description="At most 40 words. Include the fact sheet's value verbatim.")


class InjuryNote(_Out):
    roster_id: int
    player_name: str = Field(description="Copy exactly from the fact sheet.")
    status: str = Field(description="Copy the designation exactly: Out, Doubtful, Questionable, IR, PUP, Sus, NA.")
    note: str = Field(description="One sentence on what it means for that manager. No speculation about cause or timeline beyond the fact sheet.")


class Preview(_Out):
    matchup_id: int
    storyline: str = Field(description="50-80 words. Records, streaks, absences and projections from the fact sheet only.")
    predicted_winner_roster_id: int = Field(description="Must equal the fact sheet's favorite unless upset_reason is given.")
    margin_bucket: Literal["close", "comfortable", "blowout"]
    upset_reason: str | None = Field(description="Required (one sentence) only when predicting against the projection favorite; otherwise null.")


class Newsletter(_Out):
    headline: str = Field(description="At most 12 words, newspaper style, present tense.")
    lede: str = Field(description="At most 120 words. The week's biggest story with its score line early.")
    matchups: list[MatchupRecap] = Field(description="Exactly one entry per matchup in the fact sheet.")
    game_of_week_matchup_id: int = Field(description="The matchup_id flagged is_closest unless another is clearly the story.")
    standings_note: str = Field(description="2-3 sentences on the standings and playoff picture. Use the playoff_note.")
    power_rankings: list[PowerRankingEntry] = Field(description="One entry per manager, ranks copied from the fact sheet.")
    awards: list[AwardEntry] = Field(description="One entry per award in the fact sheet.")
    transactions_note: str = Field(description="1-3 sentences summarizing the week's moves, or 'No moves this week.' when the list is empty.")
    injury_notes: list[InjuryNote] = Field(description="One entry per injured starter in the fact sheet's injuries list.")
    previews: list[Preview] = Field(description="Exactly one entry per preview in the fact sheet.")
    closing: str = Field(description="At most 60 words.")
    storylines_for_next_issue: list[str] = Field(
        description="3-6 short phrases: nicknames, rivalries, running bits to carry forward. No numbers."
    )


class NotebookItem(_Out):
    subhead: str = Field(description="At most 6 words, bold-subhead style.")
    body: str = Field(description="1-3 sentences, at most 80 words, from the fact sheet only.")
    roster_ids: list[int] = Field(description="Managers this item is about.")
    matchup_id: int | None = Field(description="The previews entry this item is about, copied from the fact sheet; null for any other item.")


class NotebookIssue(_Out):
    headline: str = Field(description="At most 10 words.")
    items: list[NotebookItem] = Field(description="3-9 items: one per previews entry first, then the day's changes, then a 'Commish recap'.")
    storylines_for_next_issue: list[str] = Field(description="0-3 short phrases. No numbers.")
