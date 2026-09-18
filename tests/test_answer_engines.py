import pytest

from pf_helper.answer.engines import ContextRagAnswerer
from pf_helper.models import EntryDetail, SearchHit


class FakeRetriever:
    def __init__(self, hits, details):
        self._hits = hits
        self._details = details
        self.searched = None

    def search(self, query, category, limit):
        self.searched = (query, category, limit)
        return self._hits

    def get(self, name, category):
        return self._details.get(name)


def _patch_query(monkeypatch, captured, reply="ANSWER"):
    """Patch claude_agent_sdk.query (imported into engines) with a fake async gen."""
    from claude_agent_sdk import AssistantMessage, TextBlock

    async def fake_query(prompt, options=None):
        captured["prompt"] = prompt
        captured["options"] = options
        yield AssistantMessage(content=[TextBlock(text=reply)], model="claude-sonnet-4-6")

    monkeypatch.setattr("pf_helper.answer.engines.query", fake_query)


@pytest.mark.asyncio
async def test_rag_uses_retriever_and_returns_sources(monkeypatch):
    hit = SearchHit(
        id="condition:frightened",
        name="Frightened",
        category="condition",
        excerpt="...",
        source_url="https://2e.aonprd.com/Conditions.aspx?ID=1",
    )
    detail = EntryDetail(
        id="condition:frightened",
        name="Frightened",
        category="condition",
        text="You take a status penalty...",
        source_url=hit.source_url,
    )
    r = FakeRetriever([hit], {"Frightened": detail})
    captured = {}
    _patch_query(monkeypatch, captured, reply="Frightened gives a status penalty.")

    answer = await ContextRagAnswerer(r).answer("what is frightened")

    assert r.searched[0] == "what is frightened"
    assert answer.text == "Frightened gives a status penalty."
    assert answer.sources == [("Frightened", "https://2e.aonprd.com/Conditions.aspx?ID=1")]
    assert answer.engine == "rag"
    assert "You take a status penalty" in captured["prompt"]  # full entry text fed as context


@pytest.mark.asyncio
async def test_rag_no_hits_returns_no_match(monkeypatch):
    r = FakeRetriever([], {})
    captured = {}
    _patch_query(monkeypatch, captured)
    answer = await ContextRagAnswerer(r).answer("nonsense")
    assert answer.sources == []
    assert "no matching" in answer.text.lower()


@pytest.mark.asyncio
async def test_agent_returns_text(monkeypatch):
    r = FakeRetriever([], {})
    captured = {}
    _patch_query(monkeypatch, captured, reply="Per the rules, yes.")
    from pf_helper.answer.engines import AgentMcpAnswerer

    answer = await AgentMcpAnswerer(r).answer("can I do X?")
    assert answer.text == "Per the rules, yes."
    assert answer.engine == "agent"
    opts = captured["options"]
    assert "pf2e" in opts.mcp_servers
    assert set(opts.allowed_tools) == {"mcp__pf2e__search", "mcp__pf2e__get_entry"}


@pytest.mark.asyncio
async def test_agent_tool_functions_record_sources(monkeypatch):
    hit = SearchHit(
        id="spell:heal",
        name="Heal",
        category="spell",
        excerpt="heal...",
        source_url="https://2e.aonprd.com/Spells.aspx?ID=1",
    )
    detail = EntryDetail(
        id="spell:heal",
        name="Heal",
        category="spell",
        text="Heal a creature.",
        source_url=hit.source_url,
    )
    r = FakeRetriever([hit], {"Heal": detail})
    from pf_helper.answer.engines import AgentMcpAnswerer

    eng = AgentMcpAnswerer(r)
    search_fn, get_fn, sources = eng._build_tools()  # plain callables + the sources sink
    out = await search_fn({"query": "heal", "category": ""})
    assert "Heal" in out["content"][0]["text"]
    assert ("Heal", hit.source_url) in sources.items()
    out2 = await get_fn({"name": "Heal", "category": "spell"})
    assert "Heal a creature." in out2["content"][0]["text"]


# --- _collect_text: error / empty results must raise so ask() can fall back --


def _result(is_error, subtype="success", result=None, errors=None):
    from claude_agent_sdk import ResultMessage

    return ResultMessage(
        subtype=subtype,
        duration_ms=1,
        duration_api_ms=1,
        is_error=is_error,
        num_turns=1,
        session_id="s",
        result=result,
        errors=errors,
    )


def _patch_query_messages(monkeypatch, messages):
    async def fake_query(prompt, options=None):
        for m in messages:
            yield m

    monkeypatch.setattr("pf_helper.answer.engines.query", fake_query)


@pytest.mark.asyncio
async def test_error_result_raises_sdk_error(monkeypatch):
    from claude_agent_sdk import AssistantMessage, ClaudeSDKError, TextBlock

    from pf_helper.answer.engines import ContextRagAnswerer

    hit = SearchHit(id="c:x", name="X", category="condition", excerpt="..", source_url="u")
    detail = EntryDetail(id="c:x", name="X", category="condition", text="t", source_url="u")
    _patch_query_messages(
        monkeypatch,
        [
            AssistantMessage(content=[TextBlock(text="partial")], model="m"),
            _result(True, subtype="error_during_execution", result="API Error: 500"),
        ],
    )
    with pytest.raises(ClaudeSDKError, match="error_during_execution.*API Error: 500"):
        await ContextRagAnswerer(FakeRetriever([hit], {"X": detail})).answer("q")


@pytest.mark.asyncio
async def test_empty_answer_raises_sdk_error(monkeypatch):
    from claude_agent_sdk import ClaudeSDKError

    from pf_helper.answer.engines import AgentMcpAnswerer

    _patch_query_messages(monkeypatch, [_result(False)])  # no assistant text at all
    with pytest.raises(ClaudeSDKError, match="empty answer"):
        await AgentMcpAnswerer(FakeRetriever([], {})).answer("q")


@pytest.mark.asyncio
async def test_cli_stderr_is_forwarded_to_logger(monkeypatch):
    from pf_helper.answer.engines import AgentMcpAnswerer

    captured = {}
    _patch_query(monkeypatch, captured, reply="ok")
    await AgentMcpAnswerer(FakeRetriever([], {})).answer("q")
    assert callable(captured["options"].stderr)
