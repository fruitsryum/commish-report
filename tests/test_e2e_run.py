"""Seam: commish.run.run_edition end to end: fake Sleeper server, scripted provider, fake Discord, real sqlite."""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from commish.config import Settings
from commish.llm.fake_provider import FakeProvider
from commish.run import run_edition
from commish.stats.facts import compute_week_facts
from commish.store.db import Database
from commish.writer.pipeline import ValidationFailed
from commish.writer.schema import NotebookIssue, NotebookItem
from tests.conftest import make_matchup, make_player, make_state
from tests.test_facts_week import four_team_week_one
from tests.test_publish import FakeChannel, FakeClient
from tests.test_validate import correct_newsletter

WEEK2_STARTERS = {1: ["qb1", "rb1", "wr1", "wr2"], 2: ["qb2", "rb2", "wr3", "wr4"], 3: ["qb3", "rb3", "wr5", "wr6"], 4: ["qb4", "rb4", "wr7", "wr8"]}


def dump(models):
    return [m.model_dump(mode="json") for m in models]


class SleeperFake:
    """Serves the four-team league. Week 1 is complete; week 2 matchups are scheduled; players carry designations."""

    def __init__(self):
        league, users, rosters, matchups, players = four_team_week_one()
        players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out", injury_body_part="Knee")
        players["pm"] = make_player("pm", "Patrick Mahomes", "QB", "KC")  # in the dump, on nobody's roster
        matchups[2] = [make_matchup(1, 1, WEEK2_STARTERS[1], {}), make_matchup(3, 1, WEEK2_STARTERS[3], {}),
                       make_matchup(2, 2, WEEK2_STARTERS[2], {}), make_matchup(4, 2, WEEK2_STARTERS[4], {})]
        self.league, self.users, self.rosters, self.matchups, self.players = league, users, rosters, matchups, players
        self.state = make_state(week=2)
        self.calls: list[str] = []

    def week_facts(self, week: int = 1):
        return compute_week_facts(self.league, self.users, self.rosters, self.matchups, [], self.players, [], [],
                                  week=week, next_week=week + 1, state=self.state)

    def app(self) -> web.Application:
        async def handler(request):
            self.calls.append(request.path)
            path = request.path
            if "/state/" in path:
                return web.json_response(self.state.model_dump(mode="json"))
            if path.endswith("/league/L1"):
                return web.json_response(self.league.model_dump(mode="json"))
            if path.endswith("/users"):
                return web.json_response(dump(self.users))
            if path.endswith("/rosters"):
                return web.json_response(dump(self.rosters))
            if "/matchups/" in path:
                return web.json_response(dump(self.matchups.get(int(path.rsplit("/", 1)[1]), [])))
            if "/transactions/" in path:
                return web.json_response([])
            if path.endswith("/players/nfl") or path.endswith("/players/nba"):
                return web.json_response({pid: p.model_dump(mode="json") for pid, p in self.players.items()})
            if "/trending/" in path:
                return web.json_response([])
            if path.endswith("/winners_bracket") or path.endswith("/losers_bracket"):
                return web.json_response([])
            if "/stats/nfl/" in path or "/projections/nfl/" in path:
                return web.json_response([])
            return web.Response(status=404)

        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        return app


@pytest.fixture
async def sleeper():
    fake = SleeperFake()
    async with TestServer(fake.app()) as srv:
        yield fake, f"http://{srv.host}:{srv.port}"


@pytest.fixture
def settings(sleeper, tmp_path):
    _, base = sleeper
    return Settings(sleeper_league_id="L1", sleeper_api_base=f"{base}/v1", sleeper_data_base=base, discord_channel_id=555,
                    data_dir=tmp_path, timezone="America/New_York", _env_file=None)


@pytest.fixture
def discord():
    channel = FakeChannel(555)
    return FakeClient(channel), channel


def weekly_provider(fake: SleeperFake, week: int = 1) -> FakeProvider:
    return FakeProvider(lambda prompt, model: correct_newsletter(fake.week_facts(week)))


async def test_weekly_publish_posts_once_and_is_idempotent(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord
    result = await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))

    assert result.posted and result.week == 1 and "**Jesse 142.56, Jason 98.10**" in result.markdown
    thread = channel.threads[0]
    assert thread.name == "Week 1 Commissioner Report" and not any(m.file for m in thread.sent)
    assert channel.sent[-1].poll.question.startswith("How should next week's issue sound")
    row = await Database(settings.db_path, league_id=settings.sleeper_league_id).get_issue("2026", 1, "weekly")
    assert row.status == "posted" and row.thread_id == thread.id and row.poll_message_id == channel.sent[-1].id
    assert row.storylines == ["Jesse's hot start", "Dana's bench blunder"]

    sends_before = (len(channel.sent), len(thread.sent))
    again = await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    assert not again.posted and again.skipped_reason == "already posted"
    assert (len(channel.sent), len(thread.sent)) == sends_before
    notices = [m for m in channel.sent if (m.content or "").startswith("Heads up:")]
    assert len(notices) == 1, "the quote policy is announced once, before the first issue, and never again"


async def test_dry_run_generates_without_posting(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord
    result = await run_edition(settings, edition="weekly", week=1, dry_run=True, client=client, provider=weekly_provider(fake))
    assert result.issue is not None and result.markdown.startswith("# ") and not result.posted
    assert channel.sent == [] and await Database(settings.db_path, league_id=settings.sleeper_league_id).get_issue("2026", 1, "weekly") is None


async def test_crash_mid_thread_resumes_from_the_next_chunk(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord
    channel.thread_fail_after = 1  # the thread accepts one chunk, then the process dies
    with pytest.raises(RuntimeError):
        await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    row = await Database(settings.db_path, league_id=settings.sleeper_league_id).get_issue("2026", 1, "weekly")
    thread = channel.threads[0]
    embed_message = next(m for m in channel.sent if m.embed)
    assert row.status == "posting" and row.message_ids == [embed_message.id, thread.sent[0].id]

    thread.fail_after = None
    result = await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    assert result.posted and len(channel.threads) == 1  # no second thread, no second embed
    # the missing chunk and the quote reminder that closes every thread; nothing attached
    assert len(thread.sent) == 3 and not any(m.file for m in thread.sent)
    assert len([m for m in channel.sent if m.embed]) == 1


async def test_force_republish_edits_in_place_without_a_second_poll(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord
    await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    thread = channel.threads[0]
    first_chunk = thread.sent[0]

    result = await run_edition(settings, edition="weekly", week=1, force=True, client=client, provider=weekly_provider(fake))
    assert result.posted and first_chunk.content.startswith("(corrected ")
    assert len([m for m in channel.sent if m.poll]) == 1 and len(channel.threads) == 1


async def test_poll_votes_set_next_weeks_tone(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord
    await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    poll = channel.sent[-1].poll
    for answer in poll.answers:
        answer.vote_count = {"Roast": 3, "Hype": 1}.get(answer.text, 0)

    # Week 2 is now complete: reuse week 1 scores; week 3 is scheduled for previews.
    fake.matchups[2] = [m.model_copy(update={"roster_id": m.roster_id}) for m in fake.matchups[1]]
    fake.matchups[3] = [make_matchup(1, 1, WEEK2_STARTERS[1], {}), make_matchup(2, 1, WEEK2_STARTERS[2], {}),
                        make_matchup(3, 2, WEEK2_STARTERS[3], {}), make_matchup(4, 2, WEEK2_STARTERS[4], {})]
    fake.rosters = [r.model_copy(update={"settings": r.settings.model_copy(update={"wins": r.settings.wins * 2, "losses": r.settings.losses * 2})})
                    for r in fake.rosters]
    provider = weekly_provider(fake, week=2)
    result = await run_edition(settings, edition="weekly", week=2, client=client, provider=provider)

    assert result.posted and poll.ended
    assert result.issue.tone.primary.value == "roast" and result.issue.tone.accent is None  # 3 of 4 votes: no accent
    tone = await Database(settings.db_path, league_id=settings.sleeper_league_id).latest_tone("2026")
    assert tone.source == "vote" and tone.week == 2


async def test_validation_failure_posts_nothing_and_leaves_no_posted_issue(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord

    def bad(prompt, model):
        n = correct_newsletter(fake.week_facts())
        n.closing = "Patrick Mahomes would have scored more."
        return n

    with pytest.raises(ValidationFailed):
        await run_edition(settings, edition="weekly", week=1, client=client, provider=FakeProvider(bad))
    assert channel.sent == [] and await Database(settings.db_path, league_id=settings.sleeper_league_id).get_issue("2026", 1, "weekly") is None


async def test_quiet_notebook_day_posts_nothing_and_records_the_snapshot(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord
    db = Database(settings.db_path, league_id=settings.sleeper_league_id)
    await db.init()
    await db.save_injury_snapshot("2026", 2, "wed", {"wr2": "Out"})  # Nacua was already Out on Wednesday

    def notebook(prompt, model):
        return NotebookIssue(headline="Quiet", items=[NotebookItem(subhead="Nothing", body="Nothing changed.", roster_ids=[1], matchup_id=None)],
                             storylines_for_next_issue=[])

    result = await run_edition(settings, edition="fri", week=2, client=client, provider=FakeProvider(notebook))
    assert not result.posted and result.skipped_reason == "quiet day, nothing to report" and channel.sent == []
    assert await db.last_injury_snapshot("2026") == {"wr2": "Out"}


async def test_notebook_with_a_new_designation_is_posted(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord

    def notebook(prompt, model):
        return NotebookIssue(headline="Nacua ruled Out", storylines_for_next_issue=[],
                             items=[NotebookItem(subhead="Jesse vs Norman", body="Jesse goes in without Puka Nacua.", roster_ids=[1, 3], matchup_id=1),
                                    NotebookItem(subhead="Nacua Out", body="Puka Nacua is Out for Week 2, a blow to Jesse.", roster_ids=[1], matchup_id=None)])

    result = await run_edition(settings, edition="fri", week=2, client=client, provider=FakeProvider(notebook))
    assert result.posted and channel.sent[0].content.startswith("## Friday Notebook, Week 2")
    body = "\n".join(m.content or "" for m in channel.sent)
    assert "-# Jesse (1-0, W1) vs Norman (1-0, W1). No projection yet. Out: Puka Nacua (Jesse)." in body
    row = await Database(settings.db_path, league_id=settings.sleeper_league_id).get_issue("2026", 2, "fri")
    assert row.status == "posted" and (await Database(settings.db_path, league_id=settings.sleeper_league_id).last_injury_snapshot("2026")) == {"wr2": "Out"}


async def test_thursday_correction_republishes_in_place_only_when_a_score_moved(settings, sleeper, discord):
    """Q23: the posted fact sheet is compared with a fresh pull; the thread note lists exactly which scores moved,
    and the commissioner's eye test survives the re-run."""
    from commish.run import run_correction

    fake, _ = sleeper
    client, channel = discord
    db = Database(settings.db_path, league_id=settings.sleeper_league_id)
    await db.init()
    await db.set_kv("eye_test", "Jesse looks like the class of the league.")
    await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    thread = channel.threads[0]
    first_chunk = thread.sent[0]

    unchanged = await run_correction(settings, week=1, client=client, provider=weekly_provider(fake))
    assert not unchanged.posted and unchanged.skipped_reason == "no stat corrections"
    assert not first_chunk.content.startswith("(corrected")

    # Sleeper corrects a rushing line on Thursday: Jesse 142.56 becomes 142.80.
    fake.matchups[1][0] = make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.30, "wr1": 42.0, "wr2": 30.0, "bn1": 12.0})
    corrected = await run_correction(settings, week=1, client=client, provider=weekly_provider(fake))
    assert corrected.posted and first_chunk.content.startswith("(corrected ")
    assert "**Jesse 142.80, Jason 98.10**" in corrected.markdown
    assert "**Commissioner's eye test:** Jesse looks like the class of the league." in corrected.markdown
    notes = [m.content for m in thread.sent if (m.content or "").startswith("Corrected: ")]
    assert notes == ["Corrected: Stat corrections: Jesse 142.56 to 142.80."]
    assert len([m for m in channel.sent if m.poll]) == 1 and len(channel.threads) == 1

    again = await run_correction(settings, week=1, client=client, provider=weekly_provider(fake))
    assert not again.posted and again.skipped_reason == "no stat corrections"


async def test_a_second_model_version_is_dmd_to_commissioners_for_the_first_weeks_and_never_posted(settings, sleeper, discord):
    """Q35: the same facts written by COMPARE_MODEL go to the commissioners by DM for COMPARE_WEEKS weeks, then stop."""
    fake, _ = sleeper
    client, channel = discord
    settings = settings.model_copy(update={"compare_model": "claude-sonnet-5-5", "compare_weeks": 1, "commissioner_discord_ids": [7]})
    compare = FakeProvider(lambda prompt, model: correct_newsletter(fake.week_facts(1)), model="claude-sonnet-5-5")

    result = await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake), compare_provider=compare)
    assert result.posted and compare.calls == 1
    dm = await client.fetch_user(7)
    assert dm.sent[0].content == "Week 1 as written by claude-sonnet-5-5, for comparison with the posted issue. Not posted anywhere."
    assert any("**Jesse 142.56, Jason 98.10**" in (m.content or "") for m in dm.sent[1:])
    assert len(channel.threads) == 1 and not any("claude-sonnet-5-5" in (m.content or "") for m in channel.sent)

    later = settings.model_copy(update={"compare_weeks": 0})
    quiet = FakeProvider(lambda prompt, model: correct_newsletter(fake.week_facts(1)), model="claude-sonnet-5-5")
    await run_edition(later, edition="weekly", week=1, force=True, client=client, provider=weekly_provider(fake), compare_provider=quiet)
    assert quiet.calls == 0


async def test_the_comparison_window_counts_issues_posted_not_league_weeks(settings, sleeper, discord):
    """A bot started in week 7. Counting COMPARE_WEEKS by league week meant the comparison could never run at
    all; the window has to open with the first weekly issue the bot actually posts."""
    fake, _ = sleeper
    client, channel = discord
    fake.matchups[7], fake.matchups[8] = fake.matchups.pop(1), fake.matchups.pop(2)
    settings = settings.model_copy(update={"compare_model": "claude-sonnet-5-5", "compare_weeks": 1, "commissioner_discord_ids": [7]})
    compare = FakeProvider(lambda prompt, model: correct_newsletter(fake.week_facts(7)), model="claude-sonnet-5-5")

    result = await run_edition(settings, edition="weekly", week=7, client=client, provider=weekly_provider(fake, 7),
                               compare_provider=compare)
    assert result.posted, result.skipped_reason
    assert compare.calls == 1, "week 7 is the first issue the bot posted, so it is inside a one-issue window"
    dm = await client.fetch_user(7)
    assert dm.sent[0].content == "Week 7 as written by claude-sonnet-5-5, for comparison with the posted issue. Not posted anywhere."


async def test_a_failing_comparison_never_blocks_the_posted_issue(settings, sleeper, discord):
    fake, _ = sleeper
    client, channel = discord
    settings = settings.model_copy(update={"compare_model": "claude-sonnet-5-5", "compare_weeks": 4, "commissioner_discord_ids": [7]})
    broken = FakeProvider(lambda prompt, model: (_ for _ in ()).throw(RuntimeError("quota")), model="claude-sonnet-5-5")
    result = await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake), compare_provider=broken)
    assert result.posted and broken.calls == 1
    dm = await client.fetch_user(7)
    assert dm.sent == [] or not any("**Jesse" in (m.content or "") for m in dm.sent)


async def test_sunday_names_the_last_posted_notebook_even_when_saturday_was_quiet(settings, sleeper, discord):
    """Q34: "Changed since Friday" must point at a notebook the league actually saw. A quiet Saturday check
    records a snapshot but posts nothing, so Sunday still leads with Friday."""
    fake, _ = sleeper
    client, channel = discord

    def notebook(prompt, model):
        return NotebookIssue(headline="Nacua ruled Out", storylines_for_next_issue=[],
                             items=[NotebookItem(subhead="Nacua Out", body="Puka Nacua is Out for Week 2, a blow to Jesse.", roster_ids=[1], matchup_id=None)])

    friday = await run_edition(settings, edition="fri", week=2, client=client, provider=FakeProvider(notebook))
    assert friday.posted
    saturday = await run_edition(settings, edition="sat", week=2, client=client, provider=FakeProvider(notebook))
    assert not saturday.posted and saturday.skipped_reason == "quiet day, nothing to report"

    sunday_provider = FakeProvider(notebook)
    sunday = await run_edition(settings, edition="sun", week=2, client=client, provider=sunday_provider)
    assert sunday.posted, "Sunday's lineup alert lists designated starters even when nothing moved"
    prompt_text = sunday_provider.prompts[0].turns[0].text
    assert "Changed since Friday" in prompt_text and "Changed since Saturday" not in prompt_text

    wednesday_provider = FakeProvider(notebook)
    await run_edition(settings, edition="wed", week=3, client=client, provider=wednesday_provider, force=True)
    assert "Changed since" not in wednesday_provider.prompts[0].turns[0].text, "a new week starts without a baseline label"


async def test_with_quoting_off_no_thread_is_read_no_notice_is_posted_and_no_reminder_is_added(settings, sleeper, discord):
    """The whole feature is one setting: /quotes off, and the bot stops reading the thread entirely."""
    from commish.publish.discord_post import QUOTE_THREAD_REMINDER

    fake, _ = sleeper
    client, channel = discord
    quiet = settings.model_copy(update={"quotes_enabled": False})
    result = await run_edition(quiet, edition="weekly", week=1, client=client, provider=weekly_provider(fake))

    assert result.posted
    assert not any((m.content or "").startswith("Heads up:") for m in channel.sent)
    assert not any(m.content == QUOTE_THREAD_REMINDER for m in channel.threads[0].sent)


async def test_with_quoting_on_the_thread_carries_the_reminder(settings, sleeper, discord):
    from commish.publish.discord_post import QUOTE_THREAD_REMINDER

    fake, _ = sleeper
    client, channel = discord
    await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    assert channel.threads[0].sent[-1].content == QUOTE_THREAD_REMINDER


async def test_the_comparison_issue_is_written_once_per_week_not_again_on_every_correction(settings, sleeper, discord):
    """A stat correction, a withdrawn quote or any /publish force republishes the issue. Each one used to
    re-run the comparison model and DM the whole issue again: real money, and a second copy nobody asked for."""
    fake, _ = sleeper
    client, channel = discord
    settings = settings.model_copy(update={"compare_model": "claude-sonnet-5-5", "compare_weeks": 4, "commissioner_discord_ids": [7]})
    compare = FakeProvider(lambda prompt, model: correct_newsletter(fake.week_facts(1)), model="claude-sonnet-5-5")

    await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake), compare_provider=compare)
    assert compare.calls == 1
    dm = await client.fetch_user(7)
    sent_after_first = len(dm.sent)

    await run_edition(settings, edition="weekly", week=1, force=True, client=client, provider=weekly_provider(fake),
                      compare_provider=compare, correction_note="Stat corrections: Jesse 142.56 to 142.80.")
    assert compare.calls == 1, "the comparison belongs to the week, not to each publish of it"
    assert len(dm.sent) == sent_after_first


async def test_a_correction_leaves_next_weeks_pending_eye_test_alone(settings, sleeper, discord):
    """Any republish deleted the pending eye test, so a Thursday correction silently threw away the note the
    commissioner had already written for next week."""
    from commish.run import run_correction

    fake, _ = sleeper
    client, channel = discord
    db = Database(settings.db_path, league_id=settings.sleeper_league_id)
    await db.init()
    await db.set_kv("eye_test", "This week's note.")
    await run_edition(settings, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    assert await db.get_kv("eye_test") is None, "the first post consumes the note it printed"

    await db.set_kv("eye_test", "Next week's note.")
    fake.matchups[1][0] = make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.30, "wr1": 42.0, "wr2": 30.0, "bn1": 12.0})
    corrected = await run_correction(settings, week=1, client=client, provider=weekly_provider(fake))
    assert corrected.posted and "This week's note." in corrected.markdown and "Next week's note." not in corrected.markdown
    assert await db.get_kv("eye_test") == "Next week's note."


# ----- the command line, end to end: the same fake Sleeper server, the provider swapped at its registry -----

async def run_cli(monkeypatch, tmp_path, base: str, *argv: str, provider=None) -> int:
    """Run `python -m commish ...` in a worker thread (it calls asyncio.run itself) while this test's event loop
    keeps serving the fake Sleeper. Settings come only from the environment set here, never the checkout's .env."""
    import asyncio

    from commish import cli

    monkeypatch.setenv("COMMISH_ENV_FILE", str(tmp_path / "no.env"))
    for key, value in {"SLEEPER_LEAGUE_ID": "L1", "SLEEPER_API_BASE": f"{base}/v1", "SLEEPER_DATA_BASE": base,
                       "DATA_DIR": str(tmp_path / "data"), "DISCORD_TOKEN": "", "ANTHROPIC_API_KEY": ""}.items():
        monkeypatch.setenv(key, value)
    if provider is not None:
        monkeypatch.setattr("commish.llm.registry.get_provider", lambda settings, model=None: provider)

    def call() -> int:
        try:
            cli.main(list(argv))
        except SystemExit as exc:
            return int(exc.code or 0)
        return 0

    return await asyncio.to_thread(call)


async def test_cli_preview_prints_the_issue_writes_the_file_and_posts_nothing(sleeper, tmp_path, monkeypatch, capsys):
    fake, base = sleeper
    out = tmp_path / "issue.md"
    code = await run_cli(monkeypatch, tmp_path, base, "preview", "--week", "1", "--out", str(out), provider=weekly_provider(fake))

    printed = capsys.readouterr()
    assert code == 0
    assert "**Jesse 142.56, Jason 98.10**" in printed.out and out.read_text(encoding="utf-8") in printed.out
    assert "attempts 1]" in printed.err


async def test_cli_preview_lists_every_violation_and_exits_2_when_validation_fails(sleeper, tmp_path, monkeypatch, capsys):
    fake, base = sleeper
    wrong = correct_newsletter(fake.week_facts(1))
    wrong.matchups[0] = wrong.matchups[0].model_copy(update={"winner_score": "142.65"})
    code = await run_cli(monkeypatch, tmp_path, base, "preview", "--week", "1",
                         provider=FakeProvider(lambda prompt, model: wrong))

    err = capsys.readouterr().err
    assert code == 2
    assert "VALIDATION FAILED:" in err and "[matchups[1]] winner_score must be '142.56' :: 142.65" in err


async def test_cli_publish_and_correct_name_the_missing_token_instead_of_crashing(sleeper, tmp_path, monkeypatch, capsys):
    _, base = sleeper
    assert await run_cli(monkeypatch, tmp_path, base, "publish", "--week", "1") == 1
    assert await run_cli(monkeypatch, tmp_path, base, "correct", "--week", "1") == 1
    assert capsys.readouterr().err.count("DISCORD_TOKEN is required") == 2


async def test_cli_a_league_from_another_sport_is_a_message_not_a_traceback(sleeper, tmp_path, monkeypatch, capsys):
    """With the basketball settings file selected by mistake, preview used to end in a stack trace."""
    fake, base = sleeper
    fake.league = fake.league.model_copy(update={"sport": "nba"})
    code = await run_cli(monkeypatch, tmp_path, base, "preview", "--week", "1", provider=weekly_provider(fake))

    assert code == 2
    assert "is a Sleeper nba league, but SLEEPER_SPORT is nfl" in capsys.readouterr().err


async def test_basketball_is_refused_because_sleepers_weekly_scores_ignore_daily_lineups(sleeper, tmp_path, monkeypatch, capsys):
    """Sleeper's matchup data credits each NBA team's final lineup with the whole week. On 2026-12-07 it gave
    fruitsryum 239.50 where the app showed 260.50, and its records disagreed with Sleeper's own standings
    (minhtyyfresh 5-2 against an official 0-6). Nothing from it may be posted, or previewed as if true."""
    fake, base = sleeper
    fake.league = fake.league.model_copy(update={"sport": "nba"})
    monkeypatch.setenv("SLEEPER_SPORT", "nba")
    for command in ("preview", "publish"):
        code = await run_cli(monkeypatch, tmp_path, base, command, "--week", "1", provider=weekly_provider(fake))
        err = capsys.readouterr().err
        assert code == 2, command
        assert "Basketball can't be posted" in err and "daily lineups" in err, command
    assert not any("/matchups/" in call for call in fake.calls), "refused before a single score is read"


async def test_the_always_on_bot_path_refuses_basketball_too(settings, sleeper, discord):
    """The always-on bot calls run_edition directly, past the command-line check, so the fact builder refuses too."""
    from commish.sleeper.client import SleeperError

    fake, _ = sleeper
    client, channel = discord
    fake.league = fake.league.model_copy(update={"sport": "nba"})
    hoops = settings.model_copy(update={"sleeper_sport": "nba"})
    with pytest.raises(SleeperError, match="Basketball can't be posted"):
        await run_edition(hoops, edition="weekly", week=1, client=client, provider=weekly_provider(fake))
    assert channel.sent == [] and not any("/matchups/" in call for call in fake.calls)


async def test_cli_record_fixtures_saves_the_leagues_json_from_the_configured_sleeper(sleeper, tmp_path, monkeypatch, capsys):
    """It ignored SLEEPER_API_BASE and always called the live API, so it could not be pointed at a recorded server."""
    fake, base = sleeper
    out = tmp_path / "fixtures"
    code = await run_cli(monkeypatch, tmp_path, base, "record-fixtures", "--week", "1", "--out", str(out))

    assert code == 0
    assert sorted(p.name for p in out.iterdir()) == sorted(
        ["state.json", "league.json", "users.json", "rosters.json", "transactions.json", "winners_bracket.json",
         "matchups_1.json", "matchups_2.json", "stats_1.json", "projections_2.json", "players.json"])
    assert json.loads((out / "league.json").read_text(encoding="utf-8"))["league_id"] == "L1"
    saved = json.loads((out / "players.json").read_text(encoding="utf-8"))
    assert set(saved) == {pid for r in fake.rosters for pid in r.players} & set(fake.players)
    assert "pm" not in saved, "unrostered players are left out"
    assert any(path.startswith("/v1/league/L1") for path in fake.calls)


async def test_cli_facts_only_preview_prints_every_number_without_a_model(sleeper, tmp_path, monkeypatch, capsys):
    """Before there is an Anthropic key, the numbers can still be checked against the Sleeper app: the issue's
    own layout and code-built figures, with no prose and no model call at all."""
    fake, base = sleeper

    def no_model(settings, model=None):
        raise AssertionError("a facts-only preview must not build a model provider")

    monkeypatch.setattr("commish.llm.registry.get_provider", no_model)
    code = await run_cli(monkeypatch, tmp_path, base, "preview", "--week", "1", "--facts-only")

    out = capsys.readouterr().out
    assert code == 0
    assert "**Jesse 142.56, Jason 98.10**" in out and "**Norman 101.00, Dana 99.50**" in out
    assert "Facts only: every number below is computed from Sleeper; the writing is left out." in out
    assert "**Last place watch:** Jason (0-1) sits last, 1.40 points behind Dana." in out
    assert "Pick:" not in out, "with no writer the margin bucket would be invented"


def no_key_provider() -> FakeProvider:
    from commish.llm.base import LLMNotConfigured

    def raise_no_key(prompt, model):
        raise LLMNotConfigured("No Anthropic credentials: set ANTHROPIC_API_KEY in .env")

    return FakeProvider(raise_no_key)


async def test_without_a_key_the_weekly_issue_posts_the_numbers_alone(settings, sleeper, discord):
    """Decided 2026-11-24: until there is an Anthropic key, the league gets the week's numbers every Tuesday rather
    than nothing. No prose, so no pick (its margin would be a guess), no tone poll (there is no voice to vote on),
    and no comparison (there is nothing to compare)."""
    fake, _ = sleeper
    client, channel = discord
    settings = settings.model_copy(update={"compare_model": "claude-sonnet-5-5", "compare_weeks": 4, "commissioner_discord_ids": [7]})
    compare = FakeProvider(lambda prompt, model: correct_newsletter(fake.week_facts(1)), model="claude-sonnet-5-5")

    result = await run_edition(settings, edition="weekly", week=1, client=client, provider=no_key_provider(),
                               compare_provider=compare)

    assert result.posted, result.skipped_reason
    assert result.markdown.startswith("# Week 1 by the numbers\n\nNumbers only this week: every figure comes straight from Sleeper.")
    assert "**Jesse 142.56, Jason 98.10**" in result.markdown and "**Norman 101.00, Dana 99.50**" in result.markdown
    assert "**Last place watch:** Jason (0-1) sits last, 1.40 points behind Dana." in result.markdown
    assert "Pick:" not in result.markdown
    assert not any(m.poll for m in channel.sent), "no tone poll for an issue with no voice"
    assert compare.calls == 0
    embed = next(m.embed for m in channel.sent if m.embed)
    assert embed.title == "Week 1 by the numbers"
    row = await Database(settings.db_path, league_id=settings.sleeper_league_id).get_issue("2026", 1, "weekly")
    assert row.status == "posted" and row.facts_json and row.storylines == []


async def test_a_numbers_only_issue_still_takes_stat_corrections(settings, sleeper, discord):
    from commish.run import run_correction

    fake, _ = sleeper
    client, channel = discord
    await run_edition(settings, edition="weekly", week=1, client=client, provider=no_key_provider())
    thread = channel.threads[0]

    fake.matchups[1][0] = make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {"qb1": 30.5, "rb1": 40.30, "wr1": 42.0, "wr2": 30.0, "bn1": 12.0})
    corrected = await run_correction(settings, week=1, client=client, provider=no_key_provider())

    assert corrected.posted and "**Jesse 142.80, Jason 98.10**" in corrected.markdown
    assert thread.sent[0].content.startswith("(corrected ")
    assert not any(m.poll for m in channel.sent) and len(channel.threads) == 1


async def test_without_a_key_a_notebook_still_posts_nothing(settings, sleeper, discord):
    """A notebook is all prose around a code-built line; with no writer there is nothing worth posting, and the
    bot's once-a-day DM to the commissioner (test_bot) stays the only signal."""
    from commish.llm.base import LLMNotConfigured

    client, channel = discord
    with pytest.raises(LLMNotConfigured):
        await run_edition(settings, edition="fri", week=2, client=client, provider=no_key_provider())
    assert channel.sent == []


async def test_nothing_is_written_for_weeks_after_the_leagues_final(sleeper, discord, settings):
    """B4, decided 2026-11-24. The schedule ran notebooks to NFL week 18, but a league's season ends with its own
    final: six teams from week 15 is three rounds, so the final is week 17 and week 18 has nothing to cover."""
    fake, _ = sleeper
    client, channel = discord
    fake.league = fake.league.model_copy(update={"settings": fake.league.settings.model_copy(
        update={"playoff_teams": 6, "playoff_week_start": 15, "playoff_type": 0})})
    provider = FakeProvider(lambda prompt, model: (_ for _ in ()).throw(AssertionError("nothing should be written")))

    for edition, week in (("wed", 18), ("sun", 18), ("weekly", 18)):
        result = await run_edition(settings, edition=edition, week=week, client=client, provider=provider)
        assert not result.posted and result.skipped_reason == "the season is over (the final was week 17)", (edition, result)
    assert channel.sent == [] and provider.calls == 0


async def test_cli_eyetest_sets_shows_and_clears_the_pending_line(sleeper, tmp_path, monkeypatch, capsys):
    """v0.1.0 has no slash commands: the commissioner's line comes in through the Bot workflow's input instead,
    stored exactly where /eyetest set would store it."""
    _, base = sleeper
    assert await run_cli(monkeypatch, tmp_path, base, "eyetest", "set", "Jason's roster is better than his record.") == 0
    db = Database(tmp_path / "data" / "commish.db", league_id="L1")
    assert await db.get_kv("eye_test") == "Jason's roster is better than his record."
    assert await run_cli(monkeypatch, tmp_path, base, "eyetest", "show") == 0
    assert await run_cli(monkeypatch, tmp_path, base, "eyetest", "clear") == 0
    assert await db.get_kv("eye_test") is None
    out = capsys.readouterr().out
    assert "Pending: Jason's roster is better than his record." in out and "Cleared." in out
