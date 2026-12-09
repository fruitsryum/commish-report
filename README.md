# The Commish Report

A Discord bot that writes a weekly commissioner newsletter about the managers in your Sleeper fantasy football league, in a beat reporter's voice, plus short notebook posts through the week. Every number is computed from Sleeper data in code. The model writes only the prose, and a validator rejects anything it cannot verify against the fact sheet. If validation fails, nothing is posted.

Just running the bot (posting, re-posting, names, the eye test)? Read [GUIDE.md](GUIDE.md), the plain version.

## v0.1.0: how it runs

**Several leagues, one bot:** each league gets its own Discord channel and its own memory folder, all listed in the `LEAGUES` repository variable (one line per league: `name|sleeper_league_id|discord_channel_id|data_dir|last_place_title`, the first league's `data_dir` being `data`). A `tick` posts for every league; the other actions take a `league` input.

**No server and no Anthropic key.** The [Bot workflow](.github/workflows/bot.yml) on GitHub Actions runs
`python -m commish tick` every hour (GitHub skips many scheduled runs, so it tries often; an on-time outside timer
is one script away: [scripts/setup-timer.sh](scripts/setup-timer.sh)). Each run reads Sleeper's schedule, posts whatever is due,
then exits. Without a key the weekly issue is **numbers only**: every computed section, no prose, no tone poll, no
notebooks. The bot's memory (its SQLite database) lives on the `bot-data` branch and is committed back after
every run.

Because nothing stays connected to Discord between runs, **v0.1.0 has no slash commands**, and none are
registered in the server. The controls are:

| To | Do this |
|---|---|
| Name a manager | Fill in their line in [config/nicknames.yaml](config/nicknames.yaml) on GitHub |
| Name the last-place line | The fifth field of that league's line in the `LEAGUES` variable (Settings > Secrets and variables > Actions > Variables) |
| Add the eye test | Actions > Bot > Run workflow, fill in "eye_test" (action: tick stores it for next Tuesday) |
| Post or re-post now | Run workflow with action `publish` (tick `force` to edit the posted issue in place) |
| Re-check stat corrections | Run workflow with action `correct` |
| See an issue without posting | Run workflow with action `preview`; it prints in the run's log |
| Turn on the written newsletter | Add the `ANTHROPIC_API_KEY` secret (with a spending cap). For notebooks too, set variable `EDITIONS` to `weekly,wed,thu,fri,sat,sun` |

The **always-on mode** (`python -m commish bot`, on any machine that stays up) is still in the code: it adds
the slash commands below and acts on 🚫 reactions immediately. It reads and writes the same database, so
moving between the modes loses nothing.

## What it posts

| When (Eastern by default) | What | Where |
|---|---|---|
| Tuesday 09:00 | **Weekly issue**: headline, every matchup recapped with the score line, standings, power rankings, awards, transactions, injuries, next week's previews with a pick, closing. Ends with a poll for next week's tone. | Headline embed in the channel, sections in a thread named "Week N Commissioner Report" |
| Wednesday 10:00 | **Notebook**: one manager-versus-manager item per matchup (records, streaks, Sleeper's projection and favorite, absences, idle starters), then waivers and injury changes, then a commish recap | Channel |
| Thursday 09:00 | **Stat-correction check**: the posted issue is compared with a fresh pull; if a score moved, it is republished in place with a note listing exactly which ones | Existing thread |
| Thursday 17:00 | Notebook, late enough to carry the day's practice reports and last-minute lineup changes before the night game | Channel |
| Friday 10:00 | Notebook with the final injury designations | Channel |
| Saturday 10:00 | Notebook, only if something changed since Friday | Channel |
| Sunday 09:00 | **Lineup alert**: what changed since the last notebook, designated starters with the day they play, before the London kickoff | Channel |
| Monday (off by default) | Open matchups and who still has players to play | Channel |

**Odd weeks need no change.** Game days come from Sleeper's schedule, not a calendar. The weekly issue waits until every game of its week is final, so a game moved to Tuesday night delays the issue instead of being recapped half-played, and the commissioner gets one DM a day naming the game it waits for. On a day with two or more games (Thanksgiving, Christmas, December Saturdays) a notebook set for later than `NOTEBOOK_PUBLISH_TIME` posts at that morning time instead, so Thursday's 17:00 notebook goes out at 10:00 on Thanksgiving. Sleeper gives dates, not kickoff times, so one game on a day is taken to be a night game.

A notebook with nothing new posts nothing, and a notebook only ever posts on its own day, so news that breaks on Thursday goes in Thursday's notebook rather than a late Wednesday one. In playoff weeks the standings and power rankings give way to a Playoffs section covering both brackets, with labels from your league's own settings (Championship, Semifinal, Third place, Consolation final). Once the final is played the issue opens with a champion banner, the run that won it, third place and the consolation winner, and the commissioner's note.

In the last three regular-season weeks a **Playoff race** block follows the standings. It walks through every way
the remaining games can go (15 games is 32,768 endings, each game a coin flip), and gives each team still in
doubt one line: what each final record means for it, as in, on points, or out. Teams that have clinched, can only
lose a points tiebreak, or are eliminated are named underneath. The Status column follows the same exact count.
Leagues with divisions get no race, because their seeding isn't modelled. A median league gets two results per team each week (the game and the median), with every order of the week's scores equally likely; that is 1,632 endings a week for 10 teams, so its race starts in the last regular-season week.

The standings end with a last-place line: who, their record, the gap to the team above. Name it after your league's punishment with `/punishment set`.

## Slash commands (always-on mode only)

Not available in v0.1.0's scheduled mode: see the controls table above. They live in
`commish/bot/slash_commands.py` and exist only while `python -m commish bot` is running; register them with
`sync-commands` and remove them with `clear-commands`.

Commands marked **C** are commissioner-only (the Discord ids in `COMMISSIONER_DISCORD_IDS`). Everything else is open to the league.

| Command | Who | What it does |
|---|---|---|
| `/preview [edition] [week] [tone]` | C | Generate an issue and DM you the Markdown. Nothing is posted. |
| `/publish [edition] [week] [force] [tone] [note]` | C | Generate, validate and post now. `force` republishes in place, stamped in league time, and posts `note` in the thread. |
| `/correct [week]` | C | Run the stat-correction check now. |
| `/tone set <spec>` | C | Override next issue's tone once: `hype`, or a mix like `hype:0.6,roast:0.4`. |
| `/tone heat <0-3>` | C | How hard the roast lands. |
| `/tone status` | all | What the next issue will sound like and why (poll, override, default). |
| `/manager list` | all | Sleeper accounts and the names the newsletter uses. |
| `/manager set <sleeper name> <name>` | C | Call someone by their real name. Stored in the bot's database, so no file on the server to edit. |
| `/manager clear <sleeper name>` | C | Back to the Sleeper display name. |
| `/storyline list` | all | Running bits the next issue will carry forward. |
| `/storyline drop <number>` | C | Veto one before it becomes canon. |
| `/eyetest set <text>` | C | Your own words, printed verbatim in the next weekly issue and labelled as yours. The model never sees them. |
| `/eyetest clear`, `/eyetest show` | C / all | Drop or show the pending line. |
| `/punishment set <title>` | C | Title of the last-place line, e.g. `Sacko watch`. |
| `/punishment clear`, `/punishment show` | C / all | Back to the default, or show it. |
| `/quotes list` | all | Everything gathered from the threads that could be quoted next. |
| `/quotes off`, `/quotes on` | C | Stop or resume reading the issue threads entirely. |
| `/editions` | all | Which editions are enabled. |

### For everyone in the league

- **Vote on the tone.** Each weekly issue ends with a poll: Broadcast, Hype, Mock-epic, Roast. Pick two for a mix. A runner-up with 30 percent or more of the votes colours the awards and closing.
- **Reply in the thread.** Replies in the issue thread may be quoted in the next issue, word for word, with your name. The bot says so once, before the first issue.
- **Veto a quote.** React 🚫 to any message and it will not be used. Anyone can do it, not only the author. Two ways to know what to veto:
  - **Before**, the last message in every issue thread says that replies there may be quoted. Everything in that thread is a candidate, so 🚫 on your own message keeps it out of next week's issue. `/quotes list` shows exactly what has been gathered.
  - **After**, the quote is printed with your name. React 🚫 to the thread message it came from and the bot drops it and rewrites the issue in place, with a note in the thread saying a quote was withdrawn.

## How it stays honest

1. **Facts first.** Standings, streaks, all-play records, optimal lineups, bench points, awards, transactions, injury designations, projections, brackets and the playoff picture are computed from Sleeper in code (`commish/stats`).
2. **Prose only.** Claude writes into a strict JSON schema whose fields echo the facts: ids and canonical score strings, never arithmetic (`commish/writer`).
3. **Validation.** Score lines, records, point totals, box-score figures, streak lengths, transaction counts, injury wording, quotations, player names and the predicted winner are checked against the facts, in digits and spelled out. A real number attributed to the wrong manager is rejected. One regeneration with the violations listed, then stop and DM the commissioner. After three failed attempts at the weekly issue the channel gets a vague, rotating "running late" notice instead of a stack trace, and the bot stops trying until you run `/publish`. A notebook that gives up says nothing in the channel; only the commissioner hears about it.
4. **Publishing.** The database is copied to `data/backups/` (seven kept) before every post. A crash resumes from the next chunk. Corrections edit the existing messages in place.

Power rankings are 0.7 times all-play win percentage plus 0.3 times points-for rank, the luck-adjusted standard used by leeger, the Fantasy Football Metrics Weekly Report and ffwrapped. Each row shows the all-play record; leeger's Team Score is computed as a second opinion and a sentence appears only when the two disagree by two places or more.

Predictions follow Sleeper's projection favorite unless the writer gives a concrete reason from the fact sheet for an upset. Bye-week starters count as zero, so a forgotten bye is a preview point, not missing data.

## Setup

**Which mode?** GitHub Actions needs no server and is free, but has no slash commands and posts within the hour. Always-on (a machine or Docker) adds slash commands and instant 🚫 vetoes, but something has to stay running.

### On GitHub Actions (scheduled mode, no server)

This is how v0.1.0 runs: GitHub wakes the bot every hour, it posts whatever is due and exits.

1. **Copy the repo** (fork it, or push this code to a repo of your own). Actions in a new copy start disabled or
   unconfigured; leave the Bot workflow off until step 6.
2. **Create the memory branch** the workflow checks out and commits back to:
   ```bash
   git switch --orphan bot-data
   git commit --allow-empty -m "Bot memory"
   git push -u origin bot-data
   git switch main
   ```
3. **Make a Discord bot** (Discord Developer Portal, discord.com/developers/applications):
   1. **New Application**, name it (e.g. "The Commish").
   2. **Bot** tab: **Reset Token** and copy it; that is `DISCORD_TOKEN`. Under **Privileged Gateway Intents**,
      turn on **Message Content** so replies in the issue thread can be quoted.
   3. **OAuth2 > URL Generator**: scopes `bot` and `applications.commands`; bot permissions View Channel, Send
      Messages, Send Polls, Embed Links, Read Message History, Add Reactions, Create Public Threads and Send
      Messages in Threads. Open the generated URL and add the bot to your server.
   4. In Discord, turn on **Developer Mode** (User Settings > Advanced), then right-click to **Copy ID**: the
      server (`DISCORD_GUILD_ID`), each league's channel (for `LEAGUES`) and each commissioner's user
      (`COMMISSIONER_DISCORD_IDS`).
4. **Add secrets** (Settings > Secrets and variables > Actions > Secrets): `DISCORD_TOKEN`, `DISCORD_GUILD_ID`,
   `COMMISSIONER_DISCORD_IDS` (comma-separated Discord user ids), and optionally `ANTHROPIC_API_KEY` for the
   written newsletter (set a spending cap on the key).
5. **Add variables** (same page, Variables tab):
   - `LEAGUES`: one line per league, `name|sleeper_league_id|discord_channel_id|data_dir|last_place_title`.
     The first league's `data_dir` is `data`; give each other league its own, e.g. `data/leagues/second`.
     Leave the title blank for the default.
     ```
     main|123456789012345678|987654321098765432|data|Sacko watch
     second|223456789012345678|887654321098765432|data/leagues/second|
     ```
   - `EDITIONS` (optional): `weekly` by default; `weekly,wed,thu,fri,sat,sun` for the notebooks too.
6. **Enable the Bot workflow** (Actions > Bot > Enable workflow), then try **Run workflow** with action
   `preview`: it prints an issue in the run log and posts nothing. After that the hourly schedule takes over.

Sleeper league ids are public to anyone who has them, so keep them in the `LEAGUES` variable rather than in
the workflow file.

### Locally, or always-on

```bash
cp .env.example .env                       # Sleeper league id, Discord ids and token, Anthropic key
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"   # or bin/pip on Linux
python -m commish preview                  # latest finished week to stdout, nothing posted
python -m commish sync-commands            # register slash commands once
python -m commish bot                      # gateway bot with its scheduler
```

Docker, for a long-running bot on a server:

```bash
docker compose up -d --build
docker compose run --rm commish publish    # one-shot publish; safe to re-run
```

The `./data` volume holds the database (names, tones, quotes, issues), the players cache and the backups.

**A second league.** Each league runs as its own copy with its own settings file, Discord bot and data folder: `.env` and `./data` for the first, `.env.basketball` and `./data-basketball` for the second. Locally, `COMMISH_ENV_FILE=.env.basketball python -m commish preview` reads the second file. In Docker the `basketball` service only starts with `docker compose --profile basketball up -d`. Give the second copy its own Discord application and token, because two bots on one token would both answer every command. `SLEEPER_SPORT` (`nfl` or `nba`) says which sport the copy reads; a league of the other sport is refused by name. **Basketball is refused:** `preview`, `publish`, `correct`, `tick` and `bot` stop with a message when `SLEEPER_SPORT` is `nba`, because Sleeper's matchup data keeps one starter list per week and credits it with every game, so with daily lineups its weekly scores and records come out wrong.

**Discord.** Bot permissions: View Channel, Send Messages, Send Polls, Embed Links, Read Message History, Add Reactions, Create Public Threads, Send Messages in Threads. Privileged intent: Message Content, so thread replies can be quoted. Invite scopes: `bot applications.commands`.

**Settings** you are likely to change (all in `.env.example`, with comments, alongside a couple of advanced ones for pointing the client at a different server):

| Setting | Default | Meaning |
|---|---|---|
| `SLEEPER_LEAGUE_ID` | required | Your league |
| `DISCORD_TOKEN`, `DISCORD_GUILD_ID`, `DISCORD_CHANNEL_ID` | required | Where to post |
| `COMMISSIONER_DISCORD_IDS` | required | Who may run the C commands and who gets alerts |
| `ANTHROPIC_API_KEY`, `LLM_MODEL` | `claude-opus-5-5` | The writer |
| `COMPARE_MODEL`, `COMPARE_WEEKS` | off, 4 | A second model also writes each weekly issue, DM'd to the commissioners for the first 4 issues the bot posts (counted from its first issue, not week 1), never posted. Once per week, not again when an issue is corrected |
| `TIMEZONE` | `America/New_York` | League time for the schedule and correction stamps |
| `EDITIONS` | `weekly,wed,thu,fri,sat,sun` | Which editions run |
| `WEEKLY_PUBLISH_TIME`, `NOTEBOOK_PUBLISH_TIME`, `NOTEBOOK_TIME_OVERRIDES` | `09:00`, `10:00`, `thu=17:00,sun=09:00` | When |
| `AUTO_CORRECTIONS`, `CORRECTION_TIME` | `true`, `09:00` | The Thursday check |
| `LAST_PLACE_TITLE` | `Last place watch` | Title of the last-place line (`/punishment set` overrides) |
| `QUOTES_ENABLED` | `true` | Quote members' thread replies at all (`/quotes off` overrides) |
| `NICKNAMES_FILE` | none | Optional YAML seed of real names; `/manager set` wins |

## Command line

| Command | What it does |
|---|---|
| `preview [--week N] [--edition weekly\|wed\|thu\|fri\|sat\|sun\|mon] [--tone hype:0.6,roast:0.4] [--out file.md]` | Generate and print, no Discord. With no Anthropic key the weekly issue is numbers only, exactly as it would post |
| `preview --facts-only [--week N]` | Every number of the weekly issue in its own layout, no writing: needs no Anthropic key, so the figures can be checked against the Sleeper app first |
| `publish [--week N] [--edition ...] [--tone ...] [--force] [--note "what changed"]` | Generate, validate, post. Idempotent per (season, week, edition) |
| `correct [--week N]` | The stat-correction check |
| `record-fixtures --week N` | Save this league's Sleeper JSON for tests |
| `tick` | **Scheduled mode (v0.1.0):** post whatever is due, once, then exit. What the Bot workflow runs |
| `eyetest set "text"` / `show` / `clear` | The commissioner's line for the next weekly issue (what `/eyetest` does in the always-on mode) |
| `bot` | **Always-on mode:** stay connected, check every 15 minutes for due editions, answer slash commands |
| `sync-commands` | Always-on mode only: register the slash commands in the guild |
| `clear-commands` | Remove the slash commands from the guild, so the scheduled mode shows none that cannot answer |

## Tests

```bash
.venv/Scripts/python -m pytest -q
```

Tests are written at the public seams: fact-sheet builders, validator and pipeline (fake provider), rendering, Sleeper client (local aiohttp server), storage, Discord posting (fake objects), the Anthropic boundary (fake stream), and `run_edition` end to end. Expected values are hand-computed.
