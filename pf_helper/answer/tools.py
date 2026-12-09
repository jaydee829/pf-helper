"""Shared retriever-tool logic for the agentic engines (search / get_entry).

Returns plain JSON-able payloads and records (name -> source_url) into `sources`.
The Claude engine wraps these in MCP tool-result envelopes; the OpenAI-compatible
engine json.dumps them for tool messages.

The tools' descriptions and argument schemas are here too, so every engine tells
its model the same thing about them.
"""

from __future__ import annotations

from collections.abc import Mapping

from pf_helper.models import NO_FILTERS, EntryDetail, EntryRef, Filters
from pf_helper.retrieval.base import Retriever

_SEARCH_LIMIT = 8

SEARCH_DESCRIPTION = (
    "Search PF2e rules; returns id/name/category/excerpt/source_url for each hit, "
    "with its level and traits where it has them. Narrow the search with "
    "`category`, `min_level`/`max_level`, `traits` and `source`. "
    "To read a hit in full, pass its id to get_entry."
)
GET_ENTRY_DESCRIPTION = (
    "Get one full PF2e entry. Give `id` or `name`. After a search, pass the hit's "
    "`id`: that returns exactly the entry found. Without an id, give the exact "
    "`name` (and optionally `category`). Several entries can share a name; you "
    "then get the most likely one, and its `other_matches` lists the others. If "
    "one of those is the entry meant, call again with its `id`."
)
# JSON Schema, as both the Claude Agent SDK and an OpenAI-compatible endpoint take it.
# The filters are the MCP `search` tool's, under the same names (pf_helper.server).
SEARCH_PARAMETERS: dict = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "category": {"type": "string"},
        "min_level": {
            "type": "integer",
            "description": "Lowest level or spell rank wanted, inclusive.",
        },
        "max_level": {
            "type": "integer",
            "description": "Highest level or spell rank wanted, inclusive.",
        },
        "traits": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Traits the entry must have, every one, e.g. ['fire', 'dwarf'].",
        },
        "source": {
            "type": "string",
            "description": "The book the entry is from, e.g. 'Player Core'.",
        },
    },
    "required": ["query"],
}
# No argument is required: a caller sends `id`, or `name`.
GET_ENTRY_PARAMETERS: dict = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "The `id` of a search hit. Preferred."},
        "name": {"type": "string", "description": "Exact entry name, when there is no id."},
        "category": {"type": "string", "description": "Narrows a lookup by name."},
    },
}

_NOTHING_TO_LOOK_UP = "Give `id` (from a search hit) or `name`."


def _whole_number(value: object) -> int | None:
    """A level as a model may send it: 3, "3" or 3.0. Anything else is no level."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def search_filters(args: Mapping[str, object] | None) -> Filters:
    """Read the filters out of the arguments a model sent to the `search` tool.

    The arguments are whatever the model wrote. A filter that cannot be read
    is left out, so that a malformed one widens the search instead of failing
    it: the model still gets hits, each showing its level and traits.

    Args:
        args: The tool call's arguments; keys other than the filters' are ignored.

    Returns:
        The filters, equal to `NO_FILTERS` when none was sent.
    """
    args = args or {}
    traits = args.get("traits")
    if isinstance(traits, str):
        traits = traits.split(",")
    if not isinstance(traits, list | tuple):
        traits = ()
    source = args.get("source")
    return Filters(
        min_level=_whole_number(args.get("min_level")),
        max_level=_whole_number(args.get("max_level")),
        traits=tuple(t.strip() for t in traits if isinstance(t, str) and t.strip()),
        source=(source.strip() or None) if isinstance(source, str) else None,
    )


def search_payload(
    retriever: Retriever,
    sources: dict[str, str],
    query: str,
    category: str | None,
    args: Mapping[str, object] | None = None,
) -> list[dict]:
    """Run the `search` tool for an engine.

    Args:
        retriever: The rules index.
        sources: Filled with name -> source_url for each hit.
        query: The model's search text.
        category: A category to search in; blank or None for all.
        args: The tool call's arguments, for the filters in them (see
            `search_filters`).

    Returns:
        One dict per hit, best first. Each carries the hit's ``id``, and its
        level and traits when it has them.
    """
    filters = search_filters(args)
    if filters == NO_FILTERS:
        hits = retriever.search(query, category=category or None, limit=_SEARCH_LIMIT)
    else:
        page = retriever.search_page(query, category or None, _SEARCH_LIMIT, filters=filters)
        hits = page.result
    payload: list[dict] = []
    for h in hits:
        sources[h.name] = h.source_url
        item: dict = {
            "id": h.id,
            "name": h.name,
            "category": h.category,
            "source_url": h.source_url,
        }
        # What the filters are about, so the model can see why a hit is here and
        # what to narrow by. Left out when empty, as `get_entry_payload` does.
        if h.level is not None:
            item["level"] = h.level
        if h.traits:
            item["traits"] = h.traits
        item["excerpt"] = h.excerpt
        payload.append(item)
    return payload


def get_entry_payload(
    retriever: Retriever,
    sources: dict[str, str],
    name: str | None,
    category: str | None,
    entry_id: str | None = None,
) -> dict | None:
    """Run the `get_entry` tool for an engine.

    Args:
        retriever: The rules index.
        sources: Gains name -> source_url for the entry returned.
        name: Exact entry name. Ignored when ``entry_id`` is given.
        category: Narrows a lookup by name; blank or None for any.
        entry_id: The id of a search hit. Blank counts as not given.

    Returns:
        The entry; None when there is no such entry; or a dict with only an
        ``error`` key when neither an id nor a name was sent. An entry found by
        a name that others share also has ``other_matches``.
    """
    # The arguments are whatever the model sent; only a string can be an id or a name.
    if isinstance(entry_id, str) and entry_id.strip():
        d = retriever.get_by_id(entry_id)
    elif isinstance(name, str) and name:
        d = retriever.get(name, category=category or None)
    else:
        return {"error": _NOTHING_TO_LOOK_UP}
    if d is None:
        return None
    sources[d.name] = d.source_url
    payload: dict = {
        "id": d.id,
        "name": d.name,
        "category": d.category,
        "source_url": d.source_url,
    }
    # The header, as the MCP `get_entry` tool gives it: a creature's AC and HP
    # and a spell's range are here and nowhere in the text. It goes before the
    # text so that a model reads the entry in the order a statblock is printed.
    if d.level is not None:
        payload["level"] = d.level
    if d.traits:
        payload["traits"] = d.traits
    if d.stats:
        payload["stats"] = d.stats
    payload["text"] = d.text
    if d.other_matches:
        payload["other_matches"] = [_ref_payload(m) for m in d.other_matches]
        if d.other_match_count > len(d.other_matches):
            payload["other_match_count"] = d.other_match_count
    return payload


def _ref_payload(ref: EntryRef) -> dict:
    # The link is left out: an answer's sources are the entries the model was
    # given the text of, and it has only been told that these exist.
    payload: dict = {"id": ref.id, "name": ref.name, "category": ref.category}
    for key in ("level", "source_book", "license"):
        value = getattr(ref, key)
        if value is not None:
            payload[key] = value
    return payload


def retrieve_details(retriever: Retriever, question: str, limit: int) -> list[EntryDetail]:
    """Search for the question and load each hit's full entry (the single-shot engines' context).

    One function so an async engine can run the whole blocking lookup in one worker thread.
    """
    hits = retriever.search(question, category=None, limit=limit)
    # By id: two hits can share a name, and by name both would load the same entry.
    details = [retriever.get_by_id(h.id) for h in hits]
    return [d for d in details if d is not None]
