"""The scheduler and publisher, shared by both ways of running The Commish Report.

- **Scheduled (v0.1.0, the default):** GitHub Actions runs `python -m commish tick`, which logs in over HTTP,
  calls `maybe_publish_due` once, and exits. No gateway connection, no slash commands, no live reactions:
  a 🚫 veto is honoured the next time an issue is built.
- **Always-on:** `python -m commish bot` (`run_bot`) connects to the gateway, calls the same `maybe_publish_due`
  every 15 minutes, acts on 🚫 reactions immediately, and answers the slash commands in `slash_commands.py`.

`CommishBot(settings, slash_commands=...)` says which one it is; only the always-on mode registers commands.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import discord
from discord import app_commands
from discord.ext import tasks

from commish.config import Settings
from commish.discord_input.thread_reader import OPT_OUT_EMOJI
from commish.llm.base import LLMNotConfigured
from commish.run import RunResult, run_correction, run_edition
from commish.schedule import default_week, due_targets, weekly_waiting_on
from commish.sleeper import SleeperClient
from commish.stats.models import WeekFacts
from commish.store.db import Database
from commish.writer.pipeline import ValidationFailed
from commish.writer.prompts import EDITION_LABELS
from commish.writer.validate import quote_appears

log = logging.getLogger(__name__)

# A failing edition is retried a bounded number of times, then left alone until the commissioner
# runs /publish. Retrying forever burned two model calls and one direct message every 15 minutes.
MAX_EDITION_ATTEMPTS = 3

# When an edition gives up, the league gets a vague, self-deprecating note rather than silence or a
# stack trace. Rotated by week so the same excuse does not run every time.
LATE_MESSAGES = (
    "The Commish Report is delayed. The newsroom is experiencing technical difficulties. Nobody is being blamed yet.",
    "No issue this morning. The backend ate it. Management has been notified.",
    "Press stopped. A server somewhere said no. Standings unaffected.",
    "The Commish Report is running late. An intern unplugged something. We are looking into it.",
    "No issue today. The newsroom is down a writer and up a problem. Back next time.",
)


def late_message(week: int) -> str:
    return LATE_MESSAGES[week % len(LATE_MESSAGES)]


QUOTE_WITHDRAWN_NOTE = "A quote was withdrawn at a league member's request."


class CommishBot(discord.Client):
    def __init__(self, settings: Settings, *, slash_commands: bool) -> None:
        intents = discord.Intents.default()
        intents.message_content = True  # replies in the issue thread may be quoted
        super().__init__(intents=intents)
        self.settings = settings
        self.tree = app_commands.CommandTree(self)  # stays empty in the scheduled mode
        self.db = Database(settings.db_path, league_id=settings.sleeper_league_id)
        self._publish_lock = asyncio.Lock()
        if slash_commands:
            from commish.bot.slash_commands import register_commands

            register_commands(self)

    async def setup_hook(self) -> None:
        await self.db.init()
        self.scheduler.start()

    async def on_ready(self) -> None:
        log.info("logged in as %s", self.user)

    async def on_raw_reaction_add(self, payload) -> None:
        """A \U0001F6AB on a stored quote withdraws it. If that quote is already in a posted issue, the issue is
        rewritten without it and edited in place, so reacting to what you read is enough to take it back."""
        emoji = getattr(payload, "emoji", None)
        name = getattr(emoji, "name", None) or str(emoji)
        if name != OPT_OUT_EMOJI:
            return
        # Deliberately not gated on the quotes setting: turning quoting off stops new replies being
        # gathered, and must not strand a quote that is already stored or already printed.
        vetoed = await self.db.veto_quote(int(payload.message_id))
        if vetoed is None:
            return
        log.info("quote by %s withdrawn from week %s", vetoed.author_name, vetoed.week)
        # Any edition of that week may have printed it, weekly or notebook, and possibly only a fragment of it:
        # the validator accepts part of a reply, so the search uses the same rule rather than an exact match.
        for edition in ["weekly", *EDITION_LABELS]:
            issue = await self.db.get_issue(vetoed.season, vetoed.week, edition)
            if issue is None or issue.status != "posted" or not quote_appears(issue.markdown or "", vetoed.text):
                continue
            # Replay the eye test this issue was posted with. Left to itself the republish reads the pending
            # note, which by now is next week's, and would print it here and delete it.
            note = None
            if edition == "weekly" and issue.facts_json:
                note = WeekFacts.model_validate_json(issue.facts_json).commissioner_note or ""
            try:
                await self.publish(edition, vetoed.week, force=True, tone_spec=None,
                                   correction_note=QUOTE_WITHDRAWN_NOTE, commissioner_note=note)
            except Exception as exc:  # noqa: BLE001 - the quote is already out of the store either way
                log.exception("could not republish %s week %s without the withdrawn quote", edition, vetoed.week)
                await self.alert_commissioner(
                    f"A quote by {vetoed.author_name} was withdrawn from the {edition} issue of week {vetoed.week}, "
                    f"but republishing failed ({type(exc).__name__}). Run /publish edition:{edition} "
                    f"week:{vetoed.week} force:true to take it out.")

    @tasks.loop(minutes=15)
    async def scheduler(self) -> None:
        try:
            await self.maybe_publish_due()
        except Exception:  # noqa: BLE001 - the loop must never die
            log.exception("scheduler tick failed")

    @scheduler.before_loop
    async def _before_scheduler(self) -> None:
        await self.wait_until_ready()

    async def maybe_publish_due(self) -> None:
        async with SleeperClient(**self.settings.sleeper_client_options) as sleeper:
            state = await sleeper.get_state()
            # Game days come from the schedule, so odd weeks need no code. Basketball's feed has another shape.
            games = await sleeper.get_schedule(state.season) if self.settings.sleeper_sport == "nfl" else None
        now = datetime.now(UTC)
        if games is not None:
            await self._report_unfinished_week(now, state, games)
        for target in due_targets(now, self.settings, state, games):
            if target.edition == "correction":
                if await self.db.get_kv(self._correction_key(target.season, target.week)):
                    continue
            else:
                existing = await self.db.get_issue(target.season, target.week, target.edition)
                if existing and existing.status == "posted":
                    continue
            attempts = int(await self.db.get_kv(self._attempt_key(target.season, target.week, target.edition)) or 0)
            if attempts >= MAX_EDITION_ATTEMPTS:
                continue
            log.info("publishing due edition %s week %s (attempt %d)", target.edition, target.week, attempts + 1)
            try:
                await self.publish(target.edition, target.week, force=False, tone_spec=None, season=target.season)
            except Exception:  # noqa: BLE001 - one failing edition must not cancel the rest of the tick
                log.exception("edition %s week %s failed", target.edition, target.week)

    async def _report_unfinished_week(self, now: datetime, state, games) -> None:
        """Past the weekly's publish time with a game not final: tell the commissioner which, once a day."""
        waiting = weekly_waiting_on(now, self.settings, state, games)
        if not waiting:
            return
        week = default_week(now, self.settings, state, "weekly")
        existing = await self.db.get_issue(state.season, week, "weekly")
        key = f"weekly_waiting_alerted:{now.date().isoformat()}"
        if (existing and existing.status == "posted") or await self.db.get_kv(key):
            return
        await self.db.set_kv(key, "1")
        log.info("weekly week %s waits for: %s", week, "; ".join(waiting))
        await self.alert_commissioner(
            f"The week {week} issue is waiting: {'; '.join(waiting)}. It posts on the first run after Sleeper marks "
            "every game final. If a game will never finish, post it by hand (Run workflow, action publish).")

    @staticmethod
    def _attempt_key(season: str, week: int, edition: str) -> str:
        return f"attempts:{season}:{week}:{edition}"

    @staticmethod
    def _correction_key(season: str, week: int) -> str:
        return f"correction_checked:{season}:{week}"

    async def publish(self, edition: str, week: int | None, *, force: bool, tone_spec: str | None,
                      season: str | None = None, correction_note: str | None = None,
                      commissioner_note: str | None = None):
        async with self._publish_lock:
            season = season or await self.db.get_kv("season") or ""
            if week is None:
                # Resolve the week before counting anything: "/publish" with no week used to count its failures
                # under week 0, a second counter beside the scheduler's, and so a second public late notice.
                async with SleeperClient(**self.settings.sleeper_client_options) as sleeper:
                    state = await sleeper.get_state()
                week = default_week(datetime.now(UTC), self.settings, state,
                                    "weekly" if edition == "correction" else edition)
            key = self._attempt_key(season, week, edition)
            try:
                if edition == "correction":
                    result = await run_correction(self.settings, week=week, client=self)
                else:
                    result = await run_edition(self.settings, edition=edition, week=week, force=force,
                                               tone_spec=tone_spec, client=self, correction_note=correction_note,
                                               commissioner_note=commissioner_note)
            except LLMNotConfigured as exc:
                # A setting nobody has filled in yet, not a failure: counted as one, three ticks later the league
                # channel was told the issue was "running late". One DM a day, and no attempts used up.
                today = datetime.now(UTC).date().isoformat()
                if not await self.db.get_kv(f"no_key_alerted:{today}"):
                    await self.db.set_kv(f"no_key_alerted:{today}", "1")
                    await self.alert_commissioner(f"{exc}\nUntil then the weekly issue goes out as numbers only and notebooks "
                                                  "are skipped; nothing about it is said in the channel.")
                raise
            except ValidationFailed as exc:
                attempts = await self._give_up_if_out_of_attempts(edition, week, key)
                await self.alert_commissioner(
                    f"{edition} week {week or '?'} was NOT posted: validation failed after retry "
                    f"(attempt {attempts} of {MAX_EDITION_ATTEMPTS}).\n"
                    + "\n".join(f"- [{v.section}] {v.message}" for v in exc.violations[:15])
                )
                raise
            except Exception as exc:  # noqa: BLE001
                attempts = await self._give_up_if_out_of_attempts(edition, week, key)
                await self.alert_commissioner(
                    f"{edition} week {week or '?'} failed (attempt {attempts} of {MAX_EDITION_ATTEMPTS}): "
                    f"{type(exc).__name__}: {exc}")
                raise
            # Only this edition's own counter. run_correction reports its result as the weekly, and clearing the
            # weekly's counter here re-armed a weekly that had already given up after three failures.
            await self.db.delete_kv(key)
            # The check is done only if it actually compared scores. "Not posted yet" must stay due, or a weekly
            # published by hand later that day never gets its stat corrections.
            if edition == "correction" and result.skipped_reason in (None, "no stat corrections"):
                await self.db.set_kv(self._correction_key(result.season, result.week), datetime.now(UTC).isoformat())
            await self._report_storylines(result)
            return result

    async def _report_storylines(self, result: RunResult) -> None:
        """The running bits the next issue inherits, so the commissioner can veto one before it becomes canon."""
        storylines = getattr(result.issue, "storylines", None) if result.issue else None
        if not storylines or not result.posted:
            return
        listed = "\n".join(f"{i}. {s}" for i, s in enumerate(storylines, start=1))
        await self.alert_commissioner(
            "Running bits the next issue will carry:\n" + listed + "\n\nDrop one with /storyline drop <number>."
        )

    async def _record_attempt(self, key: str) -> int:
        attempts = int(await self.db.get_kv(key) or 0) + 1
        await self.db.set_kv(key, str(attempts))
        return attempts

    async def _give_up_if_out_of_attempts(self, edition: str, week: int | None, key: str) -> int:
        """Count this failure and, on the one that exhausts the attempts, tell the league the weekly issue is
        late. Exactly once, and only for the weekly: a notebook is allowed to say nothing."""
        attempts = await self._record_attempt(key)
        if edition == "weekly" and attempts == MAX_EDITION_ATTEMPTS:
            await self.announce_late(week or 0)
        return attempts

    async def announce_late(self, week: int) -> None:
        if not self.settings.discord_channel_id:
            return
        try:
            channel = await self.fetch_channel(self.settings.discord_channel_id)
            await channel.send(late_message(week))
        except Exception as exc:  # noqa: BLE001 - the commissioner already got the detail
            log.warning("could not post the late notice: %s", exc)

    async def alert_commissioner(self, text: str) -> None:
        for user_id in self.settings.commissioner_discord_ids:
            try:
                user = await self.fetch_user(user_id)
                await user.send(text[:1900])
            except Exception as exc:  # noqa: BLE001
                log.warning("could not DM commissioner %s: %s", user_id, exc)

    def is_commissioner(self, user_id: int) -> bool:
        return user_id in self.settings.commissioner_discord_ids


def run_bot(settings: Settings) -> int:
    """Always-on mode: stay connected, publish on the 15-minute scheduler, answer slash commands."""
    if not settings.discord_token:
        print("DISCORD_TOKEN is required")
        return 1
    bot = CommishBot(settings, slash_commands=True)
    bot.run(settings.discord_token, log_handler=None)
    return 0


async def tick(settings: Settings) -> int:
    """Scheduled mode (v0.1.0): one pass of the scheduler, then exit. Run as often as you like: an issue already
    posted is skipped, so a repeated or overlapping schedule never posts twice."""
    if not settings.discord_token:
        print("DISCORD_TOKEN is required")
        return 1
    bot = CommishBot(settings, slash_commands=False)
    await bot.login(settings.discord_token)  # HTTP only: posting, editing and DMs need no gateway connection
    try:
        await bot.db.init()
        await bot.maybe_publish_due()
    finally:
        await bot.close()
    return 0
