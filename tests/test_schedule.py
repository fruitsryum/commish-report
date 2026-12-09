from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from commish.config import Settings
from commish.schedule import default_week, due_targets, week_anchor, weekly_waiting_on, window_week
from commish.sleeper.models import NflState, ScheduledGame

TZ = ZoneInfo("America/New_York")


def make_settings(**overrides) -> Settings:
    base = dict(sleeper_league_id="1", timezone="America/New_York", editions=["weekly", "wed", "fri", "sun"],
                weekly_publish_time="09:00", notebook_publish_time="10:00", _env_file=None)
    base.update(overrides)
    return Settings(**base)


def state(start: str = "2026-09-09", leg: int = 1, season_type: str = "regular") -> NflState:
    return NflState(week=leg, leg=leg, season="2026", season_type=season_type, season_start_date=start)


def test_week_anchor_is_tuesday_on_or_before_start():
    assert week_anchor(date(2026, 9, 9)).weekday() == 1  # Wednesday start -> Tuesday Sept 8
    assert week_anchor(date(2026, 9, 9)) == date(2026, 9, 8)
    assert week_anchor(date(2025, 9, 4)) == date(2025, 9, 2)  # Thursday start
    assert week_anchor(date(2026, 9, 8)) == date(2026, 9, 8)  # Tuesday start stays


def test_window_week_counts_tuesday_to_monday():
    start = date(2026, 9, 9)
    assert window_week(datetime(2026, 9, 7, 12, tzinfo=TZ), start) == 0
    assert window_week(datetime(2026, 9, 10, 20, tzinfo=TZ), start) == 1  # Thursday kickoff
    assert window_week(datetime(2026, 9, 14, 23, tzinfo=TZ), start) == 1  # MNF week 1
    assert window_week(datetime(2026, 9, 15, 0, 30, tzinfo=TZ), start) == 2  # Tuesday after MNF


def test_weekly_due_tuesday_after_publish_time():
    settings = make_settings()
    before = datetime(2026, 9, 15, 8, 59, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    after = datetime(2026, 9, 15, 9, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert [t.edition for t in due_targets(before, settings, state())] == []
    targets = due_targets(after, settings, state(leg=2))
    weekly = [t for t in targets if t.edition == "weekly"]
    assert len(weekly) == 1 and weekly[0].week == 1


def test_notebook_targets_accumulate_through_the_week():
    settings = make_settings()
    sunday = datetime(2026, 9, 20, 11, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    editions = {t.edition: t.week for t in due_targets(sunday, settings, state(leg=2))}
    # Sunday: only Sunday's notebook. Wednesday's and Friday's had their own days; the weekly issue and the
    # correction check still catch up, because a late recap is still the right recap.
    assert editions == {"weekly": 1, "sun": 2, "correction": 1}


def test_no_targets_before_week_one_completes_or_outside_regular_season():
    settings = make_settings()
    wed_week1 = datetime(2026, 9, 9, 12, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    editions = {t.edition for t in due_targets(wed_week1, settings, state(leg=1))}
    assert "weekly" not in editions and "wed" in editions
    assert due_targets(wed_week1, settings, state(season_type="pre")) == []


def test_default_week():
    settings = make_settings()
    tuesday = datetime(2026, 9, 15, 9, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert default_week(tuesday, settings, state(leg=2), "weekly") == 1
    assert default_week(tuesday, settings, state(leg=2), "wed") == 2


def test_sunday_notebook_is_due_at_nine_not_ten():
    """The 9:30 am London kickoffs land before a 10:00 issue, so Sunday ships at 09:00 by default."""
    settings = make_settings()
    before = datetime(2026, 9, 13, 8, 59, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    after = datetime(2026, 9, 13, 9, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "sun" not in {t.edition for t in due_targets(before, settings, state(leg=1))}
    sunday = [t for t in due_targets(after, settings, state(leg=1)) if t.edition == "sun"]
    assert len(sunday) == 1
    assert sunday[0].week == 1
    assert sunday[0].due_at == datetime(2026, 9, 13, 9, 0, tzinfo=TZ)


def test_other_notebooks_keep_the_ten_oclock_publish_time():
    settings = make_settings()
    before = datetime(2026, 9, 9, 9, 59, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    after = datetime(2026, 9, 9, 10, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert {t.edition for t in due_targets(before, settings, state(leg=1))} == set()
    wednesday = [t for t in due_targets(after, settings, state(leg=1)) if t.edition == "wed"]
    assert len(wednesday) == 1
    assert wednesday[0].due_at == datetime(2026, 9, 9, 10, 0, tzinfo=TZ)


def test_custom_override_replaces_the_default_sunday_shift():
    settings = make_settings(notebook_time_overrides="fri=23:30")
    assert settings.notebook_time_overrides == {"fri": "23:30"}
    early = datetime(2026, 9, 11, 23, 29, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    late = datetime(2026, 9, 11, 23, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "fri" not in {t.edition for t in due_targets(early, settings, state(leg=1))}
    friday = [t for t in due_targets(late, settings, state(leg=1)) if t.edition == "fri"]
    assert len(friday) == 1
    assert friday[0].due_at == datetime(2026, 9, 11, 23, 30, tzinfo=TZ)
    sunday_morning = datetime(2026, 9, 13, 9, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "sun" not in {t.edition for t in due_targets(sunday_morning, settings, state(leg=1))}


@pytest.mark.parametrize("bad", ["nope=09:00", "sun=9am", "sun=25:00", "sun=9:00", "sun"])
def test_bad_notebook_time_override_is_rejected(bad):
    with pytest.raises(ValidationError):
        make_settings(notebook_time_overrides=bad)


def test_the_correction_check_is_due_thursday_morning_for_the_week_just_recapped():
    """Q23: stat corrections land through Thursday, so the posted issue is re-checked at 09:00 that day."""
    settings = make_settings()
    before = datetime(2026, 9, 17, 8, 59, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    after = datetime(2026, 9, 17, 9, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "correction" not in {t.edition for t in due_targets(before, settings, state(leg=2))}
    checks = [t for t in due_targets(after, settings, state(leg=2)) if t.edition == "correction"]
    assert len(checks) == 1 and checks[0].week == 1 and checks[0].due_at == datetime(2026, 9, 17, 9, 0, tzinfo=TZ)
    first_thursday = datetime(2026, 9, 10, 9, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "correction" not in {t.edition for t in due_targets(first_thursday, settings, state(leg=1))}, "no completed week yet"
    assert "correction" not in {t.edition for t in due_targets(after, make_settings(auto_corrections=False), state(leg=2))}
    late = make_settings(correction_time="12:30")
    assert "correction" not in {t.edition for t in due_targets(after, late, state(leg=2))}


def test_the_thursday_notebook_ships_late_afternoon_so_last_minute_changes_are_in():
    """Thursday-night kickoff is after 8 pm Eastern; a 17:00 notebook carries the day's practice reports and lineup changes."""
    settings = make_settings(editions=["weekly", "thu"])
    before = datetime(2026, 9, 10, 16, 59, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    after = datetime(2026, 9, 10, 17, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "thu" not in {t.edition for t in due_targets(before, settings, state(leg=1))}
    thursday = [t for t in due_targets(after, settings, state(leg=1)) if t.edition == "thu"]
    assert len(thursday) == 1 and thursday[0].due_at == datetime(2026, 9, 10, 17, 0, tzinfo=TZ)
    assert settings.notebook_time_overrides == {"thu": "17:00", "sun": "09:00"}


def test_a_notebook_is_only_due_on_its_own_day():
    """A quiet Wednesday posts nothing and records no issue, so the old schedule kept it due all week. On Thursday
    it ran before the Thursday notebook and posted "Wednesday Notebook" with Thursday's news, which then made the
    real Thursday notebook look quiet and skip."""
    settings = make_settings(editions=["weekly", "wed", "thu"])
    wednesday_afternoon = datetime(2026, 9, 16, 15, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "wed" in {t.edition for t in due_targets(wednesday_afternoon, settings, state(leg=2))}, \
        "still due later the same day, so news that breaks on Wednesday still makes Wednesday's notebook"
    thursday_morning = datetime(2026, 9, 17, 10, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "wed" not in {t.edition for t in due_targets(thursday_morning, settings, state(leg=2))}


# --- Game days come from Sleeper's schedule, so moved games and odd weeks need no code change ---

def game(week: int, day: str, status: str = "complete", away: str = "GB", home: str = "LAR") -> ScheduledGame:
    return ScheduledGame(week=week, date=day, status=status, away=away, home=home, game_id=f"{week}{day}{home}")


def test_the_weekly_waits_until_every_game_of_the_week_is_final():
    """A Monday game moved to Tuesday night would have been recapped at 09:00 Tuesday as a final score with half
    of it unplayed. The issue now waits for Sleeper to mark every game of the week complete."""
    settings = make_settings(editions=["weekly"])
    tuesday = datetime(2026, 9, 15, 9, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    moved = [game(1, "2026-09-13"), game(1, "2026-09-15", status="pre_game", away="NYJ", home="BUF"), game(2, "2026-09-17", "pre_game")]
    assert "weekly" not in {t.edition for t in due_targets(tuesday, settings, state(leg=2), moved)}
    assert weekly_waiting_on(tuesday, settings, state(leg=2), moved) == ["NYJ at BUF (pre_game)"]
    wednesday = datetime(2026, 9, 16, 9, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    finished = [game(1, "2026-09-13"), game(1, "2026-09-15", away="NYJ", home="BUF"), game(2, "2026-09-17", "pre_game")]
    weekly = [t for t in due_targets(wednesday, settings, state(leg=2), finished) if t.edition == "weekly"]
    assert [(t.week, t.due_at) for t in weekly] == [(1, datetime(2026, 9, 15, 9, 0, tzinfo=TZ))]
    assert weekly_waiting_on(wednesday, settings, state(leg=2), finished) == []


def test_a_week_the_schedule_does_not_list_is_not_called_final():
    settings = make_settings(editions=["weekly"])
    tuesday = datetime(2026, 9, 15, 9, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert due_targets(tuesday, settings, state(leg=2), [game(2, "2026-09-17", "pre_game")]) == []
    assert weekly_waiting_on(tuesday, settings, state(leg=2), []) == ["week 1 is not in Sleeper's schedule"]
    before_nine = datetime(2026, 9, 15, 8, 30, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert weekly_waiting_on(before_nine, settings, state(leg=2), []) == [], "nothing is late before the publish time"


def test_on_a_day_slate_the_late_notebook_moves_to_the_morning():
    """Thursday's notebook waits until 17:00 for the night game. On Thanksgiving (2026-11-26, week 12) three games
    start from 12:30, so with two or more games that day it posts at the morning notebook time instead."""
    settings = make_settings(editions=["weekly", "wed", "thu"])
    week12 = [game(12, "2026-11-25", "pre_game"), *(game(12, "2026-11-26", "pre_game", home=h) for h in ("DET", "DAL", "KC")),
              game(12, "2026-11-27", "pre_game", home="PHI"), game(11, "2026-11-22")]
    thanksgiving = datetime(2026, 11, 26, 10, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    thursday = [t for t in due_targets(thanksgiving, settings, state(leg=12), week12) if t.edition == "thu"]
    assert [(t.week, t.due_at) for t in thursday] == [(12, datetime(2026, 11, 26, 10, 0, tzinfo=TZ))]
    normal = [game(13, "2026-12-03", "pre_game"), game(12, "2026-11-29")]
    morning = datetime(2026, 12, 3, 10, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    assert "thu" not in {t.edition for t in due_targets(morning, settings, state(leg=13), normal)}, \
        "one game that day is a night game: still 17:00"
    wednesday = datetime(2026, 11, 25, 10, 0, tzinfo=TZ).astimezone(ZoneInfo("UTC"))
    wed = [t for t in due_targets(wednesday, settings, state(leg=12), week12) if t.edition == "wed"]
    assert [t.due_at for t in wed] == [datetime(2026, 11, 25, 10, 0, tzinfo=TZ)], "an earlier time is never pushed later"
