"""The ask() orchestrator: cache -> engine A -> engine B, with graceful failure."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from pf_helper.answer.base import Answer, Answerer, AnswerError, EngineUnavailable
from pf_helper.answer.cache import AnswerCache, index_version
from pf_helper.answer.config import AnswerConfig
from pf_helper.answer.querylog import log_query
from pf_helper.retrieval.base import Retriever

_log = logging.getLogger(__name__)


def _build_engines(cfg: AnswerConfig, retriever: Retriever) -> tuple[Answerer, Answerer]:
    """Return (primary, fallback) answerers for the configured provider."""
    if cfg.provider != "claude-sdk":
        # Every other provider is an OpenAI-compatible endpoint; an unknown name is
        # reported by the engine when it answers.
        from pf_helper.answer.openai_engines import OpenAiAgentAnswerer, OpenAiRagAnswerer

        return OpenAiAgentAnswerer(retriever, cfg), OpenAiRagAnswerer(retriever, cfg)
    try:
        from pf_helper.answer.engines import AgentMcpAnswerer, ContextRagAnswerer
    except ImportError as exc:
        raise AnswerError(
            "error", "provider=claude-sdk needs the extra: `uv sync --extra bot`."
        ) from exc

    return AgentMcpAnswerer(retriever), ContextRagAnswerer(retriever)


def _build_cache(cfg: AnswerConfig) -> AnswerCache | None:
    """Open the answer cache the config asks for, or None when it is switched off."""
    if not cfg.cache_enabled:
        return None
    return AnswerCache(
        cfg.core.data_dir / "ask_cache.db",
        cfg.core.db_path,
        cfg.cache_ttl_days,
        cfg.cache_max,
        cfg.cache_similarity,
    )


@dataclass
class AnswerResources:
    """What `ask()` needs that is worth building once and reusing for every question.

    A long-running caller (the Discord bot) opens these at start, passes them to each
    `ask()` call, and closes them at shutdown. Without that, every question opens two
    SQLite connections of its own.
    """

    retriever: Retriever
    cache: AnswerCache | None
    engine_a: Answerer
    engine_b: Answerer

    def close(self) -> None:
        """Close the index and cache connections. Safe to call twice."""
        self.retriever.close()
        if self.cache is not None:
            self.cache.close()


def open_resources(cfg: AnswerConfig, retriever: Retriever | None = None) -> AnswerResources:
    """Build the cache and engines for `cfg`. The caller must `close()` the result.

    Args:
        cfg: Provider, engine and cache settings.
        retriever: An already-open retriever to answer from. The result takes it over,
            so closing the result closes it. Built from `cfg` when not given.

    Raises:
        AnswerError: The configured provider's engines cannot be built (a missing extra).
            A retriever that was passed in is left open; one built here is closed.
    """
    own_retriever = retriever is None
    if retriever is None:
        from pf_helper.retrieval.factory import build_retriever

        retriever = build_retriever(cfg.core)
    try:
        engine_a, engine_b = _build_engines(cfg, retriever)
        cache = _build_cache(cfg)
    except BaseException:
        if own_retriever:
            retriever.close()
        raise
    return AnswerResources(retriever, cache, engine_a, engine_b)


def _claude_sdk_errors() -> tuple[type[Exception], type[Exception]]:
    """Return the Claude SDK's (CLINotFoundError, ClaudeSDKError), or stand-ins without it.

    The SDK is only needed for provider="claude-sdk", so `ask()` must not require it
    for other providers. The stand-ins are never raised, so they never match.
    """
    try:
        from claude_agent_sdk import ClaudeSDKError, CLINotFoundError
    except ImportError:

        class _NeverRaised(Exception):
            pass

        return _NeverRaised, _NeverRaised
    return CLINotFoundError, ClaudeSDKError


async def ask(
    question: str,
    cfg: AnswerConfig | None = None,
    *,
    retriever: Retriever | None = None,
    cache: AnswerCache | None = None,
    engine_a: Answerer | None = None,
    engine_b: Answerer | None = None,
    fuzzy: bool = True,
    fresh: bool = False,
    query_logger: Callable[[dict], None] | None = None,
) -> Answer:
    """Answer a question. Tries cache, then engine A, then engine B.

    fuzzy=False suspends the lexical cache layer (exact cache + agent only);
    fresh=True bypasses the cache read entirely (forces a new agent answer).
    Raises AnswerError(reason='auth') if Claude is not signed in, or
    AnswerError(reason='quota') if every engine failed (e.g. rate-limited).
    Dependencies are injectable for testing; defaults are built from cfg.

    A long-running caller should pass the fields of one `open_resources()` result on
    every call. Whatever is not passed is built here and closed again before returning.
    The cache and the query log are blocking, so they run on worker threads.
    """
    cfg = cfg or AnswerConfig.from_env()
    own_retriever: Retriever | None = None
    own_cache: AnswerCache | None = None
    try:
        if engine_a is None or engine_b is None:
            if retriever is None:
                from pf_helper.retrieval.factory import build_retriever

                retriever = own_retriever = build_retriever(cfg.core)
            built_a, built_b = _build_engines(cfg, retriever)
            engine_a = engine_a or built_a
            engine_b = engine_b or built_b

        if cache is None:
            cache = own_cache = _build_cache(cfg)

        if query_logger is None and cfg.query_log_enabled:
            log_path = cfg.core.data_dir / "ask_queries.jsonl"
            query_logger = lambda rec: log_query(log_path, rec)  # noqa: E731

        return await _answer(
            question,
            cfg,
            cache,
            engine_a,
            engine_b,
            fuzzy=fuzzy,
            fresh=fresh,
            query_logger=query_logger,
        )
    finally:
        if own_retriever is not None:
            own_retriever.close()
        if own_cache is not None:
            own_cache.close()


async def _answer(
    question: str,
    cfg: AnswerConfig,
    cache: AnswerCache | None,
    engine_a: Answerer,
    engine_b: Answerer,
    *,
    fuzzy: bool,
    fresh: bool,
    query_logger: Callable[[dict], None] | None,
) -> Answer:
    """Run one question through the cache and the engines. See `ask()`."""
    cli_not_found, sdk_error = _claude_sdk_errors()

    def _write_log(served_by: str, ans: Answer | None) -> None:
        query_logger(
            {
                "ts": datetime.now(UTC).isoformat(),
                "question": question,
                "served_by": served_by,
                "match_score": ans.match_score if ans else None,
                "matched_question": ans.matched_question if ans else None,
                "threshold": cfg.cache_similarity,
                "fuzzy": fuzzy,
                "fresh": fresh,
                "index_version": index_version(cfg.core.db_path),
            }
        )

    async def _log_query(served_by: str, ans: Answer | None = None) -> None:
        if query_logger is not None:
            await asyncio.to_thread(_write_log, served_by, ans)

    if cache is not None and not fresh:
        hit = await asyncio.to_thread(cache.get, question, fuzzy=fuzzy)
        if hit is not None:
            await _log_query(hit.engine, hit)
            return hit

    order = {"a": [engine_a], "b": [engine_b]}.get(cfg.engine, [engine_a, engine_b])
    last_error: Exception | None = None
    for engine in order:
        try:
            answer = await engine.answer(question)
            if cache is not None and answer.sources:
                await asyncio.to_thread(cache.put, question, answer)
            await _log_query(answer.engine, answer)
            return answer
        except cli_not_found as exc:
            await _log_query("error:auth")
            raise AnswerError(
                "auth",
                "`/ask` needs Claude sign-in: run `claude setup-token` and set "
                "`CLAUDE_CODE_OAUTH_TOKEN` (or `claude login`).",
            ) from exc
        except AnswerError as exc:  # e.g. a missing API key or extra: surface as-is
            await _log_query(f"error:{exc.reason}")
            raise
        except (sdk_error, EngineUnavailable) as exc:
            last_error = exc
            _log.warning("%s failed: %s", type(engine).__name__, exc)
            continue
    await _log_query("error:quota")
    raise AnswerError(
        "quota",
        "The `/ask` LLM is unavailable right now (possibly rate-limited) — try "
        "`/lookup` or `/search`, which work without it.",
    ) from last_error
