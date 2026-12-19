"""Content sources: the Foundry PF2e compendium and the cached Archives of Nethys data."""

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
from pf_helper.ingest.clean import CleaningNotes, clean_text
from pf_helper.ingest.errors import IngestError
from pf_helper.ingest.extract import extract_stats, spell_traditions
from pf_helper.ingest.foundry_docs import FoundryDocuments
from pf_helper.ingest.readahead import read_files
from pf_helper.ingest.statblock import creature_text, glossary_keys, hazard_text
from pf_helper.models import LICENSE_OGL, LICENSE_ORC, PREREQUISITES_LABEL, Entry, RemasteredIn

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

# Foundry files class features and ancestry features as `feat` documents and tells
# them apart by `system.category`. These kinds have a category of their own here;
# an ancestry feature goes where heritages already go. Every other kind stays a
# feat: the true feats, and deity boons and curses, Pathfinder Society boons and
# mythic callings, which no category fits.
FEAT_KIND_CATEGORY: dict[str, str] = {
    "classfeature": "class-feature",
    "ancestryfeature": "ancestry",
}


@dataclass(frozen=True)
class JournalSelection:
    """Which pages of one Foundry journal are indexed, each as a `rules` entry.

    Attributes:
        pages: Names of the pages to index. None means every page that has text.
        skip: Names of pages to leave out when `pages` is None, such as a
            table of contents.
        link_category: The AON link category in which a page's name is the name
            of its page on Archives of Nethys ("class" for the Classes journal),
            or None when the pages have no counterpart there.
    """

    pages: frozenset[str] | None = None
    skip: frozenset[str] = frozenset()
    link_category: str | None = None

    def selects(self, page_name: str) -> bool:
        """Whether the page of this name is one to index."""
        if self.pages is not None:
            return page_name in self.pages
        return page_name not in self.skip


# Foundry journals to index, by name. A journal is here because most of what its
# pages say is in no other entry; one that is not here (Archetypes, Domains, the
# card decks) is counted as left out. Measured against the index, 2026-12:
# Archetypes and Domains restate the AON `archetype` and `domain` entries, and
# 48 of the 61 GM Screen pages are navigation or repeat AON `rules` and `trait`
# text almost word for word, so only the condensed reference pages are named.
JOURNALS: dict[str, JournalSelection] = {
    "Remaster Changes": JournalSelection(),
    "GM Screen": JournalSelection(
        pages=frozenset(
            {
                "Basic Actions",
                "Conditions",
                "DCs by Level",
                "Death, Dying and Unconscious",
                "Detecting Creatures",
                "Environmental Damage",
                "Exploration Activities",
                "Hero Points",
                "Monster Adjustments",
                "Skill Actions",
                "Specific Skill DCs",
                "Terrain and Cover",
                "Treat Wounds",
            }
        )
    ),
    # The only place the index has a class's Hit Points, proficiencies and level
    # table, or an ancestry's Hit Points, Speed, boosts and languages.
    "Classes": JournalSelection(link_category="class"),
    "Ancestries": JournalSelection(skip=frozenset({"Index"}), link_category="ancestry"),
}

# AON Elasticsearch categories to ingest (those the Foundry compendium lacks).
# Adding one here (plus a matching Category enum value) is all that's needed.
# Two are shared: Foundry's class features are `class-feature` entries too (see
# `AonSource` for which copy is kept), and selected Foundry journal pages are
# `rules` entries.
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

# The pack whose documents are the abilities every monster shares (Grab,
# Knockdown), each of them an `action` entry here.
GLOSSARY_PACK = "bestiary-ability-glossary-srd"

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
        source may leave out what it can only work out once it has read every
        entry; that is in `late_updates` afterwards.
        """
        return self.iter_entries()

    def late_updates(self) -> Mapping[str, Mapping[str, object]]:
        """What `stream_entries` could not put on its entries, by entry id.

        Returns:
            For each entry that needs one, the `Entry` fields to replace and
            their values. Only `former_names` and `source_url` may be given.
            Only meaningful once `stream_entries` has been read to the end.
        """
        return {}


class FoundrySource(Source):
    """Walks `<root>/pf2e/<pack>/**/*.json` and yields cleaned Entries.

    A document becomes an entry when its `type` is in `CATEGORY_MAP`; a `feat`
    document of a kind in `FEAT_KIND_CATEGORY` goes to that category instead.
    A journal named in `JOURNALS` gives one `rules` entry per selected page.
    Everything else is left out and counted.

    Foundry renamed remastered entries in place, so the compendium no longer
    knows that Force Barrage was Magic Missile. Where the AON link index does,
    the old name is attached as a former name.

    Some descriptions are only a reference into Foundry's translation files
    (`@Localize[KEY]`). Given the translation table, the reference is replaced
    by the text it names. Others pull in another document's text
    (`@Embed[UUID]`); given the document lookup, that text is put in its place.

    A creature or a hazard has no description of that kind. Its text is built
    from its notes and from the abilities, attacks and spell lists embedded in
    it (see `statblock`).

    Attributes:
        former_names: Former names attached in the most recent pass, per category.
        former_names_skipped: Old names AON offered that were not attached, by reason.
        missing_translations: Translation keys that descriptions of indexed
            entries needed in the most recent pass (directly, or through
            another translation) and the table did not have, with how many
            entries needed each.
        unresolved_documents: Embedded or id-only linked documents that could
            not be resolved in the most recent pass, as "UUID (reason)", with
            how many entries referred to each.
        skipped_files: Pack files the most recent pass could not parse, by reason.
        skipped_types: Documents left out because their `type` is not indexed,
            by type.
        skipped_documents: Documents and journal pages left out for any other
            reason, by reason.
        no_description: Entries indexed with no text at all, per category:
            the document has none in any field read here, and what the entry
            serves is its name and its stat header.
        journal_pages: Journal pages indexed, by journal name.
        shared_ids: Entries given an id of their own because an earlier entry
            of the most recent pass had the id they would have had, per category.
    """

    def __init__(
        self,
        root: str | Path,
        link_index: AonLinkIndex | None = None,
        translations: Mapping[str, str] | None = None,
        documents: FoundryDocuments | None = None,
    ):
        # root is the directory that contains the `pf2e/` packs tree.
        self.packs_root = Path(root) / "pf2e"
        self._link_index = link_index
        self._translations = translations or {}
        self._documents = documents
        self.former_names: Counter[str] = Counter()
        self.former_names_skipped: Counter[str] = Counter()
        self.missing_translations: Counter[str] = Counter()
        self.unresolved_documents: Counter[str] = Counter()
        self.skipped_files: Counter[str] = Counter()
        self.skipped_types: Counter[str] = Counter()
        self.skipped_documents: Counter[str] = Counter()
        self.no_description: Counter[str] = Counter()
        self.journal_pages: Counter[str] = Counter()
        self.shared_ids: Counter[str] = Counter()
        # Class slug -> slugs of the item names its class document grants.
        self._grants: dict[str, set[str]] = {}
        self._class_features: frozenset[tuple[str, str]] | None = None
        self._glossary: frozenset[str] | None = None
        # What the most recent pass keeps of each entry in place of the entry:
        # (id, category, name slug), and for a class feature its traits and licence.
        self._seen: list[tuple[str, str, str]] = []
        self._features: list[tuple[str, str, tuple[str, ...], str | None]] = []
        self._late: dict[str, dict[str, object]] = {}

    def iter_entries(self) -> Iterator[Entry]:
        """Read the packs and yield their entries, each one complete.

        Holds every entry until the last has been read. A build uses
        `stream_entries` and `late_updates` instead.

        Raises:
            IngestError: The packs folder is missing, or nothing in it can be
                indexed. Either means the layout this class expects is not the
                one on disk, and a build that carried on would hold AON's
                entries alone.
        """
        entries = list(self.stream_entries())
        for entry in entries:
            changes = self._late.get(entry.id)
            yield replace(entry, **changes) if changes else entry

    def class_features(self) -> frozenset[tuple[str, str]]:
        """The class features this source supplies in their current wording.

        Returns:
            (class, feature name) pairs, both normalized, from the most recent
            pass; the packs are read now if there has not been one. A feature
            belongs to the classes among its traits and to the classes whose
            document grants it. One Foundry marks OGL is left out, so that it
            never stands in for the remastered text of another source.

        Raises:
            IngestError: See `iter_entries`.
        """
        if self._class_features is None:
            for _ in self.stream_entries():
                pass
        return self._class_features or frozenset()

    def stream_entries(self) -> Iterator[Entry]:
        """Read the packs and yield each entry as soon as its file is read.

        Entries carry their whole document, so holding them all is holding the
        compendium. Two things about an entry depend on every other entry (the
        names it used to have, and for a class feature the page of its class);
        they are left off here and are in `late_updates` once this is exhausted.

        Raises:
            IngestError: See `iter_entries`. That nothing can be indexed is
                known, and raised, only at the end.
        """
        self.missing_translations = Counter()
        self.unresolved_documents = Counter()
        self.skipped_files = Counter()
        self.skipped_types = Counter()
        self.skipped_documents = Counter()
        self.no_description = Counter()
        self.journal_pages = Counter()
        self.shared_ids = Counter()
        self._grants = {}
        self._glossary = None
        self._seen = []
        self._features = []
        self._late = {}
        if self._documents is not None:
            self._documents.forget()
        if not self.packs_root.is_dir():
            raise IngestError(
                f"The Foundry PF2e data has no `pf2e` packs folder: {self.packs_root} is "
                f"missing. {self._layout_advice()}"
            )
        files = 0
        ids: set[str] = set()
        paths = (
            path for path in sorted(self.packs_root.rglob("*.json")) if path.name != "_folders.json"
        )
        for path, raw in read_files(paths):
            files += 1
            for entry in self._load(path, raw):
                if entry.id in ids:
                    entry = replace(entry, id=self._id_of_its_own(entry, path, ids))
                ids.add(entry.id)
                slug = _slug(entry.name)
                self._seen.append((entry.id, entry.category, slug))
                if entry.category == "class-feature":
                    self._features.append((entry.id, slug, entry.traits, entry.license))
                yield entry
        if not self._seen:
            raise IngestError(self._nothing_indexed(files))
        self._settle()

    def _id_of_its_own(self, entry: Entry, path: Path, ids: set[str]) -> str:
        """An id for an entry whose usual id an earlier entry already has.

        A Foundry `_id` is unique within a pack, not across the compendium: an
        adventure's bestiary may carry its own version of a creature under the
        `_id` and name the rulebook's version has. Both are entries, and an
        index keyed on the shared id would keep only the one read last.
        """
        self.shared_ids[entry.category] += 1
        pack = _slug(path.parent.relative_to(self.packs_root).as_posix())
        candidate = f"{entry.id}-{pack}"
        n = 2
        while candidate in ids:
            candidate = f"{entry.id}-{pack}-{n}"
            n += 1
        return candidate

    def late_updates(self) -> dict[str, dict[str, object]]:
        return self._late

    def _settle(self) -> None:
        """Work out what depended on the whole pass, from what was kept of each entry."""
        granted_by: dict[str, set[str]] = {}
        for class_slug, names in self._grants.items():
            for name in names:
                granted_by.setdefault(name, set()).add(class_slug)
        former_names = self._former_names([(category, slug) for _, category, slug in self._seen])
        late: dict[str, dict[str, object]] = {}
        for entry_id, category, slug in self._seen:
            names = former_names.get((category, slug))
            if names:
                late[entry_id] = {"former_names": names}
        current: set[tuple[str, str]] = set()
        for entry_id, slug, traits, license in self._features:
            classes = set(traits) | granted_by.get(slug, set())
            if license != LICENSE_OGL:
                current.update((_slug(c), slug) for c in classes)
            url = self._class_page(classes)
            if url:
                late.setdefault(entry_id, {})["source_url"] = url
        self._class_features = frozenset(current)
        self._late = late

    def _nothing_indexed(self, files: int) -> str:
        if not files:
            found = f"Found no pack files under {self.packs_root}."
        else:
            seen = self.skipped_files + self.skipped_documents
            seen.update({f"type {t}": n for t, n in self.skipped_types.items()})
            listed = ", ".join(f"{reason}: {n}" for reason, n in seen.most_common(8))
            found = (
                f"Read {files} file{'s' if files != 1 else ''} under {self.packs_root} and "
                f"none of them is a document this version indexes ({listed})."
            )
        return f"{found} {self._layout_advice()}"

    def _layout_advice(self) -> str:
        return (
            "Either the download is incomplete or the layout of the Foundry repository has "
            f"changed. Delete the Foundry PF2e download that {self.packs_root.parent} is "
            "part of and run this again to fetch it afresh; if this message comes back, "
            "pf-helper needs an update for the new layout. The index was not changed."
        )

    def _class_page(self, classes: set[str]) -> str | None:
        """The AON page of a class feature's class, when it has exactly one class.

        AON has no page per class feature: its own link for one is the page of
        the class. A feature several classes share has no single such page.
        """
        if self._link_index is None:
            return None
        urls = {self._link_index.url_for("class", name) for name in classes} - {None}
        return next(iter(urls)) if len(urls) == 1 else None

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

    def _clean(self, html: str, *, embed_names: bool = False) -> str:
        """Clean one description, counting what it refers to and could not get."""
        notes = CleaningNotes()
        text = clean_text(html, self._translations, self._documents, notes, embed_names=embed_names)
        self.missing_translations.update(notes.missing_translations)
        self.unresolved_documents.update(
            f"{uuid} ({reason})" for uuid, reason in notes.unresolved_documents.items()
        )
        return text

    def _glossary_keys(self) -> frozenset[str]:
        """The translation keys of the glossary abilities that are entries here.

        A creature's Grab refers to the glossary's text by such a key. Only
        where the glossary ability itself is indexed can the creature give it
        by name alone; the pack is small, and is read here ahead of its turn
        because most bestiaries sort before it or after it without order.
        """
        if self._glossary is None:
            keys: set[str] = set()
            folder = self.packs_root / GLOSSARY_PACK
            for path in sorted(folder.rglob("*.json")) if folder.is_dir() else []:
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(doc, dict) and doc.get("type") in CATEGORY_MAP:
                    html = (doc.get("system") or {}).get("description") or {}
                    value = html.get("value") if isinstance(html, dict) else None
                    keys.update(glossary_keys(value if isinstance(value, str) else ""))
            self._glossary = frozenset(keys)
        return self._glossary

    def _load(self, path: Path, raw: bytes | OSError | None = None) -> list[Entry]:
        """Turn one compendium file into its entries; none if it is not indexed.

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
            self.skipped_files["could not be read"] += 1
            return []
        except ValueError:
            # JSONDecodeError, and UnicodeDecodeError from a file that is not UTF-8.
            self.skipped_files["not valid JSON"] += 1
            return []
        if self._documents is not None:
            # So that an embed of this document does not read the file again.
            self._documents.add(path, doc)
        if not isinstance(doc, dict):
            self.skipped_documents["not a single document"] += 1
            return []
        doc_type = doc.get("type")
        if not isinstance(doc_type, str):
            # Journals and roll tables are the two kinds of document without a type.
            if isinstance(doc.get("pages"), list):
                return self._journal_entries(doc)
            reason = "roll table" if isinstance(doc.get("results"), list) else "no document type"
            self.skipped_documents[reason] += 1
            return []
        base_category = CATEGORY_MAP.get(doc_type)
        if base_category is None:
            self.skipped_types[doc_type] += 1
            return []
        if not isinstance(doc.get("name"), str) or not isinstance(doc.get("_id"), str):
            self.skipped_documents["no name or no id"] += 1
            return []
        system = doc.get("system") or {}
        category = base_category
        if doc_type == "feat":
            category = FEAT_KIND_CATEGORY.get(system.get("category"), base_category)
        elif doc_type == "class":
            granted = (system.get("items") or {}).values()
            self._grants[_slug(doc["name"])] = {
                _slug(item["name"])
                for item in granted
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
        name = doc["name"]
        embedded = doc.get("items")
        embedded = embedded if isinstance(embedded, list) else []
        # By the document's type, not its category: a class feature is laid
        # out as a feat and keeps a feat's header.
        stats = extract_stats(base_category, system, embedded, kind=doc_type, name=name)
        if doc_type == "npc":
            text = creature_text(doc, self._clean, stats, self._glossary_keys())
        elif doc_type == "hazard":
            text = hazard_text(doc, self._clean, self._glossary_keys())
        else:
            text = self._clean((system.get("description") or {}).get("value", ""))
        if not text:
            self.no_description[category] += 1
        exact = self._link_index.url_for(category, name) if self._link_index else None
        source_url = exact or f"https://2e.aonprd.com/Search.aspx?q={quote_plus(name)}"
        return [
            Entry(
                # Human-readable slug plus the Foundry _id, which is unique within the
                # compendium. The _id suffix prevents same-name/same-category documents
                # (e.g. creature variants across books) from colliding on the primary
                # key and being silently dropped at build time. Lookups are by name.
                id=f"{category}:{_slug(doc['name'])}-{doc['_id']}",
                name=doc["name"],
                category=category,
                traits=_extract_traits(system),
                level=_extract_level(system),
                source_book=_extract_source(system),
                license=_extract_license(system),
                text=text,
                raw_json=json.dumps(doc, separators=(",", ":")),
                stats=stats,
                source_url=source_url,
            )
        ]

    def _journal_entries(self, doc: dict) -> list[Entry]:
        journal = doc.get("name")
        selection = JOURNALS.get(journal) if isinstance(journal, str) else None
        if selection is None:
            self.skipped_documents["journal not selected"] += 1
            return []
        entries: list[Entry] = []
        for page in doc["pages"]:
            if not (
                isinstance(page, dict)
                and isinstance(page.get("name"), str)
                and isinstance(page.get("_id"), str)
            ):
                self.skipped_documents["journal page with no name or no id"] += 1
                continue
            page_name = page["name"]
            if not selection.selects(page_name):
                self.skipped_documents["journal page not selected"] += 1
                continue
            content = page.get("text")
            html = content.get("content") if isinstance(content, dict) else None
            html = html if isinstance(html, str) else ""
            # A class page embeds every feature of the class, and each of those
            # is an entry of its own. With their text the page would hold the
            # same rules twice, match any search for one of its features and
            # run to 60,000 characters, so it names them instead.
            text = self._clean(html, embed_names=True)
            if not text:
                # Heading pages and image pages: a name with nothing under it.
                self.skipped_documents["journal page with no text"] += 1
                continue
            # A page name alone ("Feats", "Conditions") says too little and would
            # collide with the AON rules section of the same name.
            name = journal if page_name == journal else f"{journal}: {page_name}"
            url = None
            if self._link_index and selection.link_category:
                url = self._link_index.url_for(selection.link_category, page_name)
            self.journal_pages[journal] += 1
            entries.append(
                Entry(
                    id=f"rules:{_slug(name)}-{page['_id']}",
                    name=name,
                    category="rules",
                    traits=(),
                    level=None,
                    # A journal is Foundry's own compilation: it names no book
                    # and carries no licence field.
                    source_book=None,
                    license=None,
                    text=text,
                    raw_json=json.dumps({"journal": journal, **page}, separators=(",", ":")),
                    # No search link as a fallback: a search of AON for "Feats"
                    # does not lead to this text.
                    source_url=url or "",
                )
            )
        return entries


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
        foundry_duplicates: Skipped; the Foundry source supplies the same
            class feature for the same class.
        skipped_files: Cache files that could not be used, with the reason.
            Every entry of such a file's category is missing from the index.
        malformed: Documents in a cache file that are not usable AON
            documents, by the file's category.
    """

    duplicates: Counter[str] = field(default_factory=Counter)
    renamed: Counter[str] = field(default_factory=Counter)
    kept_legacy: Counter[str] = field(default_factory=Counter)
    former_names: Counter[str] = field(default_factory=Counter)
    pointer_unresolved: Counter[str] = field(default_factory=Counter)
    foundry_duplicates: Counter[str] = field(default_factory=Counter)
    skipped_files: dict[str, str] = field(default_factory=dict)
    malformed: Counter[str] = field(default_factory=Counter)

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

    Class features also come from Foundry. Given the Foundry source, a current
    AON class feature is left out when Foundry supplies a feature of that name
    for the same class, as Foundry's copy is the one indexed in every category
    the two share. AON's copy stays when Foundry's is marked OGL, and a kept
    legacy document always stays: it is the only copy of that text.

    Attributes:
        report: Counts from the most recent `iter_entries` pass.
    """

    def __init__(
        self,
        aon_dir: str | Path,
        link_index: AonLinkIndex | None = None,
        foundry: FoundrySource | None = None,
    ):
        self.aon_dir = Path(aon_dir)
        self._link_index = link_index
        self._foundry = foundry
        self.report = AonReport()

    def iter_entries(self) -> Iterator[Entry]:
        self.report = AonReport()
        docs = list(self._iter_docs())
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
                self.report.skipped_files[path.name] = "could not be read"
                continue
            except ValueError:
                # Covers JSONDecodeError and UnicodeDecodeError from a corrupt
                # or partially-written cache file -- skip it rather than crash.
                self.report.skipped_files[path.name] = "not valid JSON"
                continue
            if not isinstance(docs, list):
                self.report.skipped_files[path.name] = "not a list of documents"
                continue
            for doc in docs:
                if isinstance(doc, dict) and all(
                    isinstance(doc.get(key), str) and doc[key] for key in ("name", "category", "id")
                ):
                    yield doc
                else:
                    self.report.malformed[category] += 1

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

        in_foundry = self._foundry.class_features() if self._foundry else frozenset()
        skip: set[int] = set()
        pointers: dict[int, RemasteredIn] = {}
        # (category, old name slug) -> {replacement id: old name as written}
        claims: dict[tuple[str, str], dict[str, str]] = {}
        for position, doc in enumerate(docs):
            targets = remaster_targets(doc)
            category, old = doc["category"], _slug(doc["name"])
            if not targets:
                of_class = doc.get("class")
                if (
                    category == "class-feature"
                    and isinstance(of_class, str)
                    and (_slug(of_class), old) in in_foundry
                ):
                    skip.add(position)
                    self.report.foundry_duplicates[category] += 1
                continue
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
        prerequisite = doc.get("prerequisite")
        requirements = ""
        if isinstance(prerequisite, str):
            requirements = "; ".join(
                part.strip() for part in prerequisite.split(";") if part.strip()
            )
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
            stats=((PREREQUISITES_LABEL, requirements),) if requirements else (),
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


def _extract_traits(system: dict) -> tuple[str, ...]:
    """An entry's traits, led by its rarity when that is not common.

    Foundry keeps rarity beside the traits. Archives of Nethys lists it among
    them, and so does a printed statblock; a search for uncommon entries looks
    for it there.

    A spell's traditions follow its traits. Foundry keeps those beside the
    traits as well, and the trait filter is how a listing is asked for the
    primal spells of a rank.
    """
    block = system.get("traits") or {}
    traits = [t for t in block.get("value") or [] if isinstance(t, str)]
    rarity = block.get("rarity")
    if isinstance(rarity, str) and rarity and rarity != "common" and rarity not in traits:
        traits.insert(0, rarity)
    traits += [t for t in spell_traditions(system) if t not in traits]
    return tuple(traits)


def _extract_license(system: dict) -> str | None:
    value = _publication(system).get("license")
    # Only the two values Foundry defines; anything else is reported as unknown
    # rather than passed through as if it were a licence.
    return value if value in (LICENSE_ORC, LICENSE_OGL) else None
