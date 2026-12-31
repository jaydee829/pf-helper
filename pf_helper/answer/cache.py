"""Persistent exact-match (normalized) cache for /ask answers.

Keyed by the normalized question, stamped with an index-version token so a
re-ingest busts stale rulings, with a TTL and a size cap. Not semantic.

The provider and model are deliberately not part of the key: a cached answer is
about the rules, not about who wrote it, so changing the /ask provider keeps
serving the answers already cached until they age out. Owner's decision.
The same goes for the engine: an agent answer and a RAG answer to one question
share a row. The row records which engine wrote it, so a hit can say so.

Rows past the TTL or from an older index can never be served again. They are
deleted when the cache is opened and on every write, so the row cap counts
only answers that can still be served.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from pf_helper.answer.base import Answer

_WS = re.compile(r"\s+")
# Stop stripping at a number's sign, even inside quotes or parentheses.
_EDGE_PUNCT = re.compile(r"^(?:(?![+-]\d)\W)+|\W+$")
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")
_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
_INDEX_MISSING = "missing"

# Function words + rules-question framing words. The framing words are the main
# tuning lever: they collapse keyword-dominated paraphrases to the same token.
_STOPWORDS: frozenset[str] = frozenset(
    (
        # function words
        "a am an and are as at be by can could do does did for from how i if in into "
        "is it me my of on or should that the their them then there this to use what "
        "when where which who why will with would you your "
        # rules-question framing words
        "again happen happens mean means rule rules work works explain tell about"
    ).split()
)


def _stem(w: str) -> str:
    """Deliberately crude suffix stripping; only needs to be consistent.

    Length guards keep a >=2-3 char stem so short words aren't mangled.
    """
    if len(w) > 5 and w.endswith("ing"):
        return w[:-3]
    if len(w) > 4 and w.endswith("ed"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _content_tokens(question: str) -> frozenset[str]:
    """Salient stemmed content tokens (stopwords + framing words removed)."""
    raw = _TOKEN_SPLIT.split(question.lower())
    return frozenset(_stem(t) for t in raw if t and t not in _STOPWORDS)


def _jaccard(a: frozenset[str] | set[str], b: frozenset[str] | set[str]) -> float:
    """Jaccard similarity of two token sets (0.0 when both are empty)."""
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def normalize_question(question: str) -> str:
    """Lowercase, collapse whitespace, strip surrounding punctuation (incl. '?')."""
    q = _WS.sub(" ", question.strip().lower().replace("−", "-"))
    return _EDGE_PUNCT.sub("", q)


def index_version(index_db_path: Path) -> str:
    """Cheap version token for the rules index: mtime + size."""
    try:
        st = Path(index_db_path).stat()
        return f"{int(st.st_mtime)}-{st.st_size}"
    except OSError:
        return _INDEX_MISSING


class AnswerCache:
    """The /ask answer cache: one SQLite connection, safe to call from any thread.

    The bot builds one cache at start and calls it through `asyncio.to_thread`, so calls
    arrive on whichever worker thread is free. A lock makes each `get`/`put` (several
    statements and a commit) run whole, instead of interleaving on the shared connection.
    """

    def __init__(
        self,
        path: str | Path,
        index_db_path: str | Path,
        ttl_days: int = 30,
        max_rows: int = 500,
        similarity: float = 0.5,
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.index_db_path = Path(index_db_path)
        self.ttl_seconds = ttl_days * 86400
        self.max_rows = max_rows
        self.similarity = similarity
        self._lock = threading.Lock()
        self._closed = False
        # check_same_thread=False: built on one thread, used from worker threads (see above).
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._create_or_migrate()
            self._sweep()
            self._conn.commit()
        except BaseException:
            self._conn.close()  # or Windows keeps the file locked until the object is collected
            raise

    def _columns(self) -> set[str]:
        return {r[1] for r in self._conn.execute("PRAGMA table_info(answers)").fetchall()}

    def _create_or_migrate(self) -> None:
        """Create the table, or bring one written by an older release up to date."""
        cols = self._columns()
        if cols and "tokens" not in cols:
            self._conn.execute("DROP TABLE answers")  # disposable cache; recreate cleanly
            cols = set()
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS answers ("
            "norm TEXT PRIMARY KEY, text TEXT NOT NULL, sources_json TEXT NOT NULL, "
            "index_version TEXT NOT NULL, created_at REAL NOT NULL, "
            "tokens TEXT NOT NULL DEFAULT '', engine TEXT NOT NULL DEFAULT '')"
        )
        if cols and "engine" not in cols:
            # Added in place, so the answers already cached survive the upgrade. The
            # default also lets the previous release keep writing to this file after a
            # rollback: its INSERT names its columns and leaves this one out.
            try:
                self._conn.execute("ALTER TABLE answers ADD COLUMN engine TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                # Another process opening the same file may have added it first.
                if "engine" not in self._columns():
                    raise

        if self._conn.execute("PRAGMA user_version").fetchone()[0] == 0:
            # An old key starting with a digit may have lost a leading minus sign.
            # Only discard those ambiguous rows, and only on the first upgrade.
            self._conn.execute("DELETE FROM answers WHERE norm GLOB '[0-9]*'")
            self._conn.execute("PRAGMA user_version = 1")

    def _sweep(self) -> None:
        """Delete every row that can no longer be served. The caller commits.

        One pass over a table the row cap keeps small, so it is cheap enough to run
        on every write (which follows a model call anyway).
        """
        cutoff = time.time() - self.ttl_seconds
        current = index_version(self.index_db_path)
        if current == _INDEX_MISSING:
            # The index could not be read just now (it is replaced during a re-ingest).
            # That says nothing about the rows, so only the TTL applies.
            self._conn.execute("DELETE FROM answers WHERE created_at < ?", (cutoff,))
        else:
            self._conn.execute(
                "DELETE FROM answers WHERE created_at < ? OR index_version != ?",
                (cutoff, current),
            )

    def close(self) -> None:
        """Close the connection, waiting for a call in progress. Safe to call twice."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def get(self, question: str, *, fuzzy: bool = True) -> Answer | None:
        with self._lock:
            return self._get(question, fuzzy=fuzzy)

    def _get(self, question: str, *, fuzzy: bool) -> Answer | None:
        norm = normalize_question(question)
        row = self._conn.execute("SELECT * FROM answers WHERE norm = ?", (norm,)).fetchone()
        if row is not None:
            if self._is_live(row):
                return self._to_answer(row)
            self._conn.execute("DELETE FROM answers WHERE norm = ?", (norm,))
            self._conn.commit()
        if not fuzzy or self.similarity <= 0:
            return None
        qtokens = _content_tokens(question)
        if not qtokens:
            return None
        current = index_version(self.index_db_path)
        cutoff = time.time() - self.ttl_seconds
        numbers = _NUMBER.findall(norm)
        best_row = None
        best_score = 0.0
        # newest first, so the strict `>` below keeps the most recent row on ties
        for r in self._conn.execute(
            "SELECT * FROM answers WHERE index_version = ? AND created_at > ? "
            "ORDER BY created_at DESC",
            (current, cutoff),
        ):
            # Token sets lose signs, order and multiplicity. Even one changed level
            # can change an answer regardless of how many other words overlap.
            if _NUMBER.findall(r["norm"]) != numbers:
                continue
            score = _jaccard(qtokens, frozenset(r["tokens"].split()))
            if score >= self.similarity and score > best_score:
                best_row, best_score = r, score
        if best_row is None:
            return None
        ans = self._to_answer(best_row)
        ans.match_score = best_score
        ans.matched_question = best_row["norm"]
        return ans

    def _is_live(self, row: sqlite3.Row) -> bool:
        stale = row["index_version"] != index_version(self.index_db_path)
        expired = (time.time() - row["created_at"]) > self.ttl_seconds
        return not (stale or expired)

    def _to_answer(self, row: sqlite3.Row) -> Answer:
        """Construct a cache Answer from a DB row (match fields set by the caller)."""
        sources = [tuple(s) for s in json.loads(row["sources_json"])]
        return Answer(
            text=row["text"], sources=sources, engine="cache", cached_engine=row["engine"]
        )

    def put(self, question: str, answer: Answer) -> None:
        norm = normalize_question(question)
        tokens = " ".join(sorted(_content_tokens(question)))
        with self._lock:
            self._put(norm, tokens, answer)

    def _put(self, norm: str, tokens: str, answer: Answer) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO answers "
            "(norm, text, sources_json, index_version, created_at, tokens, engine) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                norm,
                answer.text,
                json.dumps([list(s) for s in answer.sources]),
                index_version(self.index_db_path),
                time.time(),
                tokens,
                answer.engine,
            ),
        )
        # Before the cap, so the cap only ever evicts answers that could still be served.
        self._sweep()
        self._conn.execute(
            "DELETE FROM answers WHERE norm NOT IN "
            "(SELECT norm FROM answers ORDER BY created_at DESC LIMIT ?)",
            (self.max_rows,),
        )
        self._conn.commit()
