"""SQLite FTS5-backed retriever."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path

from pf_helper.models import (
    MAX_OTHER_MATCHES,
    EntryDetail,
    EntryList,
    EntryRef,
    EntrySummary,
    Filters,
    SearchHit,
    SearchResults,
)
from pf_helper.retrieval.base import MAX_LIMIT, NO_FILTERS, Retriever
from pf_helper.retrieval.spelling import Speller
from pf_helper.store import db

_EXCERPT_LEN = 240

# Words of one query that are looked up for what they misspell. A query with
# more words than this that no entry holds is not a slip of spelling, and each
# lookup costs milliseconds.
_MAX_CORRECTIONS = 3


def _excerpt(text: str, snippet: str | None = None) -> str:
    """One line to show for a hit: where the query matched, else how the text starts.

    Args:
        text: The entry's whole text.
        snippet: The part of it the search matched, as `db.fts_search` cut it,
            or None when the entry was found by its name or traits alone.
    """
    if snippet:
        return " ".join(snippet.split())
    text = " ".join(text.split())
    if len(text) <= _EXCERPT_LEN:
        return text
    return text[:_EXCERPT_LEN].rstrip() + db.SNIPPET_ELLIPSIS


class Fts5Retriever(Retriever):
    """Retriever over the index's FTS5 table: one connection, safe to call from any thread.

    The bot shares one retriever between commands and runs each query on a worker thread,
    so queries can overlap. The connection is opened with check_same_thread=False (see
    `db.open_index`) and a lock lets one query at a time use it; each takes milliseconds.
    """

    def __init__(self, db_path: str | Path) -> None:
        """Open the index at ``db_path`` read-only.

        Raises:
            pf_helper.store.db.IndexUnavailableError: The index is missing or
                cannot be served; the message says how to rebuild it.
        """
        self._lock = threading.Lock()
        self._closed = False
        # Built from every name in the index by the first search that has a word
        # no entry holds, and kept: most processes never need it, and no search
        # should read the names again. The index is opened read-only and a new
        # build is a new file, so it cannot go stale while this is open.
        self._speller: Speller | None = None
        self._conn = db.open_index(db_path)

    def close(self) -> None:
        """Close the connection, waiting for a query in progress. Safe to call twice."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def search(self, query: str, category: str | None, limit: int) -> list[SearchHit]:
        with self._lock:
            # Not counted: nothing here shows a total, and counting costs a query.
            rows, _, _ = self._find(query, category, _clamp(limit), 0, NO_FILTERS, counted=False)
        return [_hit(row) for row in rows]

    def search_page(
        self,
        query: str,
        category: str | None,
        limit: int,
        *,
        offset: int = 0,
        filters: Filters = NO_FILTERS,
    ) -> SearchResults:
        offset = max(offset, 0)
        with self._lock:
            rows, total, corrected = self._find(
                query, category, _clamp(limit), offset, filters, counted=True
            )
        return SearchResults(
            total=total,
            offset=offset,
            result=[_hit(row) for row in rows],
            corrected_query=corrected,
        )

    def _find(
        self,
        query: str,
        category: str | None,
        limit: int,
        offset: int,
        filters: Filters,
        *,
        counted: bool,
    ) -> tuple[list[sqlite3.Row], int, str | None]:
        """Search for the query, respelt if a word of it is in no entry. Call with the lock held.

        Returns:
            The rows, how many entries match (0 unless ``counted``), and the
            query searched for when that is not the one given.
        """

        def run(text: str) -> tuple[list[sqlite3.Row], int]:
            if counted:
                return db.fts_search_page(
                    self._conn, text, category, limit, offset=offset, filters=filters
                )
            return db.fts_search(self._conn, text, category, limit, offset=offset), 0

        respelt = self._respelt(query)
        if respelt is not None:
            rows, total = run(respelt)
            # A page past the last hit has no rows and is still of this search.
            if rows or total:
                return rows, total, respelt
        # Also when the respelt query found nothing, here or under these filters:
        # the answer is then the plain miss, not a correction that leads nowhere.
        return *run(query), None

    def _respelt(self, query: str) -> str | None:
        """The query with its misspelt words corrected, or None when it has none.

        A word is taken for misspelt only when no entry holds it at all, so a
        query that is spelt correctly is never changed, whatever it finds.
        """
        absent = db.absent_words(self._conn, query)
        if not absent:
            return None
        if self._speller is None:
            self._speller = Speller(db.name_words(self._conn))
        fixes: dict[str, str] = {}
        for word in absent[:_MAX_CORRECTIONS]:
            closest = self._speller.closest(word)
            if closest is not None:
                fixes[word] = closest
        if not fixes:
            return None
        respelt = db.respell(query, fixes)
        return None if respelt == query else respelt

    def list_entries(
        self,
        category: str | None,
        limit: int,
        *,
        offset: int = 0,
        filters: Filters = NO_FILTERS,
    ) -> EntryList:
        offset = max(offset, 0)
        with self._lock:
            rows = db.list_entries(
                self._conn, category, _clamp(limit), offset=offset, filters=filters
            )
            total = db.count_entries(self._conn, category, filters=filters)
        entries = [
            EntrySummary(
                id=row["id"],
                name=row["name"],
                category=row["category"],
                level=row["level"],
                traits=_traits(row),
                source_book=row["source_book"],
                license=db.row_license(row),
                source_url=row["source_url"],
                prerequisites=db.row_prerequisites(row),
            )
            for row in rows
        ]
        return EntryList(total=total, offset=offset, result=entries)

    def get(self, name: str, category: str | None) -> EntryDetail | None:
        with self._lock:
            rows = db.find_by_name(self._conn, name, category)
        if not rows:
            return None
        return _detail(rows[0], rows[1:])

    def get_by_id(self, entry_id: str) -> EntryDetail | None:
        with self._lock:
            row = db.get_by_id(self._conn, entry_id)
        return None if row is None else _detail(row)


def _clamp(limit: int) -> int:
    return max(1, min(limit, MAX_LIMIT))


def _traits(row: sqlite3.Row) -> list[str]:
    return [t for t in (row["traits"] or "").split(",") if t]


def _hit(row: sqlite3.Row) -> SearchHit:
    return SearchHit(
        id=row["id"],
        name=row["name"],
        category=row["category"],
        level=row["level"],
        traits=_traits(row),
        source_book=row["source_book"],
        excerpt=_excerpt(row["text"], row["snippet"]),
        source_url=row["source_url"],
        license=db.row_license(row),
        former_names=db.row_former_names(row),
        remastered_in=db.row_remastered_in(row),
    )


def _detail(row: sqlite3.Row, others: Sequence[sqlite3.Row] = ()) -> EntryDetail:
    stats = {label: value for label, value in json.loads(row["stats_json"] or "[]")}
    return EntryDetail(
        id=row["id"],
        name=row["name"],
        category=row["category"],
        level=row["level"],
        traits=_traits(row),
        source_book=row["source_book"],
        stats=stats,
        text=row["text"],
        source_url=row["source_url"],
        license=db.row_license(row),
        former_names=db.row_former_names(row),
        remastered_in=db.row_remastered_in(row),
        other_matches=[
            EntryRef(
                id=other["id"],
                name=other["name"],
                category=other["category"],
                level=other["level"],
                source_book=other["source_book"],
                license=db.row_license(other),
                source_url=other["source_url"],
            )
            for other in others[:MAX_OTHER_MATCHES]
        ],
        other_match_count=len(others),
    )
