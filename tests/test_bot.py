"""Seam: commish.bot.app.CommishBot construction, command registration, and the state-driven scheduler."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import discord

from commish.bot import app as bot_app
from commish.bot import slash_commands as slash
from commish.config import Settings
from commish.schedule import Target
from commish.sleeper.models import NflState


def make_settings(tmp_path) -> Settings:
    return Settings(sleeper_league_id="L1", discord_guild_id=42, discord_channel_id=555, commissioner_discord_ids=[7],
                    data_dir=tmp_path, _env_file=None)


def test_bot_registers_commissioner_commands(tmp_path):
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    names = {cmd.name for cmd in bot.tree.get_commands(guild=discord.Object(id=42))}
    assert {"preview", "publish", "correct", "tone", "quotes", "editions"} <= names
    assert bot.is_commissioner(7) and not bot.is_commissioner(8)
    assert bot.intents.message_content is True


# ----- what each slash command does, run as Discord would call it -----

class _Interaction:
    """Records every reply: the immediate response, a deferred follow-up, and a direct message."""

    def __init__(self, user_id: int = 7, followup_fails: bool = False):
        self.replies: list[str] = []
        self.dms: list[tuple[str | None, object]] = []
        outer = self

        async def send_message(text, **kwargs):
            outer.replies.append(text)

        async def defer(**kwargs):
            return None

        async def followup_send(text, **kwargs):
            if followup_fails:
                raise discord.HTTPException(SimpleNamespace(status=404, reason="Unknown interaction"), "expired")
            outer.replies.append(text)

        async def user_send(content=None, file=None, **kwargs):
            outer.dms.append((content, file))

        self.user = SimpleNamespace(id=user_id, send=user_send)
        self.response = SimpleNamespace(send_message=send_message, defer=defer)
        self.followup = SimpleNamespace(send=followup_send)


def _commands(bot) -> dict:
    out = {}
    for cmd in bot.tree.get_commands(guild=discord.Object(id=42)):
        for sub in getattr(cmd, "commands", None) or [cmd]:
            out[sub.qualified_name] = sub
    return out


async def _call(bot, name: str, *args, **kwargs) -> _Interaction:
    """Invoke a command's callback, then wait for any background work it started (preview, publish, correct)."""
    interaction = kwargs.pop("interaction", None) or _Interaction()
    before = asyncio.all_tasks()
    await _commands(bot)[name].callback(interaction, *args, **kwargs)
    started = asyncio.all_tasks() - before - {asyncio.current_task()}
    if started:
        await asyncio.gather(*started)
    return interaction


def _scripted(*outcomes):
    """A stand-in for run_edition or bot.publish that returns, or raises, the given outcomes in order."""
    queue = iter(outcomes)

    async def fake(*args, **kwargs):
        outcome = next(queue)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return fake


COMMISSIONER_COMMANDS = {"preview", "publish", "correct", "quotes off", "quotes on", "tone set", "tone heat",
                         "manager set", "manager clear", "storyline drop", "eyetest set", "eyetest clear",
                         "punishment set", "punishment clear"}
OPEN_COMMANDS = {"quotes list", "tone status", "manager list", "storyline list", "eyetest show", "punishment show",
                 "editions"}


async def test_every_commissioner_command_turns_away_everyone_else_and_the_read_only_ones_stay_open(tmp_path):
    """The guard is a decorator on each command; dropping it from one left every test green and would have let
    any league member /publish, rename a manager or rewrite the eye test. Each check is run as a real caller."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    commands = _commands(bot)
    assert set(commands) == COMMISSIONER_COMMANDS | OPEN_COMMANDS, "a command was added or removed: classify it here"

    async def allowed(cmd, user_id: int) -> bool:
        interaction = _Interaction(user_id=user_id)
        results = [await check(interaction) for check in cmd.checks]
        if not all(results):
            assert interaction.replies == ["Commissioner only."]
        return all(results)

    for name, cmd in commands.items():
        assert await allowed(cmd, 7), f"/{name} refused the commissioner"
        assert await allowed(cmd, 8) is (name in OPEN_COMMANDS), f"/{name} guard is wrong for a league member"


async def test_scheduler_publishes_only_due_unposted_editions(tmp_path, monkeypatch):
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.save_issue("2026", 1, "weekly", markdown="# done", storylines=[], status="posted")
    published: list[tuple[str, int]] = []

    class FakeSleeper:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get_state(self):
            return NflState(week=2, leg=2, season="2026", season_type="regular", season_start_date="2026-09-09")

        async def get_schedule(self, season):
            return []

    async def fake_publish(edition, week, *, force, tone_spec, season=None):
        published.append((edition, week))

    due = [Target("weekly", "2026", 1, datetime(2026, 9, 15, 13, tzinfo=UTC)), Target("wed", "2026", 2, datetime(2026, 9, 16, 14, tzinfo=UTC))]
    monkeypatch.setattr(bot_app, "SleeperClient", lambda *a, **k: FakeSleeper())
    monkeypatch.setattr(bot_app, "due_targets", lambda now, settings, state, games=None: due)
    monkeypatch.setattr(bot, "publish", fake_publish)

    await bot.maybe_publish_due()

    assert published == [("wed", 2)]  # week 1 weekly is already posted; the Wednesday notebook is due and not posted


async def test_a_failing_edition_stops_after_three_attempts_and_never_blocks_the_others(tmp_path, monkeypatch):
    """Confirmed blocker scen-3: a validation failure wrote no row, so the same edition was
    regenerated every 15 minutes forever, and the raised exception aborted the rest of the tick."""
    from commish.writer.pipeline import ValidationFailed
    from commish.writer.validate import Violation

    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    attempts: list[tuple[str, int]] = []

    class FakeSleeper:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get_state(self):
            return NflState(week=2, leg=2, season="2026", season_type="regular", season_start_date="2026-09-09")

        async def get_schedule(self, season):
            return []

    async def fake_run_edition(settings, *, edition, week, **kwargs):
        attempts.append((edition, week))
        if edition == "weekly":
            raise ValidationFailed([Violation("lede", "invented figure 300")], attempts=2)
        return bot_app.RunResult(edition, "2026", week, None, "md", True)

    due = [Target("weekly", "2026", 1, datetime(2026, 9, 15, 13, tzinfo=UTC)),
           Target("wed", "2026", 2, datetime(2026, 9, 16, 14, tzinfo=UTC))]
    monkeypatch.setattr(bot_app, "SleeperClient", lambda *a, **k: FakeSleeper())
    monkeypatch.setattr(bot_app, "due_targets", lambda now, settings, state, games=None: due)
    monkeypatch.setattr(bot_app, "run_edition", fake_run_edition)
    monkeypatch.setattr(bot, "alert_commissioner", lambda text: asyncio.sleep(0))

    for _ in range(5):
        await bot.maybe_publish_due()

    weekly_attempts = [a for a in attempts if a[0] == "weekly"]
    assert len(weekly_attempts) == bot_app.MAX_EDITION_ATTEMPTS == 3, "a failing edition must stop after three tries"
    assert ("wed", 2) in attempts, "the failing weekly must not abort the notebooks due in the same tick"


async def test_a_manual_publish_clears_the_attempt_counter(tmp_path, monkeypatch):
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.set_kv("attempts:2026:1:weekly", "3")

    calls: list[str] = []

    async def fake_run_edition(settings, *, edition, week, **kwargs):
        calls.append(edition)
        return bot_app.RunResult(edition, "2026", week, None, "md", True)

    monkeypatch.setattr(bot_app, "run_edition", fake_run_edition)
    await bot.publish("weekly", 1, force=True, tone_spec=None)

    assert calls == ["weekly"]
    assert await bot.db.get_kv("attempts:2026:1:weekly") is None


def test_the_late_message_varies_week_to_week_and_never_names_a_real_cause():
    """The commissioner asked for a vague, funny reason rather than a stack trace in the channel."""
    seen = {bot_app.late_message(week) for week in range(1, 19)}
    assert len(seen) >= 3, "the excuse should not be the same every week"
    for text in seen:
        assert 40 < len(text) < 200, "short enough to read in the channel"
        assert not any(word in text for word in ("Traceback", "Error", "Exception", "Anthropic", "Sleeper", "validation"))


def test_the_commissioner_can_manage_names_and_storylines_from_discord(tmp_path):
    """The bot runs on a machine the commissioner has no regular access to, so both live in Discord."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    groups = {cmd.name: cmd for cmd in bot.tree.get_commands(guild=discord.Object(id=42))}
    assert {"manager", "storyline", "eyetest", "punishment"} <= set(groups)
    assert {c.name for c in groups["eyetest"].commands} == {"set", "clear", "show"}
    assert {c.name for c in groups["punishment"].commands} == {"set", "clear", "show"}  # Q37: the title differs per league
    assert {c.name for c in groups["manager"].commands} == {"list", "set", "clear"}
    assert {c.name for c in groups["storyline"].commands} == {"list", "drop"}


async def test_storylines_are_reported_to_the_commissioner_after_an_issue(tmp_path, monkeypatch):
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    sent: list[str] = []

    async def fake_run_edition(settings, *, edition, week, **kwargs):
        return bot_app.RunResult(edition, "2026", week, _FakeIssue(["Jesse's hot start", "Dana's bench"]), "md", True)

    async def fake_alert(text):
        sent.append(text)

    monkeypatch.setattr(bot_app, "run_edition", fake_run_edition)
    monkeypatch.setattr(bot, "alert_commissioner", fake_alert)
    await bot.publish("weekly", 1, force=False, tone_spec=None, season="2026")

    assert sent and "Jesse's hot start" in sent[0] and "/storyline drop" in sent[0]


class _FakeIssue:
    def __init__(self, storylines):
        self.storylines = storylines
        self.attempts = 1
        self.model = "fake"


async def test_the_thursday_correction_check_runs_once_per_week(tmp_path, monkeypatch):
    """Q23: the scheduler re-checks a posted issue against Sleeper on Thursday, once, and never loops on it."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    ran: list[int] = []

    class FakeSleeper:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get_state(self):
            return NflState(week=2, leg=2, season="2026", season_type="regular", season_start_date="2026-09-09")

        async def get_schedule(self, season):
            return []

    async def fake_run_correction(settings, *, week, **kwargs):
        ran.append(week)
        return bot_app.RunResult("weekly", "2026", week, None, "", False, "no stat corrections")

    monkeypatch.setattr(bot_app, "SleeperClient", lambda *a, **k: FakeSleeper())
    monkeypatch.setattr(bot_app, "run_correction", fake_run_correction)
    monkeypatch.setattr(bot_app, "due_targets",
                        lambda now, settings, state, games=None: [Target("correction", "2026", 1, datetime(2026, 9, 17, 13, tzinfo=UTC))])
    await bot.maybe_publish_due()
    await bot.maybe_publish_due()
    assert ran == [1]


def _reaction(message_id: int, emoji: str = "\U0001F6AB", user_id: int = 7):
    return SimpleNamespace(message_id=message_id, emoji=SimpleNamespace(name=emoji), user_id=user_id, guild_id=42)


async def test_a_reaction_on_a_printed_quote_withdraws_it_and_republishes_that_issue(tmp_path, monkeypatch):
    """This is how a member knows what to veto: they read it in the issue, react \U0001F6AB, and it comes out."""
    from commish.store.db import QuoteRow

    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.save_quotes("2026", 2, [QuoteRow(discord_message_id=111, author_discord_id=7, author_name="Jason",
                                                  text="we were robbed", posted_at="2026-09-09T12:00:00+00:00")])
    await bot.db.save_issue("2026", 2, "weekly", markdown='Jason said "we were robbed" after the loss.', storylines=[], status="posted")
    published: list[tuple] = []

    async def fake_publish(edition, week, *, force, tone_spec, correction_note=None, **kwargs):
        published.append((edition, week, force, correction_note))
        return bot_app.RunResult(edition, "2026", week, None, "md", True)

    monkeypatch.setattr(bot, "publish", fake_publish)
    await bot.on_raw_reaction_add(_reaction(111))

    assert published == [("weekly", 2, True, "A quote was withdrawn at a league member's request.")]
    assert [q.text for q in await bot.db.quotes_for("2026", 2)] == []


async def test_a_reaction_that_is_not_a_veto_of_a_printed_quote_republishes_nothing(tmp_path, monkeypatch):
    from commish.store.db import QuoteRow

    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.save_quotes("2026", 2, [QuoteRow(discord_message_id=111, author_discord_id=7, author_name="Jason",
                                                  text="we were robbed", posted_at="2026-09-09T12:00:00+00:00")])
    await bot.db.save_issue("2026", 2, "weekly", markdown="Nobody was quoted this week.", storylines=[], status="posted")
    published: list[tuple] = []

    async def fake_publish(edition, week, **kwargs):
        published.append((edition, week))
        return bot_app.RunResult(edition, "2026", week, None, "md", True)

    monkeypatch.setattr(bot, "publish", fake_publish)

    await bot.on_raw_reaction_add(_reaction(111, emoji="\U0001F44D"))  # a thumbs up is not a veto
    assert published == [] and len(await bot.db.quotes_for("2026", 2)) == 1

    await bot.on_raw_reaction_add(_reaction(111))  # a veto of a quote the issue never printed
    assert published == [], "nothing to correct: the quote was gathered but never used"
    assert await bot.db.quotes_for("2026", 2) == []


async def test_sync_commands_without_a_token_says_so_instead_of_raising(tmp_path, capsys):
    """Running any Discord command before the token is in .env should read as a missing setting, not a traceback."""
    settings = Settings(sleeper_league_id="L1", discord_guild_id=42, data_dir=tmp_path, discord_token="", _env_file=None)
    assert await slash.sync_commands(settings) == 1
    assert "DISCORD_TOKEN" in capsys.readouterr().out


def test_tone_status_reports_the_tone_that_will_actually_be_used():
    """It read the tone history with a null season, so it always answered "none yet" whatever had been voted."""
    from commish.store.db import ToneRow

    latest = ToneRow(season="2026", week=3, source="vote", mix_json='{"roast": 0.75, "hype": 0.25}', heat=2,
                     created_at="2026-09-15T13:00:00+00:00")
    text = slash.tone_status_text(override=None, heat=2, latest=latest)
    assert "roast 0.75" in text and "hype 0.25" in text
    assert "week 3" in text and "vote" in text and "Heat: 2" in text
    assert "Override: none" in text

    assert "Override: hype:0.6,roast:0.4" in slash.tone_status_text(override="hype:0.6,roast:0.4", heat=1, latest=latest)
    assert "nothing recorded yet" in slash.tone_status_text(override=None, heat=1, latest=None)


async def test_the_league_gets_the_late_notice_once_the_weekly_issue_has_given_up(tmp_path, monkeypatch):
    """The decision was three attempts then a vague notice in the channel. The notice was written but never
    sent, so the league just saw silence on a Tuesday morning."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    notices: list[str] = []

    async def fake_run_edition(settings, **kwargs):
        raise RuntimeError("Sleeper is down")

    monkeypatch.setattr(bot_app, "run_edition", fake_run_edition)
    monkeypatch.setattr(bot, "alert_commissioner", lambda text: asyncio.sleep(0))
    monkeypatch.setattr(bot, "announce_late", lambda week: notices.append(week) or asyncio.sleep(0))

    for _ in range(3):
        try:
            await bot.publish("weekly", 2, force=False, tone_spec=None, season="2026")
        except RuntimeError:
            pass

    assert notices == [2], "once, on the attempt that gives up; not on every failure"


async def test_a_failing_notebook_never_posts_a_late_notice(tmp_path, monkeypatch):
    """A notebook is allowed to say nothing on a quiet day, so its silence needs no apology."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    notices: list[str] = []

    async def fake_run_edition(settings, **kwargs):
        raise RuntimeError("Sleeper is down")

    monkeypatch.setattr(bot_app, "run_edition", fake_run_edition)
    monkeypatch.setattr(bot, "alert_commissioner", lambda text: asyncio.sleep(0))
    monkeypatch.setattr(bot, "announce_late", lambda week: notices.append(week) or asyncio.sleep(0))

    for _ in range(4):
        try:
            await bot.publish("fri", 2, force=False, tone_spec=None, season="2026")
        except RuntimeError:
            pass

    assert notices == []


async def test_a_veto_is_honoured_even_when_quoting_has_been_switched_off(tmp_path, monkeypatch):
    """Turning quoting off stops new quotes being gathered. It must not strand a quote already stored."""
    from commish.store.db import QuoteRow

    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.set_kv("quotes_enabled", "0")
    await bot.db.save_quotes("2026", 2, [QuoteRow(discord_message_id=111, author_discord_id=7, author_name="Jason",
                                                  text="we were robbed", posted_at="2026-09-09T12:00:00+00:00")])
    await bot.db.save_issue("2026", 2, "weekly", markdown="Nobody quoted here.", storylines=[], status="posted")

    await bot.on_raw_reaction_add(_reaction(111))
    assert await bot.db.quotes_for("2026", 2) == []


async def _veto_scenario(tmp_path, monkeypatch, *, edition: str, markdown: str):
    from commish.store.db import QuoteRow

    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.save_quotes("2026", 2, [QuoteRow(discord_message_id=111, author_discord_id=7, author_name="Carl",
                                                  text="honestly I should have benched him three weeks ago and I knew it",
                                                  posted_at="2026-09-09T12:00:00+00:00")])
    await bot.db.save_issue("2026", 2, edition, markdown=markdown, storylines=[], status="posted")
    republished: list[tuple[str, int, str | None]] = []

    async def fake_publish(ed, week, *, force, tone_spec, correction_note=None, **kwargs):
        republished.append((ed, week, correction_note))

    monkeypatch.setattr(bot, "publish", fake_publish)
    await bot.on_raw_reaction_add(_reaction(111))
    return bot, republished


async def test_a_quote_printed_in_a_notebook_is_withdrawn_from_that_notebook(tmp_path, monkeypatch):
    """Notebooks quote people too. The handler only ever looked at the weekly, so a notebook quote was
    marked withdrawn in the database and left on the page."""
    _, republished = await _veto_scenario(
        tmp_path, monkeypatch, edition="fri",
        markdown='Carl said "honestly I should have benched him three weeks ago and I knew it".')
    assert republished == [("fri", 2, bot_app.QUOTE_WITHDRAWN_NOTE)]


async def test_a_quote_printed_as_a_fragment_is_still_withdrawn(tmp_path, monkeypatch):
    """The validator accepts part of a reply as a quotation, so the veto has to recognise one too."""
    _, republished = await _veto_scenario(
        tmp_path, monkeypatch, edition="weekly",
        markdown='Carl said "I should have benched him three weeks ago".')
    assert republished == [("weekly", 2, bot_app.QUOTE_WITHDRAWN_NOTE)]


async def test_a_quote_that_was_never_printed_republishes_nothing(tmp_path, monkeypatch):
    _, republished = await _veto_scenario(tmp_path, monkeypatch, edition="weekly",
                                          markdown="Nobody was quoted in this issue at all.")
    assert republished == []


class _StateOnly:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def get_state(self):
        return NflState(week=2, leg=2, season="2026", season_type="regular", season_start_date="2026-09-09")

    async def get_schedule(self, season):
        return []


async def test_a_correction_run_does_not_rearm_a_weekly_that_already_gave_up(tmp_path, monkeypatch):
    """run_correction reports its result as the weekly edition, so a successful correction cleared the weekly's
    attempt counter: a weekly that had given up after three failures was retried, with a second late notice."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.set_kv("attempts:2026:1:weekly", "3")

    async def fake_run_correction(settings, *, week, **kwargs):
        return bot_app.RunResult("weekly", "2026", week, None, "", False, "no stat corrections")

    monkeypatch.setattr(bot_app, "run_correction", fake_run_correction)
    await bot.publish("correction", 1, force=False, tone_spec=None, season="2026")
    assert await bot.db.get_kv("attempts:2026:1:weekly") == "3"


async def test_the_correction_is_only_marked_done_when_it_actually_compared_scores(tmp_path, monkeypatch):
    """If the weekly had not posted by Thursday, the check found nothing to compare but was marked done anyway,
    so a weekly posted by hand later that day never had its stat corrections applied."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    reason = {"value": "weekly issue not posted"}

    async def fake_run_correction(settings, *, week, **kwargs):
        return bot_app.RunResult("weekly", "2026", week, None, "", False, reason["value"])

    monkeypatch.setattr(bot_app, "run_correction", fake_run_correction)
    await bot.publish("correction", 1, force=False, tone_spec=None, season="2026")
    assert await bot.db.get_kv("correction_checked:2026:1") is None, "nothing was compared, so try again next tick"

    reason["value"] = "no stat corrections"
    await bot.publish("correction", 1, force=False, tone_spec=None, season="2026")
    assert await bot.db.get_kv("correction_checked:2026:1") is not None


async def test_a_manual_publish_without_a_week_counts_against_the_same_issue_as_the_scheduler(tmp_path, monkeypatch):
    """/publish with no week counted failures under week 0, a separate counter, so after the scheduler had given up
    three more manual failures posted a second public late notice, with the wrong week's rotating excuse."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.set_kv("attempts:2026:2:weekly", "2")
    notices: list[int] = []

    async def failing(settings, **kwargs):
        raise RuntimeError("Sleeper is down")

    monkeypatch.setattr(bot_app, "SleeperClient", lambda *a, **k: _StateOnly())
    monkeypatch.setattr(bot_app, "default_week", lambda now, settings, state, edition: 2)
    monkeypatch.setattr(bot_app, "run_edition", failing)
    monkeypatch.setattr(bot, "alert_commissioner", lambda text: asyncio.sleep(0))
    monkeypatch.setattr(bot, "announce_late", lambda week: notices.append(week) or asyncio.sleep(0))

    try:
        await bot.publish("weekly", None, force=False, tone_spec=None)
    except RuntimeError:
        pass
    assert await bot.db.get_kv("attempts:2026:2:weekly") == "3"
    assert await bot.db.get_kv("attempts:2026:0:weekly") is None
    assert notices == [2]


async def test_withdrawing_a_quote_keeps_the_eye_test_the_issue_was_posted_with(tmp_path, monkeypatch):
    """The republish read the pending eye test instead, so the league's issue lost its note, or worse, printed next
    week's note this week and deleted it."""
    from commish.stats.facts import compute_week_facts
    from commish.store.db import QuoteRow
    from tests.conftest import make_matchup, make_state
    from tests.test_facts_week import four_team_week_one

    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = [make_matchup(1, 1, ["qb1"], {}), make_matchup(3, 1, ["qb3"], {}), make_matchup(2, 2, ["qb2"], {}),
                   make_matchup(4, 2, ["qb4"], {})]
    posted = compute_week_facts(league, users, rosters, matchups, [], players, [], [], week=2, next_week=3, state=make_state(),
                                commissioner_note="Jesse is the class of the league.")
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    await bot.db.set_kv("eye_test", "Next week's note, not this one's.")
    await bot.db.save_quotes("2026", 2, [QuoteRow(discord_message_id=111, author_discord_id=7, author_name="Carl",
                                                  text="honestly I should have benched him three weeks ago and I knew it",
                                                  posted_at="2026-09-09T12:00:00+00:00")])
    await bot.db.save_issue("2026", 2, "weekly", markdown='Carl said "I should have benched him three weeks ago".',
                            storylines=[], status="posted")
    await bot.db.save_issue_facts("2026", 2, "weekly", posted.model_dump_json())
    calls: list[dict] = []

    async def fake_publish(edition, week, **kwargs):
        calls.append({"edition": edition, **kwargs})

    monkeypatch.setattr(bot, "publish", fake_publish)
    await bot.on_raw_reaction_add(_reaction(111))
    assert calls and calls[0]["commissioner_note"] == "Jesse is the class of the league."


async def _ready_bot(tmp_path):
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")
    return bot


async def test_a_dropped_storyline_is_gone_from_the_list_and_from_what_the_next_issue_inherits(tmp_path):
    """Q10/Q15. /storyline drop answered "Dropped" but wrote a key nothing read, so the next issue carried the
    storyline forward anyway. The next issue reads db.latest_storylines, so that is what must change."""
    bot = await _ready_bot(tmp_path)
    await bot.db.save_issue("2026", 7, "weekly", markdown="# Week 7", storylines=["Jesse's hot start", "Dana's bench blunder"],
                            status="posted")

    assert (await _call(bot, "storyline drop", 1)).replies == ["Dropped: Jesse's hot start"]
    assert await bot.db.latest_storylines("2026") == ["Dana's bench blunder"]
    assert (await _call(bot, "storyline list")).replies == ["1. Dana's bench blunder"]
    assert (await _call(bot, "storyline drop", 5)).replies == ["Pick a number between 1 and 1."]

    # A Thursday correction regenerates the same week and stores whatever the model wrote, which can be the
    # dropped line again. The veto outlives that, and the posted issue's own record is left as it was printed.
    await bot.db.save_issue("2026", 7, "weekly", markdown="# Week 7, corrected",
                            storylines=["Jesse's hot start", "Dana's bench blunder"], status="posted")
    assert await bot.db.latest_storylines("2026") == ["Dana's bench blunder"]
    assert (await bot.db.get_issue("2026", 7, "weekly")).storylines == ["Jesse's hot start", "Dana's bench blunder"]


async def test_the_settings_commands_store_what_they_say_and_show_it_back(tmp_path):
    bot = await _ready_bot(tmp_path)

    assert (await _call(bot, "tone set", "loud")).replies[0].startswith("Bad tone spec: unknown tone 'loud'")
    assert await bot.db.get_kv("tone_override") is None
    await _call(bot, "tone set", "hype:0.6,roast:0.4")
    await _call(bot, "tone heat", 3)
    assert (await _call(bot, "tone status")).replies == ["Override: hype:0.6,roast:0.4\nHeat: 3\nLast used: nothing recorded yet"]

    await _call(bot, "quotes off")
    assert await bot.db.get_kv("quotes_enabled") == "0"
    await _call(bot, "quotes on")
    assert await bot.db.get_kv("quotes_enabled") == "1"
    assert (await _call(bot, "quotes list")).replies[0].startswith("Nothing gathered yet.")

    assert (await _call(bot, "eyetest show")).replies == ["Nothing pending."]
    await _call(bot, "eyetest set", "  Jesse looks like the class of the league.  ")
    assert (await _call(bot, "eyetest show")).replies == ["Pending: Jesse looks like the class of the league."]
    await _call(bot, "eyetest clear")
    assert await bot.db.get_kv("eye_test") is None

    await _call(bot, "punishment set", "  Sacko watch ")
    assert (await _call(bot, "punishment show")).replies == ["Last-place line: Sacko watch"]
    assert (await _call(bot, "punishment clear")).replies == ['Back to "Last place watch".']
    assert (await _call(bot, "punishment show")).replies == ["Last-place line: Last place watch"]

    assert (await _call(bot, "editions")).replies == ["Enabled editions: weekly, wed, thu, fri, sat, sun"]


async def test_quotes_list_shows_what_could_be_quoted(tmp_path):
    from commish.store.db import QuoteRow

    bot = await _ready_bot(tmp_path)
    await bot.db.save_quotes("2026", 7, [QuoteRow(111, 9, "Jason", "wait till next week", "2026-10-27T12:00:00+00:00")])
    reply = (await _call(bot, "quotes list")).replies[0]
    assert reply.endswith("Week 7: Jason: wait till next week")


async def test_manager_names_are_matched_by_sleeper_name_set_listed_and_cleared(tmp_path, monkeypatch):
    from tests.conftest import make_user

    bot = await _ready_bot(tmp_path)
    users = [make_user("u1", "jesse_ff", "Burrow's Boys"), make_user("u2", "jason_ff")]

    class FakeSleeper:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get_users(self, league_id):
            return users

    monkeypatch.setattr(slash, "SleeperClient", FakeSleeper)

    assert (await _call(bot, "manager set", "nobody", "X")).replies == ["No manager matched 'nobody'. Known: jesse_ff, jason_ff"]
    assert (await _call(bot, "manager set", "burrow's boys", " Jesse ")).replies == [
        "jesse_ff will be called **Jesse** from the next issue."]
    assert await bot.db.manager_names() == {"u1": "Jesse"}
    assert (await _call(bot, "manager list")).replies == [
        "- **jesse_ff** (Burrow's Boys) -> Jesse\n- **jason_ff** (jason_ff) -> jason_ff  _(not set)_"]
    assert (await _call(bot, "manager clear", "nobody")).replies == ["No manager matched 'nobody'."]
    assert (await _call(bot, "manager clear", "JESSE_FF")).replies == ["jesse_ff falls back to their Sleeper name."]
    assert await bot.db.manager_names() == {}


async def test_preview_dms_the_issue_or_says_exactly_why_it_failed(tmp_path, monkeypatch):
    from commish.writer.pipeline import ValidationFailed
    from commish.writer.validate import Violation

    bot = await _ready_bot(tmp_path)
    monkeypatch.setattr(slash, "run_edition", _scripted(
        bot_app.RunResult("weekly", "2026", 7, None, "# Week 7\n\nbody", False, "dry run"),
        ValidationFailed([Violation("matchups[1]", "winner_score must be '142.56'")], 2),
        RuntimeError("Sleeper is down"),
    ))

    first = await _call(bot, "preview", "weekly", 7)
    assert first.replies == ["Generating a preview. I will DM you the Markdown in a few minutes."]
    content, file = first.dms[0]
    assert content == "Preview: weekly week 7" and file.filename == "preview-weekly-week-7.md"
    assert file.fp.read() == b"# Week 7\n\nbody"
    assert (await _call(bot, "preview", "weekly", 7)).dms[0][0] == (
        "Preview failed validation:\n- [matchups[1]] winner_score must be '142.56'")
    assert (await _call(bot, "preview", "weekly", 7)).dms[0][0] == "Preview failed: RuntimeError: Sleeper is down"


async def test_publish_and_correct_report_back_even_after_the_interaction_has_expired(tmp_path, monkeypatch):
    """Generation takes minutes; Discord's follow-up window can close first, so the answer falls back to a DM."""
    bot = await _ready_bot(tmp_path)
    monkeypatch.setattr(bot, "publish", _scripted(
        bot_app.RunResult("weekly", "2026", 7, None, "md", True),
        RuntimeError("boom"),
        bot_app.RunResult("correction", "2026", 7, None, "md", False, "no stat corrections"),
        bot_app.RunResult("correction", "2026", 7, None, "md", True),
        RuntimeError("boom"),
    ))

    posted = await _call(bot, "publish", "weekly", 7)
    assert posted.replies == ["Publishing weekly week 7. This takes a few minutes.", "Posted weekly week 7."]
    expired = await _call(bot, "publish", "weekly", 7, interaction=_Interaction(followup_fails=True))
    assert expired.dms == [("Publish failed: RuntimeError", None)], "no stack trace, and still delivered"
    assert (await _call(bot, "correct", 7)).replies[-1] == "Nothing changed: no stat corrections"
    assert (await _call(bot, "correct", 7)).replies[-1] == "Corrected week 7 in place."
    failed = await _call(bot, "correct", 7, interaction=_Interaction(followup_fails=True))
    assert failed.dms == [("Correction failed: RuntimeError", None)]


async def test_the_scheduler_and_the_default_week_read_the_configured_sleeper(tmp_path, monkeypatch):
    """Two bot paths built their Sleeper client with no settings, so they always read the live API while
    run_edition read the configured one: pointed at a recorded server, the bot could pick its week from one
    Sleeper and its facts from another."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    seen: list[str] = []

    async def state(request):
        seen.append(request.path)
        # No start date, so the default week comes from Sleeper's leg alone (leg 2: the weekly recaps week 1),
        # whatever today's date is.
        return web.json_response({"week": 2, "leg": 2, "season": "2026", "season_type": "regular"})

    app = web.Application()
    app.router.add_get("/v1/state/nfl", state)
    async with TestServer(app) as server:
        base = f"http://{server.host}:{server.port}"
        settings = make_settings(tmp_path).model_copy(update={"sleeper_api_base": f"{base}/v1", "sleeper_data_base": base,
                                                              "editions": ["weekly"]})
        bot = bot_app.CommishBot(settings, slash_commands=True)
        await bot.db.init()
        monkeypatch.setattr(bot_app, "due_targets", lambda now, settings, state, games=None: [])
        monkeypatch.setattr(bot_app, "run_edition",
                            lambda settings, **kwargs: asyncio.sleep(0, bot_app.RunResult("weekly", "2026", kwargs["week"], None, "", False, "test")))

        await bot.maybe_publish_due()
        result = await bot.publish("weekly", None, force=False, tone_spec=None)

    assert seen == ["/v1/state/nfl", "/v1/state/nfl"]
    assert result.week == 1, "the default week came from the configured Sleeper's state"


async def test_without_an_anthropic_key_the_bot_says_so_once_and_never_tells_the_league_it_is_late(tmp_path, monkeypatch):
    """Discord can be set up before the Anthropic key. A missing key used to count as a failed attempt, so after
    three 15-minute ticks the league channel got the "running late" notice for a setting nobody had filled in.
    It is a missing setting, not a failure: one DM a day to the commissioner, nothing in the channel, and no
    attempts used up, so the issue still goes out once the key is added."""
    from commish.llm.base import LLMNotConfigured

    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=True)
    await bot.db.init()
    await bot.db.set_kv("season", "2026")

    class FakeSleeper:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get_state(self):
            return NflState(week=2, leg=2, season="2026", season_type="regular", season_start_date="2026-09-09")

        async def get_schedule(self, season):
            return []

    async def no_key(settings, **kwargs):
        raise LLMNotConfigured("No Anthropic credentials: set ANTHROPIC_API_KEY in .env")

    dms: list[str] = []
    late: list[int] = []

    async def alert(text):
        dms.append(text)

    async def announce(week):
        late.append(week)

    due = [Target("weekly", "2026", 1, datetime(2026, 9, 15, 13, tzinfo=UTC)),
           Target("wed", "2026", 2, datetime(2026, 9, 16, 14, tzinfo=UTC))]
    monkeypatch.setattr(bot_app, "SleeperClient", lambda *a, **k: FakeSleeper())
    monkeypatch.setattr(bot_app, "due_targets", lambda now, settings, state, games=None: due)
    monkeypatch.setattr(bot_app, "run_edition", no_key)
    monkeypatch.setattr(bot, "alert_commissioner", alert)
    monkeypatch.setattr(bot, "announce_late", announce)
    monkeypatch.setattr(bot_app, "weekly_waiting_on", lambda *a: [])

    for _ in range(5):
        await bot.maybe_publish_due()

    assert late == [], "nothing in the league channel"
    assert len(dms) == 1 and "ANTHROPIC_API_KEY" in dms[0]
    assert "the weekly issue goes out as numbers only and notebooks are skipped" in dms[0], \
        "since 2026-11-24 a missing key no longer means nothing is posted"
    assert await bot.db.get_kv("attempts:2026:1:weekly") is None, "no attempts used up by a missing setting"


# --- v0.1.0: the scheduled mode (GitHub Actions) has no gateway and no slash commands ---

def test_the_scheduled_mode_registers_no_slash_commands(tmp_path):
    """Nothing is online between scheduled runs to answer a command, so the scheduled bot has none at all."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=False)
    assert bot.tree.get_commands() == [] and bot.tree.get_commands(guild=discord.Object(id=42)) == []


class _HttpOnly:
    """Records what tick and clear_commands do with the bot instead of talking to Discord."""

    def __init__(self, monkeypatch):
        self.calls: list[str] = []
        self.synced: list[tuple[list, int | None]] = []
        test = self

        async def login(bot, token):
            test.calls.append(f"login:{token}")

        async def close(bot):
            test.calls.append("close")

        async def due(bot):
            test.calls.append(f"due:commands={len(bot.tree.get_commands(guild=discord.Object(id=42)))}")

        async def sync(tree, *, guild=None):
            test.synced.append((tree.get_commands(guild=guild), guild.id if guild else None))
            return []

        monkeypatch.setattr(bot_app.CommishBot, "login", login)
        monkeypatch.setattr(bot_app.CommishBot, "close", close)
        monkeypatch.setattr(bot_app.CommishBot, "maybe_publish_due", due)
        monkeypatch.setattr(discord.app_commands.CommandTree, "sync", sync)


async def test_tick_runs_the_scheduler_once_over_http_and_exits(tmp_path, monkeypatch):
    recorded = _HttpOnly(monkeypatch)
    settings = make_settings(tmp_path).model_copy(update={"discord_token": "t0ken"})

    assert await bot_app.tick(settings) == 0
    assert recorded.calls == ["login:t0ken", "due:commands=0", "close"]
    assert (tmp_path / "commish.db").exists(), "the database is ready before anything is published"


async def test_tick_without_a_token_says_so(tmp_path, capsys):
    assert await bot_app.tick(make_settings(tmp_path)) == 1
    assert "DISCORD_TOKEN" in capsys.readouterr().out


async def test_clear_commands_syncs_an_empty_list_to_the_server(tmp_path, monkeypatch, capsys):
    """Commands left registered from the always-on test would show in Discord and never answer."""
    recorded = _HttpOnly(monkeypatch)
    settings = make_settings(tmp_path).model_copy(update={"discord_token": "t0ken"})

    assert await slash.clear_commands(settings) == 0
    assert recorded.synced == [([], 42)]
    assert recorded.calls == ["login:t0ken", "close"]
    assert "cleared the slash commands from the server" in capsys.readouterr().out


async def test_the_scheduler_hands_sleepers_schedule_to_the_due_check(tmp_path, monkeypatch):
    from commish.sleeper.models import ScheduledGame

    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=False)
    await bot.db.init()
    games = [ScheduledGame(week=12, date="2026-11-25", status="pre_game", away="GB", home="LAR")]
    seen: list = []

    class FakeSleeper(_StateOnly):
        async def get_schedule(self, season):
            seen.append(season)
            return games

    def due(now, settings, state, games=None):
        seen.append(games)
        return []

    monkeypatch.setattr(bot_app, "SleeperClient", lambda *a, **k: FakeSleeper())
    monkeypatch.setattr(bot_app, "due_targets", due)
    await bot.maybe_publish_due()
    assert seen == ["2026", games]


async def test_a_week_still_being_played_is_not_posted_and_the_commissioner_hears_why_once_a_day(tmp_path, monkeypatch):
    """Past Tuesday 09:00 with a game not final is never normal (a moved game, or Sleeper behind), so the
    commissioner is told which game the issue is waiting for, once a day, and nothing goes to the league."""
    bot = bot_app.CommishBot(make_settings(tmp_path), slash_commands=False)
    await bot.db.init()
    dms: list[str] = []

    async def alert(text):
        dms.append(text)

    monkeypatch.setattr(bot_app, "SleeperClient", lambda *a, **k: _StateOnly())
    monkeypatch.setattr(bot_app, "due_targets", lambda now, settings, state, games=None: [])
    monkeypatch.setattr(bot_app, "weekly_waiting_on", lambda now, settings, state, games: ["NYJ at BUF (in_game)"])
    monkeypatch.setattr(bot, "alert_commissioner", alert)
    await bot.maybe_publish_due()
    await bot.maybe_publish_due()
    week = bot_app.default_week(datetime.now(UTC), bot.settings, await _StateOnly().get_state(), "weekly")
    assert dms == [f"The week {week} issue is waiting: NYJ at BUF (in_game). It posts on the first run after Sleeper "
                   "marks every game final. If a game will never finish, post it by hand (Run workflow, action publish)."]

    await bot.db.save_issue("2026", week, "weekly", markdown="# done", storylines=[], status="posted")
    await bot.db.delete_kv(f"weekly_waiting_alerted:{datetime.now(UTC).date().isoformat()}")
    await bot.maybe_publish_due()
    assert len(dms) == 1, "posted by hand already: nothing to wait for"
