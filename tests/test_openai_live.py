"""Opt-in live smoke test for the OpenAI-compatible engines.

Skipped unless PF_HELPER_TEST_ASK_MODEL is set. Run it deliberately, for example:

    PF_HELPER_TEST_ASK_PROVIDER=ollama PF_HELPER_TEST_ASK_MODEL=llama3.1 uv run pytest -m live

Local Ollama is free and needs no key. For a hosted provider, also set its API key variable
(GEMINI_API_KEY, OPENAI_API_KEY, ...). PF_HELPER_TEST_ASK_BASE_URL overrides the address.
"""

import os

import pytest

pytestmark = pytest.mark.live

_MODEL = os.environ.get("PF_HELPER_TEST_ASK_MODEL")


@pytest.mark.skipif(not _MODEL, reason="set PF_HELPER_TEST_ASK_MODEL to run the live test")
@pytest.mark.asyncio
async def test_live_rag_and_agent():
    from pf_helper.answer.config import AnswerConfig
    from pf_helper.answer.openai_engines import OpenAiAgentAnswerer, OpenAiRagAnswerer
    from pf_helper.retrieval.factory import build_retriever

    cfg = AnswerConfig(
        provider=os.environ.get("PF_HELPER_TEST_ASK_PROVIDER", "ollama"),
        model=_MODEL,
        base_url=os.environ.get("PF_HELPER_TEST_ASK_BASE_URL"),
    )
    if not cfg.core.db_path.exists():
        pytest.skip("no rules index built (run `pf-helper ingest`)")
    retriever = build_retriever(cfg.core)

    rag = await OpenAiRagAnswerer(retriever, cfg).answer("How does flanking work?")
    assert rag.text.strip()
    assert rag.sources

    agent = await OpenAiAgentAnswerer(retriever, cfg).answer("How does flanking work?")
    assert agent.text.strip()
    assert agent.sources  # >=1 source collected -> a tool was actually called
