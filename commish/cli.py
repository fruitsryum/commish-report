"""Command line entry point.

Scheduled mode (v0.1.0, GitHub Actions): tick, eyetest, plus preview | publish | correct by hand.
Always-on mode: bot, sync-commands. Either: record-fixtures, clear-commands.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from commish.config import Settings, load_settings


def _configure_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="commish", description="The Commish Report")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_edition_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--week", type=int, default=None)
        p.add_argument("--edition", default="weekly", help="weekly or one of wed,thu,fri,sat,sun,mon")
        p.add_argument("--tone", default=None, help='e.g. "hype" or "hype:0.6,roast:0.4"')

    p = sub.add_parser("preview", help="generate and print an issue; nothing is posted")
    add_edition_args(p)
    p.add_argument("--out", type=Path, default=None, help="also write the Markdown to this file")
    p.add_argument("--facts-only", action="store_true",
                   help="weekly only: print every computed number in the issue's layout, with no model and no key")

    p = sub.add_parser("publish", help="generate, validate and post to Discord (idempotent)")
    add_edition_args(p)
    p.add_argument("--force", action="store_true", help="re-publish, editing the existing messages in place")
    p.add_argument("--note", default=None, help="with --force: one line posted in the thread saying what changed")

    p = sub.add_parser("correct", help="re-check a posted weekly issue against Sleeper's stat corrections; republish in place if a score moved")
    p.add_argument("--week", type=int, default=None)

    p = sub.add_parser("record-fixtures", help="save this league's Sleeper JSON for tests")
    p.add_argument("--week", type=int, required=True)
    p.add_argument("--out", type=Path, default=Path("tests/fixtures/live"))

    sub.add_parser("tick", help="scheduled mode (v0.1.0): post whatever is due, once, then exit")
    p = sub.add_parser("eyetest", help="the commissioner's line under the power rankings in the next weekly issue")
    eye = p.add_subparsers(dest="eyetest_action", required=True)
    eye.add_parser("set").add_argument("text")
    eye.add_parser("show")
    eye.add_parser("clear")

    sub.add_parser("bot", help="always-on mode: stay connected, publish on schedule, answer slash commands")
    sub.add_parser("sync-commands", help="always-on mode only: register the slash commands in the guild")
    sub.add_parser("clear-commands", help="remove the slash commands from the guild (the scheduled mode has none)")
    return parser


async def _fact_check(settings: Settings, args: argparse.Namespace) -> int:
    """The numbers of a weekly issue, with the same names and last-place title the real one would use."""
    from datetime import UTC, datetime

    from commish.render.markdown import render_fact_check
    from commish.schedule import default_week
    from commish.sleeper import SleeperClient
    from commish.stats.facts import build_week_facts
    from commish.stats.names import load_nicknames
    from commish.store.db import Database

    if args.edition != "weekly":
        print("--facts-only covers the weekly issue", file=sys.stderr)
        return 2
    db = Database(settings.db_path, league_id=settings.sleeper_league_id)
    await db.init()
    names = {**load_nicknames(settings.nicknames_file), **await db.manager_names()}
    async with SleeperClient(**settings.sleeper_client_options) as sleeper:
        week = args.week or default_week(datetime.now(UTC), settings, await sleeper.get_state(), "weekly")
        facts = await build_week_facts(sleeper, settings.sleeper_league_id, week, names=names,
                                       last_place_title=await db.get_kv("last_place_title") or settings.last_place_title)
    markdown = render_fact_check(facts)
    print(markdown)
    if args.out:
        args.out.write_text(markdown, encoding="utf-8")
    return 0


async def _preview(settings: Settings, args: argparse.Namespace) -> int:
    from commish.run import run_edition
    from commish.writer.pipeline import ValidationFailed

    if args.facts_only:
        return await _fact_check(settings, args)
    try:
        result = await run_edition(settings, edition=args.edition, week=args.week, tone_spec=args.tone, dry_run=True)
    except ValidationFailed as exc:
        print("VALIDATION FAILED:", file=sys.stderr)
        for v in exc.violations:
            print(f"  [{v.section}] {v.message}" + (f" :: {v.excerpt}" if v.excerpt else ""), file=sys.stderr)
        return 2
    if result.skipped_reason and result.issue is None:
        print(f"skipped: {result.skipped_reason}")
        return 0
    print(result.markdown)
    if args.out:
        args.out.write_text(result.markdown, encoding="utf-8")
    if result.issue:
        u = result.issue.usage
        print(f"\n[{result.issue.model}: in {u.input_tokens}, out {u.output_tokens}, cache read {u.cache_read_tokens}, "
              f"cache write {u.cache_write_tokens}, attempts {result.issue.attempts}]", file=sys.stderr)
    return 0


async def _publish(settings: Settings, args: argparse.Namespace) -> int:
    import discord

    from commish.run import run_edition

    if not settings.discord_token:
        print("DISCORD_TOKEN is required", file=sys.stderr)
        return 1
    client = discord.Client(intents=discord.Intents.default())
    await client.login(settings.discord_token)
    try:
        result = await run_edition(settings, edition=args.edition, week=args.week, force=args.force,
                                   tone_spec=args.tone, client=client, correction_note=args.note)
    finally:
        await client.close()
    if result.posted:
        print(f"posted {result.edition} week {result.week}")
    else:
        print(f"not posted: {result.skipped_reason}")
    return 0


async def _correct(settings: Settings, args: argparse.Namespace) -> int:
    import discord

    from commish.run import run_correction

    if not settings.discord_token:
        print("DISCORD_TOKEN is required", file=sys.stderr)
        return 1
    client = discord.Client(intents=discord.Intents.default())
    await client.login(settings.discord_token)
    try:
        result = await run_correction(settings, week=args.week, client=client)
    finally:
        await client.close()
    print(f"corrected week {result.week} in place" if result.posted else f"nothing changed: {result.skipped_reason}")
    return 0


async def _eyetest(settings: Settings, args: argparse.Namespace) -> int:
    """Stored under the same key /eyetest uses, so both modes read one pending line."""
    from commish.store.db import Database

    db = Database(settings.db_path, league_id=settings.sleeper_league_id)
    await db.init()
    if args.eyetest_action == "set":
        await db.set_kv("eye_test", args.text.strip())
        print("The next weekly issue will print that as the Commissioner's eye test.")
    elif args.eyetest_action == "clear":
        await db.delete_kv("eye_test")
        print("Cleared.")
    else:
        text = await db.get_kv("eye_test")
        print(f"Pending: {text}" if text else "Nothing pending.")
    return 0


async def _record_fixtures(settings: Settings, args: argparse.Namespace) -> int:
    from commish.sleeper import SleeperClient

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    lid = settings.sleeper_league_id
    week = args.week
    # The configured servers, not the live constants: a recording can then be made from a recorded server too.
    api, data = settings.sleeper_api_base.rstrip("/"), settings.sleeper_data_base.rstrip("/")
    async with SleeperClient(players_cache_path=settings.players_cache_path, api_base=api, data_base=data) as c:
        state = await c.get_json(f"{api}/state/nfl")
        season = state["season"]
        payloads = {
            "state": state,
            "league": await c.get_json(f"{api}/league/{lid}"),
            "users": await c.get_json(f"{api}/league/{lid}/users"),
            "rosters": await c.get_json(f"{api}/league/{lid}/rosters"),
            "transactions": await c.get_json(f"{api}/league/{lid}/transactions/{week}"),
            "winners_bracket": await c.get_json(f"{api}/league/{lid}/winners_bracket"),
        }
        for w in range(1, week + 2):
            payloads[f"matchups_{w}"] = await c.get_json(f"{api}/league/{lid}/matchups/{w}")
        params = [("season_type", "regular"), ("order_by", "pts_ppr")] + [("position[]", p) for p in ("QB", "RB", "WR", "TE", "K", "DEF")]
        payloads[f"stats_{week}"] = await c.get_json(f"{data}/stats/nfl/{season}/{week}", params=params)
        payloads[f"projections_{week + 1}"] = await c.get_json(f"{data}/projections/nfl/{season}/{week + 1}", params=params)
        players = await c.get_players()
        rostered = {pid for r in payloads["rosters"] or [] for pid in (r.get("players") or [])}
        payloads["players"] = {pid: players[pid].model_dump(mode="json") for pid in rostered if pid in players}
    for name, data in payloads.items():
        (out / f"{name}.json").write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    print(f"wrote {len(payloads)} files to {out}")
    return 0


def main(argv: list[str] | None = None) -> None:
    from commish.llm.base import LLMError
    from commish.sleeper.client import SleeperError

    args = _parser().parse_args(argv)
    settings = load_settings()
    _configure_logging(settings.log_level)
    if settings.sleeper_sport != "nfl" and args.command in ("preview", "publish", "correct", "tick", "bot"):
        from commish.stats.facts import DAILY_LINEUP_REFUSAL

        print(DAILY_LINEUP_REFUSAL, file=sys.stderr)
        sys.exit(2)
    try:
        _dispatch(args, settings)
    except (LLMError, SleeperError) as exc:  # a missing key, a wrong league or an outage is a setting to fix, not a crash to read
        print(str(exc), file=sys.stderr)
        sys.exit(2)


def _dispatch(args: argparse.Namespace, settings: Settings) -> None:
    if args.command == "preview":
        code = asyncio.run(_preview(settings, args))
    elif args.command == "publish":
        code = asyncio.run(_publish(settings, args))
    elif args.command == "correct":
        code = asyncio.run(_correct(settings, args))
    elif args.command == "record-fixtures":
        code = asyncio.run(_record_fixtures(settings, args))
    elif args.command == "tick":
        from commish.bot.app import tick

        code = asyncio.run(tick(settings))
    elif args.command == "eyetest":
        code = asyncio.run(_eyetest(settings, args))
    elif args.command == "sync-commands":
        from commish.bot.slash_commands import sync_commands

        code = asyncio.run(sync_commands(settings))
    elif args.command == "clear-commands":
        from commish.bot.slash_commands import clear_commands

        code = asyncio.run(clear_commands(settings))
    elif args.command == "bot":
        from commish.bot.app import run_bot

        code = run_bot(settings)
    else:
        code = 1
    sys.exit(code)
