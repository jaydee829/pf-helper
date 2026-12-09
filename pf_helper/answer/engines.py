"""LLM answering engines over the Claude Agent SDK (subscription auth).

A = AgentMcpAnswerer: agent searches via in-process tools wrapping the Retriever.
B = ContextRagAnswerer: one tool-less query over retrieved entries (cheaper).
Both ground answers in the local index and return AON sources.
"""

from __future__ import annotations

import asyncio
import json

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    TextBlock,
    create_sdk_mcp_server,
    query,
    tool,
)

from pf_helper.answer.base import Answer, Answerer, EngineUnavailable
from pf_helper.answer.prompts import SYS_AGENT as _SYS_AGENT
from pf_helper.answer.prompts import SYS_RAG as _SYS_RAG
from pf_helper.answer.prompts import agent_prompt, rag_prompt
from pf_helper.answer.tools import (
    GET_ENTRY_DESCRIPTION,
    GET_ENTRY_PARAMETERS,
    SEARCH_DESCRIPTION,
    SEARCH_PARAMETERS,
    get_entry_payload,
    retrieve_details,
    search_payload,
)
from pf_helper.retrieval.base import Retriever


def _locked_down_options(**kwargs) -> ClaudeAgentOptions:
    """Options for answering untrusted Discord text: the agent gets nothing from the host.

    Left at the SDK defaults, the CLI's built-in tools stay available, so a question
    could ask the agent to read local files (such as the config holding the bot token).
    """
    return ClaudeAgentOptions(
        tools=[],  # no built-ins (Read, Bash, WebFetch, ...); MCP tools are unaffected
        setting_sources=[],  # ignore the host's settings, CLAUDE.md, skills and hooks
        strict_mcp_config=True,  # only the MCP servers passed here; no user or claude.ai ones
        env={"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},  # keep the host's memory out of the prompt
        **kwargs,
    )


async def _collect_text(prompt: str, options: ClaudeAgentOptions) -> str:
    parts: list[str] = []
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, TextBlock):
                    parts.append(block.text)
    return "".join(parts).strip()


class ContextRagAnswerer(Answerer):
    """Engine B: retrieve top-k locally, answer in one tool-less SDK query."""

    def __init__(self, retriever: Retriever, limit: int = 6):
        self._retriever = retriever
        self._limit = limit

    async def answer(self, question: str) -> Answer:
        details = await asyncio.to_thread(retrieve_details, self._retriever, question, self._limit)
        if not details:
            return Answer(text="No matching rules entry found.", sources=[], engine="rag")
        prompt = rag_prompt(details, question)
        options = _locked_down_options(system_prompt=_SYS_RAG, max_turns=1)
        text = (await _collect_text(prompt, options)).strip()
        if not text:
            # Nothing to post. As the last engine in the chain, failing here gets the
            # caller the "try /lookup or /search" reply instead of an empty message.
            raise EngineUnavailable("The /ask model returned an empty answer.")
        sources = [(d.name, d.source_url) for d in details]
        return Answer(text=text, sources=sources, engine="rag")


class AgentMcpAnswerer(Answerer):
    """Engine A: the agent searches via in-process tools wrapping the Retriever."""

    def __init__(self, retriever: Retriever, max_turns: int = 6):
        self._retriever = retriever
        self._max_turns = max_turns

    def _build_tools(self):
        """Return (search_callable, get_callable, sources_dict).

        The callables are plain async functions (directly testable); the same
        logic is registered as SDK tools in answer(). `sources` is populated as
        the callables run, so Answer.sources reflects what the agent looked up.
        """
        retriever = self._retriever
        sources: dict[str, str] = {}

        async def do_search(args):
            # The SDK awaits these on the event loop; the index query itself is blocking.
            payload = await asyncio.to_thread(
                search_payload, retriever, sources, args["query"], args.get("category"), args
            )
            return {"content": [{"type": "text", "text": json.dumps(payload)}]}

        async def do_get(args):
            payload = await asyncio.to_thread(
                get_entry_payload,
                retriever,
                sources,
                args.get("name"),
                args.get("category"),
                args.get("id"),
            )
            text = json.dumps(payload) if payload is not None else "null"
            return {"content": [{"type": "text", "text": text}]}

        return do_search, do_get, sources

    async def answer(self, question: str) -> Answer:
        do_search, do_get, sources = self._build_tools()
        search_tool = tool("search", SEARCH_DESCRIPTION, SEARCH_PARAMETERS)(do_search)
        get_tool = tool("get_entry", GET_ENTRY_DESCRIPTION, GET_ENTRY_PARAMETERS)(do_get)
        server = create_sdk_mcp_server(name="pf2e", tools=[search_tool, get_tool])
        options = _locked_down_options(
            system_prompt=_SYS_AGENT,
            max_turns=self._max_turns,
            mcp_servers={"pf2e": server},
            allowed_tools=["mcp__pf2e__search", "mcp__pf2e__get_entry"],
        )
        text = (await _collect_text(agent_prompt(question), options)).strip()
        if not text:
            # Ran out of turns still calling tools, or said nothing: fall back to engine B.
            raise EngineUnavailable("The /ask agent produced no answer.")
        return Answer(text=text, sources=list(sources.items()), engine="agent")
