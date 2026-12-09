"""Orchestration: build facts, pick a tone, generate, validate, render, post. Used by the CLI and the bot."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from commish.config import Settings
from commish.llm.base import LLMNotConfigured, LLMProvider, Usage
from commish.schedule import default_week
from commish.sleeper import SleeperClient
from commish.stats.corrections import correction_note, score_changes
from commish.stats.facts import build_day_facts, build_week_facts
from commish.stats.models import DayFacts, QuoteFact, WeekFacts
from commish.stats.names import load_nicknames
from commish.stats.playoffs import final_week
from commish.store.backup import backup_database
from commish.writer.prompts import EDITION_LABELS
from commish.store.db import Database, IssueRow
from commish.writer.pipeline import Issue, generate_notebook, generate_weekly
from commish.writer.tones import ResolvedTone, Tone, ToneMix, mix_from_votes, parse_tone_spec, resolve

if TYPE_CHECKING:
    import discord

log = logging.getLogger(__name__)

POLL_QUESTION = "How should next week's issue sound? (pick two for a mix)"
POLL_ANSWERS = {"Broadcast": Tone.broadcast, "Hype": Tone.hype, "Mock-epic": Tone.mock_epic, "Roast": Tone.roast}
NOTEBOOK_TITLES = {
    "wed": "Wednesday Notebook",
    "thu": "Thursday Notebook",
    "fri": "Friday Notebook",
    "sat": "Saturday Notebook",
    "sun": "Sunday Lineup Alert",
    "mon": "Monday Night Stakes",
}
FANTASY_POSITIONS = {"QB", "RB", "WR", "TE", "K", "DEF", "PG", "SG", "SF", "PF", "C", "G", "F"}
NUMBERS_ONLY_MODEL = "numbers-only"


@dataclass
class RunResult:
    edition: str
    season: str
    week: int
    issue: Issue | None
    markdown: str
    posted: bool
    skipped_reason: str | None = None


def _mix_json(mix: ToneMix) -> dict[str, float]:
    return {tone.value: weight for tone, weight in mix.weights.items()}


async def resolve_tone(db: Database, season: str, week: int, tone_spec: str | None,
                       poll_counts: dict[str, int] | None) -> ResolvedTone:
    heat = int(await db.get_kv("heat") or 1)
    override = tone_spec or await db.get_kv("tone_override")
    if override:
        if not tone_spec:
            await db.delete_kv("tone_override")  # an override applies to one issue only
        mix = parse_tone_spec(override)
        await db.save_tone(season, week, "override", _mix_json(mix), heat)
        return resolve(mix, heat)
    if poll_counts:
        counts = {POLL_ANSWERS[name]: n for name, n in poll_counts.items() if name in POLL_ANSWERS}
        if sum(counts.values()) > 0:
            mix = mix_from_votes(counts, multi_select_mix=True)
            await db.save_tone(season, week, "vote", _mix_json(mix), heat)
            return resolve(mix, heat)
    latest = await db.latest_tone(season)
    if latest and latest.mix:
        return resolve(ToneMix({Tone(k): float(v) for k, v in latest.mix.items()}), heat)
    mix = ToneMix({Tone.broadcast: 1.0})
    await db.save_tone(season, week, "default", _mix_json(mix), heat)
    return resolve(mix, heat)


async def run_edition(
    settings: Settings,
    *,
    edition: str,
    week: int | None,
    force: bool = False,
    tone_spec: str | None = None,
    dry_run: bool = False,
    client: "discord.Client | None" = None,
    provider: LLMProvider | None = None,
    now: datetime | None = None,
    correction_note: str | None = None,
    commissioner_note: str | None = None,
    compare_provider: LLMProvider | None = None,
) -> RunResult:
    """`commissioner_note` overrides the pending eye test; a correction passes the one the issue was posted with."""
    from commish.llm.registry import get_provider
    from commish.render.discord import headline_embed
    from commish.render.markdown import render_notebook, render_weekly

    now = now or datetime.now(UTC)
    db = Database(settings.db_path, league_id=settings.sleeper_league_id)
    await db.init()
    # The YAML file seeds the mapping; anything the commissioner set through Discord wins, so names
    # can be fixed without shell access to the machine the bot runs on.
    names = {**load_nicknames(settings.nicknames_file), **await db.manager_names()}
    provider = provider or get_provider(settings)

    async with SleeperClient(**settings.sleeper_client_options) as sleeper:
        state = await sleeper.get_state()
        season = state.season
        await db.set_kv("season", season)
        target_week = week or default_week(now, settings, state, edition)
        # B4: Sleeper's calendar runs to NFL week 18; a league's season ends with its own final.
        last = final_week(await sleeper.get_league(settings.sleeper_league_id))
        if target_week > last:
            return RunResult(edition, season, target_week, None, "", False, f"the season is over (the final was week {last})")

        existing = await db.get_issue(season, target_week, edition)
        if existing and existing.status == "posted" and not force and not dry_run:
            return RunResult(edition, season, target_week, None, existing.markdown or "", False, "already posted")

        quoting = await quotes_enabled(db, settings)
        quotes = await _collect_quotes(db, client, season, target_week, enabled=quoting)
        players = await sleeper.get_players()
        known_names = {p.display_name for p in players.values() if p.position in FANTASY_POSITIONS}
        previous_storylines = await db.latest_storylines(season)
        day: DayFacts | None = None
        facts: WeekFacts | None = None
        ranks: dict[int, int] | None = None
        previous_headline: str | None = None
        pending_eye_test: str | None = None

        if edition == "weekly":
            prev_raw = await db.get_kv(f"power_ranks:{season}:{target_week - 1}")
            prev_ranks = {int(k): int(v) for k, v in json.loads(prev_raw).items()} if prev_raw else None
            facts = await build_week_facts(sleeper, settings.sleeper_league_id, target_week, quotes=quotes, names=names,
                                           previous_power_ranks=prev_ranks,
                                           commissioner_note=commissioner_note if commissioner_note is not None
                                           else (pending_eye_test := await db.get_kv("eye_test")),
                                           last_place_title=await db.get_kv("last_place_title") or settings.last_place_title)
            poll_counts = await _tally_previous_poll(db, client, settings, season, target_week)
            tone = await resolve_tone(db, season, target_week, tone_spec, poll_counts)
            previous_headline = await db.latest_headline(season)
            try:
                issue = await generate_weekly(facts, tone, provider, previous_storylines=previous_storylines,
                                              previous_headline=previous_headline, known_player_names=known_names)
            except LLMNotConfigured:
                # Decided 2026-11-24: with no key the league still gets the week's numbers. Only a missing key;
                # an issue the model wrote and the validator rejected still posts nothing.
                log.warning("no Anthropic key: posting week %s as numbers only", target_week)
                issue = _numbers_only_issue(facts, tone)
            markdown = render_weekly(issue.output, facts)  # type: ignore[arg-type]
            embed = headline_embed(issue.output, facts)  # type: ignore[arg-type]
            ranks = {row.roster_id: row.rank for row in facts.power_rankings}
        else:
            # Measured against the check before this one, so a re-run reports the same changes it did the first time.
            # The label names the last notebook the league actually saw this week: a quiet day records a snapshot
            # identical to the one before it, so the diff is the same either way.
            snapshot = await db.last_injury_snapshot(season, before=(target_week, edition))
            changes_since = await _last_posted_notebook_label(db, season, target_week, edition)
            day = await build_day_facts(sleeper, settings.sleeper_league_id, target_week, edition,  # type: ignore[arg-type]
                                        previous_injury_statuses=snapshot, quotes=quotes, names=names, changes_since=changes_since)
            if day.is_quiet and not force:
                await db.save_injury_snapshot(season, target_week, edition, _injury_statuses(day))
                return RunResult(edition, season, target_week, None, "", False, "quiet day, nothing to report")
            tone = await resolve_tone(db, season, target_week, tone_spec, None)
            issue = await generate_notebook(day, tone, provider, previous_storylines=previous_storylines,
                                            known_player_names=known_names)
            markdown = render_notebook(issue.output, day)  # type: ignore[arg-type]
            embed = None

    log.info("generated %s week %s (%s attempts, %s tokens out, model %s)", edition, target_week, issue.attempts,
             issue.usage.output_tokens, issue.model)

    if dry_run or client is None:
        return RunResult(edition, season, target_week, issue, markdown, False, "dry run" if dry_run else "no discord client")

    posted = await _post(settings, db, client, edition, season, target_week, issue, markdown, embed, force, existing,
                         correction_note)
    if posted and ranks is not None:
        await db.set_kv(f"power_ranks:{season}:{target_week}", json.dumps(ranks))
        if pending_eye_test is not None:
            # Consumed only by the issue that printed it. A correction or a withdrawn quote replays the note the
            # issue was posted with, and must not throw away one the commissioner has written for next week.
            await db.delete_kv("eye_test")
    if posted and facts is not None:
        await db.save_issue_facts(season, target_week, edition, facts.model_dump_json())
    if posted and facts is not None and issue.model != NUMBERS_ONLY_MODEL:
        await _send_comparison(db, settings, client, facts, tone, previous_storylines, previous_headline, known_names,
                               compare_provider, target_week)
    if posted and day is not None:
        await db.save_injury_snapshot(season, target_week, edition, _injury_statuses(day))
    return RunResult(edition, season, target_week, issue, markdown, posted, None if posted else "already posted")


def _numbers_only_issue(facts: WeekFacts, tone: ResolvedTone) -> Issue:
    from commish.render.markdown import NUMBERS_ONLY_LEDE, numbers_only_newsletter

    output = numbers_only_newsletter(facts, headline=f"Week {facts.week} by the numbers", lede=NUMBERS_ONLY_LEDE)
    return Issue(edition="weekly", season=facts.season, week=facts.week, tone=tone, output=output, storylines=[],
                 raw_text="", model=NUMBERS_ONLY_MODEL, usage=Usage(), attempts=0)


async def _last_posted_notebook_label(db: Database, season: str, week: int, edition: str) -> str | None:
    """Weekday name of the most recent posted notebook earlier in the same week, or None."""
    order = list(EDITION_LABELS)
    if edition not in order:
        return None
    for earlier in reversed(order[:order.index(edition)]):
        row = await db.get_issue(season, week, earlier)
        if row is not None and row.status == "posted":
            return EDITION_LABELS[earlier]
    return None


async def _send_comparison(db: Database, settings: Settings, client, facts: WeekFacts, tone: ResolvedTone,
                           previous_storylines: list[str], previous_headline: str | None, known_names: set[str],
                           compare_provider: LLMProvider | None, week: int) -> None:
    """Q35: the same facts written by COMPARE_MODEL, by direct message to the commissioners, never posted.
    Runs for the first COMPARE_WEEKS weekly issues posted and then stops on its own; a failure here never
    touches the issue. Counted in issues, not league weeks: a bot started mid-season would find a window of
    weeks 1 to 4 already closed.

    Once per week, not once per publish: a stat correction or a withdrawn quote republishes the issue, and
    each republish would otherwise buy a second comparison and DM it again."""
    if not settings.compare_model or client is None or not settings.commissioner_discord_ids:
        return
    already = f"compared:{facts.season}:{week}"
    if await db.get_kv(already):
        return
    if await db.count_kv_prefix(f"compared:{facts.season}:") >= settings.compare_weeks:
        return
    from commish.llm.registry import get_provider
    from commish.render.discord import chunk_markdown
    from commish.render.markdown import render_weekly

    provider = compare_provider or get_provider(settings, model=settings.compare_model)
    try:
        other = await generate_weekly(facts, tone, provider, previous_storylines=previous_storylines,
                                      previous_headline=previous_headline, known_player_names=known_names)
        markdown = render_weekly(other.output, facts)  # type: ignore[arg-type]
        header = (f"Week {week} as written by {settings.compare_model}, for comparison with the posted issue. "
                  "Not posted anywhere.")
        for user_id in settings.commissioner_discord_ids:
            user = await client.fetch_user(user_id)
            await user.send(header)
            for chunk in chunk_markdown(markdown):
                await user.send(chunk)
        await db.set_kv(already, settings.compare_model)
    except Exception as exc:  # noqa: BLE001 - the comparison is a courtesy
        log.warning("comparison issue by %s for week %s failed: %s", settings.compare_model, week, exc)


async def _post(settings: Settings, db: Database, client, edition: str, season: str, week: int, issue: Issue,
                markdown: str, embed: dict[str, str] | None, force: bool, existing: IssueRow | None,
                correction_note: str | None = None) -> bool:
    from commish.publish.discord_post import QUOTE_THREAD_REMINDER, DiscordPoster
    from commish.publish.state import IssueState
    from commish.render.discord import chunk_markdown

    if not settings.discord_channel_id:
        raise RuntimeError("DISCORD_CHANNEL_ID is required to publish")
    backup_database(settings.db_path)
    state = IssueState(db)
    if not await state.begin(season, week, edition, force):
        return False
    resuming = existing is not None and existing.status == "posting" and not force
    tone_json = json.dumps({"primary": issue.tone.primary.value,
                            "accent": issue.tone.accent.value if issue.tone.accent else None, "heat": issue.tone.heat})
    await state.mark_posting(season, week, edition, tone_json=tone_json, markdown=markdown,
                             storylines_json=json.dumps(issue.storylines),
                             headline=getattr(issue.output, "headline", None))
    poster = DiscordPoster(client, settings.discord_channel_id)
    quoting = await quotes_enabled(db, settings)
    if edition == "weekly" and quoting:
        announced = bool(await db.get_kv("quote_policy_announced"))
        await poster.announce_quote_policy(already_announced=announced)
        if not announced:
            await db.set_kv("quote_policy_announced", "1")

    async def on_message_id(message_id: int) -> None:
        await state.record_message(season, week, edition, message_id)

    async def on_thread_id(thread_id: int) -> None:
        await db.record_thread_id(season, week, edition, thread_id)

    chunks = chunk_markdown(markdown)
    if edition == "weekly" and quoting:
        chunks.append(QUOTE_THREAD_REMINDER)  # the last word in the thread: what can be quoted, and how to stop it
    try:
        if edition == "weekly":
            reuse = existing is not None and (resuming or force) and bool(existing.message_ids)
            result = await poster.post_weekly(
                week=week, embed=embed or {}, chunks=chunks, markdown=markdown,
                poll_question=None if issue.model == NUMBERS_ONLY_MODEL else POLL_QUESTION,
                poll_answers=list(POLL_ANSWERS), on_message_id=on_message_id,
                existing_message_ids=existing.message_ids if reuse else None,
                thread_id=existing.thread_id if reuse else None, edit_in_place=bool(force and reuse),
                on_thread_id=on_thread_id, timezone=settings.timezone, correction_note=correction_note,
            )
            poll_id = result.poll_message_id or (existing.poll_message_id if existing else None)
        else:
            reuse = existing is not None and force and bool(existing.message_ids)
            result = await poster.post_notebook(title=f"{NOTEBOOK_TITLES.get(edition, edition)}, Week {week}",
                                                chunks=chunks, on_message_id=on_message_id,
                                                existing_message_ids=existing.message_ids if reuse else None,
                                                edit_in_place=reuse, timezone=settings.timezone,
                                                correction_note=correction_note)
            poll_id = None
    except Exception as exc:  # noqa: BLE001 - record the failure state, then re-raise
        current = await state.existing(season, week, edition)
        if current is not None and current.message_ids:
            await state.mark_interrupted(season, week, edition, str(exc))
        else:
            await state.mark_failed(season, week, edition, str(exc))
        await state.release(season, week, edition)  # a crashed run must not hold the lease
        raise
    # Authoritative, rather than append-only: an in-place correction can drop chunks, and the resume
    # path reads this list as "the embed, then one id per chunk".
    await db.set_message_ids(season, week, edition, result.message_ids)
    await state.mark_posted(season, week, edition, thread_id=result.thread_id, poll_message_id=poll_id)
    await state.release(season, week, edition)
    return True


async def quotes_enabled(db: Database, settings: Settings) -> bool:
    """The commissioner can turn quoting off from Discord without shell access; the setting is the default."""
    stored = await db.get_kv("quotes_enabled")
    if stored is None:
        return settings.quotes_enabled
    return stored == "1"


async def _collect_quotes(db: Database, client, season: str, week: int, *, enabled: bool = True) -> list[QuoteFact]:
    """Replies in the previous weekly issue's thread become quotable material for this week."""
    from commish.discord_input.thread_reader import read_thread_quotes

    if not enabled:
        return []
    stored = await db.quotes_for(season, week)
    if client is None:
        return stored
    previous = await db.get_issue(season, week - 1, "weekly")
    if previous is None or previous.thread_id is None:
        return stored
    since = datetime.fromisoformat(previous.updated_at) if previous.updated_at else None
    try:
        quotes = await read_thread_quotes(client, previous.thread_id, since=since)
    except Exception as exc:  # noqa: BLE001 - quotes are optional
        log.warning("could not read thread quotes: %s", exc)
        return stored
    if quotes:
        await db.save_quotes(season, week, quotes)
        return await db.quotes_for(season, week)
    return stored


async def _tally_previous_poll(db: Database, client, settings: Settings, season: str, week: int) -> dict[str, int] | None:
    from commish.publish.discord_post import DiscordPoster

    if client is None or not settings.discord_channel_id:
        return None
    previous = await db.get_issue(season, week - 1, "weekly")
    if previous is None or previous.poll_message_id is None:
        return None
    try:
        return await DiscordPoster(client, settings.discord_channel_id).tally_poll(previous.poll_message_id)
    except Exception as exc:  # noqa: BLE001 - a missing poll must not block the issue
        log.warning("could not tally tone poll: %s", exc)
        return None


def _injury_statuses(day: DayFacts) -> dict[str, str | None]:
    statuses: dict[str, str | None] = {}
    for change in day.injury_changes:
        statuses[change.player.player_id] = change.new_status
    for alert in day.lineup_alerts:
        statuses[alert.player.player_id] = alert.status
    return statuses


async def run_correction(
    settings: Settings,
    *,
    week: int | None,
    client: "discord.Client | None" = None,
    provider: LLMProvider | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> RunResult:
    """Thursday re-check (Q23): pull the week again and, if any weekly total moved, republish the issue in
    place with a computed note listing exactly which scores changed. Nothing moved: nothing happens."""
    now = now or datetime.now(UTC)
    db = Database(settings.db_path, league_id=settings.sleeper_league_id)
    await db.init()
    names = {**load_nicknames(settings.nicknames_file), **await db.manager_names()}
    async with SleeperClient(**settings.sleeper_client_options) as sleeper:
        state = await sleeper.get_state()
        season = state.season
        target_week = week or default_week(now, settings, state, "weekly")
        existing = await db.get_issue(season, target_week, "weekly")
        if existing is None or existing.status != "posted":
            return RunResult("weekly", season, target_week, None, existing.markdown if existing else "", False,
                             "weekly issue not posted")
        if not existing.facts_json:
            return RunResult("weekly", season, target_week, None, existing.markdown or "", False,
                             "no fact sheet stored with this issue; republish with --force to start tracking it")
        posted = WeekFacts.model_validate_json(existing.facts_json)
        fresh = await build_week_facts(sleeper, settings.sleeper_league_id, target_week, names=names)
    changes = score_changes(posted, fresh)
    if not changes:
        return RunResult("weekly", season, target_week, None, existing.markdown or "", False, "no stat corrections")
    note = correction_note(changes, fresh)
    log.info("week %s corrections: %s", target_week, note)
    return await run_edition(settings, edition="weekly", week=target_week, force=True, client=client, provider=provider,
                             now=now, dry_run=dry_run, correction_note=note, commissioner_note=posted.commissioner_note or "")
