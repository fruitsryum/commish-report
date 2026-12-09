"""Issue lifecycle: generating -> posting -> posted | failed. One row per (season, week, edition)."""

from __future__ import annotations

import json

from commish.store.db import Database, IssueRow


class IssueState:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def existing(self, season: str, week: int, edition: str) -> IssueRow | None:
        return await self._db.get_issue(season, week, edition)

    async def begin(self, season: str, week: int, edition: str, force: bool = False) -> bool:
        """Atomically claim the right to publish. False when the issue is posted, or when another
        publisher holds a live lease on it."""
        return await self._db.claim_issue(season, week, edition, force=force)

    async def release(self, season: str, week: int, edition: str) -> None:
        """Drop the lease so a later run can resume a half-posted issue."""
        await self._db.release_claim(season, week, edition)

    async def mark_posting(self, season: str, week: int, edition: str, *, tone_json: str, markdown: str,
                           storylines_json: str, headline: str | None = None) -> None:
        await self._db.save_issue(season, week, edition, markdown=markdown, storylines=json.loads(storylines_json),
                                  headline=headline, tone_json=json.loads(tone_json), status="posting")

    async def record_message(self, season: str, week: int, edition: str, message_id: int) -> list[int]:
        return await self._db.record_message_id(season, week, edition, message_id)

    async def mark_posted(self, season: str, week: int, edition: str, *, thread_id: int | None,
                          poll_message_id: int | None) -> None:
        if thread_id is not None:
            await self._db.record_thread_id(season, week, edition, thread_id)
        if poll_message_id is not None:
            await self._db.record_poll_message_id(season, week, edition, poll_message_id)
        await self._db.upsert_issue_status(season, week, edition, "posted")

    async def mark_interrupted(self, season: str, week: int, edition: str, error: str) -> None:
        """Some messages went out before the failure: keep status 'posting' so the next run resumes."""
        await self._db.set_kv(f"last_error:{season}:{week}:{edition}", error[:2000])

    async def mark_failed(self, season: str, week: int, edition: str, error: str) -> None:
        await self._db.upsert_issue_status(season, week, edition, "failed")
        await self._db.set_kv(f"last_error:{season}:{week}:{edition}", error[:2000])
