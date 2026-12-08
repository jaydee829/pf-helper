"""Content sources. v1: FoundrySource over a cloned foundryvtt/pf2e checkout."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote_plus

if TYPE_CHECKING:
    from pf_helper.ingest.aon_links import AonLinkIndex

from pf_helper.ingest.aon_clean import clean_aon
from pf_helper.ingest.clean import clean_text, missing_localize_keys
from pf_helper.ingest.extract import extract_stats
from pf_helper.ingest.readahead import read_files
from pf_helper.models import LICENSE_OGL, LICENSE_ORC, Entry, RemasteredIn

# Foundry document `type` -> our Category value. Types not present are skipped.
CATEGORY_MAP: dict[str, str] = {
    "condition": "condition",
    "spell": "spell",
    "feat": "feat",
    "action": "action",
    "hazard": "hazard",
    "npc": "creature",
    "ancestry": "ancestry",
    "heritage": "ancestry",
    "class": "class",
    "background": "background",
    "deity": "deity",
    # equipment-ish item types (verified against the equipment pack)
    "equipment": "equipment",
    "weapon": "equipment",
    "armor": "equipment",
    "shield": "equipment",
    "consumable": "equipment",
    "treasure": "equipment",
    "backpack": "equipment",
    "ammo": "equipment",
    "kit": "equipment",
}

# AON Elasticsearch categories to ingest (those the Foundry compendium lacks).
# Adding one here (plus a matching Category enum value) is all that's needed.
# Note: AON "heritage" is its own category here, whereas FoundrySource maps
# Foundry's heritage docs to "ancestry" -- so heritages can appear under both.
AON_CATEGORIES: tuple[str, ...] = (
    "trait",
    "skill",
    "archetype",
    "rules",
    "class-feature",
    "heritage",
    "bloodline",
    "mystery",
    "patron",
    "lesson",
    "arcane-school",
    "domain",
    "implement",
    "ikon",
    "animal-companion",
    "familiar-ability",
    "ritual",
    "relic",
    "curse",
    "disease",
    "language",
    "plane",
    "vehicle",
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")

# An AON document id, e.g. "class-feature-12". AON also writes "0" into
# `remaster_id` on some entries that have no replacement; that is not an id.
_AON_ID_RE = re.compile(r"[a-z][a-z-]*-\d+")


def _slug(name: str) -> str:
    return _SLUG_RE.sub("-", name.lower()).strip("-")


def _aon_ids(value: object) -> tuple[str, ...]:
    values = value if isinstance(value, list) else [value]
    return tuple(v for v in values if isinstance(v, str) and _AON_ID_RE.fullmatch(v))


def remaster_targets(doc: dict) -> tuple[str, ...]:
    """Ids of the remastered AON entries that replace a legacy AON document.

    Args:
        doc: An AON Elasticsearch `_source` object.

    Returns:
        The ids in its `remaster_id`. Empty when the document is not superseded,
        including when `remaster_id` holds only AON's "0" placeholder.
    """
    return _aon_ids(doc.get("remaster_id"))


def _aon_license(doc: dict) -> str | None:
    # AON has no licence field. The only per-entry evidence is the link between
    # the two editions of an entry: the legacy side was published under the OGL
    # and its remastered replacement under the ORC License. An entry with
    # neither link could be either, so it stays unknown.
    if remaster_targets(doc):
        return LICENSE_OGL
    if _aon_ids(doc.get("legacy_id")):
        return LICENSE_ORC
    return None


class Source(ABC):
    """A source of rules Entries. The pluggability point for data origins."""

    @abstractmethod
    def iter_entries(self) -> Iterable[Entry]: ...

    def stream_entries(self) -> Iterable[Entry]:
        """Yield the entries one at a time, for a build that must not hold them all.

        The same entries as `iter_entries`, in the same order, except that a
        source may leave out former names it can only work out once it has
        read every entry; those are in `late_former_names` afterwards.
        """
        return self.iter_entries()

    def late_former_names(self) -> Mapping[str, tuple[str, ...]]:
        """Former names `stream_entries` could not attach, by entry id.

        Only meaningful once `stream_entries` has been read to the end.
        """
        return {}


class FoundrySource(Source):
    """Walks `<root>/pf2e/<pack>/**/*.json` and yields cleaned Entries.

    Foundry renamed remastered entries in place, so the compendium no longer
    knows that Force Barrage was Magic Missile. Where the AON link index does,
    the old name is attached as a former name.

    Some descriptions are only a reference into Foundry's translation files
    (`@Localize[KEY]`). Given the translation table, the reference is replaced
    by the text it names.

    Attributes:
        former_names: Former names attached in the most recent pass, per category.
        former_names_skipped: Old names AON offered that were not attached, by reason.
        missing_translations: Translation keys that descriptions of indexed
            entries needed in the most recent pass (directly, or through
            another translation) and the table did not have, with how many
            entries needed each.
    """

    def __init__(
        self,
        root: str | Path,
        link_index: AonLinkIndex | None = None,
        translations: Mapping[str, str] | None = None,
    ):
        # root is the directory that contains the `pf2e/` packs tree.
        self.packs_root = Path(root) / "pf2e"
        self._link_index = link_index
        self._translations = translations or {}
        self.former_names: Counter[str] = Counter()
        self.former_names_skipped: Counter[str] = Counter()
        self.missing_translations: Counter[str] = Counter()
        # (id, category, name slug) of each entry of the most recent pass.
        self._read: list[tuple[str, str, str]] = []

    def iter_entries(self) -> Iterator[Entry]:
        entries = list(self.stream_entries())
        former_names = self.late_former_names()
        for entry in entries:
            names = former_names.get(entry.id)
            yield replace(entry, former_names=names) if names else entry

    def stream_entries(self) -> Iterator[Entry]:
        # Entries carry their whole document, so holding them all is holding
        # the compendium. What an entry used to be called depends on every
        # other entry's name, so it is settled afterwards from these keys.
        self.missing_translations = Counter()
        self._read = []
        paths = (
            path for path in sorted(self.packs_root.rglob("*.json")) if path.name != "_folders.json"
        )
        for path, raw in read_files(paths):
            entry = self._load(path, raw)
            if entry is not None:
                self._read.append((entry.id, entry.category, _slug(entry.name)))
                yield entry

    def late_former_names(self) -> dict[str, tuple[str, ...]]:
        by_name = self._former_names([(category, slug) for _, category, slug in self._read])
        return {
            entry_id: by_name[(category, slug)]
            for entry_id, category, slug in self._read
            if (category, slug) in by_name
        }

    def _former_names(self, names: list[tuple[str, str]]) -> dict[tuple[str, str], tuple[str, ...]]:
        self.former_names = Counter()
        self.former_names_skipped = Counter()
        renames = self._link_index.renames() if self._link_index else {}
        in_index = Counter(names)
        attached: dict[tuple[str, str], tuple[str, ...]] = {}
        for (category, current), old_names in renames.items():
            # AON and Foundry are joined by name, so the old name is only safe
            # on a name that picks out exactly one entry.
            if in_index[(category, current)] == 0:
                self.former_names_skipped["current name not in Foundry"] += len(old_names)
                continue
            if in_index[(category, current)] > 1:
                self.former_names_skipped["current name not unique in Foundry"] += len(old_names)
                continue
            # Foundry still ships some legacy entries under their own name; a
            # former name must never stand in for one of those.
            usable = tuple(n for n in old_names if in_index[(category, _slug(n))] == 0)
            if len(usable) < len(old_names):
                still_live = len(old_names) - len(usable)
                self.former_names_skipped["old name is still an entry"] += still_live
            if usable:
                attached[(category, current)] = usable
                self.former_names[category] += len(usable)
        return attached

    def _load(self, path: Path, raw: bytes | OSError | None = None) -> Entry | None:
        """Turn one compendium file into an entry, or None if it is not one.

        Args:
            path: The file.
            raw: Its contents if they have been read already, or the error
                that reading it raised. None reads the file here.
        """
        try:
            if raw is None:
                raw = path.read_bytes()
            if isinstance(raw, OSError):
                raise raw
            doc = json.loads(raw.decode("utf-8"))
        except OSError:
            return None
        except json.JSONDecodeError:
            return None
        if not isinstance(doc, dict):
            return None  # skip top-level JSON arrays (not Foundry documents)
        doc_type = doc.get("type")
        category = CATEGORY_MAP.get(doc_type)
        if category is None or "name" not in doc or "_id" not in doc:
            return None
        system = doc.get("system", {})
        html = (system.get("description") or {}).get("value", "")
        name = doc["name"]
        self.missing_translations.update(missing_localize_keys(html, self._translations))
        exact = self._link_index.url_for(category, name) if self._link_index else None
        source_url = exact or f"https://2e.aonprd.com/Search.aspx?q={quote_plus(name)}"
        return Entry(
            # Human-readable slug plus the Foundry _id, which is unique within the
            # compendium. The _id suffix prevents same-name/same-category documents
            # (e.g. creature variants across books) from colliding on the primary
            # key and being silently dropped at build time. Lookups are by name.
            id=f"{category}:{_slug(doc['name'])}-{doc['_id']}",
            name=doc["name"],
            category=category,
            traits=tuple((system.get("traits") or {}).get("value") or []),
            level=_extract_level(system),
            source_book=_extract_source(system),
            license=_extract_license(system),
            text=clean_text(html, self._translations),
            raw_json=json.dumps(doc, separators=(",", ":")),
            stats=extract_stats(category, system),
            source_url=source_url,
        )


# AON pairs legacy and remastered `rules` pages section by section, and the
# replacement is often a different section rather than the same one renamed
# ("Rolling Initiative" -> "Starting Encounters", "Appendix" -> "Conditions
# Appendix"). Serving those as former names would mislead.
_NO_FORMER_NAME_CATEGORIES = frozenset({"rules"})


@dataclass
class AonReport:
    """What `AonSource` did with superseded legacy documents, counted per category.

    Attributes:
        duplicates: Skipped; the replacement in the index has the same name.
        renamed: Skipped; the replacement in the index has a different name.
        kept_legacy: Kept; nothing in the caches replaces the document.
        former_names: Old names attached to replacements, by the replacement's
            category. Lower than `renamed` where an old name was not usable.
        pointer_unresolved: Kept legacy documents given no pointer to a
            remastered entry, by reason. The build drops further pointers whose
            target is not in the index; those are counted there.
    """

    duplicates: Counter[str] = field(default_factory=Counter)
    renamed: Counter[str] = field(default_factory=Counter)
    kept_legacy: Counter[str] = field(default_factory=Counter)
    former_names: Counter[str] = field(default_factory=Counter)
    pointer_unresolved: Counter[str] = field(default_factory=Counter)

    @property
    def skipped(self) -> Counter[str]:
        """Documents left out of the index, per category."""
        return self.duplicates + self.renamed


class AonSource(Source):
    """Yields Entries from locally-cached AON Elasticsearch JSON.

    Reads `<aon_dir>/<category>.json` (a JSON array of AON `_source` objects)
    for each category in AON_CATEGORIES. Missing files are skipped.

    AON keeps the legacy edition of an entry beside its remastered replacement
    and links the two with `remaster_id`. A legacy document is left out when its
    replacement is also here; if the replacement has a different name, the old
    name is kept on it as a former name. A legacy document whose replacement is
    not in the caches is the only copy there is, so it stays (marked OGL).

    Such a kept document is usually a legacy class feature, which AON links to
    the remastered class as a whole. Where the link index knows that class, the
    entry carries a pointer to it (`Entry.remastered_in`): the legacy text stays
    under its own name and says where the current rules are. The build keeps
    the pointer only if its target is in the index.

    Attributes:
        report: Counts from the most recent `iter_entries` pass.
    """

    def __init__(self, aon_dir: str | Path, link_index: AonLinkIndex | None = None):
        self.aon_dir = Path(aon_dir)
        self._link_index = link_index
        self.report = AonReport()

    def iter_entries(self) -> Iterator[Entry]:
        docs = list(self._iter_docs())
        self.report = AonReport()
        skip, former_names, pointers = self._plan(docs)
        for position, doc in enumerate(docs):
            if position in skip:
                continue
            entry = self._to_entry(doc, tuple(former_names.get(doc["id"], ())))
            pointer = pointers.get(position)
            yield replace(entry, remastered_in=pointer) if pointer else entry

    def _iter_docs(self) -> Iterator[dict]:
        for category in AON_CATEGORIES:
            path = self.aon_dir / f"{category}.json"
            if not path.exists():
                continue
            try:
                docs = json.loads(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            except ValueError:
                # Covers JSONDecodeError and UnicodeDecodeError from a corrupt
                # or partially-written cache file -- skip it rather than crash.
                continue
            if not isinstance(docs, list):
                continue
            for doc in docs:
                if isinstance(doc, dict) and all(
                    isinstance(doc.get(key), str) and doc[key] for key in ("name", "category", "id")
                ):
                    yield doc

    def _pointer(self, targets: tuple[str, ...]) -> RemasteredIn | None:
        """Where a kept legacy document's `remaster_id` leads, if to one place."""
        if self._link_index is None:
            self.report.pointer_unresolved["no AON link cache to resolve the target"] += 1
            return None
        found = {self._link_index.live_entry(t) for t in targets}
        if None in found:
            self.report.pointer_unresolved["target is not a current entry in the link cache"] += 1
            return None
        if len(found) != 1:
            # Two targets give the reader two places to look and no way to choose.
            self.report.pointer_unresolved["more than one target"] += 1
            return None
        ((category, name, url),) = found
        return RemasteredIn(name=name, category=category, source_url=url)

    def _plan(
        self, docs: list[dict]
    ) -> tuple[set[int], dict[str, list[str]], dict[int, RemasteredIn]]:
        """Decide which documents to leave out and what to attach to the rest.

        Returns:
            The positions in ``docs`` to skip; former names keyed by the AON id
            of the document that carries them; and, by position, the pointer a
            kept legacy document carries to its remastered entry.
        """
        live = {doc["id"]: doc for doc in docs if not remaster_targets(doc)}
        live_names: dict[str, set[str]] = {}
        live_class_features: set[tuple[str, str, str]] = set()
        for doc in live.values():
            live_names.setdefault(doc["category"], set()).add(_slug(doc["name"]))
            if isinstance(doc.get("class"), str):
                live_class_features.add((doc["category"], doc["class"], _slug(doc["name"])))

        skip: set[int] = set()
        pointers: dict[int, RemasteredIn] = {}
        # (category, old name slug) -> {replacement id: old name as written}
        claims: dict[tuple[str, str], dict[str, str]] = {}
        for position, doc in enumerate(docs):
            targets = remaster_targets(doc)
            if not targets:
                continue
            category, old = doc["category"], _slug(doc["name"])
            replacements = [live[t] for t in targets if t in live]
            if replacements:
                skip.add(position)
                if any(_slug(r["name"]) == old for r in replacements):
                    self.report.duplicates[category] += 1
                else:
                    self.report.renamed[category] += 1
                    for r in replacements:
                        claims.setdefault((r["category"], old), {})[r["id"]] = doc["name"]
            elif (category, doc.get("class"), old) in live_class_features:
                # AON links a legacy class feature to the remastered class as a
                # whole (a category this source does not fetch), never to the
                # matching feature. The same class having a live feature of the
                # same name is that match.
                skip.add(position)
                self.report.duplicates[category] += 1
            else:
                self.report.kept_legacy[category] += 1
                pointer = self._pointer(targets)
                if pointer:
                    pointers[position] = pointer

        former_names: dict[str, list[str]] = {}
        for (category, old), by_replacement in claims.items():
            if category in _NO_FORMER_NAME_CATEGORIES:
                continue
            # A former name must never stand in for a live entry of that name,
            # and one that two different entries used to share points nowhere.
            if old in live_names.get(category, ()) or len(by_replacement) != 1:
                continue
            ((replacement_id, name),) = by_replacement.items()
            former_names.setdefault(replacement_id, []).append(name)
            self.report.former_names[category] += 1
        return skip, former_names, pointers

    def _to_entry(self, doc: dict, former_names: tuple[str, ...] = ()) -> Entry:
        name, category, aon_id = doc["name"], doc["category"], doc["id"]
        traits = doc.get("trait")
        level = doc.get("level")
        url = doc.get("url") or ""
        return Entry(
            id=f"{category}:{_slug(name)}-{aon_id}",
            name=name,
            category=category,
            traits=tuple(traits) if isinstance(traits, list) else (),
            level=level if isinstance(level, int) else None,
            source_book=doc.get("primary_source"),
            text=clean_aon(doc.get("markdown") or ""),
            raw_json=json.dumps(doc, separators=(",", ":")),
            source_url=f"https://2e.aonprd.com/{url.lstrip('/')}" if url else "",
            license=_aon_license(doc),
            former_names=former_names,
            # AON gap categories are narrative; no structured statblock (stats=()).
        )


def _extract_level(system: dict) -> int | None:
    level = (system.get("level") or {}).get("value")
    if level is None:
        level = ((system.get("details") or {}).get("level") or {}).get("value")
    return level if isinstance(level, int) else None


def _publication(system: dict) -> dict:
    # Items (spells, feats, equipment, ...) keep it at `system.publication`;
    # actors (creatures and hazards) keep it at `system.details.publication`.
    for holder in (system, system.get("details")):
        pub = holder.get("publication") if isinstance(holder, dict) else None
        if isinstance(pub, dict):
            return pub
    return {}


def _extract_source(system: dict) -> str | None:
    pub = _publication(system)
    if pub.get("title"):
        return pub["title"]
    src = system.get("source") or {}
    return src.get("value") or None


def _extract_license(system: dict) -> str | None:
    value = _publication(system).get("license")
    # Only the two values Foundry defines; anything else is reported as unknown
    # rather than passed through as if it were a licence.
    return value if value in (LICENSE_ORC, LICENSE_OGL) else None
