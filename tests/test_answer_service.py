import sys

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
