"""MCP stdio server (MCPServer, mcp 2.x) exposing PF2e retrieval tools.

Two tools: `search` (lean hits, category enum) and `get_entry` (full detail).
The server performs no LLM calls — Claude reasons over what these return.
"""

from __future__ import annotations

import logging
import sys
import threading

from mcp.server import MCPServer

from pf_helper.attribution import SERVER_INSTRUCTIONS
from pf_helper.config import Config
from pf_helper.models import Category, EntryDetail, SearchHit
from pf_helper.retrieval.base import Retriever
from pf_helper.retrieval.factory import build_retriever
from pf_helper.store.db import IndexUnavailableError, validate_index

_log = logging.getLogger(__name__)

mcp = MCPServer("PF_Helper", instructions=SERVER_INSTRUCTIONS)

_cfg: Config = Config.from_env()
_retriever: Retriever | None = None
# Guards _cfg and _retriever together. Today's stdio transport runs sync tools on
# the event-loop thread (no concurrency), but a non-stdio transport could dispatch
# from a thread pool; the lock keeps the lazy init a correct singleton either way,
# and stops a first use that overlaps configure() from caching the old config.
_lock = threading.Lock()


def configure(cfg: Config) -> None:
    """Override config and reset the cached retriever (used by tests and main).

    The previous retriever is closed, so its index file is released. A tool call
    still running against it on another thread will fail; call this at startup,
    not while serving.
    """
    global _cfg, _retriever
    with _lock:
        previous, _retriever = _retriever, None
        _cfg = cfg
        if previous is not None:
            previous.close()


def _get_retriever() -> Retriever | None:
    global _retriever
    retriever = _retriever
    if retriever is not None:
        return retriever
    with _lock:
        if _retriever is None:
            try:
                _retriever = build_retriever(_cfg)
            except IndexUnavailableError as exc:
                # Not cached: the next call looks again, so an index built while
                # the server is running is picked up without a restart.
                _log.warning("%s", exc)
                return None
        return _retriever


@mcp.tool()
def search(query: str, category: Category | None = None, limit: int = 10) -> list[SearchHit]:
    """Search Pathfinder 2e rules. Returns lean ranked hits (name, category,
    level, excerpt, id). Use `category` to scope; call `get_entry` for full text.
    Returns an empty list if the index has not been built yet (run the
    `pf-helper-ingest` command to populate it).
    Each hit includes a `source_url` (its Archives of Nethys / AON page) — cite
    it when you answer."""
    r = _get_retriever()
    if r is None:
        return []
    cat = str(category) if category is not None else None
    return r.search(query, category=cat, limit=limit)


@mcp.tool()
def get_entry(name: str, category: Category | None = None) -> EntryDetail | None:
    """Fetch the full cleaned text of one PF2e entry by exact name (optionally
    scoped by category). Returns None if not found.
    The result includes a `source_url` (its Archives of Nethys / AON page); cite
    it when you answer."""
    r = _get_retriever()
    if r is None:
        return None
    cat = str(category) if category is not None else None
    return r.get(name, category=cat)


def _require_index(cfg: Config) -> None:
    try:
        validate_index(cfg.db_path)
    except IndexUnavailableError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from None


def main() -> None:
    cfg = Config.from_env()
    _require_index(cfg)
    configure(cfg)
    mcp.run()  # stdio transport by default


if __name__ == "__main__":
    main()
