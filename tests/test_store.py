"""Seams: commish.store.db.Database and commish.publish.state.IssueState (real sqlite in a temp dir)."""

import pytest

from commish.publish.state import IssueState
from commish.stats.models import QuoteFact
from commish.store.db import Database


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "commish.db")
    await database.init()
    await database.init()  # idempotent
    return database


async def test_issue_round_trip_and_status_changes(db):
    assert await db.get_issue("2026", 1, "weekly") is None
    await db.save_issue("2026", 1, "weekly", markdown="# Jesse routs Jason\n\nbody", storylines=["Jesse's hot start"],
                        tone_json={"primary": "hype"}, status="posting")
    row = await db.get_issue("2026", 1, "weekly")
    assert (row.status, row.headline, row.storylines, row.tone) == ("posting", "Jesse routs Jason", ["Jesse's hot start"], {"primary": "hype"})

    ids = await db.record_message_id("2026", 1, "weekly", 111)
    ids = await db.record_message_id("2026", 1, "weekly", 222)
    await db.record_thread_id("2026", 1, "weekly", 333)
    await db.record_poll_message_id("2026", 1, "weekly", 444)
    await db.upsert_issue_status("2026", 1, "weekly", "posted")
    row = await db.get_issue("2026", 1, "weekly")
    assert (ids, row.message_ids, row.thread_id, row.poll_message_id, row.status) == ([111, 222], [111, 222], 333, 444, "posted")

    await db.save_issue("2026", 1, "weekly", markdown="# corrected", storylines=[], status="posted")  # same key: one row
    assert len(await db.list_issues("2026")) == 1
    assert (await db.get_issue("2026", 1, "weekly")).message_ids == [111, 222]  # references survive a re-save


async def test_storylines_and_headline_come_from_the_latest_posted_weekly_issue(db):
    await db.save_issue("2026", 1, "weekly", markdown="# Week one", storylines=["one"], status="posted")
    await db.save_issue("2026", 2, "weekly", markdown="# Week two", storylines=["two"], status="posted")
    await db.save_issue("2026", 3, "weekly", markdown="# Week three", storylines=["three"], status="generating")
    await db.save_issue("2026", 3, "fri", markdown="## Friday", storylines=["friday"], status="posted")

    assert await db.latest_storylines("2026") == ["two"]
    assert await db.latest_headline("2026") == "Week two"
    assert await db.latest_storylines("2025") == []


async def test_tone_history_and_kv(db):
    await db.save_tone("2026", 1, "default", {"broadcast": 1.0}, heat=1)
    await db.save_tone("2026", 2, "vote", {"hype": 0.6, "roast": 0.4}, heat=2)
    latest = await db.latest_tone("2026")
    assert (latest.week, latest.source, latest.mix, latest.heat) == (2, "vote", {"hype": 0.6, "roast": 0.4}, 2)

    await db.set_kv("heat", "3")
    assert await db.get_kv("heat") == "3" and await db.get_kv("missing", "fallback") == "fallback"
    await db.delete_kv("heat")
    assert await db.get_kv("heat") is None


async def test_quotes_are_deduplicated_and_returned_as_facts(db):
    quotes = [QuoteFact(author_roster_id=None, author_name="Jason", text="we are not scared", posted_at="2026-09-15T10:00:00+00:00"),
              QuoteFact(author_roster_id=None, author_name="Dana", text="Norman is done", posted_at="2026-09-15T11:00:00+00:00")]
    assert await db.save_quotes("2026", 2, quotes) == 2
    await db.save_quotes("2026", 2, quotes)  # same messages again: no duplicates
    stored = await db.quotes_for("2026", 2)
    assert [(q.author_name, q.text) for q in stored] == [("Jason", "we are not scared"), ("Dana", "Norman is done")]


async def test_injury_snapshots_are_ordered_by_week_and_edition(db):
    await db.save_injury_snapshot("2026", 2, "wed", {"wr2": None, "qb3": "Questionable"})
    await db.save_injury_snapshot("2026", 2, "fri", {"wr2": "Out", "qb3": "Questionable"})
    await db.save_injury_snapshot("2026", 3, "weekly", {"wr2": "Out", "qb3": None})

    assert await db.last_injury_snapshot("2026") == {"wr2": "Out", "qb3": None}
    assert await db.last_injury_snapshot("2026", before=(3, "weekly")) == {"wr2": "Out", "qb3": "Questionable"}
    assert await db.last_injury_snapshot("2026", before=(2, "fri")) == {"wr2": None, "qb3": "Questionable"}
    assert await db.last_injury_snapshot("2025") is None


async def test_issue_state_blocks_reposts_and_resumes_half_posted_issues(db):
    state = IssueState(db)
    assert await state.begin("2026", 1, "weekly") is True
    await state.mark_posting("2026", 1, "weekly", tone_json='{"primary": "hype"}', markdown="# H", storylines_json='["s"]')
    await state.record_message("2026", 1, "weekly", 111)
    assert (await state.existing("2026", 1, "weekly")).status == "posting"

    # While the first publisher still holds the lease, nobody else may start.
    assert await state.begin("2026", 1, "weekly") is False

    # A crashed run releases the lease, and the next run resumes with the message ids intact.
    await state.release("2026", 1, "weekly")
    assert await state.begin("2026", 1, "weekly") is True
    assert (await state.existing("2026", 1, "weekly")).message_ids == [111]
    assert (await state.existing("2026", 1, "weekly")).status == "posting"

    await state.mark_posted("2026", 1, "weekly", thread_id=333, poll_message_id=444)
    await state.release("2026", 1, "weekly")
    assert await state.begin("2026", 1, "weekly") is False
    assert await state.begin("2026", 1, "weekly", force=True) is True

    await state.mark_failed("2026", 1, "weekly", "boom")
    assert (await state.existing("2026", 1, "weekly")).status == "failed"
    assert await db.get_kv("last_error:2026:1:weekly") == "boom"


async def test_only_one_publisher_can_claim_an_issue_at_a_time(db):
    """Confirmed blocker scen-2: begin() read then wrote, so two processes both passed the check and
    the whole issue was posted twice. The claim is now atomic and leased."""
    assert await db.claim_issue("2026", 1, "weekly") is True
    assert await db.claim_issue("2026", 1, "weekly") is False, "a second publisher must lose the race"
    assert await db.claim_issue("2026", 2, "weekly") is True, "a different edition is unaffected"


async def test_a_released_claim_can_be_resumed(db):
    """A crashed run releases its lease so the next run resumes the half-posted issue."""
    await db.claim_issue("2026", 1, "weekly")
    await db.release_claim("2026", 1, "weekly")
    assert await db.claim_issue("2026", 1, "weekly") is True


async def test_a_stale_claim_expires(db):
    await db.claim_issue("2026", 1, "weekly")
    assert await db.claim_issue("2026", 1, "weekly", lease_seconds=0) is True, "an expired lease is reclaimable"


async def test_a_posted_issue_is_only_claimable_with_force(db):
    await db.claim_issue("2026", 1, "weekly")
    await db.upsert_issue_status("2026", 1, "weekly", "posted")
    assert await db.claim_issue("2026", 1, "weekly") is False
    assert await db.claim_issue("2026", 1, "weekly", force=True) is True


async def test_manager_names_are_editable_without_touching_the_server(db):
    """The commissioner has no regular access to the machine the bot runs on, so names live in the
    database (inside the mounted data volume), not only in a YAML file on disk."""
    assert await db.manager_names() == {}

    await db.set_manager_name("u1", "Jesse")
    await db.set_manager_name("u2", "Jason")
    assert await db.manager_names() == {"u1": "Jesse", "u2": "Jason"}

    await db.set_manager_name("u2", "Jase")
    assert (await db.manager_names())["u2"] == "Jase"

    await db.clear_manager_name("u2")
    assert await db.manager_names() == {"u1": "Jesse"}


async def test_two_leagues_over_one_file_do_not_see_each_others_rows(tmp_path):
    """A second league is added by pointing another Database at the same file, so every table is
    keyed by league_id and no read crosses the boundary."""
    path = tmp_path / "commish.db"
    alpha, bravo = Database(path, league_id="alpha"), Database(path, league_id="bravo")
    await alpha.init()
    await bravo.init()

    await alpha.save_issue("2026", 1, "weekly", markdown="# Alpha week one", storylines=["alpha"], status="posted")
    await bravo.save_issue("2026", 1, "weekly", markdown="# Bravo week one", storylines=["bravo"], status="posted")
    await alpha.save_tone("2026", 1, "vote", {"hype": 1.0}, heat=3)
    await bravo.save_tone("2026", 1, "vote", {"roast": 1.0}, heat=1)
    shared = QuoteFact(author_roster_id=None, author_name="Jason", text="we are not scared", posted_at="2026-09-15T10:00:00+00:00")
    bravo_only = QuoteFact(author_roster_id=None, author_name="Dana", text="Norman is done", posted_at="2026-09-15T11:00:00+00:00")
    assert await alpha.save_quotes("2026", 1, [shared]) == 1
    assert await bravo.save_quotes("2026", 1, [shared, bravo_only]) == 2, "the same message id belongs to both leagues"
    await alpha.save_injury_snapshot("2026", 1, "weekly", {"wr2": "Out"})
    await bravo.save_injury_snapshot("2026", 1, "weekly", {"wr2": None})
    await alpha.set_manager_name("u1", "Jesse")
    await bravo.set_manager_name("u1", "Jason")
    await alpha.set_kv("season", "2026")
    await bravo.set_kv("season", "2025")

    assert (await alpha.get_issue("2026", 1, "weekly")).headline == "Alpha week one"
    assert (await bravo.get_issue("2026", 1, "weekly")).headline == "Bravo week one"
    assert len(await alpha.list_issues("2026")) == 1
    assert await alpha.latest_headline("2026") == "Alpha week one"
    assert await bravo.latest_storylines("2026") == ["bravo"]
    assert (await alpha.latest_tone("2026")).mix == {"hype": 1.0}
    assert [(t.heat, t.mix) for t in await bravo.tone_history("2026")] == [(1, {"roast": 1.0})]
    assert [q.text for q in await alpha.quotes_for("2026", 1)] == ["we are not scared"]
    assert [q.text for q in await bravo.quotes_for("2026", 1)] == ["we are not scared", "Norman is done"]
    assert await alpha.injury_snapshot("2026", 1, "weekly") == {"wr2": "Out"}
    assert await bravo.last_injury_snapshot("2026") == {"wr2": None}
    assert await alpha.manager_names() == {"u1": "Jesse"}
    assert await bravo.manager_names() == {"u1": "Jason"}
    assert (await alpha.get_kv("season"), await bravo.get_kv("season")) == ("2026", "2025")

    await bravo.delete_kv("season")
    await bravo.clear_manager_name("u1")
    assert await alpha.get_kv("season") == "2026" and await alpha.manager_names() == {"u1": "Jesse"}


async def test_a_claim_in_one_league_leaves_the_other_league_free(tmp_path):
    path = tmp_path / "commish.db"
    alpha, bravo = Database(path, league_id="alpha"), Database(path, league_id="bravo")
    await alpha.init()

    assert await alpha.claim_issue("2026", 1, "weekly") is True
    assert await bravo.claim_issue("2026", 1, "weekly") is True, "a different league is not blocked"
    assert await alpha.claim_issue("2026", 1, "weekly") is False


async def test_the_default_league_is_its_own_bucket(tmp_path):
    """run.py and bot/app.py construct Database(path) with no league, so the default must not collide."""
    path = tmp_path / "commish.db"
    default, alpha = Database(path), Database(path, league_id="alpha")
    await default.init()

    await alpha.save_issue("2026", 1, "weekly", markdown="# Alpha", storylines=[], status="posted")
    await alpha.set_kv("season", "2026")
    assert await default.get_issue("2026", 1, "weekly") is None
    assert await default.get_kv("season") is None


async def test_a_backup_is_taken_before_each_publish_and_only_seven_are_kept(tmp_path):
    """Q39: copy the database right before every publish, keep the last seven."""
    from commish.store.backup import backup_database

    db_path = tmp_path / "commish.db"
    db = Database(db_path)
    await db.init()
    await db.set_kv("season", "2026")
    made = [backup_database(db_path, stamp=f"2026-09-1{i}T09-00-00") for i in range(9)]
    backups = sorted((tmp_path / "backups").glob("commish-*.db"))
    assert len(backups) == 7 and backups[0].name == "commish-2026-09-12T09-00-00.db"
    assert made[-1].exists() and made[-1].stat().st_size > 0
    assert Database(made[-1]) is not None


async def test_the_latest_snapshot_edition_is_known_so_sunday_can_say_changed_since_friday(db):
    await db.save_injury_snapshot("2026", 2, "wed", {"wr2": None})
    await db.save_injury_snapshot("2026", 2, "fri", {"wr2": "Out"})
    assert await db.last_injury_snapshot_edition("2026") == (2, "fri")
    assert await db.last_injury_snapshot_edition("2026", before=(2, "fri")) == (2, "wed")
    assert await db.last_injury_snapshot_edition("2025") is None


async def test_the_posted_fact_sheet_is_kept_with_the_issue_for_thursday_corrections(db):
    await db.save_issue("2026", 1, "weekly", markdown="# x", storylines=[], status="posted")
    assert (await db.get_issue("2026", 1, "weekly")).facts_json is None
    await db.save_issue_facts("2026", 1, "weekly", '{"week": 1}')
    assert (await db.get_issue("2026", 1, "weekly")).facts_json == '{"week": 1}'
    await db.save_issue("2026", 1, "weekly", markdown="# y", storylines=[])  # a regeneration keeps the stored facts
    assert (await db.get_issue("2026", 1, "weekly")).facts_json == '{"week": 1}'


async def test_vetoing_a_quote_hides_it_and_names_the_issue_that_printed_it(db):
    from commish.store.db import QuoteRow

    rows = [QuoteRow(discord_message_id=111, author_discord_id=7, author_name="Jason", text="we were robbed", posted_at="2026-09-09T12:00:00+00:00"),
            QuoteRow(discord_message_id=222, author_discord_id=8, author_name="Dana", text="wait till next week", posted_at="2026-09-09T13:00:00+00:00")]
    await db.save_quotes("2026", 2, rows)
    assert [q.text for q in await db.quotes_for("2026", 2)] == ["we were robbed", "wait till next week"]

    vetoed = await db.veto_quote(111)
    assert (vetoed.season, vetoed.week, vetoed.text, vetoed.author_name) == ("2026", 2, "we were robbed", "Jason")
    assert [q.text for q in await db.quotes_for("2026", 2)] == ["wait till next week"]
    assert await db.veto_quote(111) is None, "already vetoed: nothing more to do"
    assert await db.veto_quote(999) is None, "a reaction on any other message is not a quote veto"

    await db.save_quotes("2026", 2, rows)  # a later read of the same thread must not resurrect it
    assert [q.text for q in await db.quotes_for("2026", 2)] == ["wait till next week"]
