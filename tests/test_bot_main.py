"""The bot's command handlers, driven with a stand-in for the Discord interaction.

No test here talks to Discord: the handlers are plain coroutines, and what they would
send is recorded by `FakeInteraction`.
"""

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from discord import app_commands

import pf_helper.bot.main as botmain
from pf_helper.answer import Answer, AnswerConfig, AnswerError
from pf_helper.answer.service import AnswerResources
from pf_helper.bot.config import BotConfig
from pf_helper.bot.main import BotResources, build_bot, run_ask, run_lookup, run_search
from pf_helper.config import Config
from pf_helper.models import EntryDetail, SearchHit
from pf_helper.store import db

HIT = SearchHit(
    id="s:heal", name="Heal", category="spell", excerpt="h", source_url="https://x/Heal"
)
DETAIL = EntryDetail(
    id="s:heal", name="Heal", category="spell", text="restores HP", source_url=HIT.source_url
)


class FakeRetriever:
    def __init__(self, hits=(HIT,), details=None, exc=None):
        self._hits = list(hits)
        self._details = {"Heal": DETAIL} if details is None else details
        self._exc = exc
        self.threads = []
        self.closed = 0

    def _called(self):
        self.threads.append(threading.get_ident())
        if self._exc is not None:
            raise self._exc

    def search(self, query, category, limit):
        self._called()
        return self._hits

    def get(self, name, category):
        self._called()
        return self._details.get(name)

    def close(self):
        self.closed += 1


class FakeCache:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class FakeInteraction:
    """Records what a handler sends; `sent` holds (kind, args, kwargs) in order."""

    def __init__(self, user_id=1, manage_guild=False):
        self.sent = []
        self.deferred = False
        self.user = SimpleNamespace(id=user_id)
        self.permissions = SimpleNamespace(manage_guild=manage_guild)
        self.command = SimpleNamespace(name="test")
        interaction = self

        class Response:
            def is_done(self):
                return interaction.deferred or any(k == "response" for k, _, _ in interaction.sent)

            async def defer(self, **kwargs):
                interaction.deferred = True

            async def send_message(self, *args, **kwargs):
                interaction.sent.append(("response", args, kwargs))

        class Followup:
            async def send(self, *args, **kwargs):
                interaction.sent.append(("followup", args, kwargs))

        self.response = Response()
        self.followup = Followup()

    @property
    def last(self):
        return self.sent[-1]


def _resources(retriever=None, cache=None):
    retriever = retriever or FakeRetriever()
    answering = AnswerResources(retriever, cache, engine_a=object(), engine_b=object())
    return BotResources(retriever=retriever, answering=answering)


def _answer_cfg(tmp_path, **overrides):
    return AnswerConfig(core=Config(data_dir=tmp_path), **overrides)


def _make_index(core):
    conn = db.connect(core.db_path)
    db.create_schema(conn)
    conn.close()


# --- shared resources (#29) ---


async def test_lookup_hit_sends_the_entry_and_queries_off_the_event_loop():
    resources = _resources()
    interaction = FakeInteraction()
    await run_lookup(interaction, resources, "Heal")
    kind, _, kwargs = interaction.last
    assert kind == "response" and kwargs["embed"].title == "Heal"
    assert not kwargs.get("ephemeral")
    assert resources.retriever.threads and threading.get_ident() not in resources.retriever.threads


async def test_lookup_miss_suggests_privately():
    resources = _resources(FakeRetriever(details={}))
    interaction = FakeInteraction()
    await run_lookup(interaction, resources, "Heel")
    _, _, kwargs = interaction.last
    assert kwargs["ephemeral"] is True and "Heel" in kwargs["embed"].title
    assert threading.get_ident() not in resources.retriever.threads


async def test_search_sends_hits_and_queries_off_the_event_loop():
    resources = _resources()
    interaction = FakeInteraction()
    await run_search(interaction, resources, "heal")
    kind, _, kwargs = interaction.last
    assert kind == "response" and "Heal" in kwargs["embed"].description
    assert threading.get_ident() not in resources.retriever.threads


@pytest.mark.parametrize("handler", [run_lookup, run_search])
async def test_no_index_is_reported_privately(handler):
    interaction = FakeInteraction()
    await handler(interaction, BotResources(retriever=None), "heal")
    _, args, kwargs = interaction.last
    assert "index" in args[0] and kwargs["ephemeral"] is True


async def test_ask_without_an_index_is_reported_privately(tmp_path):
    interaction = FakeInteraction()
    await run_ask(
        interaction, _answer_cfg(tmp_path), BotResources(retriever=None), asyncio.Semaphore(1), "q"
    )
    _, args, kwargs = interaction.last
    assert "index" in args[0] and kwargs["ephemeral"] is True


async def test_ask_reuses_the_shared_resources(tmp_path, monkeypatch):
    seen = []

    async def fake_ask(question, cfg, **kwargs):
        seen.append(kwargs)
        return Answer("Flank text", [("Flanking", "https://x")], "agent")

    monkeypatch.setattr(botmain, "ask", fake_ask)
    resources = _resources(cache=FakeCache())
    cfg = _answer_cfg(tmp_path)
    for _ in range(2):
        interaction = FakeInteraction()
        await run_ask(interaction, cfg, resources, asyncio.Semaphore(1), "How does flanking work?")
        assert interaction.deferred
        assert interaction.last[2]["embed"].description == "Flank text"

    for kwargs in seen:
        assert kwargs["retriever"] is resources.answering.retriever
        assert kwargs["cache"] is resources.answering.cache
        assert kwargs["engine_a"] is resources.answering.engine_a
        assert kwargs["engine_b"] is resources.answering.engine_b


def test_open_shares_one_retriever_and_close_releases_the_files(tmp_path):
    cfg = _answer_cfg(tmp_path)
    _make_index(cfg.core)
    resources = BotResources.open(cfg)
    try:
        assert resources.retriever is resources.answering.retriever
        assert resources.ask_error is None
    finally:
        resources.close()
    # Windows refuses to delete a file that still has a connection open.
    cfg.core.db_path.unlink()
    (tmp_path / "ask_cache.db").unlink()
    resources.close()  # closing twice is harmless


def test_open_without_an_index_opens_nothing(tmp_path):
    cfg = _answer_cfg(tmp_path)
    resources = BotResources.open(cfg)
    assert resources.retriever is None and resources.answering is None
    resources.close()
    assert not cfg.core.db_path.exists()  # must not create an empty index as a side effect


def test_open_keeps_lookup_working_when_ask_cannot_be_set_up(tmp_path, monkeypatch):
    def broken(cfg, retriever):
        raise AnswerError("error", "provider=claude-sdk needs the extra")

    opened = []
    real_build = botmain.build_retriever
    monkeypatch.setattr(
        botmain, "build_retriever", lambda c: opened.append(real_build(c)) or opened[-1]
    )
    monkeypatch.setattr(botmain, "open_resources", broken)
    cfg = _answer_cfg(tmp_path)
    _make_index(cfg.core)
    resources = BotResources.open(cfg)
    assert len(opened) == 1  # the index is opened in exactly one place
    try:
        assert resources.retriever is not None
        assert resources.answering is None and resources.ask_error is not None
    finally:
        resources.close()
    cfg.core.db_path.unlink()


def test_build_bot_registers_the_three_commands(tmp_path):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    assert {c.name for c in bot.tree.get_commands()} == {"lookup", "search", "ask"}


def test_main_closes_the_resources_when_the_bot_stops(tmp_path, monkeypatch):
    retriever, cache = FakeRetriever(), FakeCache()
    resources = _resources(retriever, cache)

    class StoppedBot:
        def run(self, token):
            raise KeyboardInterrupt

    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(botmain, "ensure_index", lambda core: None)
    monkeypatch.setattr(BotResources, "open", classmethod(lambda cls, cfg: resources))
    monkeypatch.setattr(botmain, "build_bot", lambda *args, **kwargs: StoppedBot())

    with pytest.raises(KeyboardInterrupt):
        botmain.main()

    assert retriever.closed == 1 and cache.closed == 1


# --- rate limits, fresh, and the concurrency cap (#30) ---


def _fake_ask(monkeypatch, calls):
    async def fake_ask(question, cfg, **kwargs):
        calls.append(kwargs)
        return Answer("Flank text", [("Flanking", "https://x")], "agent")

    monkeypatch.setattr(botmain, "ask", fake_ask)


async def test_fresh_is_refused_without_manage_server(tmp_path, monkeypatch):
    calls = []
    _fake_ask(monkeypatch, calls)
    interaction = FakeInteraction(manage_guild=False)
    await run_ask(
        interaction, _answer_cfg(tmp_path), _resources(), asyncio.Semaphore(1), "q", fresh=True
    )
    kind, args, kwargs = interaction.last
    assert calls == [] and not interaction.deferred  # no quota spent, nothing posted publicly
    assert kind == "response" and kwargs["ephemeral"] is True and "Manage Server" in args[0]


async def test_fresh_is_allowed_with_manage_server(tmp_path, monkeypatch):
    calls = []
    _fake_ask(monkeypatch, calls)
    interaction = FakeInteraction(manage_guild=True)
    await run_ask(
        interaction, _answer_cfg(tmp_path), _resources(), asyncio.Semaphore(1), "q", fresh=True
    )
    assert calls[0]["fresh"] is True
    assert interaction.last[2]["embed"].description == "Flank text"


@pytest.mark.parametrize("cap", [1, 2])
async def test_no_more_than_the_cap_are_answered_at_once(tmp_path, monkeypatch, cap):
    running = peak = 0

    async def slow_ask(question, cfg, **kwargs):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return Answer("ans", [("n", "u")], "agent")

    monkeypatch.setattr(botmain, "ask", slow_ask)
    limiter = asyncio.Semaphore(cap)
    cfg, resources = _answer_cfg(tmp_path), _resources()
    interactions = [FakeInteraction(user_id=i) for i in range(5)]
    await asyncio.gather(*(run_ask(i, cfg, resources, limiter, "q") for i in interactions))

    assert peak == cap
    # A queued user is deferred straight away and still gets the answer.
    assert all(i.deferred and i.last[2]["embed"].description == "ans" for i in interactions)


async def test_a_failed_ask_frees_its_slot(tmp_path, monkeypatch):
    async def failing_ask(question, cfg, **kwargs):
        raise AnswerError("quota", "unavailable")

    monkeypatch.setattr(botmain, "ask", failing_ask)
    limiter = asyncio.Semaphore(1)
    for _ in range(2):  # the second would wait forever if the first kept the slot
        await asyncio.wait_for(
            run_ask(FakeInteraction(), _answer_cfg(tmp_path), _resources(), limiter, "q"), 5
        )


def _ask_checks(tmp_path, **limits):
    bot = build_bot(BotConfig(token="t", **limits), _answer_cfg(tmp_path), _resources())
    return bot.tree.get_command("ask").checks


async def _use(checks, user_id, at):
    interaction = SimpleNamespace(user=SimpleNamespace(id=user_id), created_at=at)
    for check in checks:
        await check(interaction)


async def test_ask_is_limited_per_user_per_minute(tmp_path):
    checks = _ask_checks(tmp_path, ask_per_minute=3, ask_per_hour=0)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    for _ in range(3):
        await _use(checks, 1, now)
    with pytest.raises(app_commands.CommandOnCooldown) as exc:
        await _use(checks, 1, now)
    assert 0 < exc.value.retry_after <= 60
    await _use(checks, 2, now)  # someone else is not held back
    await _use(checks, 1, now + timedelta(seconds=61))  # and the window passes


async def test_ask_is_limited_per_user_per_hour(tmp_path):
    checks = _ask_checks(tmp_path, ask_per_minute=0, ask_per_hour=20)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(20):
        await _use(checks, 1, now + timedelta(minutes=i))
    with pytest.raises(app_commands.CommandOnCooldown) as exc:
        await _use(checks, 1, now + timedelta(minutes=21))
    assert exc.value.retry_after > 60


def test_default_limits_are_on_and_zero_switches_one_off(tmp_path):
    assert len(_ask_checks(tmp_path)) == 2
    assert len(_ask_checks(tmp_path, ask_per_minute=0, ask_per_hour=0)) == 0
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    assert bot.tree.get_command("lookup").checks == []  # local commands stay unlimited


@pytest.mark.parametrize(
    ("retry_after", "expected"), [(12.2, "13 seconds"), (0.4, "1 second"), (1500, "25 minutes")]
)
async def test_cooldown_is_explained_privately(retry_after, expected):
    interaction = FakeInteraction()
    error = app_commands.CommandOnCooldown(app_commands.Cooldown(3, 60), retry_after)
    await botmain.on_tree_error(interaction, error)
    kind, args, kwargs = interaction.last
    assert kind == "response" and kwargs["ephemeral"] is True
    assert expected in args[0]


def test_main_sizes_the_cap_once_and_logs_how(tmp_path, monkeypatch, caplog):
    built = {}

    class StoppedBot:
        def run(self, token):
            pass

    def fake_build(bot_cfg, answer_cfg, resources, ask_concurrency):
        built["cap"] = ask_concurrency
        return StoppedBot()

    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PF_HELPER_ASK_CONCURRENCY", "5")
    monkeypatch.setattr(botmain, "ensure_index", lambda core: None)
    monkeypatch.setattr(BotResources, "open", classmethod(lambda cls, cfg: _resources()))
    monkeypatch.setattr(botmain, "build_bot", fake_build)

    with caplog.at_level("INFO", logger=botmain.__name__):
        botmain.main()

    assert built["cap"] == 5
    assert "at most 5" in caplog.text and "PF_HELPER_ASK_CONCURRENCY" in caplog.text
