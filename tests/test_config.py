"""Seam: commish.config.Settings loading the shipped .env.example, which the README quick start copies."""

import shutil
from pathlib import Path

import pytest

from commish.config import Settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_example(tmp_path: Path, source: Path) -> Settings:
    env = tmp_path / ".env"
    shutil.copy(source, env)
    env.write_text(env.read_text(encoding="utf-8").replace("SLEEPER_LEAGUE_ID=", "SLEEPER_LEAGUE_ID=123"), encoding="utf-8")
    return Settings(_env_file=str(env))


def test_shipped_env_example_loads_with_only_the_league_id_filled(tmp_path):
    """The README says copy this file and run preview; an inline comment on an empty value used to
    become the value and crash every command before dispatch."""
    settings = load_example(tmp_path, REPO_ROOT / ".env.example")

    assert settings.sleeper_league_id == "123"
    assert settings.commissioner_discord_ids == []
    assert settings.editions == ["weekly", "wed", "thu", "fri", "sat", "sun"]
    assert settings.timezone == "America/New_York" and settings.llm_effort == "medium"
    assert settings.weekly_publish_time == "09:00" and settings.notebook_publish_time == "10:00"


def test_an_inline_comment_after_an_empty_value_is_rejected(tmp_path):
    """Guards the shape that broke it, so the template cannot regress to inline comments."""
    bad = tmp_path / "bad.env"
    bad.write_text("COMMISSIONER_DISCORD_IDS=            # comma-separated user ids\n", encoding="utf-8")
    with pytest.raises(Exception):
        load_example(tmp_path, bad)


def test_commish_env_file_picks_which_league_a_local_run_reads(tmp_path, monkeypatch):
    """Two leagues, two settings files: COMMISH_ENV_FILE=.env.basketball runs the second one from the same
    checkout. Without it, the plain .env is read as before."""
    from commish.config import load_settings

    (tmp_path / ".env").write_text(f"SLEEPER_LEAGUE_ID=football\nDATA_DIR={tmp_path / 'data'}\n", encoding="utf-8")
    (tmp_path / ".env.basketball").write_text(f"SLEEPER_LEAGUE_ID=hoops\nDATA_DIR={tmp_path / 'data-basketball'}\n",
                                              encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SLEEPER_LEAGUE_ID", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)

    monkeypatch.delenv("COMMISH_ENV_FILE", raising=False)
    assert load_settings().sleeper_league_id == "football"

    monkeypatch.setenv("COMMISH_ENV_FILE", ".env.basketball")
    other = load_settings()
    assert other.sleeper_league_id == "hoops" and other.data_dir == tmp_path / "data-basketball"


def test_env_example_documents_every_setting_that_has_no_default(tmp_path):
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    required = {name.upper() for name, field in Settings.model_fields.items() if field.is_required()}
    assert required <= {line.split("=", 1)[0] for line in text.splitlines() if "=" in line and not line.startswith("#")}


def test_the_comparison_model_is_off_unless_named(monkeypatch):
    monkeypatch.setenv("SLEEPER_LEAGUE_ID", "1")
    settings = Settings(_env_file=None)
    assert settings.compare_model is None and settings.compare_weeks == 4
    monkeypatch.setenv("COMPARE_MODEL", "claude-sonnet-5-5")
    assert Settings(_env_file=None).compare_model == "claude-sonnet-5-5"


def test_quoting_can_be_turned_off_wholesale(monkeypatch):
    monkeypatch.setenv("SLEEPER_LEAGUE_ID", "1")
    assert Settings(_env_file=None).quotes_enabled is True
    monkeypatch.setenv("QUOTES_ENABLED", "false")
    assert Settings(_env_file=None).quotes_enabled is False


def test_the_nicknames_file_seeds_real_names_and_skips_blanks(tmp_path):
    """NICKNAMES_FILE is the YAML seed for real names (/manager set wins over it). Either a flat mapping or one
    under `managers:`; blank and null names are skipped so a half-filled file never names someone "None"."""
    from commish.stats.names import load_nicknames

    wrapped = tmp_path / "names.yaml"
    wrapped.write_text("managers:\n  '111': Jesse\n  '222': '  '\n  '333':\n  444: ' Dana '\n", encoding="utf-8")
    assert load_nicknames(wrapped) == {"111": "Jesse", "444": "Dana"}

    flat = tmp_path / "flat.yaml"
    flat.write_text("'111': Jesse\n", encoding="utf-8")
    assert load_nicknames(flat) == {"111": "Jesse"}

    assert load_nicknames(None) == {}
    assert load_nicknames(tmp_path / "missing.yaml") == {}, "a missing file falls back to Sleeper names, not a crash"

    listed = tmp_path / "list.yaml"
    listed.write_text("- Jesse\n- Dana\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        load_nicknames(listed)


def test_the_sport_setting_reaches_every_sleeper_client_and_the_players_cache(monkeypatch, tmp_path):
    """Basketball (B6 tier 1, 2026-11-25): one setting, so the second league's copy reads NBA endpoints and keeps
    its own players dump instead of overwriting the football one."""
    monkeypatch.setenv("SLEEPER_LEAGUE_ID", "1")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    football = Settings(_env_file=None)
    assert football.sleeper_sport == "nfl" and football.players_cache_path == tmp_path / "players_nfl.json"
    monkeypatch.setenv("SLEEPER_SPORT", "nba")
    hoops = Settings(_env_file=None)
    assert hoops.players_cache_path == tmp_path / "players_nba.json"
    assert hoops.sleeper_client_options["sport"] == "nba"
    monkeypatch.setenv("SLEEPER_SPORT", "nhl")
    with pytest.raises(ValueError):
        Settings(_env_file=None)
