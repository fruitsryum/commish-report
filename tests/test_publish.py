"""Seams: commish.publish.discord_post.DiscordPoster and commish.discord_input.thread_reader.read_thread_quotes,
driven with fake discord.py objects (no network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from commish.discord_input.thread_reader import read_thread_quotes
from commish.publish.discord_post import DiscordPoster


class FakeMessage:
    _next_id = 1000

    def __init__(self, channel, content=None, embed=None, file=None, poll=None):
        FakeMessage._next_id += 1
        self.id = FakeMessage._next_id
        self.channel = channel
        self.content = content
        self.embed = embed
        self.file = file
        self.poll = poll
        self.edits: list[str] = []
        self.thread = None

    async def create_thread(self, name: str, **kwargs):
        self.thread = FakeThread(name, parent=self.channel)
        self.thread.fail_after = self.channel.thread_fail_after
        self.channel.threads.append(self.thread)
        if self.channel.client is not None:
            self.channel.client.register(self.thread)
        return self.thread

    async def edit(self, content=None, **kwargs):
        self.edits.append(content)
        self.content = content
        return self


class FakeAnswer:
    def __init__(self, text: str, count: int = 0):
        self.text, self.vote_count = text, count


class FakePoll:
    """Stands in for discord.Poll after sending: counts can be set by tests, end() finalises."""

    def __init__(self, question: str, answers: list[str]):
        self.question = question
        self.answers = [FakeAnswer(a) for a in answers]
        self.ended = False

    def is_finalised(self):
        return self.ended

    async def end(self):
        self.ended = True
        return self


class FakeChannel:
    def __init__(self, channel_id: int = 555):
        self.id = channel_id
        self.sent: list[FakeMessage] = []
        self.threads: list[FakeThread] = []
        self.fail_after: int | None = None
        self.thread_fail_after: int | None = None
        self.client = None

    async def send(self, content=None, *, embed=None, file=None, poll=None, **kwargs):
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise RuntimeError("simulated crash")
        if poll is not None and not isinstance(poll, FakePoll):
            poll = FakePoll(str(poll.question), [a.text for a in poll.answers])
        message = FakeMessage(self, content=content, embed=embed, file=file, poll=poll)
        self.sent.append(message)
        return message

    async def fetch_message(self, message_id: int):
        for message in self.sent:
            if message.id == message_id:
                return message
        raise LookupError(message_id)


class FakeThread(FakeChannel):
    def __init__(self, name: str, parent: FakeChannel):
        super().__init__(channel_id=parent.id + 1)
        self.name = name
        self.parent = parent
        self.history_messages: list[SimpleNamespace] = []

    async def history(self, *, limit=200, after=None, oldest_first=True):
        for message in self.history_messages:
            if after is None or message.created_at > after:
                yield message


class FakeClient:
    def __init__(self, channel: FakeChannel):
        self._channels = {channel.id: channel}
        channel.client = self
        for thread in channel.threads:
            self._channels[thread.id] = thread

    def register(self, channel):
        self._channels[channel.id] = channel

    async def fetch_channel(self, channel_id: int):
        return self._channels[channel_id]

    async def fetch_user(self, user_id: int):
        self.users = getattr(self, "users", {})
        return self.users.setdefault(user_id, FakeChannel(user_id))  # a DM target behaves like a channel: send() records


@pytest.fixture
def channel():
    return FakeChannel()


@pytest.fixture
def client(channel):
    return FakeClient(channel)


def recorder():
    ids: list[int] = []

    async def on_message_id(message_id: int) -> None:
        ids.append(message_id)

    return ids, on_message_id


async def test_weekly_post_order_thread_file_and_poll(client, channel):
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    result = await poster.post_weekly(week=3, embed={"title": "Headline", "description": "Lede"},
                                      chunks=["chunk one", "chunk two", "chunk three"], markdown="# full issue",
                                      poll_question="Tone?", poll_answers=["Broadcast", "Hype"], on_message_id=on_message_id)

    assert channel.sent[0].embed is not None and channel.sent[0].embed.title == "Headline"
    thread = channel.threads[0]
    assert thread.name == "Week 3 Commissioner Report"
    assert [m.content for m in thread.sent[:3]] == ["chunk one", "chunk two", "chunk three"]
    assert not any(m.file for m in thread.sent), "the thread is the body; no file is attached"
    assert channel.sent[1].poll is not None and channel.sent[1].poll.question == "Tone?"
    assert result.thread_id == thread.id and result.poll_message_id == channel.sent[1].id
    assert ids == result.message_ids and ids[0] == channel.sent[0].id and ids[1:4] == [m.id for m in thread.sent[:3]]
    assert len(ids) == 4


async def test_resume_skips_chunks_that_were_already_posted(client, channel):
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two"], markdown="md",
                                     poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id)
    thread = channel.threads[0]
    client.register(thread)
    posted_before = len(thread.sent)

    # A crash happened after chunk 2 last time: resume with the ids recorded so far and a third chunk.
    result = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two", "three"],
                                      markdown="md", poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id,
                                      existing_message_ids=first.message_ids[:3], thread_id=thread.id)

    assert [m.content for m in thread.sent[posted_before:] if m.content] == ["three"]
    assert len(channel.sent) == 3  # embed, first poll, second poll (no second embed)
    assert result.message_ids[:3] == first.message_ids[:3]


async def test_force_republish_edits_messages_in_place(client, channel):
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two"], markdown="md",
                                     poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id)
    thread = channel.threads[0]
    client.register(thread)

    await poster.post_weekly(week=3, embed={"title": "H2", "description": "L2"}, chunks=["one fixed", "two fixed", "extra"],
                             markdown="md2", poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id,
                             existing_message_ids=first.message_ids, thread_id=thread.id, edit_in_place=True)

    assert thread.sent[0].edits and thread.sent[0].content.startswith("(corrected ") and "one fixed" in thread.sent[0].content
    assert thread.sent[1].content == "two fixed"
    assert [m.content for m in thread.sent if m.content == "extra"] == ["extra"]
    assert len([m for m in channel.sent if m.poll is not None]) == 1  # no second poll on a correction


async def test_notebook_post_is_a_single_titled_message_run(client, channel):
    ids, on_message_id = recorder()
    result = await DiscordPoster(client, channel.id).post_notebook(title="Friday Injury Report, Week 3", chunks=["a", "b"],
                                                                    on_message_id=on_message_id)
    assert channel.sent[0].content.startswith("## Friday Injury Report, Week 3") and channel.sent[1].content == "b"
    assert result.message_ids == ids == [m.id for m in channel.sent]


async def test_tally_poll_ends_an_open_poll_and_returns_counts(client, channel):
    poll = FakePoll("Tone?", ["Broadcast", "Roast"])
    poll.answers[0].vote_count, poll.answers[1].vote_count = 3, 2
    message = await channel.send("poll", poll=poll)
    counts = await DiscordPoster(client, channel.id).tally_poll(message.id)
    assert counts == {"Broadcast": 3, "Roast": 2} and message.poll.ended


async def test_thread_reader_keeps_only_real_member_messages(client, channel):
    thread = FakeThread("Week 3 Commissioner Report", parent=channel)
    client.register(thread)
    now = datetime.now(UTC)

    def msg(content, *, bot=False, minutes_ago=10, name="Jason"):
        return SimpleNamespace(id=abs(hash((content, name))) % 1000000, content=content,
                               author=SimpleNamespace(bot=bot, display_name=name, id=abs(hash(name)) % 10000),
                               created_at=now - timedelta(minutes=minutes_ago))

    thread.history_messages = [
        msg("we are not scared of anyone", minutes_ago=30),
        msg("I am the bot", bot=True),
        msg("/tone set roast"),
        msg("   "),
        msg("old news", minutes_ago=600),
        msg("x" * 300),
        msg("Norman   is   done", name="Dana", minutes_ago=5),
    ]
    quotes = await read_thread_quotes(client, thread.id, since=now - timedelta(hours=2))

    assert [(q.author_name, q.text) for q in quotes] == [("Jason", "we are not scared of anyone"), ("Dana", "Norman is done")]
    assert quotes[1].posted_at == (now - timedelta(minutes=5)).isoformat()
    assert quotes[1].author_discord_id == abs(hash("Dana")) % 10000


# --- Q8 corrections in league time with a thread note; Q3 quote notice; resume attachment dedup ---

async def test_correction_is_stamped_in_league_time_and_announced_once_in_the_thread(client, channel):
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two"], markdown="md",
                                     poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id)
    thread = channel.threads[0]
    client.register(thread)

    await poster.post_weekly(week=3, embed={"title": "H2", "description": "L2"}, chunks=["one fixed", "two fixed"], markdown="md2",
                             poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id,
                             existing_message_ids=first.message_ids, thread_id=thread.id, edit_in_place=True,
                             timezone="America/New_York", correction_note="Stat correction on the RB1 line.")

    stamp_line = thread.sent[0].content.splitlines()[0]
    assert stamp_line.startswith("(corrected ") and "UTC" not in stamp_line
    notes = [m.content for m in thread.sent if m.content and m.content.startswith("Corrected: ")]
    assert notes == ["Corrected: Stat correction on the RB1 line."]


async def test_a_default_note_is_used_and_normal_posts_never_carry_one(client, channel):
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_weekly(week=4, embed={"title": "H", "description": "L"}, chunks=["one"], markdown="md",
                                     poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id)
    thread = channel.threads[0]
    client.register(thread)
    assert not any((m.content or "").startswith("Corrected") for m in thread.sent)

    await poster.post_weekly(week=4, embed={"title": "H", "description": "L"}, chunks=["one fixed"], markdown="md2",
                             poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id,
                             existing_message_ids=first.message_ids, thread_id=thread.id, edit_in_place=True)
    notes = [m.content for m in thread.sent if (m.content or "").startswith("Corrected")]
    assert notes == ["Corrected after a Sleeper stat update."]


async def test_an_unknown_timezone_falls_back_to_utc_without_failing(client, channel):
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_weekly(week=5, embed={"title": "H", "description": "L"}, chunks=["one"], markdown="md",
                                     poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id)
    thread = channel.threads[0]
    client.register(thread)
    await poster.post_weekly(week=5, embed={"title": "H", "description": "L"}, chunks=["one fixed"], markdown="md2",
                             poll_question="Tone?", poll_answers=["A", "B"], on_message_id=on_message_id,
                             existing_message_ids=first.message_ids, thread_id=thread.id, edit_in_place=True,
                             timezone="Mars/Olympus_Mons")
    assert "UTC" in thread.sent[0].content.splitlines()[0]


async def test_the_quote_policy_is_announced_exactly_once(client, channel):
    poster = DiscordPoster(client, channel.id)
    assert await poster.announce_quote_policy(already_announced=False) is True
    assert await poster.announce_quote_policy(already_announced=True) is True
    notices = [m.content for m in channel.sent if m.content and m.content.startswith("Heads up:")]
    assert notices == ["Heads up: replies in these issue threads may be quoted in the newsletter, word for word and with your name on them. Anyone can keep a message out by reacting to it with \U0001F6AB. Nothing else from this server is read."]


async def test_anyone_in_the_league_keeps_a_message_out_of_the_newsletter_by_reacting_to_it(client, channel):
    """Quotes are on by default; one \U0001F6AB reaction from any member, not only the author, excludes that message.
    The bot's own reactions never count."""
    thread = FakeThread("Week 3 Commissioner Report", parent=channel)
    client.register(thread)
    now = datetime.now(UTC)

    def msg(content, author, reactors=(), message_id=0):
        author_obj = SimpleNamespace(bot=False, display_name=author, id=hash(author) % 10000)
        users = [SimpleNamespace(id=hash(r) % 10000, bot=(r == "bot")) for r in reactors]
        reactions = [SimpleNamespace(emoji="\U0001F6AB", users=lambda: _aiter(users))] if reactors else []
        return SimpleNamespace(id=message_id or (hash(content) % 100000), content=content, author=author_obj,
                               created_at=now - timedelta(minutes=5), reactions=reactions)

    thread.history_messages = [
        msg("quote me", "Jason"),
        msg("do not quote me", "Jason", reactors=("Jason",)),
        msg("Dana said it, Jason vetoed it", "Dana", reactors=("Jason",)),
        msg("only the bot reacted", "Dana", reactors=("bot",)),
    ]
    quotes = await read_thread_quotes(client, thread.id, since=None)
    assert [q.text for q in quotes] == ["quote me", "only the bot reacted"]
    # The Discord message id travels with the quote, so a \U0001F6AB reaction later can find and withdraw it.
    assert [q.discord_message_id for q in quotes] == [thread.history_messages[0].id, thread.history_messages[3].id]
    assert quotes[0].to_fact().text == "quote me" and not hasattr(quotes[0].to_fact(), "discord_message_id")


async def _aiter(items):
    for item in items:
        yield item


async def test_the_issue_thread_ends_with_the_line_that_tells_people_what_can_be_quoted(client, channel):
    """You cannot veto what you do not know is a candidate: every issue thread says so in its own last message."""
    from commish.publish.discord_post import QUOTE_THREAD_REMINDER

    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    result = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"},
                                      chunks=["one", "two", QUOTE_THREAD_REMINDER], markdown="# full issue",
                                      poll_question="Tone?", poll_answers=["Broadcast"], on_message_id=on_message_id)
    thread = channel.threads[0]
    assert thread.sent[-1].content == QUOTE_THREAD_REMINDER
    assert "\U0001F6AB" in QUOTE_THREAD_REMINDER and "quoted" in QUOTE_THREAD_REMINDER
    assert result.message_ids[-1] == thread.sent[-1].id, "recorded like any chunk, so a crash resumes past it"


async def test_a_shorter_correction_does_not_leave_the_old_text_hanging_in_the_thread(client, channel):
    """A withdrawn quote makes the issue shorter. The chunk that is no longer needed used to keep its original
    words, so the quote someone had just vetoed stayed on the page."""
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"},
                                     chunks=["one", "two", "three with Jason's quote"], markdown="md",
                                     poll_question="Tone?", poll_answers=["A"], on_message_id=on_message_id)
    thread = channel.threads[0]
    client.register(thread)
    assert len(first.message_ids) == 4  # embed + three chunks

    second = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two"],
                                      markdown="md2", poll_question="Tone?", poll_answers=["A"],
                                      on_message_id=on_message_id, existing_message_ids=first.message_ids,
                                      thread_id=thread.id, edit_in_place=True, correction_note="A quote was withdrawn.")

    bodies = [m.content or "" for m in thread.sent]
    assert not any("Jason's quote" in b for b in bodies), "the withdrawn words must not survive the correction"
    assert second.message_ids == first.message_ids[:3], "the issue is now the embed and two chunks"
    assert any((m.content or "").startswith("Corrected: ") for m in thread.sent)


async def test_a_correction_note_is_not_counted_as_a_chunk_when_resuming(client, channel):
    """message_ids drives both the in-place edit and the crash resume. Counting notes as chunks made a resume
    skip a chunk it had never posted."""
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two"],
                                     markdown="md", poll_question="Tone?", poll_answers=["A"], on_message_id=on_message_id)
    thread = channel.threads[0]
    client.register(thread)
    corrected = await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two"],
                                         markdown="md", poll_question="Tone?", poll_answers=["A"],
                                         on_message_id=on_message_id, existing_message_ids=first.message_ids,
                                         thread_id=thread.id, edit_in_place=True, correction_note="note")
    assert len(corrected.message_ids) == 3, "embed plus two chunks; the note is commentary, not part of the issue"

    posted_before = len(thread.sent)
    await poster.post_weekly(week=3, embed={"title": "H", "description": "L"}, chunks=["one", "two", "three"],
                             markdown="md", poll_question="Tone?", poll_answers=["A"], on_message_id=on_message_id,
                             existing_message_ids=corrected.message_ids, thread_id=thread.id)
    assert [m.content for m in thread.sent[posted_before:]] == ["three"], "only the missing chunk is posted"


async def test_a_notebook_can_be_corrected_in_place_like_the_weekly(client, channel):
    """A quote can be printed in a notebook too, and a veto has to be able to take it back out."""
    ids, on_message_id = recorder()
    poster = DiscordPoster(client, channel.id)
    first = await poster.post_notebook(title="Friday Notebook, Week 2", chunks=["one with a quote", "two"],
                                       on_message_id=on_message_id)
    assert [m.content for m in channel.sent] == ["## Friday Notebook, Week 2\none with a quote", "two"]

    second = await poster.post_notebook(title="Friday Notebook, Week 2", chunks=["one rewritten"],
                                        on_message_id=on_message_id, existing_message_ids=first.message_ids,
                                        edit_in_place=True, timezone="America/New_York",
                                        correction_note="A quote was withdrawn.")
    bodies = [m.content or "" for m in channel.sent]
    assert not any("one with a quote" in b for b in bodies)
    assert bodies[0].startswith("(corrected ") and "one rewritten" in bodies[0]
    assert second.message_ids == first.message_ids[:1]
    assert any(b.startswith("Corrected: A quote was withdrawn.") for b in bodies)
    assert len(channel.threads) == 0, "a notebook lives in the channel, not a thread"
