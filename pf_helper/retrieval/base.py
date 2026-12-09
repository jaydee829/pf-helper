"""Retriever interface. Implementations: Fts5Retriever (v1); Vector/Hybrid later."""

from __future__ import annotations

from abc import ABC, abstractmethod

from pf_helper.models import (
    MAX_OTHER_MATCHES,
    NO_FILTERS,
    EntryDetail,
    EntryList,
    Filters,
    SearchHit,
    SearchResults,
)

__all__ = ["MAX_LIMIT", "MAX_OTHER_MATCHES", "NO_FILTERS", "Retriever"]

# The most entries one call returns, whatever limit it asks for. The rest are
# reached with `offset`.
MAX_LIMIT = 50


class Retriever(ABC):
    def close(self) -> None:  # noqa: B027 - optional hook, not every retriever holds a resource
        """Release anything the retriever holds open. Safe to call more than once."""

    @abstractmethod
    def search(self, query: str, category: str | None, limit: int) -> list[SearchHit]:
        """Find the entries that best match the query: the first page of `search_page`.

        A misspelt word is corrected as `search_page` corrects it, but nothing
        here says so; a caller that has to tell the user reads `search_page`.

        Args:
            query: Free text.
            category: Restrict the search to one category.
            limit: The most hits to return, between 1 and `MAX_LIMIT`; a value
                outside that range is brought into it.

        Returns:
            The hits, best first.
        """

    @abstractmethod
    def search_page(
        self,
        query: str,
        category: str | None,
        limit: int,
        *,
        offset: int = 0,
        filters: Filters = NO_FILTERS,
    ) -> SearchResults:
        """Find the entries that match the query and the filters, a page at a time.

        With no offset and no filters the hits are those of `search`, in the
        same order.

        A retriever may take a word of the query that no entry holds for a
        misspelling and search for the word it takes it to mean. The result's
        ``corrected_query`` is then the query searched, and the hits and the
        total are for that query on every page; it is None when the query was
        searched as given. A query whose words are all in the index is never
        changed.

        Args:
            query: Free text.
            category: Restrict the search to one category.
            limit: The most hits to return, between 1 and `MAX_LIMIT`; a value
                outside that range is brought into it.
            offset: How many of the best hits to skip. Negative counts as 0.
            filters: Conditions every hit has to meet.

        Returns:
            The page of hits, best first, and how many entries match in all.
        """

    @abstractmethod
    def list_entries(
        self,
        category: str | None,
        limit: int,
        *,
        offset: int = 0,
        filters: Filters = NO_FILTERS,
    ) -> EntryList:
        """List the entries of a category, or that meet the filters, a page at a time.

        Args:
            category: Restrict the listing to one category.
            limit: The most entries to return, between 1 and `MAX_LIMIT`; a
                value outside that range is brought into it.
            offset: How many entries to skip. Negative counts as 0.
            filters: Conditions every entry has to meet.

        Returns:
            The page of entries, by level (entries with none first) and then by
            name, and how many there are in all.
        """

    @abstractmethod
    def get(self, name: str, category: str | None) -> EntryDetail | None:
        """Fetch the entry with this exact name, or that used to have it.

        Several entries can share a name. The one returned is the same on every
        call, and its ``other_matches`` lists the rest (at most
        `MAX_OTHER_MATCHES`; ``other_match_count`` is how many there are).

        Args:
            name: The entry's name, matched case-insensitively.
            category: Restrict the lookup to one category.

        Returns:
            The entry, or None when nothing has that name.
        """

    @abstractmethod
    def get_by_id(self, entry_id: str) -> EntryDetail | None:
        """Fetch exactly the entry a search hit or an ``other_matches`` item names.

        Args:
            entry_id: The ``id`` of the hit.

        Returns:
            The entry, with no ``other_matches``, or None when no entry has that id.
        """
