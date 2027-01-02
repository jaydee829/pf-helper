"""SQLite + FTS5 storage helpers."""

from __future__ import annotations

import itertools
import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

from pydantic import ValidationError

from pf_helper.models import (
    LICENSE_OGL,
    LICENSE_ORC,
    NO_FILTERS,
    PREREQUISITES_LABEL,
    Category,
    Entry,
    Filters,
    RemasteredIn,
)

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
    conn.create_function("casefold", 1, str.casefold, deterministic=True)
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
        conn.create_function("casefold", 1, str.casefold, deterministic=True)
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


# Entries written per statement by `add_entries`. Large enough that the build
# is not slowed by statement overhead, small enough that the rows in hand are
# a few megabytes rather than the whole corpus.
INSERT_CHUNK_SIZE = 1000

_INSERT = (
    "INSERT OR REPLACE INTO entries "
    "(id, name, category, traits, level, source_book, text, stats_json, source_url, "
    "license, former_names, remastered_in, raw_json) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _row(e: Entry) -> tuple[object, ...]:
    return (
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


def add_entries(conn: sqlite3.Connection, entries: Iterable[Entry]) -> int:
    """Write entries to the index as they arrive, without holding them all.

    Reads ``entries`` a chunk of `INSERT_CHUNK_SIZE` at a time, so a generator
    is never drained into memory. Nothing is committed and the search table is
    not touched: call `finish_entries` once everything has been written.

    Args:
        conn: A connection opened with `connect`.
        entries: The entries, in the order they are to be indexed. A later
            entry with the id of an earlier one replaces it.

    Returns:
        How many entries were written.
    """
    written = 0
    remaining = iter(entries)
    while True:
        rows = [_row(entry) for entry in itertools.islice(remaining, INSERT_CHUNK_SIZE)]
        if not rows:
            return written
        conn.executemany(_INSERT, rows)
        written += len(rows)
        # Before the next chunk is read, not once it has replaced this one.
        del rows


def update_entries(conn: sqlite3.Connection, updates: Mapping[str, Mapping[str, object]]) -> None:
    """Change fields of entries already written with `add_entries`.

    For what a source can only tell about an entry once it has read every
    entry. Not committed; see `finish_entries`.

    Args:
        conn: A connection opened with `connect`.
        updates: By entry id, the `Entry` fields to replace and their values:
            `former_names` (the names, which replace any the entry has) and
            `source_url`.

    Raises:
        ValueError: An update names any other field.
    """
    for entry_id, fields in updates.items():
        for field, value in fields.items():
            if field == "former_names":
                value = _FORMER_NAME_SEP.join(value)  # type: ignore[arg-type]
            elif field != "source_url":
                raise ValueError(f"cannot update {field!r} of an entry after it is written")
            conn.execute(f"UPDATE entries SET {field} = ? WHERE id = ?", (value, entry_id))


def set_remastered_in(conn: sqlite3.Connection, pointers: Mapping[str, RemasteredIn]) -> None:
    """Record where the current rules are for legacy entries already written.

    Not committed; see `finish_entries`.

    Args:
        conn: A connection opened with `connect`.
        pointers: The pointers, by the id of the legacy entry that carries each.
    """
    conn.executemany(
        "UPDATE entries SET remastered_in = ? WHERE id = ?",
        [(pointer.model_dump_json(), entry_id) for entry_id, pointer in pointers.items()],
    )


def finish_entries(conn: sqlite3.Connection) -> None:
    """Build the search table from the entries written so far, and commit.

    Sync strategy: `entries_fts` is an external-content FTS5 table with no
    triggers, so it is rebuilt in full from the content table, once, after the
    last write. That is O(n) and suits the bulk single-build workflow. If
    incremental writes are ever added, add FTS triggers instead.
    """
    conn.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')")
    conn.commit()


def insert_entries(conn: sqlite3.Connection, entries: Iterable[Entry]) -> int:
    """Write entries, rebuild the search table and commit: a whole small build.

    Args:
        conn: A connection opened with `connect`.
        entries: The entries, in the order they are to be indexed.

    Returns:
        How many entries were written.
    """
    written = add_entries(conn, entries)
    finish_entries(conn)
    return written


def get_by_id(conn: sqlite3.Connection, entry_id: str) -> sqlite3.Row | None:
    """Find the entry with exactly this id, as a search hit reports it.

    Args:
        conn: An open index connection.
        entry_id: The entry's id. Surrounding whitespace is ignored; the match
            is otherwise exact, including case.

    Returns:
        The matching row, or None.
    """
    return conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id.strip(),)).fetchone()


def find_by_name(
    conn: sqlite3.Connection, name: str, category: str | None = None
) -> list[sqlite3.Row]:
    """Find every entry with this exact name, the likeliest one first.

    A current name always wins: former names are only looked at when no entry
    is called ``name``, so a renamed entry can never hide a live one.

    Entries that share the name come in this order, the same on every call:

    1. Text a remaster has not superseded before text it has.
    2. Anything before known legacy (OGL) text, whatever its category. Someone
       asking for "Swim" means the action in the current rules, not a legacy
       feat that happens to share the name.
    3. The order categories are declared in `Category`, as `fts_search` uses
       for entries the query names.
    4. Within a category, known remaster (ORC) text before text whose licence
       the index does not record.
    5. The order entries were indexed in.

    Args:
        conn: An open index connection.
        name: The name to look for, matched case-insensitively.
        category: Restrict the lookup to one category.

    Returns:
        The matching rows, best first; empty when there are none.
    """
    where = "category = ?" if category else "1 = 1"
    params: tuple[str, ...] = (category,) if category else ()
    # SQLite's NOCASE and lower() only fold ASCII. Keep the indexed lookup
    # for ASCII queries. For other names, scan just the covering name index
    # and fetch the (potentially large) entries only for matching rowids.
    if name.isascii():
        match = f"name = ? COLLATE NOCASE AND {where}"
        fold = "lower"
    else:
        match = f"rowid IN (SELECT rowid FROM entries WHERE casefold(name) = ? AND {where})"
        fold = "casefold"
    args = (name.casefold(), *params)
    rows = conn.execute(f"SELECT rowid, * FROM entries WHERE {match}", args).fetchall()
    if not rows and _has_column(conn, "former_names"):
        # instr over newline-fenced text rather than LIKE: a name may contain % or _.
        # `former_names != ''` is word for word the condition of the partial index
        # idx_entries_former_names, which is what lets SQLite use it. The unary plus
        # keeps the planner off the category index, which would read every entry of
        # the category where the partial index reads only the renamed ones.
        rows = conn.execute(
            "SELECT rowid, * FROM entries WHERE former_names != '' "
            f"AND instr(char(10) || {fold}(former_names) || char(10), "
            f"char(10) || ? || char(10)) > 0 AND {where.replace('category', '+category')}",
            args,
        ).fetchall()
    return sorted(rows, key=_name_order)


def _name_order(row: sqlite3.Row) -> tuple[int, ...]:
    # An index built before a column existed has nothing to say on that point,
    # so every row ties there and the later keys decide.
    license = row_license(row)
    superseded = "remastered_in" in row.keys() and bool(row["remastered_in"])
    return (
        superseded,
        license == LICENSE_OGL,
        _CATEGORY_ORDER.get(row["category"], len(_CATEGORY_ORDER)),
        license != LICENSE_ORC,
        row["rowid"],
    )


def get_by_name(
    conn: sqlite3.Connection, name: str, category: str | None = None
) -> sqlite3.Row | None:
    """Find one entry by exact name, falling back to a former name.

    When several entries share the name this is the first of `find_by_name`,
    so it is the same entry on every call.

    Args:
        conn: An open index connection.
        name: The name to look for, matched case-insensitively.
        category: Restrict the lookup to one category.

    Returns:
        The matching row, or None.
    """
    rows = find_by_name(conn, name, category)
    return rows[0] if rows else None


# Names read from the name index when `names_with_prefix` has to filter by
# category without the index for it. It bounds the work, not the result.
_PREFIX_SCAN_CAP = 200


def names_with_prefix(
    conn: sqlite3.Connection, prefix: str, category: str | None = None, limit: int = 25
) -> list[sqlite3.Row]:
    """Find entries whose name starts with ``prefix``, in name order.

    For autocomplete, so it never reads the whole table: each statement names
    the index it must use, and fails rather than fall back to a scan.

    Args:
        conn: An open index connection.
        prefix: How the name starts, matched case-insensitively (ASCII letters).
            ``%`` and ``_`` are ordinary characters.
        category: Restrict the names to one category. On an index built before
            `idx_entries_category_name` existed, only the first
            `_PREFIX_SCAN_CAP` names with the prefix are considered, so a rare
            category under a short prefix can come back short.
        limit: The most rows to return.

    Returns:
        Rows of ``id``, ``name``, ``category``, ``level`` and ``source_book``.

    Raises:
        sqlite3.Error: The index cannot be read, or lacks `idx_entries_name`.
    """
    columns = "id, name, category, level, source_book"
    # A range rather than LIKE: SQLite only turns LIKE into an index range when it
    # can see the pattern, and a bound parameter hides it. U+10FFFF sorts after
    # any character a name can continue with.
    named = "name COLLATE NOCASE >= ? AND name COLLATE NOCASE < ?"
    span = (prefix, prefix + "􏿿")
    by_name = f"SELECT {columns} FROM entries INDEXED BY idx_entries_name WHERE {named}"
    if category is None:
        return conn.execute(
            f"{by_name} ORDER BY name COLLATE NOCASE LIMIT ?", (*span, limit)
        ).fetchall()
    try:
        return conn.execute(
            f"SELECT {columns} FROM entries INDEXED BY idx_entries_category_name "
            f"WHERE category = ? AND {named} ORDER BY name COLLATE NOCASE LIMIT ?",
            (category, *span, limit),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such index" not in str(exc):
            raise
    # The inner LIMIT is what keeps this bounded: SQLite does not move the outer
    # WHERE into a subquery that has one.
    return conn.execute(
        f"SELECT * FROM ({by_name} ORDER BY name COLLATE NOCASE LIMIT {_PREFIX_SCAN_CAP}) "
        "WHERE category = ? LIMIT ?",
        (*span, category, limit),
    ).fetchall()


def traits_and_books(conn: sqlite3.Connection) -> Iterator[tuple[str, str | None]]:
    """Read every entry's traits and book, for whoever needs the values there are.

    This reads the whole index (from `idx_entries_browse` alone where the index
    has it), so it is for once when a process starts, never for each request.

    Args:
        conn: An open index connection.

    Yields:
        One pair per entry: its traits as stored (comma-separated, possibly
        empty) and its ``source_book``.
    """
    for row in conn.execute("SELECT traits, source_book FROM entries"):
        yield row[0], row[1]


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


def row_prerequisites(row: sqlite3.Row) -> str | None:
    """What an entry row's header says must be had first, if it says so.

    Returns:
        The prerequisites as the header words them, or None when the entry
        has none, the index was built before headers stated them, or the
        stored header cannot be read.
    """
    if "stats_json" not in row.keys():
        return None
    stored = row["stats_json"] or ""
    # Most rows of a listing are not feats with prerequisites; those are told
    # apart without parsing a header that for a creature runs to a dozen lines.
    if PREREQUISITES_LABEL not in stored:
        return None
    try:
        pairs = json.loads(stored)
    except ValueError:
        return None
    for pair in pairs if isinstance(pairs, list) else []:
        if isinstance(pair, list) and len(pair) == 2 and pair[0] == PREREQUISITES_LABEL:
            return pair[1] if isinstance(pair[1], str) and pair[1] else None
    return None


class _Where(NamedTuple):
    """Conditions on the ``entries`` table, aliased ``e``, ready to add to a WHERE clause.

    Attributes:
        sql: Empty, or `` AND ...`` for each condition.
        params: The values the conditions bind, in order.
    """

    sql: str
    params: tuple[object, ...]


# Foundry names a book "Pathfinder Player Core" and AON "Player Core". Someone
# asking for either means both.
_BOOK_PREFIX = "pathfinder "


def _conditions(category: str | None, filters: Filters) -> _Where:
    """Turn a category and filters into SQL over the columns every index has.

    Only ``category``, ``level``, ``name``, ``traits`` and ``source_book`` are
    read, which is what lets `idx_entries_browse` answer a listing on its own.
    """
    clauses: list[str] = []
    params: list[object] = []
    if category:
        clauses.append("e.category = ?")
        params.append(category)
    # A comparison with NULL is never true, so a bound leaves out entries with no level.
    if filters.min_level is not None:
        clauses.append("e.level >= ?")
        params.append(filters.min_level)
    if filters.max_level is not None:
        clauses.append("e.level <= ?")
        params.append(filters.max_level)
    for trait in filters.traits:
        wanted = trait.strip().lower()
        if wanted:
            # Fenced with the separator so that "fire" is not found in "firearm".
            # Lower-cased because the sources differ: Foundry has "fire", AON "Fire".
            clauses.append("instr(',' || lower(e.traits) || ',', ',' || ? || ',') > 0")
            params.append(wanted)
    book = (filters.source or "").strip().lower().removeprefix(_BOOK_PREFIX).strip()
    if book:
        clauses.append(f"lower(e.source_book) IN (?, '{_BOOK_PREFIX}' || ?)")
        params += [book, book]
    return _Where("".join(f" AND {clause}" for clause in clauses), tuple(params))


def list_entries(
    conn: sqlite3.Connection,
    category: str | None = None,
    limit: int = 50,
    *,
    offset: int = 0,
    filters: Filters = NO_FILTERS,
) -> list[sqlite3.Row]:
    """List the entries of a category, or that meet the filters, in a fixed order.

    Args:
        conn: An open index connection.
        category: Restrict the listing to one category.
        limit: The most rows to return.
        offset: How many rows to skip.
        filters: Conditions every entry has to meet.

    Returns:
        Entry rows by level (entries with none first), then by name, then in
        the order they were indexed. They have what a listing shows (id, name,
        category, level, traits, source_book, source_url, license where the
        index has it, and the header as stored, for `row_prerequisites`) and
        none of the text.
    """
    if limit <= 0:
        return []
    where = _conditions(category, filters)
    # Rowids first, from columns that are all in idx_entries_browse. Selecting
    # the rows here would make SQLite read each candidate from the table, text
    # and source JSON included, only to drop most of them.
    rowids = [
        row["rowid"]
        for row in conn.execute(
            f"SELECT e.rowid AS rowid FROM entries e WHERE 1 = 1{where.sql} "
            "ORDER BY e.level, e.name COLLATE NOCASE, e.rowid LIMIT ? OFFSET ?",
            [*where.params, limit, max(offset, 0)],
        )
    ]
    # The header is in no index. It is read here, for the rows of the page
    # alone, and never above, where it would be read for every candidate.
    columns = [c for c in _columns(conn, "entries") if c in _LISTED_COLUMNS]
    return _fetch_in_order(conn, rowids, columns)


_LISTED_COLUMNS = frozenset(
    {
        "id",
        "name",
        "category",
        "level",
        "traits",
        "source_book",
        "source_url",
        "license",
        "stats_json",
    }
)


def count_entries(
    conn: sqlite3.Connection, category: str | None = None, *, filters: Filters = NO_FILTERS
) -> int:
    """Count the entries `list_entries` would list for the same category and filters."""
    where = _conditions(category, filters)
    (count,) = conn.execute(
        f"SELECT count(*) FROM entries e WHERE 1 = 1{where.sql}", where.params
    ).fetchone()
    return count


def fts_search(
    conn: sqlite3.Connection,
    query: str,
    category: str | None = None,
    limit: int = 20,
    *,
    offset: int = 0,
    filters: Filters = NO_FILTERS,
) -> list[sqlite3.Row]:
    """Search the index, putting the entries the query names before those that mention it.

    Results come in these groups, in this order:

    1. Entries whose name, or a former name, is the query. Entries currently
       called that come before entries that used to be; within each, they come
       in the order `find_by_name` gives entries that share a name, so the
       first hit is the entry a lookup by that name returns.
    2. Entries whose name, or a former name, starts with the query: fewest
       extra words first, then text relevance.
    3. Entries whose name and former names hold every word of the query, by
       text relevance.
    4. When the query as a whole names nothing (group 1 is empty): entries
       whose name, or a former name, is some of the query's words as they
       stand in it ("Flanking" in "how does flanking work"). The longest such
       name comes first, then the one most relevant to the whole query;
       entries sharing a name are ordered as in group 1. A name inside a
       longer one that was found ("Cover" in "Take Cover") is not counted,
       nor is one that starts or ends with a filler word (see below).
    5. Entries holding the query as a phrase, by text relevance.
    6. Entries holding every word of the query, by text relevance.
    7. Every other entry holding any word of the query, by text relevance.

    Names are compared the way the index tokenizes them, so case, punctuation
    and accents make no difference. Groups 6 and 7 leave out the words a
    question is built from ("how", "does", "the" ...) unless the query has no
    others; a name is always matched as written. Text relevance is bm25 with a
    word in a name counting for more than the same word in the text. The
    ordering is the same on every call: ties end on the order entries were
    indexed in.

    Args:
        conn: An open index connection.
        query: Free text; it is never parsed as FTS5 syntax.
        category: Restrict the search to one category.
        limit: The most rows to return.
        offset: How many of the best rows to skip.
        filters: Conditions every row has to meet. They apply to every group
            above: an entry the query names is left out like any other.

    Returns:
        Entry rows, best first, with every column except ``raw_json``, and a
        ``snippet`` column: the part of the text that holds the query's words,
        or None when the text holds none of them (the entry matched on its
        name or traits).
    """
    if limit <= 0:
        return []
    rows, _ = _search(conn, query, category, limit, offset, filters, counted=False)
    return rows


def fts_search_page(
    conn: sqlite3.Connection,
    query: str,
    category: str | None = None,
    limit: int = 20,
    *,
    offset: int = 0,
    filters: Filters = NO_FILTERS,
) -> tuple[list[sqlite3.Row], int]:
    """Search as `fts_search` does, and say how many entries match in all.

    Args:
        conn: An open index connection.
        query: Free text; it is never parsed as FTS5 syntax.
        category: Restrict the search to one category.
        limit: The most rows to return.
        offset: How many of the best rows to skip.
        filters: Conditions every row has to meet.

    Returns:
        The rows `fts_search` returns for the same arguments, and the number
        of entries it would return in all with no limit and no offset.
    """
    rows, total = _search(conn, query, category, limit, offset, filters, counted=True)
    return rows, total


def _search(
    conn: sqlite3.Connection,
    query: str,
    category: str | None,
    limit: int,
    offset: int,
    filters: Filters,
    *,
    counted: bool,
) -> tuple[list[sqlite3.Row], int]:
    """The search behind `fts_search` and `fts_search_page`.

    Returns:
        The rows, and the number of entries that match, which is 0 unless
        ``counted``: a search that only wants its rows does not pay for it.
    """
    offset = max(offset, 0)
    # Rows wanted from the top of the ranking, to cut the page from its end.
    wanted = offset + max(limit, 0)
    allowed = _allowed(conn, _conditions(category, filters))
    if allowed is not None and not allowed:
        return [], 0
    entry_columns = _columns(conn, "entries")
    fts_columns = _columns(conn, "entries_fts")
    # An index built before former names were searchable has no such FTS column,
    # and naming a column the table lacks is an error rather than no match.
    name_columns = ["name"]
    if "former_names" in fts_columns:
        name_columns.append("former_names")

    words = [word for word in map(_tokens, query.split()) if word]
    if not words:
        return [], 0
    tokens = tuple(itertools.chain.from_iterable(words))
    # Every word of a query may be filler ("what is it"); then they are all there is.
    topical = [word for word in words if not _is_filler(word)] or words
    phrases = [_phrase(word) for word in topical]

    any_word = " OR ".join(phrases)
    every_name_word = (
        f"{{{' '.join(name_columns)}}} : ({' AND '.join(_phrase((t,)) for t in tokens)})"
    )
    names = (allowed, entry_columns, name_columns)

    named, starting = _named_by_query(conn, tokens, *names)
    ranked = [*named, *starting]

    def by_text(match: str) -> None:
        if len(ranked) < wanted:
            _extend(ranked, _by_relevance(conn, match, allowed, wanted + len(ranked)))

    by_text(every_name_word)
    if len(words) > 1:
        # A query that is itself a name is a lookup, and what it found leads. The
        # names of its separate words ("Magic" for "magic missile") would only
        # push down the entries that mention what was looked up.
        if not named and len(ranked) < wanted:
            _extend(ranked, _named_within_query(conn, words, any_word, *names))
        by_text(_phrase(tokens))
        by_text(" AND ".join(phrases))
    by_text(any_word)

    total = 0
    if counted:
        # Short of what was asked for, the ranking above is everything there is.
        # Otherwise it stopped early, and the entries are counted instead: every
        # group above holds either any word of the query or all of them in a name.
        total = len(ranked)
        if total >= wanted:
            total = _count(conn, f"({any_word}) OR ({every_name_word})", allowed)
    page = ranked[offset:wanted]
    # raw_json is several KB a row and no caller of a search shows it.
    columns = [c for c in entry_columns if c != "raw_json"]
    snippet_of = f"text : ({any_word})" if "text" in fts_columns else None
    return _fetch_in_order(conn, page, columns, fts_columns, snippet_of), total


def absent_words(conn: sqlite3.Connection, query: str) -> list[str]:
    """Words of a query that no entry holds, in its name, its traits or its text.

    Such a word finds nothing, whatever the rest of the query finds: it is a
    slip of spelling, or it is about something the rules do not cover. A word
    some entry does hold is never listed, however rare, so a query that is
    spelt correctly costs one probe of the search table a word and no more.

    Args:
        conn: An open index connection.
        query: Free text, as given to `fts_search`.

    Returns:
        The words, as the index tokenizes them, in the order the query has
        them and each once. The words a question is built from ("how",
        "does") are not looked at, nor is anything past the first
        `_MAX_QUERY_WORDS` words.
    """
    absent: list[str] = []
    seen: set[str] = set()
    for word in query.split()[:_MAX_QUERY_WORDS]:
        for token in _tokens(word):
            if token in seen or token in _FILLER_WORDS:
                continue
            seen.add(token)
            held = conn.execute(
                "SELECT rowid FROM entries_fts WHERE entries_fts MATCH ? LIMIT 1",
                [_phrase((token,))],
            ).fetchone()
            if held is None:
                absent.append(token)
    return absent


def name_words(conn: sqlite3.Connection) -> dict[str, int]:
    """Every word of an entry's name or former names, with how many entries have it.

    Reads every name in the index: a third of a second on a desktop, more on a
    small host. It is for building a vocabulary once, not for use in a query.

    Args:
        conn: An open index connection.

    Returns:
        The words, as the index tokenizes them, each with the number of
        entries whose name or former names hold it.
    """
    counts: dict[str, int] = {}

    def count(names: str) -> None:
        for token in set(_tokens(names)):
            counts[token] = counts.get(token, 0) + 1

    # Each statement is answered from an index that holds the column
    # (idx_entries_name, idx_entries_former_names), never from the rows.
    for (name,) in conn.execute("SELECT name FROM entries"):
        count(name)
    if _has_column(conn, "former_names"):
        for (former,) in conn.execute("SELECT former_names FROM entries WHERE former_names != ''"):
            count(former)
    return counts


def respell(query: str, replacements: Mapping[str, str]) -> str:
    """Replace words of a query, leaving the rest of it as it was written.

    Args:
        query: Free text.
        replacements: The words to replace, as the index tokenizes them (see
            `absent_words`), and what to put in place of each.

    Returns:
        The query with every occurrence of those words replaced, whatever its
        case; punctuation, spacing and the other words are untouched.
    """

    def swap(match: re.Match[str]) -> str:
        tokens = _tokens(match.group())
        return replacements.get(tokens[0], match.group()) if len(tokens) == 1 else match.group()

    return _TOKEN_RE.sub(swap, query)


def _allowed(conn: sqlite3.Connection, where: _Where) -> frozenset[int] | None:
    """Rowids of the entries that meet the conditions; None when there are no conditions.

    A search asks the search table half a dozen questions. Joined to
    ``entries`` to apply the conditions, each of them either reads a row of
    that table for every entry the words match, or, when SQLite judges the
    conditions the narrower side, looks every entry they allow up in the
    search table one by one: 150 to 250 ms a statement on the live index. So
    the conditions are applied once, here, from an index (`idx_entries_browse`
    where the index has it), and each question is then put to the search table
    alone and its answers checked against this set.
    """
    if not where.sql:
        return None
    rows = conn.execute(f"SELECT e.rowid FROM entries e WHERE 1 = 1{where.sql}", where.params)
    return frozenset(rowid for (rowid,) in rows)


def _count(conn: sqlite3.Connection, match: str, allowed: frozenset[int] | None) -> int:
    """How many entries match an FTS5 expression, of those allowed."""
    if allowed is None:
        (count,) = conn.execute(
            "SELECT count(*) FROM entries_fts WHERE entries_fts MATCH ?", [match]
        ).fetchone()
        return count
    rows = conn.execute("SELECT rowid FROM entries_fts WHERE entries_fts MATCH ?", [match])
    return len(allowed.intersection(rowid for (rowid,) in rows))


# bm25 weights in the order the FTS columns are declared: name, category (not
# indexed), traits, text, former_names. Unweighted, bm25 treats a row as one bag
# of words, so a long entry whose name is the query scores below short entries
# that repeat the word. An index with fewer FTS columns ignores the extra weights.
_BM25 = "bm25(entries_fts, 10.0, 0.0, 3.0, 1.0, 10.0)"

# Tokens in a snippet. FTS5 allows at most 64; 40 is about the 240 characters an
# excerpt cut from the start of the text has.
_SNIPPET_TOKENS = 40
SNIPPET_ELLIPSIS = "..."

_CATEGORY_ORDER = {str(c): i for i, c in enumerate(Category)}

_TOKEN_RE = re.compile(r"[^\W_]+")

# What a question is built from rather than about. Left in, these decide the
# ranking: they are in most entries, and a short entry that repeats "how" and
# "work" outscores the entry the question names. Kept to words that are never
# the subject of a rules question: "will" (the save) and "step" (the action)
# are not here.
_FILLER_WORDS = frozenset(
    "a an the this that these those there here "
    "i me my you your we our it its they their "
    "is are was were be been am do does did done can could should would may might must "
    "have has had get gets got "
    "what which who whom whose when where why how "
    "of to in on at for with from by as about into than then "
    "and or but if so not no while "
    "s t d ll re ve m "
    "work works working happen happens mean means much many".split()
)
# Words of a query looked at for names inside it, and the longest name looked
# for. A question does not spell out a longer name than this, and the bounds
# keep a pasted paragraph from becoming a MATCH of thousands of phrases.
_MAX_NAME_WORDS = 6
_MAX_QUERY_WORDS = 24


def _tokens(text: str) -> tuple[str, ...]:
    """Split text the way the index's unicode61 tokenizer does.

    Lower-cased runs of letters and digits with accents removed, so that a name
    read back from the index compares equal to a query the index matched it to.
    """
    if text.isascii():
        # Nearly every name and query. Decomposing costs several times the rest,
        # which shows when every name in the index is read: see `name_words`.
        return tuple(_TOKEN_RE.findall(text.lower()))
    decomposed = unicodedata.normalize("NFD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return tuple(_TOKEN_RE.findall(plain.lower()))


def _is_filler(word: tuple[str, ...]) -> bool:
    return all(token in _FILLER_WORDS for token in word)


def _phrase(tokens: Iterable[str]) -> str:
    """An FTS5 phrase of these tokens, in order.

    Tokens hold only letters and digits, so nothing in the phrase can be read
    as FTS5 syntax.
    """
    return '"' + " ".join(tokens) + '"'


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]


def _extend(ranked: list[int], rowids: Iterable[int]) -> None:
    seen = set(ranked)
    ranked.extend(r for r in rowids if r not in seen)


def _name_candidates(
    conn: sqlite3.Connection,
    phrases: list[str],
    allowed: frozenset[int] | None,
    entry_columns: list[str],
    name_columns: list[str],
    *,
    scored: bool,
) -> Iterator[tuple[sqlite3.Row, tuple[str, ...], list[tuple[str, ...]]]]:
    """Entries whose name starts with one of the phrases, or with a former name holding one.

    FTS5 can anchor a phrase to the start of a column but not to its end, and
    former names share one column, so this only narrows the candidates; what
    each is in fact called is for the caller to compare.

    Args:
        conn: An open index connection.
        phrases: FTS5 phrases, as `_phrase` makes them.
        allowed: Rowids a candidate must be among; None for any.
        entry_columns: Columns of the ``entries`` table.
        name_columns: FTS columns that hold names.
        scored: Whether to work out each row's text relevance to the phrases.
            bm25 counts the rows that hold each phrase of the expression, so
            it is asked for one phrase and never for the dozens a question
            breaks into.

    Yields:
        The row (with what `_name_order` reads, and a ``score`` that is 0
        unless ``scored``), the tokens of its name, and the tokens of each
        former name.
    """
    match = " OR ".join(f"name : ^ {phrase}" for phrase in phrases)
    if "former_names" in name_columns:
        match += " OR " + " OR ".join(f"former_names : {phrase}" for phrase in phrases)
    # A column the index was built without is left out, not faked: `_name_order`
    # treats a missing column as "nothing known", the same as `find_by_name` does.
    optional = "".join(
        f"e.{column} AS {column}, "
        for column in ("former_names", "license", "remastered_in")
        if column in entry_columns
    )
    sql = (
        f"SELECT e.rowid AS rowid, e.name AS name, e.category AS category, {optional}"
        f"{_BM25 if scored else '0.0'} AS score "
        "FROM entries_fts JOIN entries e ON e.rowid = entries_fts.rowid "
        "WHERE entries_fts MATCH ?"
    )
    for row in conn.execute(sql, [match]):
        if allowed is not None and row["rowid"] not in allowed:
            continue
        yield row, _tokens(row["name"]), [_tokens(n) for n in row_former_names(row)]


def _named_by_query(
    conn: sqlite3.Connection,
    tokens: tuple[str, ...],
    allowed: frozenset[int] | None,
    entry_columns: list[str],
    name_columns: list[str],
) -> tuple[list[int], list[int]]:
    """Rowids of entries whose name or a former name is the query, and of those it starts.

    Returns:
        The entries the query names, in the order documented for `fts_search`,
        then the entries whose name it only starts.
    """
    named: list[tuple[tuple[float, ...], int]] = []
    starting: list[tuple[tuple[float, ...], int]] = []
    candidates = _name_candidates(
        conn, [_phrase(tokens)], allowed, entry_columns, name_columns, scored=True
    )
    for row, own, formers in candidates:
        if own == tokens or tokens in formers:
            named.append(((own != tokens, *_name_order(row)), row["rowid"]))
            continue
        longer = [n for n in (own, *formers) if n[: len(tokens)] == tokens]
        if longer:
            extra = min(len(n) for n in longer) - len(tokens)
            starting.append(((extra, row["score"], row["rowid"]), row["rowid"]))
    return [r for _, r in sorted(named)], [r for _, r in sorted(starting)]


def _named_within_query(
    conn: sqlite3.Connection,
    words: list[tuple[str, ...]],
    any_word: str,
    allowed: frozenset[int] | None,
    entry_columns: list[str],
    name_columns: list[str],
) -> list[int]:
    """Rowids of entries whose name or a former name is a run of the query's words.

    A question names what it is about: "how does flanking work" holds the name
    "Flanking", and "can I take cover while prone" holds "Take Cover" and
    "Prone". It holds "Cover" too, but only inside the longer name, and a name
    found that way is not counted. The run that is the whole query is left to
    `_named_by_query`.

    Args:
        conn: An open index connection.
        words: The query, as the tokens of each of its words.
        any_word: The FTS5 expression for any word of the query, against which
            names of the same length are ranked.
        allowed: Rowids an entry must be among; None for any.
        entry_columns: Columns of the ``entries`` table.
        name_columns: FTS columns that hold names.

    Returns:
        Longest name first; then the name whose best entry is most relevant to
        the whole query, which puts "Fireball" before "Damage" for "how much
        damage does fireball do"; then, among entries sharing a name, the
        order `find_by_name` gives them.
    """
    words = words[:_MAX_QUERY_WORDS]
    runs: set[tuple[str, ...]] = set()
    for start in range(len(words)):
        for end in range(start + 1, min(len(words), start + _MAX_NAME_WORDS) + 1):
            run = words[start:end]
            # A run has to start and end on a word the question is about. A name
            # with a filler word inside it ("Raise a Shield") is found; one that
            # starts or ends with one ("The Harder They Fall") is found only when
            # it is the whole query. Every phrase that starts with "the" or "is"
            # costs a walk through most of the index, and a question breaks into
            # dozens of them: on the live index that was most of the search time.
            if len(run) < len(words) and not (_is_filler(run[0]) or _is_filler(run[-1])):
                runs.add(tuple(itertools.chain.from_iterable(run)))
    if not runs:
        return []

    found: list[tuple[tuple[str, ...], bool, sqlite3.Row]] = []
    candidates = _name_candidates(
        conn,
        [_phrase(run) for run in sorted(runs)],
        allowed,
        entry_columns,
        name_columns,
        scored=False,
    )
    for row, own, formers in candidates:
        named = [n for n in (own, *formers) if n in runs]
        if named:
            run = max(named, key=len)
            found.append((run, run != own, row))
    matched = {run for run, _, _ in found}
    found = [f for f in found if not any(_within(f[0], longer) for longer in matched)]

    scores = _scores(conn, any_word, [row["rowid"] for _, _, row in found])
    best: dict[tuple[str, ...], float] = {}
    for run, _, row in found:
        best[run] = min(best.get(run, 0.0), scores.get(row["rowid"], 0.0))
    found.sort(key=lambda f: (-len(f[0]), best[f[0]], f[0], f[1], *_name_order(f[2])))
    return [row["rowid"] for _, _, row in found]


def _within(run: tuple[str, ...], longer: tuple[str, ...]) -> bool:
    """Whether ``run`` is a shorter stretch of ``longer``."""
    size = len(run)
    return size < len(longer) and any(
        longer[i : i + size] == run for i in range(len(longer) - size + 1)
    )


# Rowids bound per statement: under the 999 bound variables at which SQLite
# builds older than 3.32 stop.
_ROWID_CHUNK = 500


def _scores(conn: sqlite3.Connection, match: str, rowids: list[int]) -> dict[int, float]:
    """Text relevance of these rows to an FTS5 expression; a row it does not match is absent."""
    scores: dict[int, float] = {}
    for start in range(0, len(rowids), _ROWID_CHUNK):
        chunk = rowids[start : start + _ROWID_CHUNK]
        # A lookup a row. `MATCH ? AND rowid IN (...)` on the FTS table would
        # instead walk every row the expression matches and discard most.
        rows = conn.execute(
            f"SELECT e.rowid AS rowid, (SELECT {_BM25} FROM entries_fts "
            "WHERE entries_fts MATCH ? AND entries_fts.rowid = e.rowid) AS score "
            f"FROM entries e WHERE e.rowid IN ({', '.join('?' * len(chunk))})",
            [match, *chunk],
        )
        scores.update((row["rowid"], row["score"]) for row in rows if row["score"] is not None)
    return scores


def _by_relevance(
    conn: sqlite3.Connection, match: str, allowed: frozenset[int] | None, limit: int
) -> list[int]:
    """Rowids matching an FTS5 expression, of those allowed, most relevant first."""
    sql = (
        f"SELECT rowid, {_BM25} AS score FROM entries_fts "
        "WHERE entries_fts MATCH ? ORDER BY score, rowid"
    )
    if allowed is None:
        return [row["rowid"] for row in conn.execute(f"{sql} LIMIT ?", [match, limit])]
    # No LIMIT in the statement: it would count rows that are then dropped.
    ranked = (row["rowid"] for row in conn.execute(sql, [match]))
    return list(itertools.islice((rowid for rowid in ranked if rowid in allowed), limit))


def _fetch_in_order(
    conn: sqlite3.Connection,
    rowids: list[int],
    entry_columns: list[str],
    fts_columns: Sequence[str] = (),
    snippet_of: str | None = None,
) -> list[sqlite3.Row]:
    """Load the rows found, in the order found.

    Args:
        conn: An open index connection.
        rowids: The rows to load, in the order to return them.
        entry_columns: The columns to load.
        fts_columns: Columns of the search table, when a snippet is wanted.
        snippet_of: The FTS5 expression to cut each row's ``snippet`` around;
            None for no snippet.

    Returns:
        The rows, each with a ``snippet`` column that is None when no snippet
        was asked for or the row's text does not match the expression.
    """
    if not rowids:
        return []
    columns = ", ".join(f"e.{c} AS {c}" for c in entry_columns)
    marks = ", ".join("?" * len(rowids))
    params: list[object] = list(rowids)
    snippet = "NULL"
    if snippet_of is not None:
        # One lookup a row, and only for the rows returned: asked for in the
        # ranking queries, a snippet would be cut for every row that matched.
        # An entry whose text holds none of the words has no row here, so NULL.
        snippet = (
            f"(SELECT snippet(entries_fts, {fts_columns.index('text')}, '', '', "
            f"'{SNIPPET_ELLIPSIS}', {_SNIPPET_TOKENS}) FROM entries_fts "
            "WHERE entries_fts MATCH ? AND entries_fts.rowid = e.rowid)"
        )
        params.insert(0, snippet_of)
    rows = conn.execute(
        f"SELECT e.rowid AS rowid, {columns}, {snippet} AS snippet "
        f"FROM entries e WHERE e.rowid IN ({marks})",
        params,
    ).fetchall()
    by_rowid = {row["rowid"]: row for row in rows}
    return [by_rowid[r] for r in rowids if r in by_rowid]
