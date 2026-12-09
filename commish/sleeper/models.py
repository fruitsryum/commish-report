"""Pydantic models for Sleeper API payloads. Unknown fields are ignored so API additions never break parsing."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

TEAM_DEFENSE_IDS = {
    "ARI", "ATL", "BAL", "BUF", "CAR", "CHI", "CIN", "CLE", "DAL", "DEN", "DET", "GB", "HOU", "IND",
    "JAX", "KC", "LAC", "LAR", "LV", "MIA", "MIN", "NE", "NO", "NYG", "NYJ", "PHI", "PIT", "SEA",
    "SF", "TB", "TEN", "WAS",
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class NflState(_Model):
    week: int
    leg: int
    season: str
    season_type: str
    display_week: int | None = None
    league_season: str | None = None
    previous_season: str | None = None
    season_start_date: str | None = None


class LeagueSettings(_Model):
    num_teams: int | None = None
    playoff_teams: int | None = 6  # 0 or null when the league plays no playoffs
    playoff_week_start: int | None = 15
    playoff_type: int | None = None
    playoff_seed_type: int | None = None
    league_average_match: int = 0
    best_ball: int = 0
    waiver_type: int | None = None
    waiver_budget: int = 0
    divisions: int | None = None
    type: int | None = None
    leg: int | None = None
    last_scored_leg: int | None = None
    start_week: int | None = None
    trade_deadline: int | None = None


class League(_Model):
    league_id: str
    name: str
    season: str
    season_type: str
    status: str
    sport: str = "nfl"
    total_rosters: int
    settings: LeagueSettings
    scoring_settings: dict[str, float] = Field(default_factory=dict)
    roster_positions: list[str] = Field(default_factory=list)
    previous_league_id: str | None = None
    avatar: str | None = None
    metadata: dict[str, Any] | None = None

    @property
    def is_median_league(self) -> bool:
        return self.settings.league_average_match == 1

    @property
    def playoff_spots(self) -> int:
        return self.settings.playoff_teams or 0

    @property
    def has_playoffs(self) -> bool:
        return self.playoff_spots > 0 and self.settings.playoff_week_start is not None

    @property
    def regular_season_end(self) -> int:
        """Last regular-season week: the week before the bracket, or week 17 when the league plays none."""
        if self.has_playoffs:
            return self.settings.playoff_week_start - 1  # type: ignore[operator]
        return 17

    @property
    def starting_slots(self) -> list[str]:
        return [slot for slot in self.roster_positions if slot not in ("BN", "IR", "TAXI")]

    @property
    def division_names(self) -> dict[int, str]:
        names: dict[int, str] = {}
        if self.metadata:
            for key, value in self.metadata.items():
                if key.startswith("division_") and key[9:].isdigit() and isinstance(value, str):
                    names[int(key[9:])] = value
        return names


class LeagueUser(_Model):
    user_id: str
    display_name: str
    username: str | None = None
    avatar: str | None = None
    is_owner: bool | None = None
    is_bot: bool | None = None
    metadata: dict[str, Any] | None = None

    @property
    def team_name(self) -> str:
        if self.metadata and isinstance(self.metadata.get("team_name"), str) and self.metadata["team_name"].strip():
            return self.metadata["team_name"].strip()
        return self.display_name


class RosterSettings(_Model):
    wins: int = 0
    losses: int = 0
    ties: int = 0
    fpts: int = 0
    fpts_decimal: int = 0
    fpts_against: int = 0
    fpts_against_decimal: int = 0
    ppts: int = 0
    ppts_decimal: int = 0
    waiver_position: int | None = None
    waiver_budget_used: int = 0
    total_moves: int = 0
    division: int | None = None
    eliminated: int | None = None

    @property
    def points_for(self) -> float:
        return self.fpts + self.fpts_decimal / 100

    @property
    def points_against(self) -> float:
        return self.fpts_against + self.fpts_against_decimal / 100

    @property
    def potential_points(self) -> float:
        return self.ppts + self.ppts_decimal / 100


class Roster(_Model):
    roster_id: int
    league_id: str | None = None
    owner_id: str | None = None
    co_owners: list[str] | None = None
    players: list[str] | None = None
    starters: list[str] | None = None
    reserve: list[str] | None = None
    taxi: list[str] | None = None
    keepers: list[str] | None = None
    settings: RosterSettings = Field(default_factory=RosterSettings)
    metadata: dict[str, Any] | None = None

    @property
    def owner_ids(self) -> list[str]:
        ids = [self.owner_id] if self.owner_id else []
        ids.extend(self.co_owners or [])
        return ids

    @property
    def record_string(self) -> str | None:
        if self.metadata and isinstance(self.metadata.get("record"), str):
            return self.metadata["record"]
        return None


class Matchup(_Model):
    roster_id: int
    matchup_id: int | None = None
    points: float = 0.0
    custom_points: float | None = None
    starters: list[str | None] | None = None
    players: list[str] | None = None
    starters_points: list[float] | None = None
    players_points: dict[str, float] | None = None

    @property
    def effective_points(self) -> float:
        return self.custom_points if self.custom_points is not None else self.points

    @property
    def is_bye(self) -> bool:
        return self.matchup_id is None

    @property
    def bench(self) -> list[str]:
        starters = set(s for s in (self.starters or []) if s)
        return [p for p in (self.players or []) if p not in starters]


class Transaction(_Model):
    transaction_id: str
    type: str
    status: str
    creator: str | None = None
    roster_ids: list[int] = Field(default_factory=list)
    consenter_ids: list[int] | None = None
    adds: dict[str, int] | None = None
    drops: dict[str, int] | None = None
    draft_picks: list[dict[str, Any]] | None = None
    waiver_budget: list[dict[str, Any]] | None = None
    settings: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    created: int | None = None
    status_updated: int | None = None
    leg: int | None = None

    @property
    def waiver_bid(self) -> int | None:
        if self.settings and isinstance(self.settings.get("waiver_bid"), int):
            return self.settings["waiver_bid"]
        return None


class BracketMatch(_Model):
    r: int
    m: int
    t1: int | None = None
    t2: int | None = None
    w: int | None = None
    l: int | None = None  # noqa: E741 (Sleeper field name)
    p: int | None = None
    t1_from: dict[str, int] | None = None
    t2_from: dict[str, int] | None = None


class Player(_Model):
    player_id: str
    first_name: str | None = None
    last_name: str | None = None
    full_name: str | None = None
    position: str | None = None
    fantasy_positions: list[str] | None = None
    team: str | None = None
    status: str | None = None
    active: bool | None = None
    injury_status: str | None = None
    injury_body_part: str | None = None
    injury_notes: str | None = None
    injury_start_date: str | None = None
    practice_participation: str | None = None
    practice_description: str | None = None
    news_updated: int | None = None
    depth_chart_order: int | None = None
    depth_chart_position: str | None = None
    espn_id: int | None = None
    years_exp: int | None = None
    age: int | None = None
    number: int | None = None

    @property
    def display_name(self) -> str:
        if self.full_name:
            return self.full_name
        if self.first_name or self.last_name:
            return " ".join(part for part in (self.first_name, self.last_name) if part)
        if self.player_id in TEAM_DEFENSE_IDS:
            return f"{self.player_id} D/ST"
        return self.player_id

    @property
    def eligible_positions(self) -> list[str]:
        if self.fantasy_positions:
            return list(self.fantasy_positions)
        return [self.position] if self.position else []


class StatEntry(_Model):
    """One row from api.sleeper.com/stats or /projections (same shape)."""

    player_id: str
    team: str | None = None
    opponent: str | None = None
    date: str | None = None
    week: int | None = None
    season: str | None = None
    season_type: str | None = None
    game_id: str | None = None
    updated_at: int | None = None
    last_modified: int | None = None
    category: str | None = None
    stats: dict[str, float] = Field(default_factory=dict)
    player: dict[str, Any] | None = None

    def points(self, scoring: str = "pts_ppr") -> float | None:
        value = self.stats.get(scoring)
        return float(value) if value is not None else None


class ScheduledGame(_Model):
    """One NFL game from api.sleeper.com/schedule: a date (no kickoff time) and a status that ends at "complete".
    A cancelled game (BUF at CIN, 2022 week 17) is marked complete too, so waiting on these never waits forever."""

    week: int
    date: str | None = None
    status: str | None = None
    away: str | None = None
    home: str | None = None
    game_id: str | None = None
