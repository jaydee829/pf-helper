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
from pf_helper.bot.config import BotConfig
from pf_helper.bot.main import (
    BotResources,
    build_bot,
    run_about,
    run_ask,
    run_lookup,
    run_search,
)
from pf_helper.config import Config
from pf_helper.ingest.build import IngestError, build_index
from pf_helper.ingest.sources import FoundrySource
from pf_helper.models import EntryDetail, SearchHit

FIXTURE_PACKS = Path(__file__).parent / "fixtures" / "foundry"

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


def test_build_bot_registers_the_four_commands(tmp_path):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    assert {c.name for c in bot.tree.get_commands()} == {"lookup", "search", "ask", "about"}


_COMMAND_NAMES = ["about", "ask", "lookup", "search"]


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


async def test_without_a_guild_the_commands_are_synced_globally_once(tmp_path, monkeypatch):
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), _resources())
    syncs = _record_syncs(bot, monkeypatch)
    await bot.setup_hook()
    assert syncs == [(None, _COMMAND_NAMES)]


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
