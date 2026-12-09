"""What Discord offers while an option of a command that reads the index is being typed.

That is `/lookup`, `/search`, `/browse`, `/condition` and the lists of `/encounter`.

Discord asks again on every keystroke and waits three seconds for at most 25
choices, so everything here is either pure or one indexed read. The traits and
books of the index are the one exception, and are read once, when the bot starts.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterable, Sequence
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


# difflib ratio for a "did you mean": only what is very close to what was typed.
_CLOSE_CUTOFF = 0.6

# The sources spell one book "Pathfinder Player Core" and "Player Core". The
# index treats the two as one when it filters by book (`db._conditions`), so
# they are one book here too.
_BOOK_PREFIX = "pathfinder "


def _book_key(text: str) -> str:
    return text.strip().lower().removeprefix(_BOOK_PREFIX).strip()


def _most_used_first(counts: Counter[str]) -> list[str]:
    return sorted(counts, key=lambda value: (-counts[value], value))


class FilterValues:
    """The traits and the books the index holds, kept in memory.

    What `/search` and `/browse` suggest for `traits` and `source`, and what
    they check those options against. Nothing here reads the index: a keystroke
    costs a pass over a few hundred short strings.

    Attributes:
        traits: Every trait, lower-case, the most used first.
        books: Every book once, the one with the most entries first.
    """

    def __init__(self, rows: Iterable[tuple[str | None, str | None]]) -> None:
        """Count the traits and books of every entry.

        Args:
            rows: Each entry's traits (comma-separated, as the index stores
                them) and its book, as `pf_helper.store.db.traits_and_books`
                yields them.
        """
        traits: Counter[str] = Counter()
        spellings: dict[str, Counter[str]] = {}
        for entry_traits, book in rows:
            # Lower-cased because the sources differ: Foundry has "fire", AON "Fire".
            traits.update(t.strip().lower() for t in (entry_traits or "").split(",") if t.strip())
            if book and _book_key(book):
                spellings.setdefault(_book_key(book), Counter())[book.strip()] += 1
        self._traits = frozenset(traits)
        self.traits: tuple[str, ...] = tuple(_most_used_first(traits))
        size = Counter({key: sum(counts.values()) for key, counts in spellings.items()})
        # A book is shown the way most of its entries spell it.
        self._books = {key: _most_used_first(spellings[key])[0] for key in _most_used_first(size)}
        self.books: tuple[str, ...] = tuple(self._books.values())

    def known_trait(self, text: str) -> str | None:
        """The trait ``text`` names, lower-case, or None when no entry has it."""
        trait = text.strip().lower()
        return trait if trait in self._traits else None

    def known_book(self, text: str) -> str | None:
        """The book ``text`` names, as the index spells it, or None when it holds none.

        Case and a leading "Pathfinder" make no difference, as for the filter.
        """
        return self._books.get(_book_key(text))

    def close_traits(self, text: str, n: int = 1) -> list[str]:
        """Traits very close to a misspelt one, the closest first."""
        return difflib.get_close_matches(
            text.strip().lower(), self.traits, n=n, cutoff=_CLOSE_CUTOFF
        )

    def close_books(self, text: str, n: int = 2) -> list[str]:
        """Books whose name is very close to a misspelt one, the closest first."""
        keys = difflib.get_close_matches(_book_key(text), self._books, n=n, cutoff=_CLOSE_CUTOFF)
        return [self._books[key] for key in keys]

    def trait_choices(self, current: str) -> list[app_commands.Choice[str]]:
        """Traits to offer for a comma-separated list as it is typed.

        Discord has no option that takes several values, so `traits` is one
        text. The trait after the last comma is the one being typed; a choice
        submits the whole list with that trait completed.

        Args:
            current: The text typed so far; may be empty.

        Returns:
            At most `MAX_CHOICES` choices: traits that start with what is being
            typed, then those that contain it, the most used first. Traits
            already in the list are left out, and so is a list too long to submit.
        """
        *before, typing = (part.strip() for part in current.split(","))
        chosen = [part for part in before if part]
        taken = {part.lower() for part in chosen}
        typed = typing.lower()
        free = [t for t in self.traits if t not in taken]
        starts = [t for t in free if t.startswith(typed)]
        contains = [t for t in free if typed in t and not t.startswith(typed)]
        lists = (", ".join([*chosen, trait]) for trait in starts + contains)
        fitting = [text for text in lists if len(text) <= _CHOICE_TEXT_LIMIT]
        return [app_commands.Choice(name=text, value=text) for text in fitting[:MAX_CHOICES]]

    def book_choices(self, current: str) -> list[app_commands.Choice[str]]:
        """Books to offer for what has been typed so far.

        Args:
            current: The text typed so far; may be empty.

        Returns:
            At most `MAX_CHOICES` choices: books whose name starts with the
            text (with or without "Pathfinder"), then those that contain it,
            each group with the biggest book first.
        """
        typed = current.strip().lower()
        key = _book_key(current)
        starts, contains = [], []
        for book_key, book in self._books.items():
            if len(book) > _CHOICE_TEXT_LIMIT:
                continue
            if book_key.startswith(key) or book.lower().startswith(typed):
                starts.append(book)
            elif key in book_key or typed in book.lower():
                contains.append(book)
        return [app_commands.Choice(name=b, value=b) for b in (starts + contains)[:MAX_CHOICES]]


# The count that may lead an item of one of /encounter's lists ("2x ", "2 "),
# and an item that is a level and so has no name to complete.
_LISTED_COUNT = re.compile(r"\d+\s*[x×]?\s+", re.IGNORECASE)
_LISTED_LEVEL = re.compile(r"[+-]?\d*")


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

    def listed_choices(self, current: str, category: str) -> list[app_commands.Choice[str]]:
        """Choices that complete the last item of a comma-separated list to a name.

        For `/encounter`, whose lists hold levels and names. A choice submits
        the whole list, as `FilterValues.trait_choices` does, with the count
        typed before the name kept. A name several entries share is offered
        once: text is all the list holds, and the command sorts them out.

        Args:
            current: The list typed so far.
            category: Offer only names of this category.

        Returns:
            At most `MAX_CHOICES` choices; none while the last item is empty
            or a level, and none for a list too long to submit.

        Raises:
            sqlite3.Error: The index could not be read, or has been closed.
        """
        *before, typing = (part.strip() for part in current.split(","))
        count = _LISTED_COUNT.match(typing)
        lead = count.group() if count else ""
        prefix = typing[len(lead) :]
        if not prefix or _LISTED_LEVEL.fullmatch(prefix):
            return []
        with self._lock:
            rows = db.names_with_prefix(self._conn, prefix, category, _ROWS_READ)
        kept = [part for part in before if part]
        lists = (", ".join([*kept, lead + name]) for name in dict.fromkeys(r["name"] for r in rows))
        fitting = [text for text in lists if len(text) <= _CHOICE_TEXT_LIMIT]
        return [app_commands.Choice(name=text, value=text) for text in fitting[:MAX_CHOICES]]

    def filter_values(self) -> FilterValues:
        """Read the traits and books of the whole index. For once, at start.

        Raises:
            sqlite3.Error: The index could not be read, or has been closed.
        """
        with self._lock:
            return FilterValues(db.traits_and_books(self._conn))

    def close(self) -> None:
        """Close the connection, waiting for a read in progress. Safe to call twice."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()
