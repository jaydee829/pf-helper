"""The ask() orchestrator: cache -> engine A -> engine B, with graceful failure."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from pf_helper.answer.base import Answer, Answerer, AnswerError
from pf_helper.answer.cache import AnswerCache, index_version
from pf_helper.answer.config import AnswerConfig
from pf_helper.answer.querylog import log_query

_log = logging.getLogger(__name__)

_AUTH_MSG = (
    "`/ask` needs Claude sign-in: run `claude setup-token` and set "
    "`CLAUDE_CODE_OAUTH_TOKEN` (or `claude login`)."
)
_QUOTA_MSG = (
    "Claude is unavailable right now (possibly rate-limited) — try `/lookup` "
    "or `/search`, which work without it."
)
_DETAIL_CAP = 200
# Substrings (lower-cased) in an SDK/CLI error that identify its cause when the
# CLI gives no HTTP status. Kept narrow: anything unmatched is reported verbatim.
_AUTH_MARKERS = (
    "not logged in",
    "log in",
    "login",
    "authentication",
    "unauthorized",
    "invalid api key",
    "oauth",
)
_QUOTA_MARKERS = (
    "rate limit",
    "rate_limit",
    "overloaded",
    "usage limit",
    "too many requests",
    "quota",
)


def _error_detail(exc: Exception) -> str:
    """One line describing an SDK failure, preferring the CLI's own result text.

    ResultError carries the CLI's `result` prose ("API Error: 401 ...") and
    `errors` list; a plain ProcessError only has its message. Whatever we pick is
    capped so it fits comfortably in a Discord reply.
    """
    text = getattr(exc, "result", None) or "; ".join(getattr(exc, "errors", None) or [])
    text = (text or str(exc)).strip()
    first = text.splitlines()[0] if text else type(exc).__name__
    return first if len(first) <= _DETAIL_CAP else first[: _DETAIL_CAP - 3] + "..."


def _classify(exc: Exception) -> str:
    """Map an SDK failure to an AnswerError reason: 'auth' | 'quota' | 'error'."""
    status = getattr(exc, "api_error_status", None)
    text = f"{_error_detail(exc)} {exc}".lower()
    if status in (401, 403) or any(m in text for m in _AUTH_MARKERS):
        return "auth"
    if status in (429, 529) or any(m in text for m in _QUOTA_MARKERS):
        return "quota"
    return "error"


async def ask(
    question: str,
    cfg: AnswerConfig | None = None,
    *,
    retriever=None,
    cache=None,
    engine_a: Answerer | None = None,
    engine_b: Answerer | None = None,
    fuzzy: bool = True,
    fresh: bool = False,
    query_logger: Callable[[dict], None] | None = None,
) -> Answer:
    """Answer a question. Tries cache, then engine A, then engine B.

    fuzzy=False suspends the lexical cache layer (exact cache + agent only);
    fresh=True bypasses the cache read entirely (forces a new agent answer).
    Raises AnswerError(reason='auth') if Claude is not signed in (or the CLI is
    missing), AnswerError(reason='quota') if every engine was rate-limited, or
    AnswerError(reason='error') carrying the CLI's own message otherwise.
    Dependencies are injectable for testing; defaults are built from cfg.
    """
    cfg = cfg or AnswerConfig.from_env()

    from claude_agent_sdk import ClaudeSDKError, CLINotFoundError

    if engine_a is None or engine_b is None:
        from pf_helper.answer.engines import AgentMcpAnswerer, ContextRagAnswerer
        from pf_helper.retrieval.factory import build_retriever

        retriever = retriever or build_retriever(cfg.core)
        engine_a = engine_a or AgentMcpAnswerer(retriever)
        engine_b = engine_b or ContextRagAnswerer(retriever)

    if cache is None and cfg.cache_enabled:
        cache = AnswerCache(
            cfg.core.data_dir / "ask_cache.db",
            cfg.core.db_path,
            cfg.cache_ttl_days,
            cfg.cache_max,
            cfg.cache_similarity,
        )

    if query_logger is None and cfg.query_log_enabled:
        log_path = cfg.core.data_dir / "ask_queries.jsonl"
        query_logger = lambda rec: log_query(log_path, rec)  # noqa: E731

    def _log_query(served_by: str, ans: Answer | None = None) -> None:
        if query_logger is None:
            return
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

    if cache is not None and not fresh:
        hit = cache.get(question, fuzzy=fuzzy)
        if hit is not None:
            _log_query(hit.engine, hit)
            return hit

    order = {"a": [engine_a], "b": [engine_b]}.get(cfg.engine, [engine_a, engine_b])
    last_error: Exception | None = None
    failures: list[str] = []  # classified reason per failed engine
    for engine in order:
        try:
            answer = await engine.answer(question)
            if cache is not None and answer.sources:
                cache.put(question, answer)
            _log_query(answer.engine, answer)
            return answer
        except CLINotFoundError as exc:
            _log.error("%s failed: Claude CLI not found: %s", type(engine).__name__, exc)
            _log_query("error:auth")
            raise AnswerError("auth", _AUTH_MSG) from exc
        except ClaudeSDKError as exc:
            reason = _classify(exc)
            detail = _error_detail(exc)
            # Full traceback in the bot console: this is the only place the real
            # cause of a `/ask` failure is recorded.
            _log.warning("%s failed [%s]: %s", type(engine).__name__, reason, detail, exc_info=exc)
            if reason == "auth":  # the next engine would fail the same way
                _log_query("error:auth")
                raise AnswerError("auth", f"{_AUTH_MSG}\n(Claude said: {detail})") from exc
            last_error = exc
            failures.append(reason)
            continue
    if failures and all(r == "quota" for r in failures):
        _log_query("error:quota")
        raise AnswerError("quota", _QUOTA_MSG) from last_error
    _log_query("error:error")
    raise AnswerError(
        "error",
        f"Claude failed to answer: {_error_detail(last_error)}\n"
        "Try again in a moment, or use `/lookup` / `/search` (they work without Claude). "
        "The bot console has the full traceback.",
    ) from last_error
