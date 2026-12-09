"""SQLite + FTS5 storage helpers."""

from __future__ import annotations

import itertools
import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Mapping
from importlib import resources
from pathlib import Path
from urllib.parse import quote

from pydantic import ValidationError

from pf_helper.models import LICENSE_OGL, LICENSE_ORC, Category, Entry, RemasteredIn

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
    rows = conn.execute(
        f"SELECT rowid, * FROM entries WHERE name = ? COLLATE NOCASE AND {where}",
        (name, *params),
    ).fetchall()
    if not rows and _has_column(conn, "former_names"):
        # instr over newline-fenced text rather than LIKE: a name may contain % or _.
        # `former_names != ''` is word for word the condition of the partial index
        # idx_entries_former_names, which is what lets SQLite use it. The unary plus
        # keeps the planner off the category index, which would read every entry of
        # the category where the partial index reads only the renamed ones.
        rows = conn.execute(
            "SELECT rowid, * FROM entries WHERE former_names != '' "
            "AND instr(char(10) || lower(former_names) || char(10), "
            f"char(10) || lower(?) || char(10)) > 0 AND {where.replace('category', '+category')}",
            (name, *params),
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
    """Search the index, putting the entries the query names before those that mention it.

    Results come in four groups, in this order:

    1. Entries whose name, or a former name, is the query. Entries currently
       called that come before entries that used to be; after that they follow
       the order categories are declared in `Category` (what players look up by
       name first: spells, feats, creatures ... then traits, rules), then
       entries a remaster has not superseded before ones it has, then text
       relevance.
    2. Entries whose name, or a former name, starts with the query: fewest
       extra words first, then text relevance.
    3. Entries whose name and former names hold every word of the query, by
       text relevance.
    4. Every other entry holding any word of the query, by text relevance.

    Names are compared the way the index tokenizes them, so case, punctuation
    and accents make no difference. Text relevance is bm25 with a word in a
    name counting for more than the same word in the text. The ordering is
    the same on every call: ties end on the order entries were indexed in.

    Args:
        conn: An open index connection.
        query: Free text; it is never parsed as FTS5 syntax.
        category: Restrict the search to one category.
        limit: The most rows to return.

    Returns:
        Entry rows, best first, with every column except ``raw_json``.
    """
    if limit <= 0:
        return []
    entry_columns = _columns(conn, "entries")
    # An index built before former names were searchable has no such FTS column,
    # and naming a column the table lacks is an error rather than no match.
    name_columns = ["name"]
    if "former_names" in _columns(conn, "entries_fts"):
        name_columns.append("former_names")

    ranked: list[int] = []
    tokens = _tokens(query)
    if tokens:
        ranked = _named_by_query(conn, tokens, category, entry_columns, name_columns)
        if len(ranked) < limit:
            every_word = " AND ".join(f'"{t}"' for t in tokens)
            match = f"{{{' '.join(name_columns)}}} : ({every_word})"
            _extend(ranked, _by_relevance(conn, match, category, limit + len(ranked)))
    if len(ranked) < limit:
        _extend(ranked, _by_relevance(conn, _to_match_query(query), category, limit + len(ranked)))
    return _fetch_in_order(conn, ranked[:limit], entry_columns)


# bm25 weights in the order the FTS columns are declared: name, category (not
# indexed), traits, text, former_names. Unweighted, bm25 treats a row as one bag
# of words, so a long entry whose name is the query scores below short entries
# that repeat the word. An index with fewer FTS columns ignores the extra weights.
_BM25 = "bm25(entries_fts, 10.0, 0.0, 3.0, 1.0, 10.0)"

_CATEGORY_ORDER = {str(c): i for i, c in enumerate(Category)}

_TOKEN_RE = re.compile(r"[^\W_]+")


def _tokens(text: str) -> tuple[str, ...]:
    """Split text the way the index's unicode61 tokenizer does.

    Lower-cased runs of letters and digits with accents removed, so that a name
    read back from the index compares equal to a query the index matched it to.
    """
    decomposed = unicodedata.normalize("NFD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return tuple(_TOKEN_RE.findall(plain.lower()))


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]


def _extend(ranked: list[int], rowids: Iterable[int]) -> None:
    seen = set(ranked)
    ranked.extend(r for r in rowids if r not in seen)


def _named_by_query(
    conn: sqlite3.Connection,
    tokens: tuple[str, ...],
    category: str | None,
    entry_columns: list[str],
    name_columns: list[str],
) -> list[int]:
    """Rowids of entries whose name or a former name is, or starts with, the query.

    FTS5 can anchor a phrase to the start of a column but not to its end, and
    former names share one column, so it only narrows the candidates; which of
    them the query names outright is decided here from the names themselves.
    """
    phrase = '"' + " ".join(tokens) + '"'
    match = f"name : ^ {phrase}"
    if "former_names" in name_columns:
        match += f" OR former_names : {phrase}"
    former = "e.former_names" if "former_names" in entry_columns else "''"
    superseded = "e.remastered_in IS NOT NULL" if "remastered_in" in entry_columns else "0"
    sql = (
        f"SELECT e.rowid AS rowid, e.name AS name, e.category AS category, "
        f"{former} AS former_names, {superseded} AS superseded, {_BM25} AS score "
        "FROM entries_fts JOIN entries e ON e.rowid = entries_fts.rowid "
        "WHERE entries_fts MATCH ?"
    )
    params: list[object] = [match]
    if category:
        sql += " AND e.category = ?"
        params.append(category)

    keyed: list[tuple[tuple[float, ...], int]] = []
    for row in conn.execute(sql, params):
        own = _tokens(row["name"])
        formers = [_tokens(n) for n in (row["former_names"] or "").split(_FORMER_NAME_SEP) if n]
        tail = (row["score"], row["rowid"])
        if own == tokens or tokens in formers:
            order = _CATEGORY_ORDER.get(row["category"], len(_CATEGORY_ORDER))
            keyed.append(((0, own != tokens, order, row["superseded"], *tail), row["rowid"]))
            continue
        starting = [n for n in (own, *formers) if n[: len(tokens)] == tokens]
        if starting:
            extra = min(len(n) for n in starting) - len(tokens)
            keyed.append(((1, extra, *tail), row["rowid"]))
    return [rowid for _, rowid in sorted(keyed)]


def _by_relevance(
    conn: sqlite3.Connection, match: str, category: str | None, limit: int
) -> list[int]:
    """Rowids matching an FTS5 expression, most relevant first."""
    sql = f"SELECT entries_fts.rowid AS rowid, {_BM25} AS score FROM entries_fts "
    params: list[object] = [match]
    if category:
        # The FTS table does not index category; the content table does.
        sql += (
            "JOIN entries e ON e.rowid = entries_fts.rowid "
            "WHERE entries_fts MATCH ? AND e.category = ? "
        )
        params.append(category)
    else:
        sql += "WHERE entries_fts MATCH ? "
    sql += "ORDER BY score, entries_fts.rowid LIMIT ?"
    params.append(limit)
    return [row["rowid"] for row in conn.execute(sql, params)]


def _fetch_in_order(
    conn: sqlite3.Connection, rowids: list[int], entry_columns: list[str]
) -> list[sqlite3.Row]:
    if not rowids:
        return []
    # raw_json is several KB a row and no caller of a search shows it.
    columns = ", ".join(c for c in entry_columns if c != "raw_json")
    marks = ", ".join("?" * len(rowids))
    rows = conn.execute(
        f"SELECT rowid, {columns} FROM entries WHERE rowid IN ({marks})", rowids
    ).fetchall()
    by_rowid = {row["rowid"]: row for row in rows}
    return [by_rowid[r] for r in rowids if r in by_rowid]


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
