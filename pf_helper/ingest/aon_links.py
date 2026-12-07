"""Build a name->AON-url index for the Foundry-overlapping categories.

Foundry and AON share no IDs, so exact AON deep links for Foundry entries are
resolved by matching normalized names within a category. AON entries whose
`remaster_id` names a replacement are superseded legacy duplicates and are
dropped (prefer remaster, matching Foundry); `AonSource` applies the same test.
A name still mapping to more than one URL after that is ambiguous and is
omitted, so the caller falls back to a search link.

The same cache says what a remastered entry used to be called: a superseded
entry whose name differs from its replacement's is a rename ("Magic Missile" ->
"Force Barrage"). Foundry renamed those entries in place, so this is the only
record of the old names.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pf_helper.ingest.sources import _slug, remaster_targets

# Categories to fetch from AON; most map 1:1 to Foundry's category values.
# 'heritage' is the exception: AON keeps heritages in their own category, but
# Foundry maps its heritage document type to the 'ancestry' category.
AON_LINK_CATEGORIES: tuple[str, ...] = (
    "creature",
    "spell",
    "feat",
    "hazard",
    "condition",
    "action",
    "deity",
    "ancestry",
    "class",
    "background",
    "heritage",
)

_AON_BASE = "https://2e.aonprd.com"

# AON 'heritage' entries belong to Foundry's 'ancestry' category (Foundry maps
# its heritage document type to 'ancestry'); all others map to themselves.
_AON_TO_FOUNDRY_CATEGORY: dict[str, str] = {"heritage": "ancestry"}


# The numeric id in an AON page link. A document's id is its category plus this
# number ("/NPCs.aspx?ID=2718" in the creature category is "creature-2718"),
# which lets a cache fetched before `id` was projected still be joined.
_URL_ID_RE = re.compile(r"\.aspx\?ID=(\d+)", re.IGNORECASE)


class AonLinkIndex:
    """What AON knows about entries in the categories Foundry supplies.

    Maps (category, normalized name) to the exact AON page URL for unique
    matches, and to the names AON's legacy edition used for that entry.
    """

    def __init__(
        self,
        mapping: dict[tuple[str, str], str],
        renames: dict[tuple[str, str], tuple[str, ...]] | None = None,
        live: dict[str, tuple[str, str, str]] | None = None,
    ):
        self._map = mapping
        self._renames = renames or {}
        self._live = live or {}

    def url_for(self, category: str, name: str) -> str | None:
        """Exact AON page for a Foundry entry, or None if there is no unique one."""
        return self._map.get((category, _slug(name)))

    def renames(self) -> dict[tuple[str, str], tuple[str, ...]]:
        """Legacy names by (Foundry category, normalized current name).

        Only pairs AON links with `remaster_id` and whose names differ. An old
        name that AON maps to more than one current name is left out. Whether
        the current name is an entry in the index is for the caller to check.
        """
        return dict(self._renames)

    def live_entry(self, aon_id: str) -> tuple[str, str, str] | None:
        """The current AON entry with this id, in the categories Foundry supplies.

        Args:
            aon_id: An AON document id, e.g. "class-56".

        Returns:
            (Foundry category, name, AON page URL), or None when the id is not
            in the cache or names an entry that has itself been superseded.
            Whether an entry of that name is in the index is for the caller to check.
        """
        return self._live.get(aon_id)


def _read_docs(link_dir: Path) -> list[tuple[str, dict]]:
    docs: list[tuple[str, dict]] = []
    for category in AON_LINK_CATEGORIES:
        path = link_dir / f"{category}.json"
        if not path.exists():
            continue
        try:
            with path.open(encoding="utf-8") as f:
                loaded = json.load(f)
        except OSError:
            continue
        except ValueError:  # JSON / unicode decode errors
            continue
        if not isinstance(loaded, list):
            continue
        docs += [
            (category, doc)
            for doc in loaded
            if isinstance(doc, dict)
            and all(isinstance(doc.get(key), str) and doc[key] for key in ("name", "url"))
        ]
    return docs


def _doc_id(category: str, doc: dict) -> str | None:
    if isinstance(doc.get("id"), str):
        return doc["id"]
    match = _URL_ID_RE.search(doc["url"])
    return f"{category}-{match.group(1)}" if match else None


def _live_entries(docs: list[tuple[str, dict]]) -> dict[str, tuple[str, str, str]]:
    live: dict[str, tuple[str, str, str]] = {}  # AON id -> (Foundry category, name, URL)
    for category, doc in docs:
        doc_id = _doc_id(category, doc)
        if doc_id and not remaster_targets(doc):
            live[doc_id] = (
                _AON_TO_FOUNDRY_CATEGORY.get(category, category),
                doc["name"],
                f"{_AON_BASE}/{doc['url'].lstrip('/')}",
            )
    return live


def _renames(
    docs: list[tuple[str, dict]], live: dict[str, tuple[str, str, str]]
) -> dict[tuple[str, str], tuple[str, ...]]:
    # (category, old name slug) -> {current name slug: old name as written}
    claims: dict[tuple[str, str], dict[str, str]] = {}
    for _, doc in docs:
        old = _slug(doc["name"])
        replacements = [live[t][:2] for t in remaster_targets(doc) if t in live]
        if any(_slug(name) == old for _, name in replacements):
            continue  # same name in both editions: nothing to remember
        for category, name in replacements:
            claims.setdefault((category, old), {})[_slug(name)] = doc["name"]
    renames: dict[tuple[str, str], list[str]] = {}
    for (category, _old), by_current in claims.items():
        if len(by_current) == 1:
            ((current, old_name),) = by_current.items()
            renames.setdefault((category, current), []).append(old_name)
    return {key: tuple(names) for key, names in renames.items()}


def build_link_index(link_dir: str | Path) -> AonLinkIndex:
    """Read cached AON name/url projections and build an AonLinkIndex."""
    docs = _read_docs(Path(link_dir))
    candidates: dict[tuple[str, str], set[str]] = {}
    # Legacy entries AON marks as never replaced (`remaster_id` of "0"). Foundry
    # still ships most of them, so they are linked, but only where no current
    # entry has the name: the legacy Aasimar ancestry must not make the link to
    # today's Aasimar heritage ambiguous.
    unreplaced: dict[tuple[str, str], set[str]] = {}
    for category, doc in docs:
        if remaster_targets(doc):
            continue  # drop superseded legacy entries (prefer remaster)
        foundry_category = _AON_TO_FOUNDRY_CATEGORY.get(category, category)
        key = (foundry_category, _slug(doc["name"]))
        bucket = unreplaced if doc.get("remaster_id") else candidates
        bucket.setdefault(key, set()).add(f"{_AON_BASE}/{doc['url'].lstrip('/')}")
    for key, urls in unreplaced.items():
        candidates.setdefault(key, urls)
    mapping = {key: next(iter(urls)) for key, urls in candidates.items() if len(urls) == 1}
    live = _live_entries(docs)
    return AonLinkIndex(mapping, _renames(docs, live), live)
