"""Async client for the Sleeper public API plus its undocumented stats/projections endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import aiohttp

from commish.sleeper.models import (
    BracketMatch,
    League,
    LeagueUser,
    Matchup,
    NflState,
    Player,
    Roster,
    ScheduledGame,
    StatEntry,
    Transaction,
)

log = logging.getLogger(__name__)

API_BASE = "https://api.sleeper.app/v1"
DATA_BASE = "https://api.sleeper.com"
DEFAULT_POSITIONS = ("QB", "RB", "WR", "TE", "K", "DEF")
PLAYERS_CACHE_TTL_SECONDS = 24 * 3600
RETRY_STATUSES = {429, 500, 502, 503, 504}


class SleeperError(RuntimeError):
    pass


class SleeperClient:
    def __init__(
        self,
        session: aiohttp.ClientSession | None = None,
        players_cache_path: Path | None = None,
        timeout_seconds: float = 30.0,
        api_base: str = API_BASE,
        data_base: str = DATA_BASE,
        retry_delay: float = 1.0,
        sport: str = "nfl",
    ) -> None:
        self._sport = sport
        self._api = api_base.rstrip("/")
        self._data = data_base.rstrip("/")
        self._retry_delay = retry_delay
        self._session = session
        self._owns_session = session is None
        self._players_cache_path = players_cache_path
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._players: dict[str, Player] | None = None

    async def __aenter__(self) -> "SleeperClient":
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    # ----- transport -----

    async def get_json(self, url: str, params: list[tuple[str, str]] | dict[str, str] | None = None) -> Any:
        """GET a URL and return parsed JSON. Retries on 429/5xx with backoff. Public so fixtures can be recorded."""
        if self._session is None:
            raise SleeperError("client not started; use 'async with SleeperClient() as client'")
        delay = self._retry_delay
        for attempt in range(4):
            try:
                async with self._session.get(url, params=params) as resp:
                    if resp.status in RETRY_STATUSES and attempt < 3:
                        log.warning("sleeper %s -> %s, retrying in %.0fs", url, resp.status, delay)
                        await asyncio.sleep(delay)
                        delay *= 2
                        continue
                    if resp.status == 404:
                        return None
                    if resp.status >= 400:
                        raise SleeperError(f"GET {url} -> HTTP {resp.status}")
                    return await resp.json(content_type=None)
            except aiohttp.ClientError as exc:
                if attempt == 3:
                    raise SleeperError(f"GET {url} failed: {exc}") from exc
                await asyncio.sleep(delay)
                delay *= 2
        raise SleeperError(f"GET {url} failed after retries")

    # ----- documented v1 endpoints -----

    async def get_state(self) -> NflState:
        return NflState.model_validate(await self.get_json(f"{self._api}/state/{self._sport}"))

    async def get_league(self, league_id: str) -> League:
        data = await self.get_json(f"{self._api}/league/{league_id}")
        if data is None:
            raise SleeperError(f"league {league_id} not found")
        league = League.model_validate(data)
        # Weeks, positions and stats differ by sport; a league of the other sport parses cleanly and would be
        # written up wrong, so refuse it by name instead.
        if league.sport != self._sport:
            raise SleeperError(f"league {league_id} is a Sleeper {league.sport} league, but SLEEPER_SPORT is {self._sport}")
        return league

    async def get_users(self, league_id: str) -> list[LeagueUser]:
        return [LeagueUser.model_validate(u) for u in await self.get_json(f"{self._api}/league/{league_id}/users") or []]

    async def get_rosters(self, league_id: str) -> list[Roster]:
        return [Roster.model_validate(r) for r in await self.get_json(f"{self._api}/league/{league_id}/rosters") or []]

    async def get_matchups(self, league_id: str, week: int) -> list[Matchup]:
        data = await self.get_json(f"{self._api}/league/{league_id}/matchups/{week}") or []
        return [Matchup.model_validate(m) for m in data]

    async def get_transactions(self, league_id: str, week: int) -> list[Transaction]:
        data = await self.get_json(f"{self._api}/league/{league_id}/transactions/{week}") or []
        return [Transaction.model_validate(t) for t in data]

    async def get_winners_bracket(self, league_id: str) -> list[BracketMatch]:
        data = await self.get_json(f"{self._api}/league/{league_id}/winners_bracket") or []
        return [BracketMatch.model_validate(b) for b in data]

    async def get_losers_bracket(self, league_id: str) -> list[BracketMatch]:
        data = await self.get_json(f"{self._api}/league/{league_id}/losers_bracket") or []
        return [BracketMatch.model_validate(b) for b in data]

    async def get_trending(self, kind: str = "add", lookback_hours: int = 24, limit: int = 25) -> list[dict[str, Any]]:
        params = {"lookback_hours": str(lookback_hours), "limit": str(limit)}
        return await self.get_json(f"{self._api}/players/{self._sport}/trending/{kind}", params=params) or []

    async def get_players(self, force: bool = False) -> dict[str, Player]:
        """Full player map for the sport, cached on disk for 24h (Sleeper asks for at most one fetch per day)."""
        if self._players is not None and not force:
            return self._players
        raw = None if force else self._read_players_cache()
        if raw is None:
            log.info("fetching Sleeper players dump")
            raw = await self.get_json(f"{self._api}/players/{self._sport}")
            self._write_players_cache(raw)
        self._players = await asyncio.to_thread(self._parse_players, raw)
        return self._players

    # ----- undocumented data endpoints (api.sleeper.com), with /v1 fallbacks -----

    async def get_schedule(self, season: str | int, season_type: str = "regular") -> list[ScheduledGame]:
        """Every game of the season with its week, date and status. Football only: the NBA feed has another shape."""
        data = await self.get_json(f"{self._data}/schedule/{self._sport}/{season_type}/{season}") or []
        return [ScheduledGame.model_validate(row) for row in data if isinstance(row, dict) and "week" in row]

    async def get_week_projections(
        self, season: str | int, week: int, season_type: str = "regular", positions: tuple[str, ...] = DEFAULT_POSITIONS
    ) -> list[StatEntry]:
        return await self._get_week_rows("projections", season, week, season_type, positions)

    async def get_week_stats(
        self, season: str | int, week: int, season_type: str = "regular", positions: tuple[str, ...] = DEFAULT_POSITIONS
    ) -> list[StatEntry]:
        return await self._get_week_rows("stats", season, week, season_type, positions)

    async def get_player_week_stats(self, player_id: str, season: str | int, season_type: str = "regular") -> dict[int, StatEntry]:
        params = {"season_type": season_type, "season": str(season), "grouping": "week"}
        data = await self.get_json(f"{self._data}/stats/{self._sport}/player/{player_id}", params=params) or {}
        return {int(k): StatEntry.model_validate(v) for k, v in data.items() if v}

    async def _get_week_rows(
        self, kind: str, season: str | int, week: int, season_type: str, positions: tuple[str, ...]
    ) -> list[StatEntry]:
        params: list[tuple[str, str]] = [("season_type", season_type), ("order_by", "pts_ppr")]
        params.extend(("position[]", pos) for pos in positions)
        data = await self.get_json(f"{self._data}/{kind}/{self._sport}/{season}/{week}", params=params)
        if isinstance(data, list) and data:
            return [StatEntry.model_validate(row) for row in data if row.get("player_id")]
        # Fallback: older documented-ish shape {player_id: stats}
        legacy = await self.get_json(f"{self._api}/{kind}/{self._sport}/{season_type}/{season}/{week}")
        if isinstance(legacy, dict):
            return [
                StatEntry(player_id=pid, week=week, season=str(season), season_type=season_type, stats=stats or {})
                for pid, stats in legacy.items()
                if isinstance(stats, dict)
            ]
        return []

    # ----- helpers -----

    def _read_players_cache(self) -> dict[str, Any] | None:
        path = self._players_cache_path
        if path is None or not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if time.time() - float(payload.get("fetched_at", 0)) > PLAYERS_CACHE_TTL_SECONDS:
            return None
        return payload.get("players")

    def _write_players_cache(self, raw: dict[str, Any]) -> None:
        path = self._players_cache_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"fetched_at": time.time(), "players": raw}), encoding="utf-8")

    @staticmethod
    def _parse_players(raw: dict[str, Any]) -> dict[str, Player]:
        players: dict[str, Player] = {}
        for pid, data in raw.items():
            if not isinstance(data, dict):
                continue
            data = {**data, "player_id": str(data.get("player_id") or pid)}
            try:
                players[pid] = Player.model_validate(data)
            except Exception:  # noqa: BLE001 - one malformed player must not kill the load
                log.debug("skipping unparsable player %s", pid)
        return players
