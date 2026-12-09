"""Posting an issue to Discord over HTTP: headline embed, a thread with the chunks and the Markdown file,
then the tone poll. Every send reports its message id so a crash can resume from the next chunk."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord

log = logging.getLogger(__name__)

OnMessageId = Callable[[int], Awaitable[None]]
POLL_DURATION = timedelta(days=6, hours=12)
WITHDRAWN_CHUNK = "-# (removed in a correction)"
DEFAULT_CORRECTION_NOTE = "Corrected after a Sleeper stat update."
QUOTE_THREAD_REMINDER = (
    "-# Replies in this thread may be quoted in next week's issue, word for word and with your name. "
    "React \U0001F6AB to any message here and it will not be used \u2014 and if one already made it into an "
    "issue, react \U0001F6AB to it and the issue is corrected."
)

QUOTE_POLICY_NOTICE = (
    "Heads up: replies in these issue threads may be quoted in the newsletter, word for word and with "
    "your name on them. Anyone can keep a message out by reacting to it with \U0001F6AB. Nothing else from this "
    "server is read."
)


@dataclass
class PostResult:
    message_ids: list[int] = field(default_factory=list)
    thread_id: int | None = None
    poll_message_id: int | None = None


def _embed(data: dict[str, str]) -> discord.Embed:
    return discord.Embed(title=data.get("title", "")[:256], description=data.get("description", "")[:4096])


def _stamp(timezone: str) -> str:
    """A correction stamp in the league's own time, like "(corrected Sat 7 Sep, 2:10 pm)"."""
    try:
        now = datetime.now(ZoneInfo(timezone))
        suffix = ""
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("unknown timezone %r for the correction stamp; using UTC", timezone)
        now = datetime.now(UTC)
        suffix = " UTC"
    hour = now.strftime("%I").lstrip("0") or "12"
    return f"(corrected {now:%a} {now.day} {now:%b}, {hour}:{now:%M} {now:%p}{suffix})".replace("AM", "am").replace("PM", "pm")


def _poll(question: str, answers: list[str]) -> discord.Poll:
    poll = discord.Poll(question=question, duration=POLL_DURATION, multiple=True)
    for answer in answers:
        poll.add_answer(text=answer)
    return poll


class DiscordPoster:
    def __init__(self, client: discord.Client, channel_id: int) -> None:
        self._client = client
        self._channel_id = channel_id

    async def post_weekly(
        self,
        *,
        week: int,
        embed: dict[str, str],
        chunks: list[str],
        markdown: str,
        poll_question: str | None,
        poll_answers: list[str],
        on_message_id: OnMessageId,
        existing_message_ids: list[int] | None = None,
        thread_id: int | None = None,
        edit_in_place: bool = False,
        on_thread_id: OnMessageId | None = None,
        timezone: str = "UTC",
        correction_note: str | None = None,
    ) -> PostResult:
        channel = await self._client.fetch_channel(self._channel_id)
        existing = list(existing_message_ids or [])
        result = PostResult(message_ids=list(existing), thread_id=thread_id)

        if edit_in_place and existing:
            await self._edit_in_place(channel, existing, thread_id, week, embed, chunks, markdown, on_message_id,
                                      result, timezone, correction_note)
            return result

        if not existing:
            head = await channel.send(embed=_embed(embed))
            await on_message_id(head.id)
            result.message_ids.append(head.id)
            thread = await head.create_thread(name=f"Week {week} Commissioner Report")
            result.thread_id = thread.id
            if on_thread_id is not None:
                await on_thread_id(thread.id)
        else:
            thread = await self._client.fetch_channel(thread_id) if thread_id else channel
            result.thread_id = thread_id

        already = max(len(existing) - 1, 0)  # ids after the embed are chunks already posted
        for index, chunk in enumerate(chunks):
            if index < already:
                continue
            message = await thread.send(content=chunk)
            await on_message_id(message.id)
            result.message_ids.append(message.id)
        if poll_question is not None:  # a numbers-only issue has no voice to vote on
            poll_message = await channel.send(poll=_poll(poll_question, poll_answers))
            result.poll_message_id = poll_message.id
        return result

    async def _edit_in_place(self, channel, existing: list[int], thread_id: int | None, week: int, embed: dict[str, str],
                             chunks: list[str], markdown: str, on_message_id: OnMessageId, result: PostResult,
                             timezone: str, correction_note: str | None) -> None:
        thread = await self._client.fetch_channel(thread_id) if thread_id else channel
        stamp = _stamp(timezone)
        head = await channel.fetch_message(existing[0])
        await head.edit(embed=_embed(embed))
        chunk_ids = existing[1:]
        for index, chunk in enumerate(chunks):
            content = f"(corrected {stamp})\n{chunk}" if index == 0 else chunk
            if index < len(chunk_ids):
                message = await thread.fetch_message(chunk_ids[index])
                await message.edit(content=content)
            else:
                message = await thread.send(content=content)
                await on_message_id(message.id)
                result.message_ids.append(message.id)
        # A correction can make the issue shorter, and the usual reason is that a quote was withdrawn.
        # A chunk the new issue no longer needs must not keep the old words sitting in the thread.
        for stale in chunk_ids[len(chunks):]:
            message = await thread.fetch_message(stale)
            await message.edit(content=WITHDRAWN_CHUNK)
        result.message_ids = result.message_ids[: 1 + len(chunks)]
        # The note is commentary, not part of the issue. Keeping it out of message_ids is what lets that
        # list stay "the embed, then one id per chunk", which both this edit and a crash resume rely on.
        text = f"Corrected: {correction_note}" if correction_note else DEFAULT_CORRECTION_NOTE
        await thread.send(content=text)

    async def announce_quote_policy(self, *, already_announced: bool) -> bool:
        """Tell the channel, once, that thread replies may be quoted. Returns True once it has been said."""
        if already_announced:
            return True
        channel = await self._client.fetch_channel(self._channel_id)
        await channel.send(content=QUOTE_POLICY_NOTICE)
        return True

    async def post_notebook(self, *, title: str, chunks: list[str], on_message_id: OnMessageId,
                            existing_message_ids: list[int] | None = None, edit_in_place: bool = False,
                            timezone: str = "UTC", correction_note: str | None = None) -> PostResult:
        channel = await self._client.fetch_channel(self._channel_id)
        existing = list(existing_message_ids or [])
        if edit_in_place and existing:
            return await self._edit_notebook_in_place(channel, existing, title, chunks, on_message_id, timezone,
                                                      correction_note)
        result = PostResult()
        for index, chunk in enumerate(chunks):
            content = f"## {title}\n{chunk}" if index == 0 else chunk
            message = await channel.send(content=content)
            await on_message_id(message.id)
            result.message_ids.append(message.id)
        return result

    async def _edit_notebook_in_place(self, channel, existing: list[int], title: str, chunks: list[str],
                                      on_message_id: OnMessageId, timezone: str,
                                      correction_note: str | None) -> PostResult:
        """A notebook is plain channel messages rather than a thread, but a quote in one has to be withdrawable
        all the same: edit each message, blank the ones a shorter notebook no longer needs, and say why."""
        stamp = _stamp(timezone)
        result = PostResult(message_ids=[])
        for index, chunk in enumerate(chunks):
            content = f"(corrected {stamp})\n## {title}\n{chunk}" if index == 0 else chunk
            if index < len(existing):
                message = await channel.fetch_message(existing[index])
                await message.edit(content=content)
                result.message_ids.append(existing[index])
            else:
                message = await channel.send(content=content)
                await on_message_id(message.id)
                result.message_ids.append(message.id)
        for stale in existing[len(chunks):]:
            message = await channel.fetch_message(stale)
            await message.edit(content=WITHDRAWN_CHUNK)
        text = f"Corrected: {correction_note}" if correction_note else DEFAULT_CORRECTION_NOTE
        await channel.send(content=text)
        return result

    async def tally_poll(self, poll_message_id: int) -> dict[str, int]:
        channel = await self._client.fetch_channel(self._channel_id)
        message = await channel.fetch_message(poll_message_id)
        poll = message.poll
        if poll is None:
            return {}
        try:
            if not poll.is_finalised():
                poll = await poll.end() or poll
        except (AttributeError, discord.HTTPException) as exc:
            log.warning("could not end poll %s, using live counts: %s", poll_message_id, exc)
        return {answer.text: int(answer.vote_count or 0) for answer in poll.answers}
