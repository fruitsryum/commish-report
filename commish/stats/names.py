"""Manager naming: real first names from an optional YAML file, falling back to Sleeper display names."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from commish.sleeper.models import LeagueUser, Roster
from commish.stats.models import ManagerRef

log = logging.getLogger(__name__)


def load_nicknames(path: Path | None) -> dict[str, str]:
    """Load a flat YAML mapping of Sleeper user_id -> first name. Missing file means no nicknames.

    A top-level ``managers:`` key wrapping the mapping is also accepted.
    """
    if path is None:
        return {}
    if not path.exists():
        log.warning("nicknames file %s not found; using Sleeper display names", path)
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if isinstance(data, dict) and isinstance(data.get("managers"), dict):
        data = data["managers"]
    if not isinstance(data, dict):
        raise ValueError(f"nicknames file {path} must be a mapping of user_id -> name")
    names: dict[str, str] = {}
    for key, value in data.items():
        if value is None:
            continue
        text = str(value).strip()
        if text:
            names[str(key)] = text
    return names


def _owner(roster: Roster, users_by_id: dict[str, LeagueUser]) -> LeagueUser | None:
    for user_id in roster.owner_ids:
        if user_id in users_by_id:
            return users_by_id[user_id]
    return None


def manager_refs(users: list[LeagueUser], rosters: list[Roster], names: dict[str, str]) -> list[ManagerRef]:
    """One ManagerRef per roster, ordered by roster_id. Name priority: nicknames file, display name, "Team N"."""
    users_by_id = {user.user_id: user for user in users}
    refs: list[ManagerRef] = []
    for roster in sorted(rosters, key=lambda r: r.roster_id):
        owner = _owner(roster, users_by_id)
        user_id = owner.user_id if owner else roster.owner_id
        name = names.get(user_id, "") if user_id else ""
        if not name:
            name = owner.display_name if owner else f"Team {roster.roster_id}"
        team_name = owner.team_name if owner else name
        refs.append(ManagerRef(roster_id=roster.roster_id, name=name, team_name=team_name, user_id=user_id))
    return refs


def name_lookup(managers: list[ManagerRef]) -> dict[int, str]:
    return {m.roster_id: m.name for m in managers}
