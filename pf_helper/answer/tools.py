"""Shared retriever-tool logic for the agentic engines (search / get_entry).

Returns plain JSON-able payloads and records (name -> source_url) into `sources`.
The Claude engine wraps these in MCP tool-result envelopes; the OpenAI-compatible
engine json.dumps them for tool messages.

The tools' descriptions and argument schemas are here too, so every engine tells
its model the same thing about them.
"""

from __future__ import annotations

from pf_helper.models import EntryDetail, EntryRef
from pf_helper.retrieval.base import Retriever

_SEARCH_LIMIT = 8

SEARCH_DESCRIPTION = (
    "Search PF2e rules; returns id/name/category/excerpt/source_url for each hit. "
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
SEARCH_PARAMETERS: dict = {
    "type": "object",
    "properties": {"query": {"type": "string"}, "category": {"type": "string"}},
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


def search_payload(
    retriever: Retriever, sources: dict[str, str], query: str, category: str | None
) -> list[dict]:
    """Run the `search` tool for an engine.

    Args:
        retriever: The rules index.
        sources: Filled with name -> source_url for each hit.
        query: The model's search text.
        category: A category to search in; blank or None for all.

    Returns:
        One dict per hit, best first. Each carries the hit's ``id``.
    """
    hits = retriever.search(query, category=category or None, limit=_SEARCH_LIMIT)
    for h in hits:
        sources[h.name] = h.source_url
    return [
        {
            "id": h.id,
            "name": h.name,
            "category": h.category,
            "source_url": h.source_url,
            "excerpt": h.excerpt,
        }
        for h in hits
    ]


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
