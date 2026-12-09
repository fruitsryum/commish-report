"""Reads members' replies in an issue thread so the writer can quote them verbatim."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

import discord

from commish.stats.models import QuoteFact

MAX_QUOTE_CHARS = 280
OPT_OUT_EMOJI = "\U0001F6AB"  # any member reacts to a message to keep it out of the newsletter
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class ThreadMessage:
    """One quotable reply. The Discord id stays out of QuoteFact (the model must never see an id it could
    print as a number) but is stored, so a \U0001F6AB reaction on that message can withdraw the quote later."""

    discord_message_id: int
    author_discord_id: int | None
    author_name: str
    text: str
    posted_at: str

    def to_fact(self) -> QuoteFact:
        return QuoteFact(author_roster_id=None, author_name=self.author_name, text=self.text, posted_at=self.posted_at)


async def _vetoed(message) -> bool:
    """True when any human in the league reacted with the veto emoji: the author who regrets it, or the person
    it was about. A friend league does not need a permissions model for this. Bot reactions never count."""
    for reaction in getattr(message, "reactions", None) or []:
        if str(getattr(reaction, "emoji", "")) != OPT_OUT_EMOJI:
            continue
        async for user in reaction.users():
            if not getattr(user, "bot", False):
                return True
    return False


async def read_thread_quotes(client: discord.Client, thread_id: int, *, since: datetime | None, cap: int = 40) -> list[ThreadMessage]:
    """Human, non-command messages after `since`, whitespace-collapsed, verbatim otherwise.
    Messages longer than MAX_QUOTE_CHARS are skipped rather than truncated, because quotes must be exact."""
    thread = await client.fetch_channel(thread_id)
    quotes: list[ThreadMessage] = []
    async for message in thread.history(limit=200, after=since, oldest_first=True):
        if getattr(message.author, "bot", False):
            continue
        if await _vetoed(message):
            continue
        text = _WHITESPACE.sub(" ", (message.content or "")).strip()
        if not text or text.startswith("/") or len(text) > MAX_QUOTE_CHARS:
            continue
        quotes.append(ThreadMessage(discord_message_id=int(message.id),
                                    author_discord_id=getattr(message.author, "id", None),
                                    author_name=message.author.display_name, text=text,
                                    posted_at=message.created_at.isoformat()))
    return quotes[-cap:]
