"""What Discord offers while a `/lookup` or `/search` option is being typed.

Discord asks again on every keystroke and waits three seconds for at most 25
choices, so everything here is either pure or one indexed read.
"""

from __future__ import annotations

import sqlite3
import threading
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from discord import app_commands

from pf_helper.models import Category
from pf_helper.store import db

# Discord's caps: choices in one reply, and characters in a choice's name or value.
MAX_CHOICES = 25
_CHOICE_TEXT_LIMIT = 100
# Names read for one reply. More than are shown: entries that cannot be told
# apart are offered once, and the list should still fill.
_ROWS_READ = 3 * MAX_CHOICES

_CATEGORIES = tuple(c.value for c in Category)


def known_category(text: str | None) -> str | None:
    """The category ``text`` names, or None when it names none.

    Typed text is met half-way ("Class Feature" is ``class-feature``); a
    misspelling is not, so that the caller can say so instead of guessing.
    """
    if text is None:
        return None
    value = _as_category(text)
    return value if value in _CATEGORIES else None


def _as_category(text: str) -> str:
    return "-".join(text.lower().replace("_", " ").replace("-", " ").split())


def category_choices(current: str) -> list[app_commands.Choice[str]]:
    """Categories to offer for what has been typed so far.

    There are more categories than the 25 fixed choices Discord allows on an
    option, which is why they are offered this way.

    Args:
        current: The text typed so far; may be empty.

    Returns:
        At most `MAX_CHOICES` choices: categories that start with the text, then
        those that contain it, each group in the order `Category` declares.
    """
    typed = _as_category(current)
    starts = [c for c in _CATEGORIES if c.startswith(typed)]
    contains = [c for c in _CATEGORIES if typed in c and c not in starts]
    return [app_commands.Choice(name=c, value=c) for c in (starts + contains)[:MAX_CHOICES]]


def _label(row: sqlite3.Row, *, detailed: bool) -> str:
    tags = [row["category"]]
    if detailed:
        if row["level"] is not None:
            tags.append(f"level {row['level']}")
        if row["source_book"]:
            tags.append(row["source_book"])
    suffix = f" ({', '.join(tags)})"
    name = row["name"]
    room = _CHOICE_TEXT_LIMIT - len(suffix)
    if len(name) > room:
        # The name gives way before the tags: they are what tells two apart.
        name = name[: max(0, room - 1)] + "…"
    return (name + suffix)[:_CHOICE_TEXT_LIMIT]


def entry_choices(rows: Sequence[sqlite3.Row]) -> list[app_commands.Choice[str]]:
    """Turn name-index rows into choices that each select exactly one entry.

    A choice reads "Grab (action)". Entries that share name and category also
    show level and source book. A choice submits the entry's id, which
    `/lookup` fetches directly, so picking "Grab (trait)" cannot land on the
    action. Entries that still read the same are offered once (the first).

    Args:
        rows: Rows as `pf_helper.store.db.names_with_prefix` returns them.

    Returns:
        At most `MAX_CHOICES` choices, in the order of ``rows``.
    """
    shared = Counter((row["name"].lower(), row["category"]) for row in rows)
    choices: dict[str, app_commands.Choice[str]] = {}
    for row in rows:
        label = _label(row, detailed=shared[row["name"].lower(), row["category"]] > 1)
        # An id too long to submit (none is, today) falls back to the name: the
        # lookup then picks among its namesakes as it does for a typed name.
        value = row["id"] if len(row["id"]) <= _CHOICE_TEXT_LIMIT else row["name"]
        choices.setdefault(label, app_commands.Choice(name=label, value=value))
    return list(choices.values())[:MAX_CHOICES]


class NameIndex:
    """The entry names autocomplete reads, on a connection of its own.

    Its own connection, so a keystroke never waits behind a search that holds
    the retriever's. Safe to call from any thread: one read at a time.
    """

    def __init__(self, db_path: str | Path) -> None:
        """Open the index at ``db_path`` read-only.

        Raises:
            pf_helper.store.db.IndexUnavailableError: The index is missing or
                cannot be served.
        """
        self._lock = threading.Lock()
        self._closed = False
        self._conn = db.open_index(db_path)

    def choices(self, prefix: str, category: str | None) -> list[app_commands.Choice[str]]:
        """Choices for entries whose name starts with ``prefix``.

        Args:
            prefix: The text typed so far.
            category: Offer only entries of this category.

        Raises:
            sqlite3.Error: The index could not be read, or has been closed.
        """
        with self._lock:
            rows = db.names_with_prefix(self._conn, prefix, category, _ROWS_READ)
        return entry_choices(rows)

    def close(self) -> None:
        """Close the connection, waiting for a read in progress. Safe to call twice."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()
