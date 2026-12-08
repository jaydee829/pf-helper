"""LLM answering engines for any OpenAI-compatible chat endpoint. Optional `openai` extra.

One engine pair serves OpenAI, Gemini, OpenRouter, Ollama and any other server that accepts
OpenAI's chat-completions request (see ENDPOINTS in pf_helper/answer/config.py).

`openai` is imported lazily so this module imports without the extra installed. API keys
are read from environment variables and never stored.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os

from pf_helper.answer.base import (
    Answer,
    Answerer,
    AnswerError,
    EngineUnavailable,
)
from pf_helper.answer.config import ENDPOINTS, PROVIDERS, AnswerConfig, Endpoint
from pf_helper.answer.tools import get_entry_payload, retrieve_details, search_payload
from pf_helper.extras import install_hint
from pf_helper.retrieval.base import Retriever

_log = logging.getLogger(__name__)

_ENTRY_TEXT_CAP = 1500
_MAX_TURNS = 6

_SYS_RAG = (
    "You are a Pathfinder 2e rules assistant. Answer the question using ONLY the "
    "provided entries. Cite each entry's AON link. If the entries do not cover it, "
    "say no matching rules entry was found. Be concise; this is for Discord."
)
_SYS_AGENT = (
    "You are a Pathfinder 2e rules assistant. Use the `search` and `get_entry` tools "
    "to ground every answer in the rules index. Cite each referenced entry's AON "
    "link (its source_url). If nothing matches, say so. Be concise; this is for Discord."
)

_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search PF2e rules; returns name/category/excerpt/source_url.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "category": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_entry",
            "description": "Get the full PF2e entry by exact name.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "category": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
]


def _endpoint(cfg: AnswerConfig) -> Endpoint:
    """Resolve the configured provider to an address and key variable, or say what is missing."""
    preset = ENDPOINTS.get(cfg.provider)
    if preset is None:
        raise AnswerError(
            "error", f"Unknown /ask provider {cfg.provider!r}. Use one of: {', '.join(PROVIDERS)}."
        )
    if not cfg.model:
        raise AnswerError("error", "Set PF_HELPER_ASK_MODEL (or [ask] model).")
    endpoint = Endpoint(cfg.base_url or preset.base_url, cfg.api_key_env or preset.api_key_env)
    if cfg.provider == "openai-compatible" and not endpoint.base_url:
        raise AnswerError(
            "error",
            "provider=openai-compatible needs PF_HELPER_ASK_BASE_URL (or [ask] base_url).",
        )
    return endpoint


class _Chat:
    """A client for the configured endpoint, open for the length of one answer."""

    def __init__(self, cfg: AnswerConfig):
        endpoint = _endpoint(cfg)
        try:
            import openai
        except ImportError as exc:  # ModuleNotFoundError or a partial/corrupt install
            raise AnswerError(
                "error",
                f"provider={cfg.provider} needs the openai extra: {install_hint('bot', 'openai')}.",
            ) from exc
        self._key_env = endpoint.api_key_env
        api_key = os.environ.get(self._key_env, "") if self._key_env else ""
        if self._key_env and not api_key:
            raise AnswerError("auth", f"`/ask` needs an API key: set `{self._key_env}`.")
        self._openai = openai
        self._model = cfg.model
        # A local server ignores the key, but the client will not start without one.
        self._client = openai.AsyncOpenAI(
            api_key=api_key or "not-needed", base_url=endpoint.base_url
        )

    async def __aenter__(self) -> _Chat:
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self._client.close()

    async def complete(self, messages: list, tools: list | None = None):
        """Send one chat request and return the reply message, translating provider errors.

        Only the failures that need their own message are named. Everything else (rate
        limits, outages, timeouts) falls back to the next engine.
        """
        openai = self._openai
        kwargs: dict = {"model": self._model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        try:
            resp = await self._client.chat.completions.create(**kwargs)
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise AnswerError("auth", self._key_hint()) from exc
        except (
            openai.NotFoundError,
            openai.BadRequestError,
            openai.UnprocessableEntityError,
        ) as exc:
            if getattr(exc, "code", None) == "context_length_exceeded":
                # OpenAI's code for a prompt that is too long. The fallback engine sends less.
                raise EngineUnavailable(str(exc)) from exc
            _log.warning("/ask provider rejected the request: %s", exc)
            if tools:
                # The rejection may be about the tools rather than the request: a model
                # without tool support (common with local ones) refuses them outright.
                # The single-shot engine sends none, so let it try before giving up.
                raise EngineUnavailable(f"rejected a request carrying tools: {exc}") from exc
            raise AnswerError(
                "error",
                "The /ask provider rejected the request. Check the model name "
                "(PF_HELPER_ASK_MODEL or [ask] model); the bot's log has the provider's reason.",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - rate limits, outages, timeouts: try the next engine
            raise EngineUnavailable(f"{type(exc).__name__}: {exc}") from exc
        if not getattr(resp, "choices", None):
            # Some providers report a failure inside a reply that looks successful.
            raise EngineUnavailable("The /ask provider returned no answer.")
        return resp.choices[0].message

    def _key_hint(self) -> str:
        if self._key_env:
            return f"The /ask provider refused the API key in `{self._key_env}`."
        return (
            "The /ask provider wants an API key. Name the variable that holds it in "
            "PF_HELPER_ASK_API_KEY_ENV (or [ask] api_key_env)."
        )


class OpenAiRagAnswerer(Answerer):
    """Fallback: retrieve top-k locally, answer in one chat request."""

    def __init__(self, retriever: Retriever, cfg: AnswerConfig, limit: int = 6):
        self._retriever, self._cfg, self._limit = retriever, cfg, limit

    async def answer(self, question: str) -> Answer:
        # "rag"/"agent" as the Claude engines use, plus the provider: the bot's footer and
        # the query log then say which engine answered, and a silent fallback is visible.
        engine = f"rag:{self._cfg.provider}"
        async with _Chat(self._cfg) as chat:
            details = await asyncio.to_thread(
                retrieve_details, self._retriever, question, self._limit
            )
            if not details:
                return Answer(text="No matching rules entry found.", sources=[], engine=engine)
            context = "\n\n".join(
                f"## {d.name} ({d.category}) — {d.source_url}\n{d.text[:_ENTRY_TEXT_CAP]}"
                for d in details
            )
            messages = [
                {"role": "system", "content": _SYS_RAG},
                {"role": "user", "content": f"Entries:\n{context}\n\nQuestion: {question}"},
            ]
            msg = await chat.complete(messages)
        text = (msg.content or "").strip()
        if not text:
            # Nothing to post. As the last engine in the chain, failing here gets the
            # caller the "try /lookup or /search" reply instead of an empty message.
            raise EngineUnavailable("The /ask provider returned an empty answer.")
        return Answer(text=text, sources=[(d.name, d.source_url) for d in details], engine=engine)


class OpenAiAgentAnswerer(Answerer):
    """Primary: the model drives the search/get_entry tools in a bounded loop."""

    def __init__(self, retriever: Retriever, cfg: AnswerConfig, max_turns: int = _MAX_TURNS):
        self._retriever, self._cfg, self._max_turns = retriever, cfg, max_turns

    def _run_tool(self, name: str, args: dict, sources: dict[str, str]) -> object:
        if name == "search":
            return search_payload(
                self._retriever, sources, args.get("query", ""), args.get("category")
            )
        if name == "get_entry":
            return get_entry_payload(
                self._retriever, sources, args.get("name", ""), args.get("category")
            )
        return None

    async def answer(self, question: str) -> Answer:
        engine = f"agent:{self._cfg.provider}"
        sources: dict[str, str] = {}
        messages: list = [
            {"role": "system", "content": _SYS_AGENT},
            {"role": "user", "content": question},
        ]
        text = ""
        async with _Chat(self._cfg) as chat:
            for _ in range(self._max_turns):
                msg = await chat.complete(messages, tools=_TOOLS)
                tool_calls = msg.tool_calls or []
                if not tool_calls:
                    text = (msg.content or "").strip()
                    break
                # Send the reply back exactly as received. Gemini rejects the next request
                # unless each tool call still carries the extra fields it arrived with.
                messages.append(msg)
                for tc in tool_calls:
                    try:  # models occasionally emit malformed tool-call arguments
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    payload = await asyncio.to_thread(
                        self._run_tool, tc.function.name, args, sources
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.function.name,
                            "content": json.dumps(payload),
                        }
                    )
        if not text:
            # Exhausted max_turns still calling tools, or an empty final answer —
            # treat as a transient miss so the service falls back to the RAG engine.
            raise EngineUnavailable("The /ask agent produced no answer (tool-loop exhausted).")
        return Answer(text=text, sources=list(sources.items()), engine=engine)
