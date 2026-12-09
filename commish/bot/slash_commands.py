"""Slash commands: only in the always-on mode (`python -m commish bot`).

The Commish Report runs one of two ways:

- **Scheduled (v0.1.0, the default):** GitHub Actions runs `python -m commish tick` a few times a day. Nothing
  is connected to Discord between runs, so there is nobody to answer a slash command, and none are registered
  (`python -m commish clear-commands` removes them). The controls are the "Bot" workflow's inputs and repo files.
- **Always-on:** `python -m commish bot` stays connected, runs the same scheduler every 15 minutes, and answers
  the commands in this file. Register them once with `python -m commish sync-commands`.

Everything here writes to the same database the scheduled runs read, so the two modes share every setting.
"""

from __future__ import annotations

import asyncio
import io

import discord
from discord import app_commands

from commish.bot.app import CommishBot
from commish.config import Settings
from commish.discord_input.thread_reader import OPT_OUT_EMOJI
from commish.run import quotes_enabled, run_edition
from commish.sleeper import SleeperClient
from commish.writer.pipeline import ValidationFailed
from commish.writer.tones import parse_tone_spec


def tone_status_text(*, override: str | None, heat: int, latest) -> str:
    """What the next issue will sound like and where that came from. `latest` is a ToneRow or None."""
    lines = [f"Override: {override or 'none'}", f"Heat: {heat}"]
    if latest is None:
        lines.append("Last used: nothing recorded yet")
        return "\n".join(lines)
    mix = ", ".join(f"{tone} {weight}" for tone, weight in latest.mix.items())
    lines.append(f"Last used: {mix} (week {latest.week}, by {latest.source})")
    return "\n".join(lines)


def register_commands(bot: CommishBot) -> None:
    guild = discord.Object(id=bot.settings.discord_guild_id) if bot.settings.discord_guild_id else None

    def commissioner_only():
        async def check(interaction: discord.Interaction) -> bool:
            if bot.is_commissioner(interaction.user.id):
                return True
            await interaction.response.send_message("Commissioner only.", ephemeral=True)
            return False

        return app_commands.check(check)

    @bot.tree.command(name="preview", description="Generate an issue and DM it to you; nothing is posted", guild=guild)
    @app_commands.describe(edition="weekly or wed/thu/fri/sat/sun/mon", week="week number", tone='e.g. hype or "hype:0.6,roast:0.4"')
    @commissioner_only()
    async def preview(interaction: discord.Interaction, edition: str = "weekly", week: int | None = None, tone: str | None = None):
        await interaction.response.send_message("Generating a preview. I will DM you the Markdown in a few minutes.", ephemeral=True)

        async def work() -> None:
            try:
                result = await run_edition(bot.settings, edition=edition, week=week, tone_spec=tone, dry_run=True, client=bot)
                body = result.markdown or f"skipped: {result.skipped_reason}"
                file = discord.File(io.BytesIO(body.encode("utf-8")), filename=f"preview-{edition}-week-{result.week}.md")
                await interaction.user.send(content=f"Preview: {edition} week {result.week}", file=file)
            except ValidationFailed as exc:
                await interaction.user.send("Preview failed validation:\n" + "\n".join(f"- [{v.section}] {v.message}" for v in exc.violations[:15]))
            except Exception as exc:  # noqa: BLE001
                await interaction.user.send(f"Preview failed: {type(exc).__name__}: {exc}")

        asyncio.create_task(work())

    @bot.tree.command(name="publish", description="Generate, validate and post an issue now", guild=guild)
    @app_commands.describe(edition="weekly or wed/thu/fri/sat/sun/mon", week="week number", force="re-publish, editing in place", tone="tone override",
                           note="with force: one line posted in the thread saying what changed")
    @commissioner_only()
    async def publish(interaction: discord.Interaction, edition: str = "weekly", week: int | None = None, force: bool = False, tone: str | None = None,
                      note: str | None = None):
        await interaction.response.send_message(f"Publishing {edition} week {week or 'current'}. This takes a few minutes.", ephemeral=True)

        async def work() -> None:
            try:
                result = await bot.publish(edition, week, force=force, tone_spec=tone, correction_note=note)
                msg = f"Posted {result.edition} week {result.week}." if result.posted else f"Not posted: {result.skipped_reason}"
            except Exception as exc:  # noqa: BLE001
                msg = f"Publish failed: {type(exc).__name__}"
            try:
                await interaction.followup.send(msg, ephemeral=True)
            except discord.HTTPException:
                await interaction.user.send(msg)

        asyncio.create_task(work())

    @bot.tree.command(name="correct", description="Re-check a posted weekly issue against Sleeper's stat corrections now", guild=guild)
    @app_commands.describe(week="week number (default: the week just recapped)")
    @commissioner_only()
    async def correct(interaction: discord.Interaction, week: int | None = None):
        await interaction.response.send_message(f"Checking week {week or 'current'} for stat corrections.", ephemeral=True)

        async def work() -> None:
            try:
                result = await bot.publish("correction", week, force=False, tone_spec=None)
                msg = f"Corrected week {result.week} in place." if result.posted else f"Nothing changed: {result.skipped_reason}"
            except Exception as exc:  # noqa: BLE001
                msg = f"Correction failed: {type(exc).__name__}"
            try:
                await interaction.followup.send(msg, ephemeral=True)
            except discord.HTTPException:
                await interaction.user.send(msg)

        asyncio.create_task(work())

    quotes_group = app_commands.Group(name="quotes", description="Quoting members' replies in the issue thread",
                                      guild_ids=[guild.id] if guild else None)

    @quotes_group.command(name="list", description="What has been gathered from the thread and could be quoted")
    async def quotes_list(interaction: discord.Interaction):
        season = await bot.db.get_kv("season") or ""
        rows = await bot.db.recent_quote_rows(season) if season else []
        if not rows:
            await interaction.response.send_message(
                "Nothing gathered yet. Replies are read when an issue is written; react "
                f"{OPT_OUT_EMOJI} to any message in a thread to keep it out.", ephemeral=True)
            return
        listed = "\n".join(f"Week {week}: {q.author_name}: {q.text}" for week, q in rows)
        await interaction.response.send_message(
            f"Could be quoted (react {OPT_OUT_EMOJI} on the message to stop it):\n{listed}"[:1900], ephemeral=True)

    @quotes_group.command(name="off", description="Stop reading the issue thread; nobody is quoted")
    @commissioner_only()
    async def quotes_off(interaction: discord.Interaction):
        await bot.db.set_kv("quotes_enabled", "0")
        await interaction.response.send_message("Quoting is off. The bot will not read the issue threads.", ephemeral=True)

    @quotes_group.command(name="on", description="Quote replies in the issue thread again")
    @commissioner_only()
    async def quotes_on(interaction: discord.Interaction):
        await bot.db.set_kv("quotes_enabled", "1")
        await interaction.response.send_message("Quoting is on. Thread replies may be quoted, verbatim.", ephemeral=True)

    bot.tree.add_command(quotes_group)

    tone_group = app_commands.Group(name="tone", description="Tone settings for the next issue", guild_ids=[guild.id] if guild else None)

    @tone_group.command(name="set", description='Override next issue\'s tone, e.g. "hype" or "hype:0.6,roast:0.4"')
    @commissioner_only()
    async def tone_set(interaction: discord.Interaction, spec: str):
        try:
            parse_tone_spec(spec)
        except ValueError as exc:
            await interaction.response.send_message(f"Bad tone spec: {exc}", ephemeral=True)
            return
        await bot.db.set_kv("tone_override", spec)
        await interaction.response.send_message(f"Next issue will use: {spec}", ephemeral=True)

    @tone_group.command(name="heat", description="How mean the roast and hype tones get (0-3)")
    @commissioner_only()
    async def tone_heat(interaction: discord.Interaction, level: app_commands.Range[int, 0, 3]):
        await bot.db.set_kv("heat", str(level))
        await interaction.response.send_message(f"Heat set to {level}.", ephemeral=True)

    @tone_group.command(name="status", description="Show the tone that will be used next")
    async def tone_status(interaction: discord.Interaction):
        override = await bot.db.get_kv("tone_override")
        heat = int(await bot.db.get_kv("heat") or 1)
        season = await bot.db.get_kv("season") or ""
        latest = await bot.db.latest_tone(season) if season else None
        await interaction.response.send_message(
            tone_status_text(override=override, heat=heat, latest=latest), ephemeral=True)

    bot.tree.add_command(tone_group)

    manager_group = app_commands.Group(name="manager", description="Manager names used in the newsletter",
                                       guild_ids=[guild.id] if guild else None)

    async def _league_users():
        async with SleeperClient(**bot.settings.sleeper_client_options) as sleeper:
            return await sleeper.get_users(bot.settings.sleeper_league_id)

    @manager_group.command(name="list", description="Show every manager and the name the newsletter uses")
    async def manager_list(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        users = await _league_users()
        overrides = await bot.db.manager_names()
        lines = [f"- **{u.display_name}** ({u.team_name}) -> {overrides.get(u.user_id, u.display_name)}"
                 + ("" if u.user_id in overrides else "  _(not set)_") for u in users]
        await interaction.followup.send("\n".join(lines)[:1900] or "No managers found.", ephemeral=True)

    @manager_group.command(name="set", description="Set the name the newsletter calls a manager")
    @app_commands.describe(sleeper="the manager's Sleeper username or team name", name="what the newsletter should call them")
    @commissioner_only()
    async def manager_set(interaction: discord.Interaction, sleeper: str, name: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        users = await _league_users()
        match = next((u for u in users if sleeper.lower() in (u.display_name.lower(), (u.username or "").lower(),
                                                             u.team_name.lower())), None)
        if match is None:
            known = ", ".join(u.display_name for u in users)
            await interaction.followup.send(f"No manager matched {sleeper!r}. Known: {known}"[:1900], ephemeral=True)
            return
        await bot.db.set_manager_name(match.user_id, name.strip())
        await interaction.followup.send(f"{match.display_name} will be called **{name.strip()}** from the next issue.",
                                        ephemeral=True)

    @manager_group.command(name="clear", description="Fall back to the manager's Sleeper name")
    @commissioner_only()
    async def manager_clear(interaction: discord.Interaction, sleeper: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        users = await _league_users()
        match = next((u for u in users if sleeper.lower() in (u.display_name.lower(), (u.username or "").lower(),
                                                             u.team_name.lower())), None)
        if match is None:
            await interaction.followup.send(f"No manager matched {sleeper!r}.", ephemeral=True)
            return
        await bot.db.clear_manager_name(match.user_id)
        await interaction.followup.send(f"{match.display_name} falls back to their Sleeper name.", ephemeral=True)

    bot.tree.add_command(manager_group)

    storyline_group = app_commands.Group(name="storyline", description="Running bits the writer carries week to week",
                                         guild_ids=[guild.id] if guild else None)

    @storyline_group.command(name="list", description="Show the running bits the next issue will inherit")
    async def storyline_list(interaction: discord.Interaction):
        season = await bot.db.get_kv("season") or ""
        lines = await bot.db.latest_storylines(season)
        body = "\n".join(f"{i}. {s}" for i, s in enumerate(lines, start=1)) or "None yet."
        await interaction.response.send_message(body[:1900], ephemeral=True)

    @storyline_group.command(name="drop", description="Stop the writer carrying one of them forward")
    @commissioner_only()
    async def storyline_drop(interaction: discord.Interaction, number: int):
        season = await bot.db.get_kv("season") or ""
        lines = await bot.db.latest_storylines(season)
        if not 1 <= number <= len(lines):
            await interaction.response.send_message(f"Pick a number between 1 and {len(lines)}.", ephemeral=True)
            return
        dropped = lines[number - 1]
        # Read back by latest_storylines, which the next issue inherits from. (The shortened list used to go to a
        # key nothing read, so a dropped line came back the next week.)
        await bot.db.drop_storyline(season, dropped)
        await interaction.response.send_message(f"Dropped: {dropped}", ephemeral=True)

    bot.tree.add_command(storyline_group)

    eye_group = app_commands.Group(name="eyetest", description="Your own line under the power rankings, or under the bracket in playoff weeks",
                                   guild_ids=[guild.id] if guild else None)

    @eye_group.command(name="set", description="Your words, printed verbatim in the next weekly issue and labelled as yours")
    @commissioner_only()
    async def eye_set(interaction: discord.Interaction, text: str):
        await bot.db.set_kv("eye_test", text.strip()[:600])
        await interaction.response.send_message("The next weekly issue will print that as the Commissioner's eye test.", ephemeral=True)

    @eye_group.command(name="clear", description="Drop the pending eye test")
    @commissioner_only()
    async def eye_clear(interaction: discord.Interaction):
        await bot.db.delete_kv("eye_test")
        await interaction.response.send_message("Cleared.", ephemeral=True)

    @eye_group.command(name="show", description="Show the pending eye test")
    async def eye_show(interaction: discord.Interaction):
        text = await bot.db.get_kv("eye_test")
        await interaction.response.send_message(f"Pending: {text}" if text else "Nothing pending.", ephemeral=True)

    bot.tree.add_command(eye_group)

    punishment_group = app_commands.Group(name="punishment", description="What the last-place line is called",
                                          guild_ids=[guild.id] if guild else None)

    @punishment_group.command(name="set", description="Name the last-place line after this league's punishment, e.g. Sacko watch")
    @commissioner_only()
    async def punishment_set(interaction: discord.Interaction, title: str):
        title = title.strip()[:60]
        await bot.db.set_kv("last_place_title", title)
        await interaction.response.send_message(f"The standings will now carry a **{title}** line.", ephemeral=True)

    @punishment_group.command(name="clear", description="Back to the default title")
    @commissioner_only()
    async def punishment_clear(interaction: discord.Interaction):
        await bot.db.delete_kv("last_place_title")
        await interaction.response.send_message(f"Back to \"{bot.settings.last_place_title}\".", ephemeral=True)

    @punishment_group.command(name="show", description="Show the current title")
    async def punishment_show(interaction: discord.Interaction):
        title = await bot.db.get_kv("last_place_title") or bot.settings.last_place_title
        await interaction.response.send_message(f"Last-place line: {title}", ephemeral=True)

    bot.tree.add_command(punishment_group)

    @bot.tree.command(name="editions", description="Show which editions are enabled", guild=guild)
    async def editions(interaction: discord.Interaction):
        await interaction.response.send_message("Enabled editions: " + ", ".join(bot.settings.editions), ephemeral=True)


async def sync_commands(settings: Settings) -> int:
    if not settings.discord_token:
        print("DISCORD_TOKEN is required")
        return 1
    bot = CommishBot(settings, slash_commands=True)
    await bot.login(settings.discord_token)
    try:
        if settings.discord_guild_id:
            synced = await bot.tree.sync(guild=discord.Object(id=settings.discord_guild_id))
        else:
            synced = await bot.tree.sync()
        print(f"synced {len(synced)} commands")
    finally:
        await bot.close()
    return 0


async def clear_commands(settings: Settings) -> int:
    """Remove every registered slash command from the server. In the scheduled mode nothing is online to answer
    them, and a command that never answers ("The application did not respond") looks like a broken bot."""
    if not settings.discord_token:
        print("DISCORD_TOKEN is required")
        return 1
    bot = CommishBot(settings, slash_commands=False)
    await bot.login(settings.discord_token)
    try:
        guild = discord.Object(id=settings.discord_guild_id) if settings.discord_guild_id else None
        await bot.tree.sync(guild=guild)  # an empty tree: syncing it deletes what Discord has stored
        print("cleared the slash commands" + (" from the server" if guild else ""))
    finally:
        await bot.close()
    return 0
