import pytest
from claude_agent_sdk import ClaudeSDKError, CLINotFoundError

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
    a = FakeEngine(exc=ClaudeSDKError("rate limit"))
    b = FakeEngine(exc=ClaudeSDKError("overloaded"))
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


# --- failure classification: the reply must name the real cause -------------


def _result_error(status=None, result=None, subtype="success", errors=None):
    from claude_agent_sdk import ResultError

    data = {"subtype": subtype, "result": result, "errors": errors or []}
    if status is not None:
        data["api_error_status"] = status
    return ResultError("Claude Code returned an error result", data=data, exit_code=1)


@pytest.mark.asyncio
async def test_401_result_raises_auth_and_skips_engine_b():
    a = FakeEngine(exc=_result_error(401, "API Error: 401 authentication_error"))
    b = FakeEngine(Answer("B-ans", [("n", "u")], "rag"))
    with pytest.raises(AnswerError) as ei:
        await ask("q", cache=FakeCache(), engine_a=a, engine_b=b)
    assert ei.value.reason == "auth"
    assert "401" in str(ei.value)  # the CLI's own text is surfaced
    assert b.calls == 0  # auth would fail identically on B


@pytest.mark.asyncio
async def test_not_logged_in_text_raises_auth():
    from claude_agent_sdk import ProcessError

    a = FakeEngine(exc=ProcessError("Not logged in · Please run /login", exit_code=1))
    with pytest.raises(AnswerError) as ei:
        await ask("q", cache=FakeCache(), engine_a=a, engine_b=FakeEngine())
    assert ei.value.reason == "auth"


@pytest.mark.asyncio
async def test_rate_limited_on_both_engines_raises_quota():
    a = FakeEngine(exc=_result_error(429, "API Error: 429 rate_limit_error"))
    b = FakeEngine(exc=_result_error(529, "API Error: 529 overloaded_error"))
    recs = []
    with pytest.raises(AnswerError) as ei:
        await ask("q", cache=FakeCache(), engine_a=a, engine_b=b, query_logger=recs.append)
    assert ei.value.reason == "quota"
    assert a.calls == 1 and b.calls == 1
    assert recs[-1]["served_by"] == "error:quota"


@pytest.mark.asyncio
async def test_unclassified_failure_raises_error_with_detail():
    a = FakeEngine(exc=ClaudeSDKError("Command failed with exit code 1"))
    b = FakeEngine(
        exc=_result_error(
            None, "API Error: 500 internal server error", subtype="error_during_execution"
        )
    )
    recs = []
    with pytest.raises(AnswerError) as ei:
        await ask("q", cache=FakeCache(), engine_a=a, engine_b=b, query_logger=recs.append)
    assert ei.value.reason == "error"
    assert "API Error: 500 internal server error" in str(ei.value)  # last failure's detail
    assert recs[-1]["served_by"] == "error:error"


@pytest.mark.asyncio
async def test_quota_then_generic_error_is_not_reported_as_quota():
    a = FakeEngine(exc=_result_error(429, "API Error: 429 rate_limit_error"))
    b = FakeEngine(exc=ClaudeSDKError("Command failed with exit code 1"))
    with pytest.raises(AnswerError) as ei:
        await ask("q", cache=FakeCache(), engine_a=a, engine_b=b)
    assert ei.value.reason == "error"


def test_error_detail_is_single_line_and_capped():
    from pf_helper.answer.service import _error_detail

    assert _error_detail(ClaudeSDKError("first line\nsecond")) == "first line"
    long = _error_detail(ClaudeSDKError("x" * 500))
    assert len(long) == 200 and long.endswith("...")
    e = _result_error(None, None, subtype="error_max_turns", errors=["hit max turns"])
    assert _error_detail(e) == "hit max turns"  # errors[] used when result prose is absent
