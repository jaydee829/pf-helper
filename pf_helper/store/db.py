"""SQLite + FTS5 storage helpers."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from importlib import resources
from pathlib import Path
from urllib.parse import quote

from pydantic import ValidationError

from pf_helper.models import Entry, RemasteredIn

# Columns the read path selects by name. An index built before one of these was
# added opens cleanly and then fails on the first query, so it is checked up front.
# `license`, `former_names` and `remastered_in` are deliberately not here: the
# read path treats them as optional, so an index built before they existed keeps
# being served.
_REQUIRED_ENTRY_COLUMNS = frozenset(
    {
        "id",
        "name",
        "category",
        "traits",
        "level",
        "source_book",
        "text",
        "stats_json",
        "source_url",
    }
)


# A name cannot contain a line break, and FTS5 treats one as a token separator.
_FORMER_NAME_SEP = "\n"


class IndexUnavailableError(Exception):
    """The rules index cannot be served: it is missing, damaged, or out of date.

    ``str()`` of the error is a complete message for the person running the
    program, including the command that fixes it.

    Attributes:
        path: Where the index was expected.
        reason: What is wrong with it, without the advice on how to fix it.
        missing: True when there is no index at all, rather than a bad one.
    """

    def __init__(self, path: Path, reason: str, *, missing: bool = False) -> None:
        self.path = path
        self.reason = reason
        self.missing = missing
        if missing:
            message = (
                f"No rules index at {path}. "
                "Run `pf-helper setup` (or `pf-helper ingest`) to build it."
            )
        else:
            message = (
                f"The rules index at {path} cannot be used: {reason}. "
                "Run `pf-helper ingest` to rebuild it."
            )
        super().__init__(message)


def connect(path: str | Path) -> sqlite3.Connection:
    """Open the index read-write, creating the file and its folder if needed.

    This is the build path. To serve an existing index use `open_index`, which
    never creates or changes anything.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: the server may serve tool calls from a worker
    # thread; the workload is read-mostly so SQLite's internal locking is safe.
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def open_index(path: str | Path) -> sqlite3.Connection:
    """Open an existing index read-only, after checking that it can be served.

    Args:
        path: Location of the index database.

    Returns:
        A read-only connection. The caller closes it.

    Raises:
        IndexUnavailableError: The file is missing, is not a SQLite database,
            lacks the tables or columns this version reads, or holds no entries.
    """
    path = Path(path)
    if not path.is_file():
        raise IndexUnavailableError(path, "there is no file there", missing=True)
    if path.stat().st_size == 0:
        raise IndexUnavailableError(path, "the file is empty")
    try:
        # mode=ro: serving must not create a missing index or write to a live one.
        # Builds swap a finished file into place, so there is never a half-written
        # journal here that a read-only connection would be unable to roll back.
        conn = sqlite3.connect(_read_only_uri(path), uri=True, check_same_thread=False)
    except sqlite3.Error as exc:
        raise IndexUnavailableError(path, f"SQLite could not open it ({exc})") from exc
    try:
        conn.row_factory = sqlite3.Row
        _check_index(conn, path)
    except BaseException:
        # An open connection keeps the file locked on Windows, which would block
        # the very rebuild the error asks for.
        conn.close()
        raise
    return conn


def _read_only_uri(path: Path) -> str:
    # Not Path.as_uri(): for a network share it puts the server name in the URI's
    # authority, which SQLite refuses. Keeping the whole path in the path part
    # (so `file:////server/share/...`) works for drive, share and POSIX paths.
    posix = path.resolve().as_posix()
    if not posix.startswith("/"):
        posix = "/" + posix
    return f"file://{quote(posix, safe='/:')}?mode=ro"


def validate_index(path: str | Path) -> None:
    """Check that the index at ``path`` can be served, without keeping it open.

    Args:
        path: Location of the index database.

    Raises:
        IndexUnavailableError: See `open_index`.
    """
    open_index(path).close()


def _check_index(conn: sqlite3.Connection, path: Path) -> None:
    try:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(entries)")}
        if not columns:
            raise IndexUnavailableError(path, "it has no `entries` table")
        missing = sorted(_REQUIRED_ENTRY_COLUMNS - columns)
        if missing:
            raise IndexUnavailableError(
                path,
                f"it was built by an older version (no {', '.join(missing)} column)",
            )
        if conn.execute("SELECT 1 FROM entries LIMIT 1").fetchone() is None:
            raise IndexUnavailableError(path, "it has no entries")
        # A real MATCH, so a missing or unreadable search table is found now
        # rather than on the first search.
        conn.execute("SELECT rowid FROM entries_fts WHERE entries_fts MATCH ? LIMIT 1", ('"a"',))
    except sqlite3.Error as exc:
        raise IndexUnavailableError(path, f"SQLite could not read it ({exc})") from exc


def create_schema(conn: sqlite3.Connection) -> None:
    sql = resources.files("pf_helper.store").joinpath("schema.sql").read_text(encoding="utf-8")
    conn.executescript(sql)
    conn.commit()


def insert_entries(conn: sqlite3.Connection, entries: Iterable[Entry]) -> int:
    rows = [
        (
            e.id,
            e.name,
            e.category,
            ",".join(e.traits),
            e.level,
            e.source_book,
            e.text,
            json.dumps([list(pair) for pair in e.stats]),
            e.source_url,
            e.license,
            _FORMER_NAME_SEP.join(e.former_names),
            e.remastered_in.model_dump_json() if e.remastered_in else None,
            e.raw_json,
        )
        for e in entries
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO entries "
        "(id, name, category, traits, level, source_book, text, stats_json, source_url, "
        "license, former_names, remastered_in, raw_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    # Sync strategy: this is an external-content FTS5 table with no triggers,
    # so we fully rebuild the index from the content table after writing. That
    # is O(n) and ideal for the intended bulk single-build workflow (Task 5).
    # If incremental writes are ever added, add FTS triggers instead.
    conn.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')")
    conn.commit()
    return len(rows)


def get_by_name(
    conn: sqlite3.Connection, name: str, category: str | None = None
) -> sqlite3.Row | None:
    """Find one entry by exact name, falling back to a former name.

    A current name always wins: the former-name lookup only runs when no entry
    is called ``name``, so a renamed entry can never hide a live one.

    Args:
        conn: An open index connection.
        name: The name to look for, matched case-insensitively.
        category: Restrict the lookup to one category.

    Returns:
        The matching row, or None.
    """
    where = "category = ?" if category else "1 = 1"
    params: tuple[str, ...] = (category,) if category else ()
    row = conn.execute(
        f"SELECT * FROM entries WHERE name = ? COLLATE NOCASE AND {where} LIMIT 1",
        (name, *params),
    ).fetchone()
    if row is not None or not _has_column(conn, "former_names"):
        return row
    # instr over newline-fenced text rather than LIKE: a name may contain % or _.
    # ORDER BY rowid keeps the answer stable should two entries share a former name.
    return conn.execute(
        "SELECT * FROM entries WHERE former_names != '' "
        "AND instr(char(10) || lower(former_names) || char(10), "
        "char(10) || lower(?) || char(10)) > 0 "
        f"AND {where} ORDER BY rowid LIMIT 1",
        (name, *params),
    ).fetchone()


def _has_column(conn: sqlite3.Connection, column: str) -> bool:
    return any(row["name"] == column for row in conn.execute("PRAGMA table_info(entries)"))


def row_license(row: sqlite3.Row) -> str | None:
    """Licence tag of an entry row; None if unknown or the index predates the column."""
    return (row["license"] or None) if "license" in row.keys() else None


def row_former_names(row: sqlite3.Row) -> list[str]:
    """Former names of an entry row; empty if none or the index predates the column."""
    if "former_names" not in row.keys():
        return []
    return [n for n in (row["former_names"] or "").split(_FORMER_NAME_SEP) if n]


def row_remastered_in(row: sqlite3.Row) -> RemasteredIn | None:
    """Pointer from a kept legacy entry row to the remastered entry, if it has one.

    Returns:
        The pointer, or None when the entry has none, the index predates the
        column, or the stored value cannot be read.
    """
    if "remastered_in" not in row.keys() or not row["remastered_in"]:
        return None
    try:
        return RemasteredIn.model_validate_json(row["remastered_in"])
    except ValidationError:
        # A pointer is advice on where to read next. One this version cannot
        # read is left out; it must not take the entry itself down with it.
        return None


def fts_search(
    conn: sqlite3.Connection, query: str, category: str | None = None, limit: int = 20
) -> list[sqlite3.Row]:
    match = _to_match_query(query)
    sql = (
        "SELECT e.*, bm25(entries_fts) AS score "
        "FROM entries_fts JOIN entries e ON e.rowid = entries_fts.rowid "
        "WHERE entries_fts MATCH ?"
    )
    params: list[object] = [match]
    if category:
        sql += " AND e.category = ?"
        params.append(category)
    sql += " ORDER BY score LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def _to_match_query(query: str) -> str:
    """Make a safe FTS5 MATCH string: quote each term, OR them together.

    Quoting each term as a phrase prevents arbitrary user input from being
    parsed as FTS5 syntax (no crashes/injection). Note: inside a quoted phrase
    FTS5 still treats a leading ``^`` as a row-start anchor and a trailing ``*``
    as a prefix operator -- surprising but harmless for rules-text queries.
    """
    terms = [t for t in query.replace('"', " ").split() if t]
    if not terms:
        return '""'
    return " OR ".join(f'"{t}"' for t in terms)
