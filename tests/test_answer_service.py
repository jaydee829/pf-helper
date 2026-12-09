import asyncio
import sys
import threading

import pytest
from claude_agent_sdk import ClaudeSDKError, CLINotFoundError

import pf_helper.answer.config as cfgmod
from pf_helper.answer import Answer, AnswerConfig, AnswerError
from pf_helper.answer.service import ask


@pytest.fixture(autouse=True)
def _no_query_log(monkeypatch):
    monkeypatch.setenv("PF_HELPER_ASK_QUERY_LOG", "0")


def test_answer_defaults():
    a = Answer(text="hi")
    assert a.sources == []
    assert a.engine == ""
    assert a.match_score is None
    assert a.matched_question is None


def test_answer_config_from_env(monkeypatch):
    monkeypatch.setenv("PF_HELPER_ASK_ENGINE", "B")
    monkeypatch.setenv("PF_HELPER_ASK_CACHE", "0")
    monkeypatch.setenv("PF_HELPER_ASK_CACHE_TTL_DAYS", "7")
    monkeypatch.setenv("PF_HELPER_ASK_CACHE_SIMILARITY", "0.7")
    monkeypatch.setenv("PF_HELPER_ASK_QUERY_LOG", "0")
    cfg = AnswerConfig.from_env()
    assert cfg.engine == "b"  # lower-cased
    assert cfg.cache_enabled is False
    assert cfg.cache_ttl_days == 7
    assert cfg.cache_similarity == 0.7
    assert cfg.query_log_enabled is False
    assert cfg.core.db_path.name == "pf2e.db"


def test_answer_error_reason():
    e = AnswerError("auth", "sign in")
    assert e.reason == "auth"


class FakeEngine:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.calls = 0

    async def answer(self, question):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return self.result


class FakeCache:
    def __init__(self, hit=None):
        self.hit = hit
        self.put_calls = []
        self.got_fuzzy = None

    def get(self, q, *, fuzzy=True):
        self.got_fuzzy = fuzzy
        return self.hit

    def put(self, q, a):
        self.put_calls.append((q, a))


@pytest.mark.asyncio
async def test_cache_hit_skips_engines():
    a = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    cache = FakeCache(hit=Answer("cached", [("n", "u")], "cache"))
    out = await ask("q", cache=cache, engine_a=a, engine_b=FakeEngine())
    assert out.text == "cached"
    assert a.calls == 0


@pytest.mark.asyncio
async def test_a_success_is_cached():
    a = FakeEngine(Answer("A-ans", [("Flank", "https://x")], "agent"))
    cache = FakeCache()
    out = await ask("q", cache=cache, engine_a=a, engine_b=FakeEngine())
    assert out.text == "A-ans"
    assert cache.put_calls and cache.put_calls[0][1].text == "A-ans"


@pytest.mark.asyncio
async def test_falls_back_to_b_on_error():
    a = FakeEngine(exc=ClaudeSDKError("rate limit"))
    b = FakeEngine(Answer("B-ans", [("n", "u")], "rag"))
    out = await ask("q", cache=FakeCache(), engine_a=a, engine_b=b)
    assert out.text == "B-ans"
    assert a.calls == 1 and b.calls == 1


@pytest.mark.asyncio
async def test_both_fail_raises_quota():
    a = FakeEngine(exc=ClaudeSDKError("x"))
    b = FakeEngine(exc=ClaudeSDKError("y"))
    with pytest.raises(AnswerError) as ei:
        await ask("q", cache=FakeCache(), engine_a=a, engine_b=b)
    assert ei.value.reason == "quota"


@pytest.mark.asyncio
async def test_auth_error_raises_auth():
    a = FakeEngine(exc=CLINotFoundError("not installed"))
    with pytest.raises(AnswerError) as ei:
        await ask("q", cache=FakeCache(), engine_a=a, engine_b=FakeEngine())
    assert ei.value.reason == "auth"


@pytest.mark.asyncio
async def test_unsourced_answer_not_cached():
    a = FakeEngine(Answer("No matching rules entry found.", [], "agent"))
    cache = FakeCache()
    await ask("q", cache=cache, engine_a=a, engine_b=FakeEngine())
    assert cache.put_calls == []


@pytest.mark.asyncio
async def test_fresh_bypasses_cache_read():
    a = FakeEngine(Answer("fresh-ans", [("n", "u")], "agent"))
    cache = FakeCache(hit=Answer("cached", [("n", "u")], "cache"))
    out = await ask("q", cache=cache, engine_a=a, engine_b=FakeEngine(), fresh=True)
    assert out.text == "fresh-ans"  # cached hit ignored
    assert a.calls == 1
    assert cache.put_calls and cache.put_calls[0][1].text == "fresh-ans"  # still written


@pytest.mark.asyncio
async def test_fuzzy_flag_threaded_to_cache():
    cache = FakeCache(hit=None)
    await ask(
        "q",
        cache=cache,
        engine_a=FakeEngine(Answer("x", [("n", "u")], "agent")),
        engine_b=FakeEngine(),
        fuzzy=False,
    )
    assert cache.got_fuzzy is False


@pytest.mark.asyncio
async def test_query_logger_records_served_by():
    recs = []
    a = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    await ask("q", cache=FakeCache(), engine_a=a, engine_b=FakeEngine(), query_logger=recs.append)
    assert recs and recs[0]["served_by"] == "agent"
    assert recs[0]["fuzzy"] is True and recs[0]["fresh"] is False


@pytest.mark.asyncio
async def test_query_logger_records_cache_and_auth():
    recs = []
    cache = FakeCache(hit=Answer("cached", [("n", "u")], "cache"))
    await ask(
        "q", cache=cache, engine_a=FakeEngine(), engine_b=FakeEngine(), query_logger=recs.append
    )
    assert recs[-1]["served_by"] == "cache"
    recs.clear()
    a = FakeEngine(exc=CLINotFoundError("nope"))
    with pytest.raises(AnswerError):
        await ask(
            "q", cache=FakeCache(), engine_a=a, engine_b=FakeEngine(), query_logger=recs.append
        )
    assert recs[-1]["served_by"] == "error:auth"


@pytest.mark.asyncio
async def test_query_logger_records_which_engine_wrote_a_cache_hit():
    recs = []
    cache = FakeCache(hit=Answer("cached", [("n", "u")], "cache", cached_engine="rag"))
    await ask(
        "q", cache=cache, engine_a=FakeEngine(), engine_b=FakeEngine(), query_logger=recs.append
    )
    assert (recs[-1]["served_by"], recs[-1]["cached_engine"]) == ("cache", "rag")
    a = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    await ask("q", cache=FakeCache(), engine_a=a, engine_b=FakeEngine(), query_logger=recs.append)
    assert recs[-1]["cached_engine"] is None  # not a cache hit


@pytest.mark.asyncio
async def test_engine_fallback_logs_once_not_per_engine():
    # engine A fails with ClaudeSDKError (continue, no log), B succeeds -> exactly one log
    recs = []
    a = FakeEngine(exc=ClaudeSDKError("rate limit"))
    b = FakeEngine(Answer("B-ans", [("n", "u")], "rag"))
    out = await ask("q", cache=FakeCache(), engine_a=a, engine_b=b, query_logger=recs.append)
    assert out.text == "B-ans"
    assert len(recs) == 1 and recs[0]["served_by"] == "rag"


_ASK_ENV = (
    "PF_HELPER_ASK_PROVIDER",
    "PF_HELPER_ASK_MODEL",
    "PF_HELPER_ASK_BASE_URL",
    "PF_HELPER_ASK_API_KEY_ENV",
)


@pytest.fixture
def no_ask_env(monkeypatch):
    for var in _ASK_ENV:
        monkeypatch.delenv(var, raising=False)


def test_answer_config_provider_default(monkeypatch, no_ask_env):
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", dict)
    cfg = cfgmod.AnswerConfig.from_env()
    assert cfg.provider == "claude-sdk"
    assert cfg.model == "" and cfg.base_url is None and cfg.api_key_env is None


def test_answer_config_provider_env_wins(monkeypatch, no_ask_env):
    monkeypatch.setenv("PF_HELPER_ASK_PROVIDER", "Gemini")
    monkeypatch.setenv("PF_HELPER_ASK_MODEL", "from-env")
    monkeypatch.setattr(
        cfgmod.userconfig,
        "load_file_config",
        lambda: {"ask": {"provider": "claude-sdk", "model": "from-file"}},
    )
    cfg = cfgmod.AnswerConfig.from_env()
    assert cfg.provider == "gemini"  # lower-cased, env wins
    assert cfg.model == "from-env"


def test_answer_config_provider_from_file(monkeypatch, no_ask_env):
    monkeypatch.setattr(
        cfgmod.userconfig,
        "load_file_config",
        lambda: {
            "ask": {
                "provider": "openai-compatible",
                "model": "llama3.1",
                "base_url": "http://x/v1",
                "api_key_env": "X_KEY",
            }
        },
    )
    cfg = cfgmod.AnswerConfig.from_env()
    assert cfg.provider == "openai-compatible"
    assert (cfg.model, cfg.base_url, cfg.api_key_env) == ("llama3.1", "http://x/v1", "X_KEY")


def test_build_engines_claude_sdk():
    from pf_helper.answer import service
    from pf_helper.answer.engines import AgentMcpAnswerer, ContextRagAnswerer

    a, b = service._build_engines(AnswerConfig(provider="claude-sdk"), retriever=object())
    assert isinstance(a, AgentMcpAnswerer) and isinstance(b, ContextRagAnswerer)


@pytest.mark.parametrize("provider", ["openai", "gemini", "ollama", "openai-compatible"])
def test_build_engines_openai_compatible(provider):
    from pf_helper.answer import service
    from pf_helper.answer.openai_engines import OpenAiAgentAnswerer, OpenAiRagAnswerer

    a, b = service._build_engines(AnswerConfig(provider=provider, model="m"), retriever=object())
    assert isinstance(a, OpenAiAgentAnswerer) and isinstance(b, OpenAiRagAnswerer)


@pytest.mark.asyncio
async def test_unknown_provider_is_reported_not_sent_to_claude(tmp_path):
    # A typo must not quietly answer with the default provider.
    from pf_helper.config import Config

    cfg = AnswerConfig(provider="gemni", model="m", core=Config(data_dir=tmp_path))
    with pytest.raises(AnswerError, match="Unknown /ask provider") as exc:
        await ask("q", cfg, retriever=object(), cache=FakeCache())
    assert exc.value.reason == "error"


@pytest.mark.asyncio
async def test_engine_unavailable_triggers_fallback():
    from pf_helper.answer.base import EngineUnavailable

    a = FakeEngine(exc=EngineUnavailable("rate limited"))
    b = FakeEngine(Answer("B-ans", [("n", "u")], "ollama:x"))
    out = await ask("q", cache=FakeCache(), engine_a=a, engine_b=b)
    assert out.text == "B-ans" and a.calls == 1 and b.calls == 1


@pytest.mark.asyncio
async def test_ask_does_not_need_the_claude_sdk(monkeypatch):
    # Any other provider must work in an environment without claude_agent_sdk.
    from pf_helper.answer.base import EngineUnavailable

    monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)  # makes the import fail
    a = FakeEngine(exc=EngineUnavailable("rate limited"))
    b = FakeEngine(Answer("B-ans", [("n", "u")], "ollama:x"))
    out = await ask("q", cache=FakeCache(), engine_a=a, engine_b=b)
    assert out.text == "B-ans" and a.calls == 1 and b.calls == 1


def test_build_engines_claude_sdk_missing_names_the_extra(monkeypatch):
    from pf_helper.answer import service

    monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)
    monkeypatch.delitem(sys.modules, "pf_helper.answer.engines", raising=False)
    with pytest.raises(AnswerError, match="--extra bot") as exc:
        service._build_engines(AnswerConfig(provider="claude-sdk"), retriever=None)
    assert exc.value.reason == "error"


def test_setup_written_config_loads(tmp_path, monkeypatch, no_ask_env):
    # What `pf-helper setup` writes must load back through the real reader and writer.
    path = tmp_path / "config.toml"
    cfgmod.userconfig.write_file_config(
        {"ask": {"provider": "ollama", "model": "llama3.1", "base_url": None}}, path=path
    )
    monkeypatch.setattr(
        cfgmod.userconfig,
        "load_file_config",
        lambda: cfgmod.userconfig.tomllib.loads(path.read_text()),
    )
    cfg = AnswerConfig.from_env()
    assert (cfg.provider, cfg.model, cfg.base_url) == ("ollama", "llama3.1", None)


def test_answer_config_tolerates_scalar_where_table_expected(monkeypatch, no_ask_env):
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", lambda: {"ask": "not-a-table"})
    cfg = AnswerConfig.from_env()
    assert cfg.provider == "claude-sdk" and cfg.model == ""


class ThreadRecordingCache(FakeCache):
    def __init__(self, hit=None):
        super().__init__(hit)
        self.threads = []

    def get(self, q, *, fuzzy=True):
        self.threads.append(threading.get_ident())
        return super().get(q, fuzzy=fuzzy)

    def put(self, q, a):
        self.threads.append(threading.get_ident())
        super().put(q, a)


@pytest.mark.asyncio
async def test_cache_and_query_log_run_off_the_event_loop():
    # A fuzzy cache read scans up to 500 rows; on the loop it would stall every other command.
    loop_thread = threading.get_ident()
    cache = ThreadRecordingCache()
    log_threads = []
    a = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    await ask(
        "q",
        cache=cache,
        engine_a=a,
        engine_b=FakeEngine(),
        query_logger=lambda rec: log_threads.append(threading.get_ident()),
    )
    assert len(cache.threads) == 2  # one read, one write
    assert loop_thread not in cache.threads
    assert log_threads and loop_thread not in log_threads


class ClosableFake:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1

    def get(self, q, *, fuzzy=True):
        return None

    def put(self, q, a):
        pass


def _core(tmp_path):
    from pf_helper.config import Config

    return Config(data_dir=tmp_path)


def _make_index(core):
    from pathlib import Path

    from pf_helper.ingest.build import build_index
    from pf_helper.ingest.sources import FoundrySource

    build_index(core, [FoundrySource(Path(__file__).parent / "fixtures" / "foundry")])


@pytest.mark.asyncio
async def test_ask_closes_what_it_builds_itself(tmp_path, monkeypatch):
    from pf_helper.answer import service
    from pf_helper.retrieval import factory

    retriever, cache = ClosableFake(), ClosableFake()
    monkeypatch.setattr(factory, "build_retriever", lambda core: retriever)
    monkeypatch.setattr(service, "AnswerCache", lambda *args: cache)
    engine = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    monkeypatch.setattr(service, "_build_engines", lambda cfg, r: (engine, FakeEngine()))

    out = await ask("q", AnswerConfig(core=_core(tmp_path)))

    assert out.text == "A-ans"
    assert retriever.closed == 1 and cache.closed == 1


@pytest.mark.asyncio
async def test_ask_closes_what_it_builds_even_when_answering_fails(tmp_path, monkeypatch):
    from pf_helper.answer import service
    from pf_helper.retrieval import factory

    retriever, cache = ClosableFake(), ClosableFake()
    monkeypatch.setattr(factory, "build_retriever", lambda core: retriever)
    monkeypatch.setattr(service, "AnswerCache", lambda *args: cache)
    failing = FakeEngine(exc=RuntimeError("boom"))
    monkeypatch.setattr(service, "_build_engines", lambda cfg, r: (failing, FakeEngine()))

    with pytest.raises(RuntimeError):
        await ask("q", AnswerConfig(core=_core(tmp_path)))

    assert retriever.closed == 1 and cache.closed == 1


@pytest.mark.asyncio
async def test_ask_leaves_shared_resources_open():
    # The bot passes the same retriever and cache to every call; ask() must not close them.
    retriever, cache = ClosableFake(), ClosableFake()
    a = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    await ask("q", retriever=retriever, cache=cache, engine_a=a, engine_b=FakeEngine())
    assert retriever.closed == 0 and cache.closed == 0


def test_open_resources_builds_once_and_close_releases_both_files(tmp_path):
    from pf_helper.answer.service import open_resources

    core = _core(tmp_path)
    _make_index(core)

    resources = open_resources(AnswerConfig(core=core))
    try:
        assert resources.retriever.search("zzz-no-such-term", category=None, limit=3) == []
        assert resources.cache is not None
        assert resources.engine_a is not None and resources.engine_b is not None
    finally:
        resources.close()
    # Windows refuses to delete a file that still has a connection open.
    core.db_path.unlink()
    (tmp_path / "ask_cache.db").unlink()
    resources.close()  # closing twice is harmless


def test_open_resources_without_cache(tmp_path):
    from pf_helper.answer.service import open_resources

    core = _core(tmp_path)
    _make_index(core)
    resources = open_resources(AnswerConfig(cache_enabled=False, core=core))
    try:
        assert resources.cache is None
    finally:
        resources.close()


def test_open_resources_closes_the_retriever_when_engines_cannot_be_built(tmp_path, monkeypatch):
    from pf_helper.answer import service
    from pf_helper.retrieval import factory

    retriever = ClosableFake()
    monkeypatch.setattr(factory, "build_retriever", lambda core: retriever)

    def no_engines(cfg, r):
        raise AnswerError("error", "missing extra")

    monkeypatch.setattr(service, "_build_engines", no_engines)
    with pytest.raises(AnswerError):
        service.open_resources(AnswerConfig(core=_core(tmp_path)))
    assert retriever.closed == 1


def test_open_resources_leaves_a_passed_in_retriever_open_on_failure(tmp_path, monkeypatch):
    # The bot keeps serving /lookup and /search from it when /ask cannot be set up.
    from pf_helper.answer import service

    def no_engines(cfg, r):
        raise AnswerError("error", "missing extra")

    monkeypatch.setattr(service, "_build_engines", no_engines)
    retriever = ClosableFake()
    with pytest.raises(AnswerError):
        service.open_resources(AnswerConfig(core=_core(tmp_path)), retriever)
    assert retriever.closed == 0


def test_concurrency_setting_defaults_to_auto(monkeypatch):
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", dict)
    assert cfgmod.AnswerConfig.from_env().concurrency == "auto"


def test_concurrency_setting_env_wins_over_file(monkeypatch):
    # TOML gives a whole number as an int; the setting is carried as text either way.
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", lambda: {"ask": {"concurrency": 4}})
    assert cfgmod.AnswerConfig.from_env().concurrency == "4"
    monkeypatch.setenv("PF_HELPER_ASK_CONCURRENCY", "auto")
    assert cfgmod.AnswerConfig.from_env().concurrency == "auto"


# --- the engine limit: how many model calls run at once ---


class GatedEngine:
    """An engine that waits to be released, and records how many ran at the same time."""

    def __init__(self, result=None, exc=None):
        self.result, self.exc = result, exc
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.running = self.peak = self.calls = 0

    async def answer(self, question):
        self.calls += 1
        self.running += 1
        self.peak = max(self.peak, self.running)
        self.started.set()
        try:
            await self.release.wait()
            if self.exc is not None:
                raise self.exc
            return self.result
        finally:
            self.running -= 1


class QuestionCache(FakeCache):
    """Hits only for the questions it was given."""

    def __init__(self, hits):
        super().__init__()
        self.hits = hits

    def get(self, q, *, fuzzy=True):
        return self.hits.get(q)


@pytest.mark.asyncio
async def test_a_cached_answer_does_not_wait_for_a_busy_engine():
    # With a cap of 1, a cache hit must not queue behind a 20-second model call.
    limit = asyncio.Semaphore(1)
    slow = GatedEngine(Answer("slow", [("n", "u")], "agent"))
    cache = QuestionCache({"cached q": Answer("cached", [("n", "u")], "cache")})
    in_flight = asyncio.create_task(
        ask("new q", cache=cache, engine_a=slow, engine_b=FakeEngine(), engine_limit=limit)
    )
    await slow.started.wait()
    assert limit.locked()

    hit = await asyncio.wait_for(
        ask("cached q", cache=cache, engine_a=slow, engine_b=FakeEngine(), engine_limit=limit), 5
    )

    assert hit.text == "cached" and not in_flight.done()
    slow.release.set()
    assert (await in_flight).text == "slow"
    assert not limit.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [1, 2])
async def test_uncached_questions_run_no_more_than_the_limit_at_once(cap):
    limit = asyncio.Semaphore(cap)
    engine = GatedEngine(Answer("ans", [("n", "u")], "agent"))
    tasks = [
        asyncio.create_task(
            ask(
                f"q{i}",
                cache=FakeCache(),
                engine_a=engine,
                engine_b=FakeEngine(),
                engine_limit=limit,
            )
        )
        for i in range(5)
    ]
    await engine.started.wait()
    for _ in range(20):  # let every task get as far as it can
        await asyncio.sleep(0)
    assert engine.running == cap

    engine.release.set()
    answers = await asyncio.gather(*tasks)

    assert engine.peak == cap and engine.calls == 5
    assert all(a.text == "ans" for a in answers)  # the queued ones are answered too


@pytest.mark.asyncio
async def test_falling_back_from_a_to_b_keeps_the_one_slot():
    # One question is one slot: the fallback must not release it and queue again,
    # nor take a second one (which would deadlock at a cap of 1).
    limit = asyncio.Semaphore(1)
    held = []

    class Recording(FakeEngine):
        async def answer(self, question):
            held.append(limit.locked())
            return await super().answer(question)

    a = Recording(exc=ClaudeSDKError("rate limit"))
    b = Recording(Answer("B-ans", [("n", "u")], "rag"))
    out = await asyncio.wait_for(
        ask("q", cache=FakeCache(), engine_a=a, engine_b=b, engine_limit=limit), 5
    )
    assert out.text == "B-ans" and held == [True, True]
    assert not limit.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        ClaudeSDKError("both engines fail"),  # -> AnswerError("quota")
        CLINotFoundError("not installed"),  # -> AnswerError("auth")
        AnswerError("error", "misconfigured"),
        RuntimeError("unexpected"),
    ],
    ids=["quota", "auth", "answer-error", "unexpected"],
)
async def test_the_slot_is_released_when_an_engine_raises(exc):
    limit = asyncio.Semaphore(1)
    with pytest.raises((AnswerError, RuntimeError)):
        await ask(
            "q",
            cache=FakeCache(),
            engine_a=FakeEngine(exc=exc),
            engine_b=FakeEngine(exc=exc),
            engine_limit=limit,
        )
    assert not limit.locked()
    ok = FakeEngine(Answer("ok", [("n", "u")], "agent"))  # and the next question gets it
    out = await asyncio.wait_for(
        ask("q", cache=FakeCache(), engine_a=ok, engine_b=FakeEngine(), engine_limit=limit), 5
    )
    assert out.text == "ok"


@pytest.mark.asyncio
async def test_cache_write_and_query_log_happen_after_the_slot_is_released():
    limit = asyncio.Semaphore(1)
    held = {}

    class Cache(FakeCache):
        def put(self, q, a):
            held["put"] = limit.locked()

    a = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    await ask(
        "q",
        cache=Cache(),
        engine_a=a,
        engine_b=FakeEngine(),
        engine_limit=limit,
        query_logger=lambda rec: held.setdefault("log", limit.locked()),
    )
    assert held == {"put": False, "log": False}


@pytest.mark.asyncio
async def test_fresh_skips_the_cache_and_still_takes_a_slot():
    limit = asyncio.Semaphore(1)
    held = []

    class Recording(FakeEngine):
        async def answer(self, question):
            held.append(limit.locked())
            return await super().answer(question)

    cache = FakeCache(hit=Answer("cached", [("n", "u")], "cache"))
    a = Recording(Answer("fresh-ans", [("n", "u")], "agent"))
    out = await ask(
        "q", cache=cache, engine_a=a, engine_b=FakeEngine(), fresh=True, engine_limit=limit
    )
    assert out.text == "fresh-ans" and held == [True]


# --- separate state directory ---


def _split_core(tmp_path):
    from pf_helper.config import Config

    # The state dir is two levels deep and absent: it must be created on first write.
    return Config(data_dir=tmp_path / "data", state_dir=tmp_path / "vol" / "state")


def _files(directory):
    return sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*"))


@pytest.mark.asyncio
async def test_cache_and_query_log_go_to_the_state_dir_and_the_index_stays_put(tmp_path):
    import json

    from pf_helper.answer.cache import index_version
    from pf_helper.answer.service import open_resources

    core = _split_core(tmp_path)
    _make_index(core)
    data_before = _files(core.data_dir)
    cfg = AnswerConfig(core=core)  # query log on: the default, whatever the environment says
    answer = Answer("A-ans", [("n", "u")], "agent")

    resources = open_resources(cfg)
    try:
        # The cache stamps rows with the version of the index in the DATA dir. Pointed at
        # the state dir it would read "missing" for ever and never notice a re-ingest.
        assert resources.cache.index_db_path == core.db_path
        await ask(
            "how does heal work",
            cfg,
            retriever=resources.retriever,
            cache=resources.cache,
            engine_a=FakeEngine(answer),
            engine_b=FakeEngine(),
        )
        assert resources.cache.get("how does heal work").text == "A-ans"
    finally:
        resources.close()

    assert _files(core.state_dir) == ["ask_cache.db", "ask_queries.jsonl"]
    assert _files(core.data_dir) == data_before
    record = json.loads((core.state_dir / "ask_queries.jsonl").read_text(encoding="utf-8"))
    assert record["index_version"] == index_version(core.db_path) != "missing"


@pytest.mark.asyncio
async def test_ask_works_over_a_read_only_data_dir_when_state_is_elsewhere(tmp_path, monkeypatch):
    import os
    import stat

    from pf_helper.answer import service

    core = _split_core(tmp_path)
    _make_index(core)
    data_before = _files(core.data_dir)
    engine = FakeEngine(Answer("A-ans", [("n", "u")], "agent"))
    monkeypatch.setattr(service, "_build_engines", lambda cfg, r: (engine, FakeEngine()))

    # The index file can be made read-only everywhere. A directory can only be made so on
    # POSIX (Windows ignores the bit, and so does root), so the listing check below is what
    # holds on every platform: nothing may appear next to the index.
    core.db_path.chmod(stat.S_IREAD)
    if os.name == "posix":
        core.data_dir.chmod(stat.S_IREAD | stat.S_IEXEC)
    try:
        # ask() opens the index, the cache and the query log itself here, as a caller
        # without shared resources does.
        first = await ask("how does heal work", AnswerConfig(core=core))
        second = await ask("how does heal work", AnswerConfig(core=core))
    finally:
        core.data_dir.chmod(stat.S_IRWXU)
        core.db_path.chmod(stat.S_IREAD | stat.S_IWRITE)

    assert first.text == second.text == "A-ans"
    assert engine.calls == 1  # the second came from the cache in the state dir
    assert _files(core.data_dir) == data_before
    log = (core.state_dir / "ask_queries.jsonl").read_text(encoding="utf-8")
    assert len(log.splitlines()) == 2


def test_without_a_state_dir_the_cache_is_where_it_always_was(tmp_path):
    from pf_helper.answer.service import open_resources

    core = _core(tmp_path)
    _make_index(core)
    resources = open_resources(AnswerConfig(core=core))
    resources.close()
    assert (tmp_path / "ask_cache.db").is_file()
