"""v0.1.0 runs from .github/workflows/bot.yml. A renamed command or a dropped memory step would only show up on
a Tuesday morning, so the workflow is checked against the code here."""

import re
from pathlib import Path

import yaml

from commish.cli import _parser

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "bot.yml"


def _steps() -> list[dict]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["run"]["steps"]


def test_every_command_the_workflow_runs_exists():
    commands = set(_parser()._subparsers._group_actions[0].choices)  # type: ignore[union-attr]
    used = set(re.findall(r"python -m commish (\w[\w-]*)", WORKFLOW.read_text(encoding="utf-8")))
    assert used == {"tick", "publish", "correct", "preview", "eyetest"}
    assert used <= commands


def test_the_bots_memory_is_checked_out_before_and_saved_after_every_run():
    steps = _steps()
    memory = next(s for s in steps if s.get("with", {}).get("ref") == "bot-data")
    assert memory["with"]["path"] == "data"
    save = steps[-1]
    assert save["working-directory"] == "data" and "always()" in save["if"] and "git push" in save["run"]
    assert steps.index(memory) < steps.index(next(s for s in steps if s.get("name") == "Run")) < steps.index(save)


def test_one_run_at_a_time_and_no_slash_commands_registered():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert "sync-commands" not in WORKFLOW.read_text(encoding="utf-8"), "the scheduled mode registers no commands"


def test_the_bot_wakes_every_hour_of_every_day():
    """Game days move (Thanksgiving Eve, Christmas, a game pushed to Tuesday), so the bot is woken every day and
    decides from Sleeper's schedule what is due. GitHub skips about three scheduled runs in four, so every hour."""
    crons = [entry["cron"] for entry in yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))[True]["schedule"]]
    assert len(crons) == 1
    minute, hours, day, month, weekday = crons[0].split()
    assert (day, month, weekday) == ("*", "*", "*")
    assert hours == "*"


def test_every_league_gets_its_own_channel_and_memory_and_tick_runs_them_all():
    """Several leagues in one job (one billed minute per run): each its own Sleeper league, Discord channel and data
    folder, so one league's "already posted" never stops another's. The leagues come from the LEAGUES repository
    variable, so no league or channel id is written into the workflow."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["run"]
    assert not {"SLEEPER_LEAGUE_ID", "DISCORD_CHANNEL_ID", "DATA_DIR"} & set(job["env"]), "set per league, not per job"
    step = next(s for s in job["steps"] if s.get("name") == "Run")
    assert step["env"]["LEAGUES"] == "${{ vars.LEAGUES }}"
    assert 'export SLEEPER_LEAGUE_ID="$lid" DISCORD_CHANNEL_ID="$channel" DATA_DIR="$dir"' in step["run"]
    assert not re.search(r"\d{15,}", WORKFLOW.read_text(encoding="utf-8")), "no Sleeper or Discord ids in the workflow"
    league_input = workflow[True]["workflow_dispatch"]["inputs"]["league"]
    assert "options" not in league_input and league_input.get("required") is False
