"""Which edition is due, for which week. Week windows run Tuesday to Monday in the league's timezone,
anchored on Sleeper's season_start_date, so the Tuesday issue always recaps the week that just ended
regardless of exactly when Sleeper rolls its `leg` counter.

Game days come from Sleeper's schedule (`games`), not from a calendar, so a moved game or an odd week (Thanksgiving
Eve, Christmas, December Saturdays) needs no code change: the weekly issue waits until every game of its week is
final, and a late notebook moves to the morning on a day with a daytime slate."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from commish.config import Settings
from commish.sleeper.models import NflState, ScheduledGame

WEEKDAY_EDITIONS = {"tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6, "mon": 0}
MAX_WEEK = 18
# Sleeper gives game dates, not kickoff times. One game on a day is a night game (Thursday night, Thanksgiving Eve);
# two or more is a daytime slate (Sunday, Thanksgiving, Christmas, December Saturdays).
DAY_SLATE_GAMES = 2


@dataclass(frozen=True)
class Target:
    edition: str  # "weekly", a notebook weekday, or "correction" (the Thursday re-check of the weekly)
    season: str
    week: int  # weekly: the completed week; notebook: the current (upcoming) week
    due_at: datetime


def parse_hhmm(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def notebook_time(settings: Settings, edition: str) -> time:
    """A notebook's publish time: its own override when one is set, else the shared notebook time."""
    return parse_hhmm(settings.notebook_time_overrides.get(edition, settings.notebook_publish_time))


def week_anchor(season_start: date) -> date:
    """The Tuesday on or before the season's first game day."""
    return season_start - timedelta(days=(season_start.weekday() - 1) % 7)


def window_week(now_local: datetime, season_start: date) -> int:
    """1-based week whose Tuesday-to-Monday window contains `now_local` (0 before the season)."""
    anchor = week_anchor(season_start)
    days = (now_local.date() - anchor).days
    if days < 0:
        return 0
    return days // 7 + 1


def season_start_date(state: NflState) -> date | None:
    if not state.season_start_date:
        return None
    try:
        return date.fromisoformat(state.season_start_date[:10])
    except ValueError:
        return None


def _unfinished(games: list[ScheduledGame], week: int) -> list[str]:
    """What keeps `week` from being final: its unfinished games, or the week missing from the schedule."""
    in_week = [g for g in games if g.week == week]
    if not in_week:
        return [f"week {week} is not in Sleeper's schedule"]
    return [f"{g.away} at {g.home} ({g.status})" for g in in_week if g.status != "complete"]


def _games_on(games: list[ScheduledGame], day: date) -> int:
    return sum(1 for g in games if g.date == day.isoformat())


def due_targets(now: datetime, settings: Settings, state: NflState,
                games: list[ScheduledGame] | None = None) -> list[Target]:
    """All enabled editions whose publish time in the current window has passed. With `games` (Sleeper's schedule),
    the weekly issue also waits until every game of its week is final. None means no schedule for this sport."""
    tz = ZoneInfo(settings.timezone)
    now_local = now.astimezone(tz)
    start = season_start_date(state)
    if start is None or state.season_type != "regular":
        return []
    current = window_week(now_local, start)
    if current < 1:
        return []
    anchor_tuesday = week_anchor(start) + timedelta(days=7 * (current - 1))
    targets: list[Target] = []
    for edition in settings.editions:
        if edition == "weekly":
            completed = current - 1
            if completed < 1:
                continue
            due = datetime.combine(anchor_tuesday, parse_hhmm(settings.weekly_publish_time), tz)
            if now_local >= due and (games is None or not _unfinished(games, completed)):
                targets.append(Target("weekly", state.season, completed, due))
        elif edition in WEEKDAY_EDITIONS and current <= MAX_WEEK:
            offset = (WEEKDAY_EDITIONS[edition] - 1) % 7  # days after Tuesday
            day = anchor_tuesday + timedelta(days=offset)
            at = notebook_time(settings, edition)
            if games is not None and _games_on(games, day) >= DAY_SLATE_GAMES:
                at = min(at, parse_hhmm(settings.notebook_publish_time))  # Thursday's 17:00 is for a night game
            due = datetime.combine(day, at, tz)
            # A notebook is named for its day. Kept due all week, a quiet Wednesday ran again on Thursday and
            # posted "Wednesday Notebook" with Thursday's news. The weekly issue and the correction still catch up.
            if now_local >= due and now_local.date() == due.date():
                targets.append(Target(edition, state.season, current, due))
    if "weekly" in settings.editions and settings.auto_corrections and current - 1 >= 1:
        due = datetime.combine(anchor_tuesday + timedelta(days=2), parse_hhmm(settings.correction_time), tz)
        if now_local >= due:
            targets.append(Target("correction", state.season, current - 1, due))
    return targets


def weekly_waiting_on(now: datetime, settings: Settings, state: NflState, games: list[ScheduledGame]) -> list[str]:
    """Why a weekly issue past its publish time is not due yet, game by game. Empty when it is due or not yet time."""
    if "weekly" not in settings.editions:
        return []
    timed = [t for t in due_targets(now, settings, state) if t.edition == "weekly"]
    return _unfinished(games, timed[0].week) if timed else []


def default_week(now: datetime, settings: Settings, state: NflState, edition: str) -> int:
    """Week to use when the user did not pass --week."""
    start = season_start_date(state)
    tz = ZoneInfo(settings.timezone)
    if start is None:
        return max(state.leg - 1, 1) if edition == "weekly" else max(state.leg, 1)
    current = max(window_week(now.astimezone(tz), start), 1)
    return max(current - 1, 1) if edition == "weekly" else current
