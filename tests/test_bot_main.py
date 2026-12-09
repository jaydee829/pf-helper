"""The bot's command handlers, driven with a stand-in for the Discord interaction.

No test here talks to Discord: the handlers are plain coroutines, and what they would
send is recorded by `FakeInteraction`.
"""

import asyncio
import os
import sqlite3
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

import pf_helper.bot.main as botmain
from pf_helper.answer import Answer, AnswerConfig, AnswerError
from pf_helper.answer.service import AnswerResources
from pf_helper.attribution import COMMUNITY_USE_NOTICE, CONTACT_URL, NOTICE_URL
from pf_helper.bot.autocomplete import FilterValues, NameIndex
from pf_helper.bot.config import BotConfig
from pf_helper.bot.main import (
    BotResources,
    build_bot,
    run_about,
    run_ask,
    run_browse,
    run_lookup,
    run_search,
)
from pf_helper.config import Config
from pf_helper.ingest.build import IngestError, build_index
from pf_helper.ingest.sources import FoundrySource
from pf_helper.models import (
    NO_FILTERS,
    EntryDetail,
    EntryList,
    EntrySummary,
    Filters,
    SearchHit,
    SearchResults,
)

FIXTURE_PACKS = Path(__file__).parent / "fixtures" / "foundry"

HIT = SearchHit(
    id="s:heal", name="Heal", category="spell", excerpt="h", source_url="https://x/Heal"
)
DETAIL = EntryDetail(
    id="s:heal", name="Heal", category="spell", text="restores HP", source_url=HIT.source_url
)


class FakeRetriever:
    def __init__(self, hits=(HIT,), details=None, exc=None, total=None, entries=(), corrected=None):
        self._corrected = corrected
        self._hits = list(hits)
        self._details = {"Heal": DETAIL} if details is None else details
        self._exc = exc
        self._total = total
        self._entries = list(entries)
        self.threads = []
        self.closed = 0
        # What each `search_page` and `list_entries` call was given.
        self.asked = []

    def _called(self):
        self.threads.append(threading.get_ident())
        if self._exc is not None:
            raise self._exc

    def search(self, query, category, limit):
        self._called()
        return self._hits

    def search_page(self, query, category, limit, *, offset=0, filters=NO_FILTERS):
        self._called()
        self.asked.append(
            {"query": query, "category": category, "limit": limit, "filters": filters}
        )
        total = len(self._hits) if self._total is None else self._total
        return SearchResults(
            result=self._hits[:limit], total=total, offset=offset, corrected_query=self._corrected
        )

    def list_entries(self, category, limit, *, offset=0, filters=NO_FILTERS):
        self._called()
        self.asked.append(
            {"category": category, "limit": limit, "offset": offset, "filters": filters}
        )
        page = self._entries[offset : offset + limit]
        return EntryList(result=page, total=len(self._entries), offset=offset)

    def get(self, name, category):
        self._called()
        return self._details.get(name)

    def get_by_id(self, entry_id):
        self._called()
        return next((d for d in self._details.values() if d.id == entry_id), None)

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
        self.deleted_original = False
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

    async def delete_original_response(self):
        self.deleted_original = True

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
    build_index(core, [FoundrySource(FIXTURE_PACKS)])


# --- shared resources (#29) ---


async def test_lookup_hit_sends_the_entry_and_queries_off_the_event_loop():
    resources = _resources()
    interaction = FakeInteraction()
    await run_lookup(interaction, resources, "Heal")
    kind, _, kwargs = interaction.last
    # Deferred first: Discord drops a command not acknowledged within three seconds,
    # and a query on a small host with a cold disk can take longer.
    assert interaction.deferred and kind == "followup" and kwargs["embed"].title == "Heal"
    assert not kwargs.get("ephemeral") and not interaction.deleted_original
    assert resources.retriever.threads and threading.get_ident() not in resources.retriever.threads


async def test_lookup_miss_suggests_privately():
    resources = _resources(FakeRetriever(details={}))
    interaction = FakeInteraction()
    await run_lookup(interaction, resources, "Heel")
    kind, _, kwargs = interaction.last
    assert interaction.deferred and kind == "followup"
    assert kwargs["ephemeral"] is True and "Heel" in kwargs["embed"].title
    # The deferral was public, and the first follow-up takes its visibility; only
    # with the placeholder gone is the follow-up a message of its own, and private.
    assert interaction.deleted_original
    assert threading.get_ident() not in resources.retriever.threads


async def test_lookup_of_a_shared_name_answers_with_the_pick_and_names_the_others():
    from pf_helper.models import EntryRef

    shared = DETAIL.model_copy(
        update={
            "other_matches": [EntryRef(id="t:heal", name="Heal", category="trait")],
            "other_match_count": 1,
        }
    )
    resources = _resources(FakeRetriever(details={"Heal": shared}))
    interaction = FakeInteraction()
    await run_lookup(interaction, resources, "Heal")
    kind, _, kwargs = interaction.last
    # One public reply with the entry, as for any hit: a shared name is not a miss.
    assert kind == "followup" and not kwargs.get("ephemeral")
    embed = kwargs["embed"]
    assert embed.title == "Heal" and len(interaction.sent) == 1
    (field,) = [f for f in embed.fields if f.name == "Other entries named Heal"]
    assert "**Heal** · trait" in field.value


async def test_search_sends_hits_and_queries_off_the_event_loop():
    resources = _resources()
    interaction = FakeInteraction()
    await run_search(interaction, resources, "heal")
    kind, _, kwargs = interaction.last
    assert interaction.deferred and kind == "followup"
    assert "Heal" in kwargs["embed"].description
    assert threading.get_ident() not in resources.retriever.threads


@pytest.mark.parametrize("handler", [run_lookup, run_search])
async def test_no_index_is_reported_privately(handler):
    interaction = FakeInteraction()
    await handler(interaction, BotResources(retriever=None), "heal")
    _, args, kwargs = interaction.last
    assert "index" in args[0] and kwargs["ephemeral"] is True
    assert "ingest" not in args[0]  # how to rebuild it is the operator's business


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


def test_open_without_an_index_opens_nothing(tmp_path, caplog):
    cfg = _answer_cfg(tmp_path)
    with caplog.at_level("ERROR", logger=botmain.__name__):
        resources = BotResources.open(cfg)
    assert resources.retriever is None and resources.answering is None
    resources.close()
    assert not cfg.core.db_path.exists()  # must not create an empty index as a side effect
    assert "pf-helper" in caplog.text  # the operator is told how to build it


def test_open_with_an_unusable_index_serves_nothing_and_leaves_the_file_free(tmp_path, caplog):
    cfg = _answer_cfg(tmp_path)
    cfg.core.db_path.write_text("this is not a database")
    with caplog.at_level("ERROR", logger=botmain.__name__):
        resources = BotResources.open(cfg)
    assert resources.retriever is None and resources.answering is None
    assert "cannot be used" in caplog.text
    cfg.core.db_path.unlink()  # Windows: nothing may still hold it, so it can be rebuilt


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


def test_build_bot_registers_the_nine_commands(tmp_path):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    assert {c.name for c in bot.tree.get_commands()} == set(_COMMAND_NAMES)


_COMMAND_NAMES = [
    "about",
    "ask",
    "browse",
    "condition",
    "dc",
    "encounter",
    "lookup",
    "roll",
    "search",
]


def _record_syncs(bot, monkeypatch, fail_for_guild=False):
    """Stand in for `tree.sync`: note the target and the commands it would send there."""
    syncs = []

    async def fake_sync(*, guild=None):
        if guild is not None and fail_for_guild:
            raise RuntimeError("Discord refused the guild sync")
        names = sorted(c.name for c in bot.tree.get_commands(guild=guild))
        syncs.append((guild.id if guild else None, names))
        return []

    monkeypatch.setattr(bot.tree, "sync", fake_sync)
    return syncs


def _guilds_at_discord(bot, monkeypatch, commands_by_guild, refuse=()):
    """Stand in for Discord's own record: the bot's guilds and the commands each holds."""

    async def fake_fetch_guilds(**kwargs):
        for guild_id in commands_by_guild:
            yield discord.Object(id=guild_id)

    async def fake_fetch_commands(*, guild=None):
        if guild.id in refuse:
            raise discord.HTTPException(SimpleNamespace(status=403, reason="Forbidden"), "no")
        return [SimpleNamespace(name=name) for name in commands_by_guild[guild.id]]

    monkeypatch.setattr(bot, "fetch_guilds", fake_fetch_guilds)
    monkeypatch.setattr(bot.tree, "fetch_commands", fake_fetch_commands)


async def test_without_a_guild_the_commands_are_synced_globally_once(tmp_path, monkeypatch):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    syncs = _record_syncs(bot, monkeypatch)
    _guilds_at_discord(bot, monkeypatch, {7: []})
    await bot.setup_hook()
    assert syncs == [(None, _COMMAND_NAMES)]


async def test_without_a_guild_a_guilds_old_copies_are_removed(tmp_path, monkeypatch, caplog):
    # An earlier start with a guild id left that guild its own /search, with the options
    # of that day. Discord offers it beside the global one, and whoever picks it is
    # never shown the options added since.
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    syncs = _record_syncs(bot, monkeypatch)
    _guilds_at_discord(bot, monkeypatch, {7: [], 42: ["lookup", "search"]})
    with caplog.at_level("INFO", logger="pf_helper.bot.main"):
        await bot.setup_hook()
    assert syncs == [(None, _COMMAND_NAMES), (42, [])]
    assert "lookup, search" in caplog.text


async def test_a_guild_that_cannot_be_read_does_not_stop_the_bot(tmp_path, monkeypatch, caplog):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    syncs = _record_syncs(bot, monkeypatch)
    _guilds_at_discord(bot, monkeypatch, {7: ["search"], 42: ["search"]}, refuse={7})
    await bot.setup_hook()
    assert syncs == [(None, _COMMAND_NAMES), (42, [])]
    assert "old guild commands" in caplog.text


async def test_with_a_guild_the_global_copies_are_removed_after_the_guild_has_its_own(
    tmp_path, monkeypatch
):
    # An earlier start without a guild id left global commands at Discord; beside the
    # guild's copies they show every command twice (#34).
    bot = build_bot(BotConfig(token="t", guild_id=42), _answer_cfg(tmp_path), _resources())
    syncs = _record_syncs(bot, monkeypatch)
    await bot.setup_hook()
    assert syncs == [(42, _COMMAND_NAMES), (None, [])]


async def test_with_a_guild_the_commands_still_answer_after_the_sync(tmp_path, monkeypatch):
    bot = build_bot(BotConfig(token="t", guild_id=42), _answer_cfg(tmp_path), _resources())
    _record_syncs(bot, monkeypatch)
    await bot.setup_hook()
    guild = discord.Object(id=42)
    assert sorted(c.name for c in bot.tree.get_commands(guild=guild)) == _COMMAND_NAMES
    interaction = FakeInteraction()
    await bot.tree.get_command("about", guild=guild).callback(interaction)
    assert COMMUNITY_USE_NOTICE in interaction.last[2]["embed"].description


async def test_a_refused_guild_sync_leaves_the_global_commands_alone(tmp_path, monkeypatch):
    # A wrong guild id must not also take away the global commands that still work.
    bot = build_bot(BotConfig(token="t", guild_id=42), _answer_cfg(tmp_path), _resources())
    syncs = _record_syncs(bot, monkeypatch, fail_for_guild=True)
    with pytest.raises(RuntimeError):
        await bot.setup_hook()
    assert syncs == []


async def test_about_replies_privately_with_the_notice_contact_and_notices_link():
    interaction = FakeInteraction()
    await run_about(interaction)
    kind, args, kwargs = interaction.last
    assert kind == "response" and not args
    assert kwargs["ephemeral"] is True
    description = kwargs["embed"].description
    assert COMMUNITY_USE_NOTICE in description
    assert CONTACT_URL in description
    assert NOTICE_URL in description


async def test_about_works_without_an_index_and_is_not_rate_limited(tmp_path):
    # The notice has to be reachable when nothing else is: no index, /ask used up.
    bot = build_bot(
        BotConfig(token="t", ask_per_minute=1, ask_per_hour=1),
        _answer_cfg(tmp_path),
        BotResources(retriever=None),
    )
    about = bot.tree.get_command("about")
    assert about.checks == []
    assert about.parameters == []
    interaction = FakeInteraction()
    await about.callback(interaction)
    assert interaction.last[2]["ephemeral"] is True
    assert COMMUNITY_USE_NOTICE in interaction.last[2]["embed"].description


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


async def test_ask_is_given_the_bot_wide_limit_rather_than_wrapped_in_it(tmp_path, monkeypatch):
    # ask() holds the limit only around the model call, so a cached answer never queues.
    calls = []
    limiter = asyncio.Semaphore(1)

    async def fake_ask(question, cfg, **kwargs):
        calls.append((kwargs, limiter.locked()))
        return Answer("ans", [("n", "u")], "agent")

    monkeypatch.setattr(botmain, "ask", fake_ask)
    interaction = FakeInteraction()
    await run_ask(interaction, _answer_cfg(tmp_path), _resources(), limiter, "q")

    kwargs, held_by_the_bot = calls[0]
    assert kwargs["engine_limit"] is limiter and not held_by_the_bot
    assert interaction.deferred and interaction.last[2]["embed"].description == "ans"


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


# --- error handling (#31) ---

# Words that only mean something to whoever runs the bot.
_OPERATOR_ONLY = ("setup-token", "CLAUDE_CODE", "PF_HELPER", "uv sync", "API key", "[ask]", "_KEY")

_OPERATOR_ERRORS = [
    AnswerError(
        "auth",
        "`/ask` needs Claude sign-in: run `claude setup-token` and set "
        "`CLAUDE_CODE_OAUTH_TOKEN` (or `claude login`).",
    ),
    AnswerError("auth", "`/ask` needs an API key: set `GEMINI_API_KEY`."),
    AnswerError("error", "Set PF_HELPER_ASK_MODEL (or [ask] model)."),
    AnswerError("error", "provider=gemini needs the extra: `uv sync --extra bot --extra openai`."),
    AnswerError("quota", "The `/ask` LLM is unavailable right now (possibly rate-limited)."),
]


@pytest.mark.parametrize("error", _OPERATOR_ERRORS, ids=lambda e: f"{e.reason}:{str(e)[:24]}")
async def test_ask_failure_keeps_operator_guidance_out_of_the_channel(
    tmp_path, monkeypatch, caplog, error
):
    async def failing_ask(question, cfg, **kwargs):
        raise error

    monkeypatch.setattr(botmain, "ask", failing_ask)
    interaction = FakeInteraction()
    with caplog.at_level("WARNING", logger=botmain.__name__):
        await run_ask(interaction, _answer_cfg(tmp_path), _resources(), asyncio.Semaphore(1), "q")

    kind, args, _ = interaction.last
    assert kind == "followup" and "/lookup" in args[0]  # says what still works
    assert not any(word in args[0] for word in _OPERATOR_ONLY)
    assert str(error) in caplog.text  # the operator still gets the detail


async def test_ask_that_could_not_be_set_up_at_start_is_reported_neutrally(tmp_path, caplog):
    error = AnswerError("error", "provider=claude-sdk needs the extra: `uv sync --extra bot`.")
    resources = BotResources(retriever=FakeRetriever(), ask_error=error)
    interaction = FakeInteraction()
    with caplog.at_level("WARNING", logger=botmain.__name__):
        await run_ask(interaction, _answer_cfg(tmp_path), resources, asyncio.Semaphore(1), "q")
    assert not any(word in interaction.last[1][0] for word in _OPERATOR_ONLY)
    assert "uv sync --extra bot" in caplog.text


async def test_unexpected_ask_failure_is_logged_and_reported_neutrally(
    tmp_path, monkeypatch, caplog
):
    async def failing_ask(question, cfg, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(botmain, "ask", failing_ask)
    interaction = FakeInteraction()
    with caplog.at_level("ERROR", logger=botmain.__name__):
        await run_ask(interaction, _answer_cfg(tmp_path), _resources(), asyncio.Semaphore(1), "q")
    assert "secret detail" not in interaction.last[1][0]
    assert "secret detail" in caplog.text


@pytest.mark.parametrize("handler", [run_lookup, run_search])
async def test_a_broken_index_gets_a_private_apology_not_silence(handler, caplog):
    # A corrupt index raises out of the command; discord.py hands that to the tree handler.
    resources = _resources(FakeRetriever(exc=sqlite3.DatabaseError("file is not a database")))
    interaction = FakeInteraction()
    with pytest.raises(sqlite3.DatabaseError) as raised:
        await handler(interaction, resources, "heal")
    error = app_commands.CommandInvokeError(SimpleNamespace(name="lookup"), raised.value)

    with caplog.at_level("ERROR", logger=botmain.__name__):
        await botmain.on_tree_error(interaction, error)

    kind, args, kwargs = interaction.last
    # The command was deferred publicly before the index was read; the placeholder
    # is gone, so the apology is a private message and not the public reply.
    assert interaction.deleted_original
    assert kind == "followup" and kwargs["ephemeral"] is True
    assert "went wrong" in args[0] and "database" not in args[0]
    assert "file is not a database" in caplog.text


async def test_error_after_the_first_reply_uses_a_followup():
    # Discord allows one response per interaction; a second must be a follow-up.
    interaction = FakeInteraction()
    await interaction.response.defer()
    error = app_commands.CommandInvokeError(SimpleNamespace(name="ask"), RuntimeError("boom"))
    await botmain.on_tree_error(interaction, error)
    kind, _, kwargs = interaction.last
    assert kind == "followup" and kwargs["ephemeral"] is True


async def test_other_check_failures_are_explained_privately():
    interaction = FakeInteraction()
    await botmain.on_tree_error(interaction, app_commands.CheckFailure("nope"))
    _, args, kwargs = interaction.last
    assert kwargs["ephemeral"] is True and "not allowed" in args[0]


async def test_error_handler_survives_being_unable_to_reply(caplog):
    # An expired interaction (the 3-second or 15-minute deadline) cannot be answered at all.
    interaction = FakeInteraction()

    async def gone(*args, **kwargs):
        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown interaction"
        )

    interaction.response.send_message = gone
    error = app_commands.CommandInvokeError(SimpleNamespace(name="search"), RuntimeError("boom"))
    with caplog.at_level("WARNING", logger=botmain.__name__):
        await botmain.on_tree_error(interaction, error)  # must not raise
    assert "could not tell" in caplog.text


@pytest.mark.parametrize(
    ("env", "setting"),
    [
        ({"PF_HELPER_DISCORD_GUILD_ID": "not-a-number"}, "PF_HELPER_DISCORD_GUILD_ID"),
        ({"PF_HELPER_ASK_CONCURRENCY": "lots"}, "PF_HELPER_ASK_CONCURRENCY"),
        ({"PF_HELPER_ASK_PER_MINUTE": "few"}, "PF_HELPER_ASK_PER_MINUTE"),
        ({"DISCORD_BOT_TOKEN": ""}, "DISCORD_BOT_TOKEN"),
    ],
)
def test_main_stops_with_one_line_naming_a_bad_setting(tmp_path, monkeypatch, env, setting):
    opened = []
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(botmain, "ensure_index", lambda core: opened.append("index"))
    monkeypatch.setattr(BotResources, "open", classmethod(lambda cls, cfg: opened.append("res")))

    with pytest.raises(SystemExit) as stopped:
        botmain.main()

    assert setting in str(stopped.value.code)  # a message, so a non-zero exit, not a traceback
    assert opened == []  # stopped before building or opening anything


def test_main_stops_with_one_line_when_the_index_cannot_be_built(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path))

    def no_git(core):
        raise IngestError("git was not found. Install git and run this again.")

    monkeypatch.setattr(botmain, "ensure_index", no_git)
    monkeypatch.setattr(BotResources, "open", classmethod(lambda cls, cfg: opened.append("res")))

    with pytest.raises(SystemExit) as stopped:
        botmain.main()

    assert stopped.value.code == "pf-helper bot: git was not found. Install git and run this again."
    assert opened == []


# --- the Discord token does not stay in the environment ---


def _stub_main(monkeypatch, tmp_path, seen):
    """Run main() up to a bot that records what it was given instead of connecting."""

    class RecordingBot:
        def run(self, token):
            seen["run_token"] = token
            seen["env_at_run"] = os.environ.get("DISCORD_BOT_TOKEN")

    def fake_ensure_index(core):
        # The first thing main() does that can start a child process (git, for a build).
        seen["env_at_index"] = os.environ.get("DISCORD_BOT_TOKEN")

    def fake_build(bot_cfg, answer_cfg, resources, ask_concurrency):
        seen["cfg_token"] = bot_cfg.token
        return RecordingBot()

    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(botmain, "ensure_index", fake_ensure_index)
    monkeypatch.setattr(BotResources, "open", classmethod(lambda cls, cfg: _resources()))
    monkeypatch.setattr(botmain, "build_bot", fake_build)


def test_main_drops_the_token_from_the_environment_but_keeps_it_for_discord(tmp_path, monkeypatch):
    seen = {}
    _stub_main(monkeypatch, tmp_path, seen)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "secret-tok")

    botmain.main()

    assert seen["cfg_token"] == seen["run_token"] == "secret-tok"
    assert seen["env_at_index"] is None and seen["env_at_run"] is None
    assert "DISCORD_BOT_TOKEN" not in os.environ
    # What a child process started now would inherit, not just Python's view of it.
    child = subprocess.run(
        [sys.executable, "-c", "import os; print(os.environ.get('DISCORD_BOT_TOKEN'))"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert child.stdout.strip() == "None"


def test_main_with_the_token_in_the_config_file_has_nothing_to_drop(tmp_path, monkeypatch):
    seen = {}
    _stub_main(monkeypatch, tmp_path, seen)
    config = tmp_path / "config.toml"
    config.write_text("[discord]\ntoken = 'file-tok'\n", encoding="utf-8")
    monkeypatch.setenv("PF_HELPER_CONFIG", str(config))

    botmain.main()

    assert seen["run_token"] == "file-tok"
    assert "DISCORD_BOT_TOKEN" not in os.environ


def test_main_leaves_the_token_alone_when_the_settings_are_rejected(tmp_path, monkeypatch):
    # main() exits before anything could inherit it, and whoever called main() (a test, a
    # wrapper that retries) still finds the environment as they set it.
    _stub_main(monkeypatch, tmp_path, {})
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "secret-tok")
    monkeypatch.setenv("PF_HELPER_ASK_CONCURRENCY", "lots")

    with pytest.raises(SystemExit):
        botmain.main()

    assert os.environ["DISCORD_BOT_TOKEN"] == "secret-tok"


def test_main_with_a_broken_config_names_the_file_not_a_missing_token(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('[discord]\ntoken = "SECRET-TOKEN\n', encoding="utf-8")
    monkeypatch.setenv("PF_HELPER_CONFIG", str(path))
    opened = []
    monkeypatch.setattr(botmain, "ensure_index", lambda core: opened.append("index"))
    monkeypatch.setattr(BotResources, "open", classmethod(lambda cls, cfg: opened.append("res")))

    with pytest.raises(SystemExit) as stopped:
        botmain.main()

    message = str(stopped.value.code)
    assert message.startswith("pf-helper bot: ")
    assert str(path) in message and "line 2" in message
    assert "DISCORD_BOT_TOKEN" not in message and "SECRET" not in message
    assert opened == []


# --- category is checked, names are suggested (#32) ---


class RecordingRetriever(FakeRetriever):
    """A FakeRetriever that also records what each call was given."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []

    def search(self, query, category, limit):
        self.calls.append(("search", query, category))
        return super().search(query, category, limit)

    def search_page(self, query, category, limit, **kwargs):
        self.calls.append(("search_page", query, category))
        return super().search_page(query, category, limit, **kwargs)

    def get(self, name, category):
        self.calls.append(("get", name, category))
        return super().get(name, category)

    def get_by_id(self, entry_id):
        self.calls.append(("get_by_id", entry_id))
        return super().get_by_id(entry_id)


@pytest.mark.parametrize("handler", [run_lookup, run_search])
async def test_a_misspelt_category_is_refused_privately_not_ignored(handler):
    # It used to be dropped without a word, and the reply was an unfiltered one.
    retriever = RecordingRetriever()
    interaction = FakeInteraction()
    await handler(interaction, _resources(retriever), "Heal", "spel")
    kind, args, kwargs = interaction.last
    assert kind == "response" and kwargs["ephemeral"] is True and len(interaction.sent) == 1
    assert "`spel` is not a category" in args[0] and "Did you mean `spell`?" in args[0]
    assert "class-feature" in args[0] and len(args[0]) <= 2000
    assert not interaction.deferred and retriever.calls == []


@pytest.mark.parametrize("handler", [run_lookup, run_search])
async def test_a_category_typed_loosely_is_the_filter(handler):
    retriever = RecordingRetriever()
    await handler(FakeInteraction(), _resources(retriever), "Heal", "Class Feature")
    assert retriever.calls and all(call[-1] == "class-feature" for call in retriever.calls)


async def test_no_category_means_no_filter():
    retriever = RecordingRetriever()
    await run_search(FakeInteraction(), _resources(retriever), "heal")
    assert retriever.calls == [("search_page", "heal", None)]


async def test_lookup_of_a_picked_choice_fetches_exactly_that_entry():
    trait = DETAIL.model_copy(update={"id": "trait:heal", "category": "trait"})
    retriever = RecordingRetriever(details={"Heal": DETAIL, "other": trait})
    interaction = FakeInteraction()
    # A choice submits the entry's id; by name, "Heal" would be the spell.
    await run_lookup(interaction, _resources(retriever), "trait:heal")
    embed = interaction.last[2]["embed"]
    assert [f.value for f in embed.fields if f.name == "Category"] == ["trait"]
    assert retriever.calls == [("get_by_id", "trait:heal")]


async def test_a_typed_name_with_a_colon_is_still_looked_up_by_name():
    named = DETAIL.model_copy(update={"id": "rules:x", "name": "Step 1: Concept"})
    retriever = RecordingRetriever(details={"Step 1: Concept": named})
    interaction = FakeInteraction()
    await run_lookup(interaction, _resources(retriever), "Step 1: Concept")
    assert interaction.last[2]["embed"].title == "Step 1: Concept"
    assert not interaction.last[2].get("ephemeral")


async def test_a_typed_name_without_a_colon_is_not_tried_as_an_id():
    retriever = RecordingRetriever()
    await run_lookup(FakeInteraction(), _resources(retriever), "Heal")
    assert retriever.calls == [("get", "Heal", None)]


class FakeNames:
    def __init__(self, exc=None, delay=0.0):
        self.calls = []
        self.threads = []
        self._exc = exc
        self._delay = delay

    def choices(self, prefix, category):
        self.calls.append((prefix, category))
        self.threads.append(threading.get_ident())
        if self._delay:
            threading.Event().wait(self._delay)
        if self._exc is not None:
            raise self._exc
        return [app_commands.Choice(name=f"{prefix} (spell)", value="s:heal")]


def _typing(**options):
    interaction = FakeInteraction()
    interaction.namespace = SimpleNamespace(**options)
    return interaction


async def test_name_autocomplete_reads_the_index_off_the_event_loop():
    names = FakeNames()
    resources = BotResources(retriever=FakeRetriever(), names=names)
    choices = await botmain.complete_name(_typing(), resources, "hea")
    assert [(c.name, c.value) for c in choices] == [("hea (spell)", "s:heal")]
    assert names.calls == [("hea", None)]
    assert threading.get_ident() not in names.threads


@pytest.mark.parametrize(
    ("typed_category", "used"),
    [("spell", "spell"), ("Class Feature", "class-feature"), ("spe", None), (None, None)],
)
async def test_name_autocomplete_respects_a_category_once_it_is_one(typed_category, used):
    names = FakeNames()
    resources = BotResources(retriever=FakeRetriever(), names=names)
    await botmain.complete_name(_typing(category=typed_category), resources, "hea")
    assert names.calls == [("hea", used)]


async def test_name_autocomplete_offers_nothing_before_there_is_anything_to_go_on():
    names = FakeNames()
    resources = BotResources(retriever=FakeRetriever(), names=names)
    assert await botmain.complete_name(_typing(), resources, "  ") == []
    assert names.calls == []
    # A category alone is something to go on.
    assert await botmain.complete_name(_typing(category="spell"), resources, "") != []
    assert await botmain.complete_name(_typing(), BotResources(retriever=None), "hea") == []


async def test_name_autocomplete_never_raises_and_logs_a_fault_once(caplog):
    resources = BotResources(
        retriever=FakeRetriever(), names=FakeNames(exc=sqlite3.OperationalError("disk I/O error"))
    )
    with caplog.at_level("WARNING", logger=botmain.__name__):
        for _ in range(3):  # one per keystroke
            assert await botmain.complete_name(_typing(), resources, "hea") == []
    assert caplog.text.count("name autocomplete failed") == 1 and "disk I/O error" in caplog.text


async def test_name_autocomplete_gives_up_before_discord_does(monkeypatch):
    # A reply after three seconds is refused; an empty one in time is not an error.
    assert botmain._AUTOCOMPLETE_BUDGET < 3
    monkeypatch.setattr(botmain, "_AUTOCOMPLETE_BUDGET", 0.05)
    resources = BotResources(retriever=FakeRetriever(), names=FakeNames(delay=0.5))
    started = asyncio.get_running_loop().time()
    assert await botmain.complete_name(_typing(), resources, "hea") == []
    assert asyncio.get_running_loop().time() - started < 0.4


def test_the_commands_declare_their_autocompleted_options(tmp_path):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    completed = {
        command.name: {p.name for p in command.parameters if p.autocomplete}
        for command in bot.tree.get_commands()
    }
    assert completed == {
        "lookup": {"name", "category"},
        "search": {"category", "traits", "source"},
        "browse": {"category", "traits", "source"},
        "ask": set(),
        "about": set(),
        "roll": set(),
        "dc": set(),
        "condition": {"name"},
        "encounter": {"creatures", "hazards", "complex_hazards"},
    }


async def test_a_suggested_name_leads_lookup_to_that_very_entry(tmp_path):
    # The whole path over a real index: what autocomplete offers is what /lookup shows.
    cfg = _answer_cfg(tmp_path)
    _make_index(cfg.core)
    resources = BotResources.open(cfg)
    try:
        assert resources.names is not None
        conn = sqlite3.connect(cfg.core.db_path)
        entry_id, name, category = conn.execute(
            "SELECT id, name, category FROM entries ORDER BY name LIMIT 1"
        ).fetchone()
        conn.close()
        choices = await botmain.complete_name(_typing(), resources, name[:3].upper())
        picked = next(c for c in choices if c.value == entry_id)
        assert picked.name.startswith(f"{name} ({category}")
        interaction = FakeInteraction()
        await run_lookup(interaction, resources, picked.value)
        embed = interaction.sent[0][2]["embed"]
        assert embed.title == name and not interaction.sent[0][2].get("ephemeral")
    finally:
        resources.close()
    assert await botmain.complete_name(_typing(), resources, name[:3]) == []  # closed: no error
    cfg.core.db_path.unlink()  # Windows: the name index must have let go of the file


# --- long entries and answers go out as several messages (#33) ---


async def test_a_long_entry_is_sent_as_one_message_per_embed_in_order():
    paragraphs = [f"Paragraph {i}: " + "word " * 150 for i in range(12)] + ["Lore last."]
    long = DETAIL.model_copy(update={"text": "\n\n".join(paragraphs)})
    interaction = FakeInteraction()
    await run_lookup(interaction, _resources(FakeRetriever(details={"Heal": long})), "Heal")
    assert interaction.deferred and not interaction.deleted_original
    assert len(interaction.sent) > 1
    assert all(kind == "followup" and not kw.get("ephemeral") for kind, _, kw in interaction.sent)
    embeds = [kw["embed"] for _, _, kw in interaction.sent]
    assert embeds[0].title == "Heal" and embeds[1].title.startswith("Heal (continued, 2/")
    assert embeds[-1].description.endswith("Lore last.")
    # Discord's total limit holds per message, so each embed travels alone.
    assert all(len(embed) <= 6000 for embed in embeds)


async def test_a_long_answer_is_sent_as_one_message_per_embed_in_order(tmp_path, monkeypatch):
    text = "\n\n".join(f"Point {i}: " + "word " * 150 for i in range(8)) + "\n\nSo: yes."

    async def fake_ask(question, cfg, **kwargs):
        return Answer(text, [("Flanking", "https://x")], "agent")

    monkeypatch.setattr(botmain, "ask", fake_ask)
    interaction = FakeInteraction()
    await run_ask(interaction, _answer_cfg(tmp_path), _resources(), asyncio.Semaphore(1), "q")
    assert len(interaction.sent) == 2
    first, last = (kw["embed"] for _, _, kw in interaction.sent)
    assert first.description.startswith("Point 0") and not first.fields
    assert last.description.endswith("So: yes.") and last.fields


# --- /search takes filters and gives a total; /browse lists by filter (#103) ---


def _values(*rows):
    return FilterValues(
        rows
        or [
            ("fire,concentrate", "Pathfinder Player Core"),
            ("fire,manipulate", "Player Core"),
            ("fighter", "Pathfinder GM Core"),
        ]
    )


def _filtering(retriever=None, values=None):
    resources = _resources(retriever or FakeRetriever())
    resources.filter_values = values
    return resources


async def test_search_hands_the_filters_to_the_index():
    retriever = FakeRetriever()
    await run_search(
        FakeInteraction(),
        _filtering(retriever),
        "bolt",
        "spell",
        min_level=1,
        max_level=3,
        traits=" Fire ,concentrate,, fire",
        source=" Player Core ",
    )
    (asked,) = retriever.asked
    assert (asked["query"], asked["category"]) == ("bolt", "spell")
    assert asked["filters"] == Filters(
        min_level=1, max_level=3, traits=("Fire", "concentrate"), source="Player Core"
    )


async def test_search_without_filters_asks_for_none():
    retriever = FakeRetriever()
    # Discord sends nothing for an option left out; a blank one is the same thing.
    await run_search(FakeInteraction(), _filtering(retriever), "bolt", traits="  ", source=" ")
    assert retriever.asked[0]["filters"] == NO_FILTERS and retriever.asked[0]["category"] is None


async def test_search_says_how_many_matched_when_there_are_more_than_it_shows():
    interaction = FakeInteraction()
    await run_search(interaction, _filtering(FakeRetriever(hits=[HIT] * 6, total=214)), "heal")
    assert "Showing 6 of 214 matches." in interaction.last[2]["embed"].description
    few = FakeInteraction()
    await run_search(few, _filtering(FakeRetriever(hits=[HIT] * 2)), "heal")
    assert "Showing" not in few.last[2]["embed"].description


async def test_search_says_so_when_the_index_searched_for_another_spelling():
    # The hits are for "heal"; shown under what was typed they would look wrong.
    interaction = FakeInteraction()
    await run_search(interaction, _filtering(FakeRetriever(corrected="heal")), "heel")
    description = interaction.last[2]["embed"].description
    assert description.startswith("Searched for **heal**: `heel`")
    plain = FakeInteraction()
    await run_search(plain, _filtering(FakeRetriever()), "heal")
    assert "Searched for" not in plain.last[2]["embed"].description


async def test_a_filtered_search_that_finds_nothing_points_at_the_filters():
    interaction = FakeInteraction()
    await run_search(interaction, _filtering(FakeRetriever(hits=[])), "heal", min_level=20)
    kind, _, kwargs = interaction.last
    assert kind == "followup" and "filters" in kwargs["embed"].description


async def _search(interaction, resources, **options):
    await run_search(interaction, resources, "heal", **options)


async def _browse(interaction, resources, **options):
    await run_browse(interaction, resources, **options)


_BOTH = pytest.mark.parametrize("command", [_search, _browse], ids=["search", "browse"])


@_BOTH
async def test_a_level_range_the_wrong_way_round_is_refused_privately(command):
    retriever = FakeRetriever()
    interaction = FakeInteraction()
    await command(interaction, _filtering(retriever), min_level=5, max_level=3)
    kind, args, kwargs = interaction.last
    assert kind == "response" and kwargs["ephemeral"] is True and len(interaction.sent) == 1
    assert "`min_level` (5) is above `max_level` (3)" in args[0]
    # Refused before anything is acknowledged or read: there is no placeholder to remove.
    assert not interaction.deferred and retriever.asked == []


@_BOTH
async def test_a_level_range_of_one_level_is_a_range(command):
    retriever = FakeRetriever()
    await command(FakeInteraction(), _filtering(retriever), min_level=3, max_level=3)
    assert retriever.asked[0]["filters"] == Filters(min_level=3, max_level=3)


@_BOTH
@pytest.mark.parametrize("junk", [",", " , ,, "])
async def test_traits_that_name_no_trait_are_refused_privately(command, junk):
    retriever = FakeRetriever()
    interaction = FakeInteraction()
    await command(interaction, _filtering(retriever), traits=junk)
    kind, args, kwargs = interaction.last
    assert kind == "response" and kwargs["ephemeral"] is True
    assert "names no trait" in args[0] and "`fire, concentrate`" in args[0]
    assert not interaction.deferred and retriever.asked == []


@_BOTH
async def test_a_trait_or_book_the_index_does_not_have_is_refused_with_the_close_ones(command):
    # Without this the reply would be "No matches", as if nothing in the game fitted.
    retriever = FakeRetriever()
    interaction = FakeInteraction()
    await command(
        interaction, _filtering(retriever, _values()), traits="fire, fier", source="Player Cor"
    )
    kind, args, kwargs = interaction.last
    assert kind == "response" and kwargs["ephemeral"] is True and len(interaction.sent) == 1
    assert "`fier` is not a trait" in args[0] and "Did you mean `fire`?" in args[0]
    assert "`Player Cor` is not a book" in args[0] and "`Pathfinder Player Core`" in args[0]
    assert "`fire` is not" not in args[0]
    assert not interaction.deferred and retriever.asked == []


@_BOTH
async def test_known_traits_and_books_are_filtered_by_as_the_index_spells_them(command):
    retriever = FakeRetriever()
    await command(
        FakeInteraction(), _filtering(retriever, _values()), traits="FIRE", source="gm core"
    )
    assert retriever.asked[0]["filters"] == Filters(traits=("fire",), source="Pathfinder GM Core")


@_BOTH
async def test_without_the_lists_a_trait_and_a_book_are_taken_as_typed(command):
    # The lists could not be read at start: the filters still work, unchecked.
    retriever = FakeRetriever()
    interaction = FakeInteraction()
    await command(interaction, _filtering(retriever, None), traits="fier", source="Player Cor")
    assert interaction.deferred
    assert retriever.asked[0]["filters"] == Filters(traits=("fier",), source="Player Cor")


@_BOTH
async def test_every_problem_is_reported_in_one_reply_that_fits_a_message(command):
    interaction = FakeInteraction()
    long = "x" * 100
    await command(
        interaction,
        _filtering(None, _values()),
        category=long,
        min_level=9,
        max_level=1,
        traits=",".join(f"nope{i}" for i in range(16)),
        source=long,
    )
    (only,) = interaction.sent
    text = only[1][0]
    assert only[0] == "response" and only[2]["ephemeral"] is True
    for part in ("is not a category", "`min_level` (9)", "`nope0` is not a trait", "is not a book"):
        assert part in text
    assert "class-feature" in text and len(text) <= 2000
    # Sixteen misspellings are not sixteen lines.
    assert "`nope7`" not in text and "13 more" in text


async def test_a_broken_index_under_a_filtered_search_still_removes_the_placeholder():
    resources = _filtering(FakeRetriever(exc=sqlite3.DatabaseError("file is not a database")))
    interaction = FakeInteraction()
    with pytest.raises(sqlite3.DatabaseError):
        await run_search(interaction, resources, "heal", min_level=1)
    assert interaction.deferred and interaction.deleted_original and interaction.sent == []


ENTRIES = [
    EntrySummary(id=f"spell:{i}", name=f"Spell {i:02}", category="spell", level=3)
    for i in range(25)
]


async def test_browse_lists_the_entries_that_meet_the_filters_off_the_event_loop():
    retriever = FakeRetriever(entries=ENTRIES)
    interaction = FakeInteraction()
    await run_browse(interaction, _filtering(retriever), "Spell", min_level=3, traits="fire")
    (asked,) = retriever.asked
    assert asked["category"] == "spell" and asked["offset"] == 0 and asked["limit"] == 10
    assert asked["filters"] == Filters(min_level=3, traits=("fire",))
    kind, _, kwargs = interaction.last
    assert interaction.deferred and kind == "followup" and not kwargs.get("ephemeral")
    embed = kwargs["embed"]
    assert embed.title == "Entries 1–10 of 25" and "Spell 09" in embed.description
    assert "Spell 10" not in embed.description and "`page:2`" in embed.description
    assert threading.get_ident() not in retriever.threads


async def test_browse_pages_through_the_listing():
    retriever = FakeRetriever(entries=ENTRIES)
    interaction = FakeInteraction()
    await run_browse(interaction, _filtering(retriever), "spell", page=3)
    assert retriever.asked[0]["offset"] == 20
    embed = interaction.last[2]["embed"]
    assert embed.title == "Entries 21–25 of 25" and "`page:" not in embed.description
    past = FakeInteraction()
    await run_browse(past, _filtering(retriever), "spell", page=9)
    assert past.last[2]["embed"].title == "No such page"
    assert "3 pages" in past.last[2]["embed"].description


async def test_browse_with_nothing_to_go_on_is_refused_privately():
    # The whole index, by level and name, is of no use to anyone.
    retriever = FakeRetriever(entries=ENTRIES)
    interaction = FakeInteraction()
    await run_browse(interaction, _filtering(retriever), traits=" ", page=2)
    kind, args, kwargs = interaction.last
    assert kind == "response" and kwargs["ephemeral"] is True
    assert "at least one of" in args[0] and "`/search`" in args[0]
    assert not interaction.deferred and retriever.asked == []


async def test_browse_without_an_index_and_with_a_broken_one():
    interaction = FakeInteraction()
    await run_browse(interaction, BotResources(retriever=None), "spell")
    assert "rules index is not available" in interaction.last[1][0]
    assert interaction.last[2]["ephemeral"] is True
    broken = FakeInteraction()
    resources = _filtering(FakeRetriever(exc=sqlite3.DatabaseError("file is not a database")))
    with pytest.raises(sqlite3.DatabaseError):
        await run_browse(broken, resources, "spell")
    assert broken.deferred and broken.deleted_original and broken.sent == []


def _options(bot, name):
    return {p.name: p for p in bot.tree.get_command(name).parameters}


def test_search_and_browse_declare_the_filters_as_discord_options(tmp_path):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    search, browse = _options(bot, "search"), _options(bot, "browse")
    filters = ["category", "min_level", "max_level", "traits", "source"]
    assert list(search) == ["query", *filters] and list(browse) == [*filters, "page"]
    assert [name for name, option in search.items() if option.required] == ["query"]
    assert not any(option.required for option in browse.values())
    for options in (search, browse):
        for name in ("min_level", "max_level"):
            level = options[name]
            assert level.type is discord.AppCommandOptionType.integer
            # Creatures start at -1; the index goes up to 28.
            assert (level.min_value, level.max_value) == (-1, 30)
        for name in ("traits", "source"):
            assert options[name].type is discord.AppCommandOptionType.string
            assert options[name].max_value == 100
        # Discord refuses a command with a description over 100 characters.
        assert all(0 < len(option.description) <= 100 for option in options.values())
    assert browse["page"].type is discord.AppCommandOptionType.integer
    assert browse["page"].min_value == 1
    # What is sent to Discord when the commands are registered.
    sent = {o["name"]: o for o in bot.tree.get_command("search").to_dict(bot.tree)["options"]}
    assert (sent["min_level"]["min_value"], sent["min_level"]["max_value"]) == (-1, 30)
    assert sent["traits"]["autocomplete"] and sent["source"]["autocomplete"]


async def test_the_commands_pass_each_option_to_its_own_filter(tmp_path):
    retriever = FakeRetriever(entries=ENTRIES)
    resources = _filtering(retriever, _values())
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), resources)
    await bot.tree.get_command("search").callback(
        FakeInteraction(), "bolt", "spell", 1, 3, "fire", "player core"
    )
    await bot.tree.get_command("browse").callback(
        FakeInteraction(), "feat", 2, 4, "fighter", "gm core", 2
    )
    search, browse = retriever.asked
    assert (search["query"], search["category"]) == ("bolt", "spell")
    assert search["filters"] == Filters(1, 3, ("fire",), "Pathfinder Player Core")
    assert (browse["category"], browse["offset"]) == ("feat", 10)
    assert browse["filters"] == Filters(2, 4, ("fighter",), "Pathfinder GM Core")


@pytest.mark.parametrize("command", ["search", "browse"])
async def test_traits_and_source_are_each_completed_from_their_own_list(tmp_path, command):
    resources = _filtering(None, _values())
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), resources)
    # discord.py keeps an option's autocomplete callback on its private parameter.
    params = bot.tree.get_command(command)._params
    traits = await params["traits"].autocomplete(_typing(), "fire, f")
    assert [c.value for c in traits] == ["fire, fighter"]
    books = await params["source"].autocomplete(_typing(), "gm")
    assert [c.value for c in books] == ["Pathfinder GM Core"]
    # Nothing to offer when the lists could not be read: the options still take text.
    resources.filter_values = None
    assert await params["traits"].autocomplete(_typing(), "f") == []
    assert await params["source"].autocomplete(_typing(), "gm") == []


async def test_the_filters_work_from_suggestion_to_reply_over_a_real_index(tmp_path):
    cfg = _answer_cfg(tmp_path)
    _make_index(cfg.core)
    resources = BotResources.open(cfg)
    try:
        values = resources.filter_values
        assert values is not None and values.traits and values.books
        trait = values.trait_choices("")[0].value
        book = values.book_choices("")[0].value
        for options in ({"traits": trait.upper()}, {"source": book.lower()}):
            interaction = FakeInteraction()
            await run_browse(interaction, resources, **options)
            embed = interaction.last[2]["embed"]
            assert interaction.last[0] == "followup" and "entr" in embed.title.lower(), options
            assert embed.description.startswith("- ") and len(embed) <= 6000
        refused = FakeInteraction()
        await run_search(refused, resources, "a", traits=trait + "zz")
        assert refused.last[0] == "response" and "is not a trait" in refused.last[1][0]
    finally:
        resources.close()
    cfg.core.db_path.unlink()  # Windows: nothing may still hold the file


def test_open_serves_the_commands_when_the_traits_and_books_cannot_be_read(
    tmp_path, monkeypatch, caplog
):
    cfg = _answer_cfg(tmp_path)
    _make_index(cfg.core)

    def fail(self):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(NameIndex, "filter_values", fail)
    with caplog.at_level("WARNING", logger=botmain.__name__):
        resources = BotResources.open(cfg)
    try:
        assert resources.filter_values is None
        assert resources.retriever is not None and resources.names is not None
        assert "disk I/O error" in caplog.text and "traits" in caplog.text
    finally:
        resources.close()
