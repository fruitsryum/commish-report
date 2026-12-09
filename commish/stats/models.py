"""Fact-sheet models. Every number the writer may use is computed in code and lives here."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")


def fmt_points(value: float) -> str:
    """Canonical two-decimal rendering used everywhere (fact sheet, prose checks, renderer).

    Two decimals because that is what Sleeper computes and shows the league: with pass_yd at 0.04 a
    single passing yard moves a score, so one decimal can render a real win as two equal numbers.
    """
    return f"{value:.2f}"


class ManagerRef(_Fact):
    roster_id: int
    name: str  # real first name (nicknames file) or Sleeper display name
    team_name: str
    user_id: str | None = None


class Record(_Fact):
    wins: int
    losses: int
    ties: int = 0

    @property
    def text(self) -> str:
        return f"{self.wins}-{self.losses}" + (f"-{self.ties}" if self.ties else "")


class PlayerLine(_Fact):
    player_id: str
    name: str
    position: str
    nfl_team: str | None = None
    points: float
    stat_line: str | None = None  # code-rendered, e.g. "24/35, 312 pass yds, 3 TD"
    injury_status: str | None = None
    slot: str | None = None  # starting slot, or "BN"


class TeamWeek(_Fact):
    roster_id: int
    points: float
    projected: float | None = None
    starters: list[PlayerLine]
    # None for basketball: Sleeper shows one weekly set of starters while lineups can change daily, so a
    # benched player's points cannot be called points left on the bench.
    bench_points: float | None
    optimal_points: float | None
    points_left_on_bench: float | None
    top_performers: list[PlayerLine]  # top 3 starters by points
    worst_starter: PlayerLine | None = None
    best_bench_player: PlayerLine | None = None


class MatchupFact(_Fact):
    matchup_id: int
    a: TeamWeek
    b: TeamWeek
    winner_roster_id: int | None  # None on a tie
    loser_roster_id: int | None
    is_tie: bool
    winner_score: str  # canonical strings, e.g. "142.6"
    loser_score: str
    score_line: str  # "142.6-98.1" (winner first; on a tie both equal)
    margin: float
    is_closest: bool = False
    is_biggest_blowout: bool = False


class MedianResult(_Fact):
    roster_id: int
    points: float
    median: float
    beat_median: bool


PlayoffStatus = Literal["clinched", "in", "bubble", "chasing", "eliminated"]  # B3: "out" read as eliminated


class StandingRow(_Fact):
    rank: int
    roster_id: int
    record: Record
    points_for: float
    points_against: float
    streak: str  # "W7", "L2", "T1", or "-"
    division: int | None = None
    division_name: str | None = None
    playoff_status: PlayoffStatus | None = None


class PowerRankRow(_Fact):
    rank: int
    roster_id: int
    score: float  # 0.7 * all-play win pct + 0.3 * points-for rank (0..1)
    previous_rank: int | None = None
    trend: int = 0  # positive = moved up
    all_play: str = ""  # wins-losses-ties against every other team, every week
    luck: float = 0.0  # actual win pct minus all-play win pct; positive means the schedule has been kind
    team_score: float = 0.0  # leeger's Team Score, a second opinion with a published formula
    team_score_rank: int = 0


AwardKey = Literal[
    "top_scorer",
    "low_scorer",
    "closest_game",
    "biggest_blowout",
    "bench_blunder",
    "most_forgotten",
    "luckiest",
    "unluckiest",
    "most_active",
]


class Award(_Fact):
    key: AwardKey
    title: str
    roster_id: int | None
    value: str  # code-rendered figure, e.g. "142.6" or "38.4 points left on bench"
    detail: str  # code-rendered sentence fragment the writer may quote


class PlayerMove(_Fact):
    roster_id: int
    player_id: str
    player_name: str
    position: str | None = None


class TransactionFact(_Fact):
    index: int
    kind: Literal["trade", "waiver", "free_agent", "commissioner", "other"]
    status: str
    roster_ids: list[int]
    adds: list[PlayerMove]
    drops: list[PlayerMove]
    faab_bid: int | None = None
    note: str | None = None
    summary: str  # code-rendered, e.g. "Jesse claimed Rico Dowdle (RB, CAR) for $12 and dropped Zack Moss"


class InjuryFact(_Fact):
    roster_id: int
    player: PlayerLine
    status: str  # Out, Doubtful, Questionable, IR, PUP, Sus, NA
    body_part: str | None = None
    practice: str | None = None
    note: str | None = None
    is_starter: bool
    game_day: str | None = None  # weekday of the player's game this week, e.g. "Thu"; None when unknown


class PreviewFact(_Fact):
    matchup_id: int
    roster_a: int
    roster_b: int
    record_a: str
    record_b: str
    streak_a: str
    streak_b: str
    projected_a: float | None
    projected_b: float | None
    favorite_roster_id: int | None
    projected_margin: float | None
    idle_starters_a: list[str]  # starters with no NFL game that week: a bye, or a free agent left in
    idle_starters_b: list[str]
    key_absences: list[InjuryFact]
    head_to_head_note: str | None = None  # code-rendered season-series note


class BracketGame(_Fact):
    bracket: Literal["winners", "losers"]
    round: int
    match: int
    label: str  # Championship, Semifinal, Third place, Consolation final, ...
    weeks: list[int]  # the week(s) this game is played, from the league's playoff settings
    roster_a: int | None
    roster_b: int | None
    source_a: str | None = None  # who feeds this slot when not yet decided, e.g. "winner of the Semifinal (Jesse vs Jason)"
    source_b: str | None = None
    winner_roster_id: int | None = None
    loser_roster_id: int | None = None
    place: int | None = None  # the finishing place the winner secures; 1 is the title
    matchup_id: int | None = None  # the recapped week's matchup that was this game


class PlayoffFacts(_Fact):
    week_start: int
    teams: int
    consolation_teams: int
    round: int
    total_rounds: int
    games: list[BracketGame]
    this_week: list[BracketGame]
    next_week: list[BracketGame]
    champion_roster_id: int | None = None
    champion_run: list[str] = []  # code-rendered lines, one per playoff game the champion won
    third_place_roster_id: int | None = None
    consolation_winner_roster_id: int | None = None


class LastPlaceFact(_Fact):
    title: str  # the league's punishment name, or a plain title
    roster_id: int
    record: str
    points_for: float
    next_roster_id: int | None
    points_behind_next: float | None  # points-for gap to the team directly above; None when last has more points
    games_behind_next: int  # wins gap to the team directly above
    final: bool = False  # the regular season is over, so this is settled


class QuoteFact(_Fact):
    author_roster_id: int | None
    author_name: str
    text: str
    posted_at: str


class RaceOutcome(_Fact):
    """One record a team could finish the regular season with, and how the rest of the league's games treat it."""
    wins: int  # over the remaining games
    losses: int
    endings: int  # ways the other games can go with this record
    made_it: int  # top-N on wins outright
    on_points: int  # level on wins for the last spot: points for decides
    missed: int  # N or more teams finish with more wins


class RaceRow(_Fact):
    roster_id: int
    record: str  # now
    outcomes: list[RaceOutcome]  # best record first


class PlayoffRace(_Fact):
    """Every way the remaining regular-season games can go, counted exactly, each game treated as a coin flip.
    Real tied games are not modelled. Only teams whose fate is still open get a row."""
    weeks_left: int
    games_left: int
    endings: int  # distinct endings walked: 2 ** games_left, more with a median
    spots: int
    teams: int
    rows: list[RaceRow]
    clinched: list[int]  # in, whatever happens
    tiebreak_only: list[int]  # never out on wins; at worst level for the last spot
    eliminated: list[int]  # out, whatever happens
    median: bool = False  # a second result each week against the median; shares are of score orderings


class WeekFacts(_Fact):
    season: str
    week: int  # the completed week being recapped
    next_week: int | None
    weeks_left_in_regular_season: int
    league_name: str
    scoring_label: str  # "PPR", "Half PPR", "Standard"
    is_median_league: bool
    managers: list[ManagerRef]
    matchups: list[MatchupFact]
    median_results: list[MedianResult]
    standings: list[StandingRow]
    power_rankings: list[PowerRankRow]
    awards: list[Award]
    transactions: list[TransactionFact]
    injuries: list[InjuryFact]
    previews: list[PreviewFact]
    playoff_note: str  # code-rendered summary of spots, weeks left, clinches
    ranking_disagreement: str | None = None  # code-rendered; only when all-play and Team Score differ by 2+ places
    commissioner_note: str | None = None  # the commissioner's own words, printed as opinion, never a computed number
    last_place: LastPlaceFact | None = None
    playoff_race: PlayoffRace | None = None  # the last few regular-season weeks only
    playoffs: PlayoffFacts | None = None  # both brackets; None in the regular season
    quotes: list[QuoteFact]
    data_as_of: str  # ISO timestamp of the Sleeper fetch

    def manager(self, roster_id: int) -> ManagerRef:
        for m in self.managers:
            if m.roster_id == roster_id:
                return m
        raise KeyError(roster_id)

    def prompt_json(self) -> str:
        """Byte-stable JSON for the prompt (timestamps excluded so identical weeks produce identical prompts)."""
        import json

        data = self.model_dump(mode="json", exclude={"data_as_of", "commissioner_note"})
        return json.dumps(data, sort_keys=True, ensure_ascii=False)


class InjuryChange(_Fact):
    roster_id: int
    player: PlayerLine
    old_status: str | None
    new_status: str | None
    practice: str | None = None
    is_starter: bool


class TrendingFact(_Fact):
    player_name: str
    position: str | None
    nfl_team: str | None
    add_count: int
    rostered_by: int | None  # roster_id if someone in this league has him


class OpenMatchup(_Fact):
    matchup_id: int
    roster_a: int
    roster_b: int
    points_a: float
    points_b: float
    starters_remaining_a: list[str]
    starters_remaining_b: list[str]


NotebookEdition = Literal["wed", "thu", "fri", "sat", "sun", "mon"]


class DayFacts(_Fact):
    season: str
    week: int  # the upcoming/current week
    edition: NotebookEdition
    league_name: str
    managers: list[ManagerRef]
    injury_changes: list[InjuryChange]
    lineup_alerts: list[InjuryFact]  # current starters who are Out/Doubtful/Questionable/IR
    transactions: list[TransactionFact]
    trending: list[TrendingFact]
    open_matchups: list[OpenMatchup]
    previews: list[PreviewFact] = []  # this week's matchups, manager versus manager
    changes_since: str | None = None  # the earlier notebook the changes are measured against, e.g. "Friday"
    quotes: list[QuoteFact]
    data_as_of: str

    @property
    def is_quiet(self) -> bool:
        """Nothing changed since the last post. Standing designations only justify the Sunday lineup alert."""
        sunday_alerts = self.lineup_alerts if self.edition == "sun" else []
        return not (self.injury_changes or self.transactions or sunday_alerts or self.open_matchups or self.quotes)

    def prompt_json(self) -> str:
        import json

        data = self.model_dump(mode="json", exclude={"data_as_of"})
        return json.dumps(data, sort_keys=True, ensure_ascii=False)


__all__ = [name for name in dir() if name[0].isupper()] + ["fmt_points"]
