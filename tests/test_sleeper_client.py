"""Seam: commish.sleeper.client.SleeperClient against a local aiohttp server (no real network)."""

import json
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from commish.sleeper.client import SleeperClient, SleeperError

LEAGUE = {"league_id": "L1", "name": "Test", "season": "2026", "season_type": "regular", "status": "in_season",
          "total_rosters": 2, "settings": {"playoff_teams": 2}, "scoring_settings": {"rec": 1}, "roster_positions": ["QB", "BN"]}


class Fake:
    def __init__(self):
        self.calls: dict[str, int] = {}

    def app(self) -> web.Application:
        async def league(request):
            self._count("league")
            if request.match_info["lid"] == "missing":
                return web.Response(status=404)
            if request.match_info["lid"] == "hoops":
                return web.json_response({**LEAGUE, "league_id": "hoops", "sport": "nba"})
            return web.json_response(LEAGUE)

        async def players(request):
            self._count("players")
            return web.json_response({"1": {"player_id": "1", "full_name": "Joe Burrow", "position": "QB", "team": "CIN"},
                                      "DET": {"player_id": "DET", "position": "DEF", "team": "DET"}})

        async def flaky_state(request):
            n = self._count("state")
            if n == 1:
                return web.Response(status=429)
            return web.json_response({"week": 2, "leg": 2, "season": "2026", "season_type": "regular"})

        async def data_projections(request):
            self._count("data_projections")
            return web.json_response([])  # empty: the client must fall back to the /v1 shape

        async def v1_projections(request):
            self._count("v1_projections")
            return web.json_response({"1": {"pts_ppr": 18.5, "pass_yd": 250}})

        async def data_stats(request):
            self._count("data_stats")
            assert request.query.getall("position[]") == ["QB", "RB", "WR", "TE", "K", "DEF"]
            return web.json_response([{"player_id": "1", "team": "CIN", "opponent": "BAL", "week": 1, "season": "2026",
                                       "stats": {"pts_ppr": 30.5, "pass_yd": 312}}])

        async def nba_state(request):
            self._count("nba_state")
            return web.json_response({"week": 6, "leg": 6, "season": "2026", "season_type": "regular",
                                      "season_start_date": "2026-10-20"})

        async def nba_players(request):
            self._count("nba_players")
            return web.json_response({"2544": {"player_id": "2544", "full_name": "LeBron James", "position": "SF", "team": "LAL"}})

        async def schedule(request):
            self._count("schedule")
            return web.json_response([{"status": "complete", "date": "2026-11-25", "home": "LAR", "week": 12,
                                       "game_id": "202611201", "away": "GB"}])

        app = web.Application()
        app.router.add_get("/schedule/nfl/regular/{season}", schedule)
        app.router.add_get("/v1/state/nba", nba_state)
        app.router.add_get("/v1/players/nba", nba_players)

        async def bracket(request):
            self._count(request.match_info["which"])
            return web.json_response([{"r": 1, "m": 1, "t1": 1, "t2": 2, "w": None, "l": None}] if request.match_info["which"] == "winners_bracket" else [])

        app.router.add_get("/v1/league/{lid}", league)
        app.router.add_get("/v1/league/{lid}/{which:(winners|losers)_bracket}", bracket)
        app.router.add_get("/v1/players/nfl", players)
        app.router.add_get("/v1/state/nfl", flaky_state)
        app.router.add_get("/projections/nfl/{season}/{week}", data_projections)
        app.router.add_get("/v1/projections/nfl/{st}/{season}/{week}", v1_projections)
        app.router.add_get("/stats/nfl/{season}/{week}", data_stats)
        return app

    def _count(self, key: str) -> int:
        self.calls[key] = self.calls.get(key, 0) + 1
        return self.calls[key]


@pytest.fixture
async def server():
    fake = Fake()
    async with TestServer(fake.app()) as srv:
        yield fake, f"http://{srv.host}:{srv.port}"


def client_for(base: str, cache_path=None) -> SleeperClient:
    return SleeperClient(api_base=f"{base}/v1", data_base=base, players_cache_path=cache_path, retry_delay=0.0)


async def test_league_is_parsed_and_missing_league_raises(server):
    fake, base = server
    async with client_for(base) as client:
        league = await client.get_league("L1")
        assert league.name == "Test" and league.settings.playoff_teams == 2
        with pytest.raises(SleeperError):
            await client.get_league("missing")


async def test_a_league_from_another_sport_is_refused_by_name(server):
    """A basketball league id in a football bot parsed cleanly and would have been written up with football
    stats, positions and schedule. The client reads one sport, set by SLEEPER_SPORT, and refuses the other by name."""
    fake, base = server
    async with client_for(base) as client:
        assert (await client.get_league("L1")).sport == "nfl"  # Sleeper's own football leagues say so too
        with pytest.raises(SleeperError, match="is a Sleeper nba league, but SLEEPER_SPORT is nfl"):
            await client.get_league("hoops")
    async with SleeperClient(api_base=f"{base}/v1", data_base=base, retry_delay=0.0, sport="nba") as hoops:
        assert (await hoops.get_league("hoops")).sport == "nba"
        with pytest.raises(SleeperError, match="is a Sleeper nfl league, but SLEEPER_SPORT is nba"):
            await hoops.get_league("L1")


async def test_a_basketball_client_reads_basketball_state_and_players(server, tmp_path):
    fake, base = server
    async with SleeperClient(api_base=f"{base}/v1", data_base=base, retry_delay=0.0, sport="nba",
                             players_cache_path=tmp_path / "players_nba.json") as hoops:
        state = await hoops.get_state()
        players = await hoops.get_players()
    assert state.week == 6 and fake.calls["nba_state"] == 1
    assert players["2544"].display_name == "LeBron James" and fake.calls["nba_players"] == 1


async def test_rate_limited_request_is_retried(server):
    fake, base = server
    async with client_for(base) as client:
        state = await client.get_state()
    assert state.leg == 2 and fake.calls["state"] == 2


async def test_players_dump_is_fetched_once_per_day(server, tmp_path):
    fake, base = server
    cache = tmp_path / "players.json"
    async with client_for(base, cache) as client:
        players = await client.get_players()
        await client.get_players()
    assert players["1"].display_name == "Joe Burrow" and players["DET"].display_name == "DET D/ST"
    assert fake.calls["players"] == 1

    async with client_for(base, cache) as client:  # a new process with a fresh cache file: still no fetch
        await client.get_players()
    assert fake.calls["players"] == 1

    stale = json.loads(cache.read_text(encoding="utf-8"))
    stale["fetched_at"] = time.time() - 25 * 3600
    cache.write_text(json.dumps(stale), encoding="utf-8")
    async with client_for(base, cache) as client:
        await client.get_players()
    assert fake.calls["players"] == 2


async def test_projections_fall_back_to_the_v1_shape_when_the_data_endpoint_is_empty(server):
    fake, base = server
    async with client_for(base) as client:
        rows = await client.get_week_projections("2026", 2)
    assert [(r.player_id, r.stats["pts_ppr"], r.week) for r in rows] == [("1", 18.5, 2)]
    assert fake.calls == {"data_projections": 1, "v1_projections": 1}


async def test_week_stats_are_parsed_from_the_data_endpoint(server):
    fake, base = server
    async with client_for(base) as client:
        rows = await client.get_week_stats("2026", 1)
    assert rows[0].player_id == "1" and rows[0].opponent == "BAL" and rows[0].stats["pass_yd"] == 312


async def test_both_playoff_brackets_are_fetched(server):
    fake, base = server
    async with client_for(base) as client:
        winners = await client.get_winners_bracket("L1")
        losers = await client.get_losers_bracket("L1")
    assert [(b.r, b.m, b.t1, b.t2) for b in winners] == [(1, 1, 1, 2)] and losers == []
    assert fake.calls == {"winners_bracket": 1, "losers_bracket": 1}


async def test_the_nfl_schedule_gives_each_game_its_week_date_and_status(server):
    fake, base = server
    async with client_for(base) as client:
        games = await client.get_schedule("2026")
        assert await client.get_schedule("1999", season_type="post") == [], "a 404 is no games, not an error"
    assert [(g.week, g.date, g.status, g.away, g.home) for g in games] == [(12, "2026-11-25", "complete", "GB", "LAR")]
