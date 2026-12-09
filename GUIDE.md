# Running the bot: the plain version

For the people who keep the bot going. No coding needed: everything here is buttons on the GitHub website.

## What it does on its own

- **Tuesday morning:** posts the weekly issue for each league listed in the `LEAGUES` variable, each in its own channel. There's a headline card in the
  channel, and the full issue sits in a thread under it.
- **Thursday morning:** re-checks last week's scores. Sleeper sometimes fixes a stat a day or two late. If a
  score moved, the bot edits the posted issue and adds a note in the thread saying which scores changed.

Nobody has to do anything for this. GitHub wakes the bot every hour. Each time, it checks the NFL schedule on
Sleeper and posts only what's due. If there's nothing to post, it goes straight back to sleep. GitHub skips
or delays a lot of these wake-ups, which is why there are so many: one usually lands soon after 9am, but the
Tuesday issue can sometimes show up an hour or two late.

**You don't need to check GitHub.** No news means it's working. You get an email from GitHub if a run fails,
and a Discord DM from the bot if an issue can't be posted or is waiting on a game.

**Odd weeks take care of themselves.** The bot reads which days have games from Sleeper, so Thanksgiving,
Christmas or a game the NFL moves need nothing from you. If a game is still unfinished on Tuesday morning,
for example because it was pushed to Tuesday night, the weekly issue waits for it. You'll get a DM saying
which game it's waiting on, and the issue posts on the next run after that game ends.

Right now the issue is **numbers only**: scores, standings, power rankings, the playoff race, awards, moves and
injuries, but no written story. The written version comes later, once there's an Anthropic key.

## Before you start: get access

The bot runs from the GitHub repo you deploy it in. To press its buttons, you need to be
added to that repo. The owner goes to the repo, then **Settings → Collaborators → Add people**, and adds your GitHub
username. Accept the email invite and you're in.

## The one button: "Run workflow"

Almost everything is done from the same place:

1. Open the repo on GitHub and click the **Actions** tab.
2. Click **Bot** in the list on the left.
3. Click the **Run workflow** dropdown on the right.
4. Fill in the boxes (see below), then click the green **Run workflow** button.
5. A new row appears after a few seconds. A yellow dot means it's running, a green tick means it worked, and a
   red cross means it failed. It takes about 30 seconds.

The boxes:

| Box | What to put |
|---|---|
| **action** | What you want done (see the table below). Leave it on `tick` unless you mean something else. |
| **league** | Which league `publish`, `correct`, `preview` and **eye_test** act on. `tick` always does all three. |
| **week** | A week number, or leave it blank for the most recent finished week. |
| **force** | Only for re-posting an issue that's already up (see below). |
| **eye_test** | Your own one-liner for next Tuesday's issue (see below). |

## Things you might want to do

| I want to... | Do this |
|---|---|
| **Post now because the scheduled one didn't show up** | Run workflow with action `tick`. It posts whatever is due and does nothing if it's already posted or a game is still being played. This is what fixed the missing Wednesday 2026-11-25 post. |
| **See an issue without posting it** | Action `preview`. Nothing goes to Discord. To read it, click the run, then the **run** box, then the **Run** step. The issue is printed there. |
| **Post a specific week** | Action `publish`, and type the week number. If that week is already posted, nothing happens. |
| **Fix an issue that's already posted** | Action `publish`, the week number, and tick **force**. It edits the existing messages in place instead of posting a second copy. |
| **Re-check stat corrections now** | Action `correct`. It does the same as Thursday's automatic check. |
| **Add the commissioner's eye test** | Action `tick`, and type your line in **eye_test**. It's printed word for word in next Tuesday's issue, labelled as the commissioner's. Run it again with new text to replace it. To remove it, ask whoever maintains the code. |
| **Call a manager by their real name** | Open `config/nicknames.yaml` in the repo, click the pencil icon, and type the name after the colon on that manager's line, in quotes: `"100000000000000001": "Sam"   # example_user_one`. Leave the long number alone. Click **Commit changes**. The next issue uses it. |
| **Rename the last-place line** | Go to **Settings → Secrets and variables → Actions → Variables**, then edit the `LEAGUES` variable: the title is the last field of that league's line. |

If the issue is ever late too often, `bash scripts/setup-timer.sh` sets up an outside timer that's always on
time. It takes about 10 minutes and needs a free cron-job.org account.

## When something looks wrong

- **No post when you expected one.** Did you get a DM saying the issue is waiting on a game? Then that's the
  reason. Otherwise, check the Actions tab. If there's no run at that time, GitHub skipped its
  scheduled wake-up, which happens now and then. Run workflow with action `tick`. If there *is* a run, read the
  next point.
- **A red cross on a run.** Click it to see the error. Then run `tick` again. Running it twice never posts twice,
  because the bot remembers what it has posted. If it fails again, send the error to whoever maintains the code.
- **A number looks wrong.** Check it in the Sleeper app first. If Sleeper corrected a stat, Thursday's check
  fixes the issue on its own, or you can run `correct` straight away. If Sleeper agrees with you and the bot
  doesn't, that's a bug: report it, don't fix it by hand.
- **Never edit or delete the `bot-data` branch.** It's the bot's memory: what it has posted, names and the eye
  test. The bot updates it itself after every run.

## Later: turning on the written newsletter

This needs an Anthropic API key, with a spending cap set in the Anthropic console. Expect roughly $1 a week.
Add it under **Settings → Secrets and variables → Actions → Secrets** as `ANTHROPIC_API_KEY`. From then on the
weekly issue is written up, ends with a tone poll, and can quote replies from the thread. Anyone can block a
quote by reacting 🚫. For the daily notebook posts too, set the variable `EDITIONS` to `weekly,wed,thu,fri,sat,sun`.
