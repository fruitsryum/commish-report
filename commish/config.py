"""Settings loaded from environment variables and an optional .env file."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]
EDITION_NAMES = ("weekly", "wed", "thu", "fri", "sat", "sun", "mon")
HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def _csv(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


def _pairs(value: object) -> object:
    """Parse "sun=09:00,mon=23:30" into a dict; anything else is left for pydantic to reject."""
    if not isinstance(value, str):
        return value
    parsed: dict[str, str] = {}
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        key, sep, item = part.partition("=")
        if not sep:
            raise ValueError(f"expected key=value pairs like 'sun=09:00', got {part!r}")
        parsed[key.strip()] = item.strip()
    return parsed


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    # Sleeper
    sleeper_league_id: str
    sleeper_sport: Literal["nfl", "nba"] = "nfl"  # nba: B6 tier 1, numbers only, no bench maths or projections
    sleeper_api_base: str = "https://api.sleeper.app/v1"
    sleeper_data_base: str = "https://api.sleeper.com"

    # Discord
    discord_token: str = ""
    discord_guild_id: int | None = None
    discord_channel_id: int | None = None
    commissioner_discord_ids: Annotated[list[int], NoDecode] = []

    # Schedule
    timezone: str = "America/New_York"
    editions: Annotated[list[str], NoDecode] = ["weekly", "wed", "thu", "fri", "sat", "sun"]
    weekly_publish_time: str = "09:00"
    notebook_publish_time: str = "10:00"
    # Thursday late enough to carry the day's practice reports and last-minute lineup changes before the night game;
    # Sunday before the 9:30 am Eastern London kickoffs. On a day with two or more games a later time drops to
    # notebook_publish_time (schedule.DAY_SLATE_GAMES), so Thanksgiving's Thursday notebook is not after kickoff.
    notebook_time_overrides: Annotated[dict[str, str], NoDecode] = {"thu": "17:00", "sun": "09:00"}
    auto_corrections: bool = True  # Thursday re-check of the posted issue against Sleeper's stat corrections
    correction_time: str = "09:00"

    # Writer
    llm_provider: str = "anthropic"
    llm_model: str = "claude-opus-5-5"
    llm_effort: Effort = "medium"
    anthropic_api_key: str | None = None
    # A second model writes each weekly issue too, sent to the commissioners by DM for the first COMPARE_WEEKS weeks.
    compare_model: str | None = None
    compare_weeks: int = 4

    # Quoting members' thread replies. Off means the bot never reads the issue thread at all.
    quotes_enabled: bool = True

    # Storage and extras
    data_dir: Path = Path("./data")
    nicknames_file: Path | None = None
    last_place_title: str = "Last place watch"  # the league's punishment name reads better
    log_level: str = "INFO"

    @field_validator("commissioner_discord_ids", "editions", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        return _csv(value)

    @field_validator("notebook_time_overrides", mode="before")
    @classmethod
    def _split_pairs(cls, value: object) -> object:
        return _pairs(value)

    @field_validator("editions")
    @classmethod
    def _check_editions(cls, value: list[str]) -> list[str]:
        bad = [e for e in value if e not in EDITION_NAMES]
        if bad:
            raise ValueError(f"unknown editions {bad}; allowed: {', '.join(EDITION_NAMES)}")
        return value

    @field_validator("weekly_publish_time", "notebook_publish_time", "correction_time")
    @classmethod
    def _check_hhmm(cls, value: str) -> str:
        if not HHMM.fullmatch(value):
            raise ValueError(f"bad time {value!r}; expected HH:MM, 24 hour")
        return value

    @field_validator("notebook_time_overrides")
    @classmethod
    def _check_time_overrides(cls, value: dict[str, str]) -> dict[str, str]:
        for edition, when in value.items():
            if edition not in EDITION_NAMES:
                raise ValueError(f"unknown edition {edition!r}; allowed: {', '.join(EDITION_NAMES)}")
            if not HHMM.fullmatch(when):
                raise ValueError(f"bad time {when!r} for edition {edition!r}; expected HH:MM, 24 hour")
        return value

    @property
    def db_path(self) -> Path:
        return self.data_dir / "commish.db"

    @property
    def players_cache_path(self) -> Path:
        return self.data_dir / f"players_{self.sleeper_sport}.json"

    @property
    def sleeper_client_options(self) -> dict[str, object]:
        """Every Sleeper client takes these. Two bot paths once built one without them and read the live API while
        the rest of the bot read the configured server."""
        return {"players_cache_path": self.players_cache_path, "api_base": self.sleeper_api_base,
                "data_base": self.sleeper_data_base, "sport": self.sleeper_sport}


def load_settings(**overrides: object) -> Settings:
    # One checkout, two leagues: COMMISH_ENV_FILE=.env.basketball reads the second league's settings.
    overrides.setdefault("_env_file", os.environ.get("COMMISH_ENV_FILE", ".env"))
    settings = Settings(**overrides)  # type: ignore[arg-type]
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings
