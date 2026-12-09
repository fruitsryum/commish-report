"""SQLite store. Every call opens a fresh connection inside asyncio.to_thread (WAL, busy_timeout),
so the bot never blocks the event loop and concurrent readers are safe. JSON columns are stored as text;
timestamps are ISO 8601 UTC strings."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from commish.config import EDITION_NAMES
from commish.stats.models import QuoteFact

log = logging.getLogger(__name__)

T = TypeVar("T")

ISSUE_STATUSES = ("generating", "posting", "posted", "failed")
BUSY_TIMEOUT_MS = 30_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS manager_names (
    league_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (league_id, user_id)
);

CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    season TEXT NOT NULL,
    week INTEGER NOT NULL,
    edition TEXT NOT NULL,
    status TEXT NOT NULL,
    tone_json TEXT,
    markdown TEXT,
    headline TEXT,
    message_ids_json TEXT NOT NULL DEFAULT '[]',
    thread_id INTEGER,
    poll_message_id INTEGER,
    storylines_json TEXT NOT NULL DEFAULT '[]',
    claimed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(league_id, season, week, edition)
);
CREATE TABLE IF NOT EXISTS tone_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    season TEXT NOT NULL,
    week INTEGER NOT NULL,
    source TEXT NOT NULL,
    mix_json TEXT NOT NULL,
    heat INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tone_history_season ON tone_history(league_id, season, week);
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    season TEXT NOT NULL,
    week INTEGER NOT NULL,
    discord_message_id INTEGER NOT NULL,
    author_discord_id INTEGER,
    author_name TEXT NOT NULL,
    text TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    UNIQUE(league_id, discord_message_id)
);
CREATE INDEX IF NOT EXISTS idx_quotes_week ON quotes(league_id, season, week);
CREATE TABLE IF NOT EXISTS injury_snapshots (
    league_id TEXT NOT NULL,
    season TEXT NOT NULL,
    week INTEGER NOT NULL,
    edition TEXT NOT NULL,
    player_id TEXT NOT NULL,
    status TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (league_id, season, week, edition, player_id)
);
CREATE TABLE IF NOT EXISTS kv (
    league_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (league_id, key)
);
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _edition_index(edition: str) -> int:
    """Chronological position of an edition inside an NFL week (weekly on Tuesday, then wed..mon)."""
    try:
        return EDITION_NAMES.index(edition)
    except ValueError:
        return len(EDITION_NAMES)


def to_json_text(value: object) -> str | None:
    """Serialize dataclasses, pydantic models, mappings and lists to JSON text; pass strings through."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = dataclasses.asdict(value)
    elif hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _loads_list(text: str | None) -> list[Any]:
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    return list(data) if isinstance(data, list) else []


def _headline_from_markdown(markdown: str | None) -> str | None:
    if not markdown:
        return None
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip() or None
    return None


@dataclass(frozen=True)
class IssueRow:
    season: str
    week: int
    edition: str
    status: str
    tone_json: str | None
    markdown: str | None
    headline: str | None
    message_ids: list[int]
    thread_id: int | None
    poll_message_id: int | None
    storylines: list[str]
    created_at: str
    updated_at: str
    facts_json: str | None = None  # the fact sheet the issue was posted with

    @property
    def tone(self) -> Any:
        return json.loads(self.tone_json) if self.tone_json else None

    @classmethod
    def from_sql(cls, row: sqlite3.Row) -> IssueRow:
        return cls(
            season=row["season"],
            week=int(row["week"]),
            edition=row["edition"],
            status=row["status"],
            tone_json=row["tone_json"],
            markdown=row["markdown"],
            headline=row["headline"] or _headline_from_markdown(row["markdown"]),
            message_ids=[int(m) for m in _loads_list(row["message_ids_json"])],
            thread_id=int(row["thread_id"]) if row["thread_id"] is not None else None,
            poll_message_id=int(row["poll_message_id"]) if row["poll_message_id"] is not None else None,
            storylines=[str(s) for s in _loads_list(row["storylines_json"])],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            facts_json=row["facts_json"] if "facts_json" in row.keys() else None,
        )


@dataclass(frozen=True)
class ToneRow:
    season: str
    week: int
    source: str
    mix_json: str
    heat: int
    created_at: str

    @property
    def mix(self) -> Any:
        return json.loads(self.mix_json)


@dataclass(frozen=True)
class VetoedQuote:
    """What a \U0001F6AB reaction took out, and which issue had gathered it."""

    season: str
    week: int
    author_name: str
    text: str


@dataclass(frozen=True)
class QuoteRow:
    discord_message_id: int
    author_discord_id: int | None
    author_name: str
    text: str
    posted_at: str

    def to_fact(self, author_roster_id: int | None = None) -> QuoteFact:
        return QuoteFact(
            author_roster_id=author_roster_id, author_name=self.author_name, text=self.text, posted_at=self.posted_at
        )


def synthetic_quote_id(author_name: str, text: str, posted_at: str) -> int:
    """Stable positive 63-bit id for quotes that arrive without a Discord message id."""
    digest = hashlib.sha256(f"{author_name}\x00{text}\x00{posted_at}".encode()).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFF_FFFF_FFFF_FFFF


def _to_quote_row(quote: object) -> QuoteRow:
    if isinstance(quote, QuoteRow):
        return quote
    if isinstance(quote, QuoteFact):
        return QuoteRow(
            discord_message_id=synthetic_quote_id(quote.author_name, quote.text, quote.posted_at),
            author_discord_id=None,
            author_name=quote.author_name,
            text=quote.text,
            posted_at=quote.posted_at,
        )
    # Duck-typed objects (e.g. commish.discord_input.thread_reader.ThreadMessage).
    author_name = str(getattr(quote, "author_name"))
    text = str(getattr(quote, "text"))
    posted_at = str(getattr(quote, "posted_at"))
    message_id = getattr(quote, "discord_message_id", None)
    if message_id is None:
        message_id = getattr(quote, "message_id", None)
    author_id = getattr(quote, "author_discord_id", None)
    if author_id is None:
        author_id = getattr(quote, "author_id", None)
    return QuoteRow(
        discord_message_id=int(message_id) if message_id is not None else synthetic_quote_id(author_name, text, posted_at),
        author_discord_id=int(author_id) if author_id is not None else None,
        author_name=author_name,
        text=text,
        posted_at=posted_at,
    )


class Database:
    def __init__(self, path: Path, league_id: str = "default") -> None:
        self._path = Path(path)
        self._league_id = str(league_id)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def league_id(self) -> str:
        return self._league_id

    # ----- connection plumbing -----

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    @staticmethod
    @contextlib.contextmanager
    def _transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    async def _run(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        def work() -> T:
            with contextlib.closing(self._connect()) as conn:
                return fn(conn)

        return await asyncio.to_thread(work)

    async def _write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        def work(conn: sqlite3.Connection) -> T:
            with self._transaction(conn):
                return fn(conn)

        return await self._run(work)

    async def init(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)

        def create(conn: sqlite3.Connection) -> None:
            conn.executescript(SCHEMA)
            self._migrate(conn)

        await self._run(create)
        log.debug("database ready at %s", self._path)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Add columns introduced after the first release; safe to run on every start."""
        additions = {
            "issues": {"headline": "TEXT", "facts_json": "TEXT"},
            "injury_snapshots": {"created_at": "TEXT NOT NULL DEFAULT ''"},
            "quotes": {"vetoed_at": "TEXT"},
        }
        for table, columns in additions.items():
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for column, decl in columns.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    # ----- issues -----

    async def save_issue_facts(self, season: str, week: int, edition: str, facts_json: str) -> None:
        """Keep the fact sheet with the posted issue, so Thursday can tell what Sleeper corrected."""

        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE issues SET facts_json=? WHERE league_id=? AND season=? AND week=? AND edition=?",
                (facts_json, self._league_id, season, week, edition),
            )

        await self._write(write)

    async def get_issue(self, season: str, week: int, edition: str) -> IssueRow | None:
        def query(conn: sqlite3.Connection) -> IssueRow | None:
            row = conn.execute(
                "SELECT * FROM issues WHERE league_id=? AND season=? AND week=? AND edition=?",
                (self._league_id, season, week, edition),
            ).fetchone()
            return IssueRow.from_sql(row) if row else None

        return await self._run(query)

    async def list_issues(self, season: str, edition: str | None = None) -> list[IssueRow]:
        def query(conn: sqlite3.Connection) -> list[IssueRow]:
            sql = "SELECT * FROM issues WHERE league_id=? AND season=?"
            params: list[object] = [self._league_id, season]
            if edition is not None:
                sql += " AND edition=?"
                params.append(edition)
            sql += " ORDER BY week ASC, updated_at ASC"
            return [IssueRow.from_sql(r) for r in conn.execute(sql, params)]

        return await self._run(query)

    async def manager_names(self) -> dict[str, str]:
        """Sleeper user_id -> display name, set by the commissioner through Discord."""

        def query(conn: sqlite3.Connection) -> dict[str, str]:
            rows = conn.execute(
                "SELECT user_id, name FROM manager_names WHERE league_id=?", (self._league_id,)
            ).fetchall()
            return {row["user_id"]: row["name"] for row in rows}

        return await self._run(query)

    async def set_manager_name(self, user_id: str, name: str) -> None:
        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO manager_names (league_id, user_id, name, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(league_id, user_id) DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at
                """,
                (self._league_id, user_id, name, utc_now()),
            )

        await self._write(write)

    async def clear_manager_name(self, user_id: str) -> None:
        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "DELETE FROM manager_names WHERE league_id = ? AND user_id = ?", (self._league_id, user_id)
            )

        await self._write(write)

    async def claim_issue(self, season: str, week: int, edition: str, *, force: bool = False,
                          lease_seconds: int = 900) -> bool:
        """Atomically take the right to publish this issue. Returns False when someone else holds it.

        The claim is a lease rather than a flag: a process that crashes mid-post leaves the row in
        'posting' but releases the lease, so the next run resumes it, while a publisher that is
        genuinely still working keeps everyone else out.
        """
        now = utc_now()
        cutoff = (datetime.now(UTC) - timedelta(seconds=lease_seconds)).isoformat()

        def write(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                """
                INSERT INTO issues (league_id, season, week, edition, status, claimed_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'generating', ?, ?, ?)
                ON CONFLICT(league_id, season, week, edition) DO UPDATE SET
                    status = CASE WHEN issues.status = 'posting' THEN 'posting' ELSE 'generating' END,
                    claimed_at = excluded.claimed_at,
                    updated_at = excluded.updated_at
                WHERE ? OR ((issues.claimed_at IS NULL OR issues.claimed_at < ?) AND issues.status != 'posted')
                """,
                (self._league_id, season, week, edition, now, now, now, 1 if force else 0, cutoff),
            )
            return cur.rowcount > 0

        return await self._write(write)

    async def release_claim(self, season: str, week: int, edition: str) -> None:
        def write(conn: sqlite3.Connection) -> None:
            conn.execute("UPDATE issues SET claimed_at = NULL, updated_at = ? WHERE league_id = ? AND season = ? AND week = ? AND edition = ?",
                         (utc_now(), self._league_id, season, week, edition))

        await self._write(write)

    async def upsert_issue_status(self, season: str, week: int, edition: str, status: str) -> None:
        """Create the issue row if needed and set its status; other columns are left untouched."""
        _check_status(status)
        now = utc_now()

        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO issues (league_id, season, week, edition, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(league_id, season, week, edition) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at
                """,
                (self._league_id, season, week, edition, status, now, now),
            )

        await self._write(write)

    async def record_message_id(self, season: str, week: int, edition: str, message_id: int) -> list[int]:
        """Append a Discord message id to the issue (idempotent); returns the full list."""
        now = utc_now()

        def write(conn: sqlite3.Connection) -> list[int]:
            row = conn.execute(
                "SELECT message_ids_json FROM issues WHERE league_id=? AND season=? AND week=? AND edition=?",
                (self._league_id, season, week, edition)
            ).fetchone()
            ids = [int(m) for m in _loads_list(row["message_ids_json"])] if row else []
            if int(message_id) not in ids:
                ids.append(int(message_id))
            if row:
                conn.execute(
                    "UPDATE issues SET message_ids_json=?, updated_at=? WHERE league_id=? AND season=? AND week=? AND edition=?",
                    (json.dumps(ids), now, self._league_id, season, week, edition),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO issues (league_id, season, week, edition, status, message_ids_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 'posting', ?, ?, ?)
                    """,
                    (self._league_id, season, week, edition, json.dumps(ids), now, now),
                )
            return ids

        return await self._write(write)

    async def record_thread_id(self, season: str, week: int, edition: str, thread_id: int | None) -> None:
        await self._update_issue_fields(season, week, edition, thread_id=thread_id)

    async def record_poll_message_id(self, season: str, week: int, edition: str, poll_message_id: int | None) -> None:
        await self._update_issue_fields(season, week, edition, poll_message_id=poll_message_id)

    async def set_message_ids(self, season: str, week: int, edition: str, message_ids: list[int]) -> None:
        await self._update_issue_fields(season, week, edition, message_ids_json=json.dumps([int(m) for m in message_ids]))

    async def _update_issue_fields(self, season: str, week: int, edition: str, **fields: object) -> None:
        if not fields:
            return
        assignments = ", ".join(f"{column}=?" for column in fields)
        values = list(fields.values())

        def write(conn: sqlite3.Connection) -> None:
            cur = conn.execute(
                f"UPDATE issues SET {assignments}, updated_at=? WHERE league_id=? AND season=? AND week=? AND edition=?",
                [*values, utc_now(), self._league_id, season, week, edition],
            )
            if cur.rowcount == 0:
                raise KeyError(f"issue {season} week {week} {edition} does not exist")

        await self._write(write)

    async def save_issue(
        self,
        season: str,
        week: int,
        edition: str,
        *,
        markdown: str,
        storylines: list[str],
        headline: str | None = None,
        tone_json: object = None,
        status: str | None = None,
        message_ids: list[int] | None = None,
        thread_id: int | None = None,
        poll_message_id: int | None = None,
    ) -> None:
        """Upsert the generated issue. Message ids, thread and poll ids are only overwritten when given,
        so a re-generation keeps the Discord references from a previous post."""
        if status is not None:
            _check_status(status)
        now = utc_now()
        tone_text = to_json_text(tone_json)
        storylines_text = json.dumps([str(s) for s in storylines], ensure_ascii=False)
        ids_text = json.dumps([int(m) for m in message_ids]) if message_ids is not None else None
        headline_text = headline or _headline_from_markdown(markdown)

        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO issues (league_id, season, week, edition, status, tone_json, markdown, headline, message_ids_json,
                                    thread_id, poll_message_id, storylines_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, '[]'), ?, ?, ?, ?, ?)
                ON CONFLICT(league_id, season, week, edition) DO UPDATE SET
                    status=COALESCE(excluded.status, issues.status),
                    tone_json=COALESCE(excluded.tone_json, issues.tone_json),
                    markdown=excluded.markdown,
                    headline=excluded.headline,
                    message_ids_json=CASE WHEN ? IS NULL THEN issues.message_ids_json ELSE excluded.message_ids_json END,
                    thread_id=COALESCE(excluded.thread_id, issues.thread_id),
                    poll_message_id=COALESCE(excluded.poll_message_id, issues.poll_message_id),
                    storylines_json=excluded.storylines_json,
                    updated_at=excluded.updated_at
                """,
                (
                    self._league_id, season, week, edition, status or "generating", tone_text, markdown, headline_text, ids_text,
                    thread_id, poll_message_id, storylines_text, now, now, ids_text,
                ),
            )

        await self._write(write)

    async def latest_posted_issue(self, season: str, edition: str | None = "weekly") -> IssueRow | None:
        """Most recent issue with status 'posted' for the season (highest week, then latest edition)."""

        def query(conn: sqlite3.Connection) -> IssueRow | None:
            sql = "SELECT * FROM issues WHERE league_id=? AND season=? AND status='posted'"
            params: list[object] = [self._league_id, season]
            if edition is not None:
                sql += " AND edition=?"
                params.append(edition)
            rows = [IssueRow.from_sql(r) for r in conn.execute(sql, params)]
            if not rows:
                return None
            return max(rows, key=lambda r: (r.week, _edition_index(r.edition), r.updated_at))

        return await self._run(query)

    async def latest_storylines(self, season: str, edition: str | None = "weekly") -> list[str]:
        """The running bits the next issue inherits: the latest posted issue's, minus any the commissioner dropped."""
        issue = await self.latest_posted_issue(season, edition)
        dropped = set(await self.dropped_storylines(season))
        return [s for s in issue.storylines if s not in dropped] if issue else []

    async def dropped_storylines(self, season: str) -> list[str]:
        return json.loads(await self.get_kv(f"storylines_dropped:{season}") or "[]")

    async def drop_storyline(self, season: str, storyline: str) -> None:
        """Remember a vetoed storyline for the season. Kept apart from the issues, which record what was printed:
        a regenerated issue (a stat correction, a withdrawn quote) can write the same line back, and the veto
        has to outlive that."""
        dropped = await self.dropped_storylines(season)
        if storyline not in dropped:
            await self.set_kv(f"storylines_dropped:{season}", json.dumps([*dropped, storyline], ensure_ascii=False))

    async def latest_headline(self, season: str, edition: str | None = "weekly") -> str | None:
        issue = await self.latest_posted_issue(season, edition)
        return issue.headline if issue else None

    # ----- tone history -----

    async def save_tone(self, season: str, week: int, source: str, mix_json: object, heat: int = 1) -> None:
        text = to_json_text(mix_json)
        if text is None:
            raise ValueError("mix_json is required")
        now = utc_now()

        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO tone_history (league_id, season, week, source, mix_json, heat, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (self._league_id, season, week, source, text, int(heat), now),
            )

        await self._write(write)

    async def latest_tone(self, season: str, week: int | None = None, source: str | None = None) -> ToneRow | None:
        """Most recently recorded tone for the season (optionally restricted to a week and/or source)."""

        def query(conn: sqlite3.Connection) -> ToneRow | None:
            sql = "SELECT * FROM tone_history WHERE league_id=? AND season=?"
            params: list[object] = [self._league_id, season]
            if week is not None:
                sql += " AND week=?"
                params.append(week)
            if source is not None:
                sql += " AND source=?"
                params.append(source)
            sql += " ORDER BY created_at DESC, id DESC LIMIT 1"
            row = conn.execute(sql, params).fetchone()
            if not row:
                return None
            return ToneRow(
                season=row["season"], week=int(row["week"]), source=row["source"], mix_json=row["mix_json"],
                heat=int(row["heat"]), created_at=row["created_at"],
            )

        return await self._run(query)

    async def tone_history(self, season: str) -> list[ToneRow]:
        def query(conn: sqlite3.Connection) -> list[ToneRow]:
            rows = conn.execute("SELECT * FROM tone_history WHERE league_id=? AND season=? ORDER BY id ASC", (self._league_id, season))
            return [
                ToneRow(
                    season=r["season"], week=int(r["week"]), source=r["source"], mix_json=r["mix_json"],
                    heat=int(r["heat"]), created_at=r["created_at"],
                )
                for r in rows
            ]

        return await self._run(query)

    # ----- quotes -----

    async def save_quotes(self, season: str, week: int, quotes: Iterable[object]) -> int:
        """Insert quotes, ignoring ones whose Discord message id is already stored. Returns the number inserted.
        Accepts QuoteRow, QuoteFact (synthetic id) or any object with the QuoteRow attribute names."""
        rows = [_to_quote_row(q) for q in quotes]
        if not rows:
            return 0

        def write(conn: sqlite3.Connection) -> int:
            inserted = 0
            for q in rows:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO quotes (league_id, season, week, discord_message_id, author_discord_id, author_name, text, posted_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (self._league_id, season, week, q.discord_message_id, q.author_discord_id, q.author_name, q.text, q.posted_at),
                )
                inserted += cur.rowcount
            return inserted

        return await self._write(write)

    async def quote_rows_for(self, season: str, week: int) -> list[QuoteRow]:
        def query(conn: sqlite3.Connection) -> list[QuoteRow]:
            rows = conn.execute(
                "SELECT * FROM quotes WHERE league_id=? AND season=? AND week=? AND vetoed_at IS NULL ORDER BY posted_at ASC, id ASC",
                (self._league_id, season, week)
            )
            return [
                QuoteRow(
                    discord_message_id=int(r["discord_message_id"]),
                    author_discord_id=int(r["author_discord_id"]) if r["author_discord_id"] is not None else None,
                    author_name=r["author_name"], text=r["text"], posted_at=r["posted_at"],
                )
                for r in rows
            ]

        return await self._run(query)

    async def veto_quote(self, discord_message_id: int) -> VetoedQuote | None:
        """Withdraw the quote stored for this Discord message. Returns what it was, or None when the message
        is not a stored quote (any other reaction in the server) or was already withdrawn."""
        now = utc_now()

        def write(conn: sqlite3.Connection) -> VetoedQuote | None:
            row = conn.execute(
                "SELECT season, week, author_name, text FROM quotes WHERE league_id=? AND discord_message_id=? AND vetoed_at IS NULL",
                (self._league_id, int(discord_message_id)),
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE quotes SET vetoed_at=? WHERE league_id=? AND discord_message_id=?",
                         (now, self._league_id, int(discord_message_id)))
            return VetoedQuote(season=row["season"], week=int(row["week"]), author_name=row["author_name"], text=row["text"])

        return await self._write(write)

    async def recent_quote_rows(self, season: str, limit: int = 15) -> list[tuple[int, QuoteRow]]:
        """(week, quote) for the season's most recent quotes that have not been withdrawn."""

        def query(conn: sqlite3.Connection) -> list[tuple[int, QuoteRow]]:
            rows = conn.execute(
                "SELECT * FROM quotes WHERE league_id=? AND season=? AND vetoed_at IS NULL ORDER BY week DESC, id DESC LIMIT ?",
                (self._league_id, season, int(limit)),
            ).fetchall()
            return [(int(r["week"]), QuoteRow(discord_message_id=int(r["discord_message_id"]),
                                              author_discord_id=r["author_discord_id"], author_name=r["author_name"],
                                              text=r["text"], posted_at=r["posted_at"])) for r in rows]

        return await self._run(query)

    async def quotes_for(self, season: str, week: int) -> list[QuoteFact]:
        return [row.to_fact() for row in await self.quote_rows_for(season, week)]

    # ----- injury snapshots -----

    async def save_injury_snapshot(
        self, season: str, week: int, edition: str, statuses: Mapping[str, str | None]
    ) -> None:
        """Replace the snapshot for (season, week, edition) with the given player_id -> status map."""
        now = utc_now()

        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "DELETE FROM injury_snapshots WHERE league_id=? AND season=? AND week=? AND edition=?",
                (self._league_id, season, week, edition)
            )
            conn.executemany(
                "INSERT INTO injury_snapshots (league_id, season, week, edition, player_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(self._league_id, season, week, edition, str(pid), status, now) for pid, status in statuses.items()],
            )

        await self._write(write)

    async def injury_snapshot(self, season: str, week: int, edition: str) -> dict[str, str | None] | None:
        def query(conn: sqlite3.Connection) -> dict[str, str | None] | None:
            rows = conn.execute(
                "SELECT player_id, status FROM injury_snapshots WHERE league_id=? AND season=? AND week=? AND edition=?",
                (self._league_id, season, week, edition),
            ).fetchall()
            return {r["player_id"]: r["status"] for r in rows} if rows else None

        return await self._run(query)

    def _latest_snapshot_key(self, conn: sqlite3.Connection, season: str, before: tuple[int, str] | None) -> tuple[int, str] | None:
        groups = conn.execute(
            "SELECT DISTINCT week, edition FROM injury_snapshots WHERE league_id=? AND season=?", (self._league_id, season)
        ).fetchall()
        candidates = [(int(g["week"]), g["edition"]) for g in groups]
        if before is not None:
            limit = (int(before[0]), _edition_index(before[1]))
            candidates = [c for c in candidates if (c[0], _edition_index(c[1])) < limit]
        if not candidates:
            return None
        return max(candidates, key=lambda c: (c[0], _edition_index(c[1])))

    async def last_injury_snapshot_edition(
        self, season: str, *, before: tuple[int, str] | None = None
    ) -> tuple[int, str] | None:
        """(week, edition) of the most recent snapshot, so a notebook can say what its changes are measured against."""
        return await self._run(lambda conn: self._latest_snapshot_key(conn, season, before))

    async def last_injury_snapshot(
        self, season: str, *, before: tuple[int, str] | None = None
    ) -> dict[str, str | None] | None:
        """The most recent snapshot for the season, ordered by week then edition (weekly, wed, ..., mon).
        `before=(week, edition)` restricts the search to snapshots strictly earlier than that edition."""

        def query(conn: sqlite3.Connection) -> dict[str, str | None] | None:
            key = self._latest_snapshot_key(conn, season, before)
            if key is None:
                return None
            week, edition = key
            rows = conn.execute(
                "SELECT player_id, status FROM injury_snapshots WHERE league_id=? AND season=? AND week=? AND edition=?",
                (self._league_id, season, week, edition),
            ).fetchall()
            return {r["player_id"]: r["status"] for r in rows}

        return await self._run(query)

    # ----- key/value -----

    async def get_kv(self, key: str, default: str | None = None) -> str | None:
        def query(conn: sqlite3.Connection) -> str | None:
            row = conn.execute("SELECT value FROM kv WHERE league_id=? AND key=?", (self._league_id, key)).fetchone()
            return row["value"] if row else default

        return await self._run(query)

    async def set_kv(self, key: str, value: str) -> None:
        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO kv (league_id, key, value) VALUES (?, ?, ?) ON CONFLICT(league_id, key) DO UPDATE SET value=excluded.value",
                (self._league_id, key, str(value)),
            )

        await self._write(write)

    async def count_kv_prefix(self, prefix: str) -> int:
        def query(conn: sqlite3.Connection) -> int:
            # substr, not LIKE: an underscore in a key would be a LIKE wildcard.
            row = conn.execute("SELECT COUNT(*) FROM kv WHERE league_id=? AND substr(key, 1, ?)=?",
                               (self._league_id, len(prefix), prefix)).fetchone()
            return int(row[0])

        return await self._run(query)

    async def delete_kv(self, key: str) -> None:
        await self._write(lambda conn: conn.execute("DELETE FROM kv WHERE league_id=? AND key=?", (self._league_id, key)))

    # Short aliases matching the contract wording ("get/set kv").
    get = get_kv
    set = set_kv


def _check_status(status: str) -> None:
    if status not in ISSUE_STATUSES:
        raise ValueError(f"unknown issue status {status!r}; expected one of {ISSUE_STATUSES}")
