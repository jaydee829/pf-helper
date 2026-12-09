"""Look up compendium documents of a foundryvtt/pf2e checkout by UUID.

A description can pull in another document's text with
`@Embed[Compendium.pf2e.classfeatures.Item.M0UnQTqofeg1npcl inline]`, or link
to one by id alone. The UUID names a pack and a document in it, but neither
maps straight to a file: the pack id is the manifest's name for a directory
(`classfeatures` is `packs/class-features`), and files are named after the
document's name, not its id. So the whole of a pack has to be known before
anything in it can be found. The ingest reads every pack file anyway and hands
each document over as it goes (`add`); the first time something in a pack is
asked for, the files of that pack that have not been handed over yet are read
here, so that no file is read twice for being looked up.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

# Shared with foundry_lang: the manifest is where a pack id gets its directory.
_MANIFEST = "system.pf2e.json"
# Manifest paths describe the built system (`packs/actions`); the source tree
# keeps Pathfinder's packs one level down, beside Starfinder's.
_PACKS = ("packs", "pf2e")
_PREFIX = ("Compendium", "pf2e")
# The document-type segment of a UUID. Older links leave it out.
_DOCUMENT_TYPES = frozenset(
    {"Actor", "Item", "JournalEntry", "JournalEntryPage", "Macro", "RollTable"}
)
# Where a document keeps the documents inside it that a link can reach. An
# actor's items are left out: nothing in the compendium refers to one, and
# keeping them would hold every creature's abilities for the length of a build.
_CHILD_COLLECTIONS = ("pages",)
# Foundry's `FEAT_CATEGORIES`; every other category of a `feat` item is a
# feature, whose header gives a level rather than "Feat N".
_FEAT_CATEGORIES = frozenset({"ancestry", "bonus", "class", "general", "skill"})
# The link back to an archetype's journal page that ends a dedication feat.
_TRAILING_JOURNAL_LINK = re.compile(r"<p>@UUID\[[^\]]+\](?:\{[^}]+\})?</p>\s*$")


class DocumentNotFound(LookupError):
    """A UUID that names no document in the checkout; the message says why."""


@dataclass(frozen=True)
class Document:
    """The parts of a compendium document that another document can show.

    Attributes:
        name: The document's name.
        description: Its text, as Foundry HTML with enrichers.
        kind: Foundry's `type` (`feat`, `action`, `text`, ...), if it has one.
        details: For a feat, the fields Foundry prints around its description
            when it is embedded; empty for everything else.
        children: Documents inside this one (a journal entry's pages), by id
            and by name.
    """

    name: str
    description: str = ""
    kind: str | None = None
    details: Mapping[str, object] = field(default_factory=dict)
    children: Mapping[str, Document] = field(default_factory=dict)

    def embed_html(self, options: Mapping[str, object]) -> str:
        """The HTML Foundry shows where this document is embedded.

        Follows the pf2e system: any item shows its description; a feat also
        states its prerequisites, and shows a header, its traits and its
        source when the embed asks for them.

        Args:
            options: The embed's parameters, as parsed from `@Embed[...]`
                (`header`, `traits`, `publication`, `hr`, `journalLink`).

        Returns:
            HTML that may itself hold enrichers. Empty if the document has no text.
        """
        if self.kind != "feat":
            return self.description
        parts: list[str] = []
        if options.get("header"):
            level = self.details.get("level")
            label = "Feat" if self.details.get("category") in _FEAT_CATEGORIES else "Level"
            title = self.name if level is None else f"{self.name} ({label} {level})"
            parts.append(f"<h2>{html.escape(title)}</h2>")
        traits = self.details.get("traits") or ()
        if options.get("traits") and traits:
            listed = ", ".join(str(t) for t in traits)
            parts.append(f"<p><strong>Traits</strong> {html.escape(listed)}</p>")
        prerequisites = self.details.get("prerequisites") or ()
        if prerequisites:
            listed = ", ".join(str(p) for p in prerequisites)
            parts.append(f"<p><strong>Prerequisites</strong> {html.escape(listed)}</p>")
            if options.get("hr") is not False:
                parts.append("<hr>")
        description = self.description
        if options.get("journalLink") is False:
            description = _TRAILING_JOURNAL_LINK.sub("", description)
        parts.append(description)
        publication = self.details.get("publication")
        if options.get("publication") and publication:
            parts.append(f"<p>Source: {html.escape(str(publication))}</p>")
        return "".join(parts)


def _get(node: object, *path: str) -> object:
    for key in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def prerequisites(system: object) -> tuple[str, ...]:
    """What a feat asks of a character before it can be taken.

    Args:
        system: The feat document's `system` data.

    Returns:
        Each prerequisite as the compendium words it ("trained in Athletics",
        "Shield Block"), on one line. Empty when the feat has none.
    """
    listed = _get(system, "prerequisites", "value")
    found: list[str] = []
    for item in listed if isinstance(listed, list) else []:
        value = _get(item, "value")
        # One in the compendium is broken over two lines.
        text = " ".join(value.split()) if isinstance(value, str) else ""
        if text:
            found.append(text)
    return tuple(found)


def _feat_details(system: object) -> dict[str, object]:
    rarity = _get(system, "traits", "rarity")
    traits = _get(system, "traits", "value")
    listed = [t for t in (traits if isinstance(traits, list) else []) if isinstance(t, str)]
    if isinstance(rarity, str) and rarity and rarity != "common":
        listed.insert(0, rarity)
    level = _get(system, "level", "value")
    return {
        "category": _get(system, "category"),
        "level": level if isinstance(level, int) else None,
        "traits": tuple(listed),
        "prerequisites": prerequisites(system),
        "publication": _text(_get(system, "publication", "title")),
    }


def _index(documents: list[tuple[object, Document]]) -> dict[str, Document]:
    """Key documents by id and by name; an id wins over another's name."""
    by_key: dict[str, Document] = {}
    for _, document in documents:
        by_key.setdefault(document.name, document)
    for doc_id, document in documents:
        if isinstance(doc_id, str) and doc_id:
            by_key[doc_id] = document
    return by_key


def _document(raw: object) -> tuple[object, Document] | None:
    """Keep what an embed or a link can use of one parsed document."""
    if not isinstance(raw, Mapping) or not isinstance(raw.get("name"), str):
        return None
    system = raw.get("system")
    kind = raw.get("type") if isinstance(raw.get("type"), str) else None
    children = [
        child
        for collection in _CHILD_COLLECTIONS
        for child in map(_document, _as_list(raw.get(collection)))
        if child is not None
    ]
    # An item's text is its description; a journal page's is its content.
    description = _text(_get(system, "description", "value")) or _text(_get(raw, "text", "content"))
    if not description and isinstance(raw.get("pages"), list):
        # A whole journal entry reads as its pages, each under its name.
        description = "".join(
            f"<h2>{html.escape(page.name)}</h2>{page.description}" for _, page in children
        )
    document = Document(
        name=raw["name"],
        description=description,
        kind=kind,
        details=_feat_details(system) if kind == "feat" else {},
        children=_index(children),
    )
    return raw.get("_id"), document


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


@dataclass
class _Pack:
    """What is known of one pack directory so far."""

    by_id: dict[str, Document] = field(default_factory=dict)
    by_name: dict[str, Document] = field(default_factory=dict)
    # Files already taken in, relative to the packs root.
    seen: set[str] = field(default_factory=set)
    # Whether every file of the directory has been taken in.
    complete: bool = False

    def take(self, raw: object) -> None:
        found = _document(raw)
        if found is None:
            return
        doc_id, document = found
        self.by_name.setdefault(document.name, document)
        if isinstance(doc_id, str) and doc_id:
            self.by_id[doc_id] = document

    def get(self, key: str) -> Document | None:
        return self.by_id.get(key) or self.by_name.get(key)


class FoundryDocuments:
    """The documents of a checkout's packs, found by compendium UUID.

    Reading is lazy and per pack, so a build pays only for the packs that
    descriptions actually point into, and only for the files of those packs
    that it has not already read and handed over.
    """

    def __init__(self, packs_root: str | Path, pack_dirs: Mapping[str, str] | None = None):
        """Set up a lookup over a tree of pack directories.

        Args:
            packs_root: The directory holding one directory per pack.
            pack_dirs: Directory name by pack id, where they differ
                (`{"classfeatures": "class-features"}`). A pack not listed is
                looked for under its own id.
        """
        self._root = Path(packs_root)
        self._pack_dirs = dict(pack_dirs or {})
        self._packs: dict[str, _Pack] = {}

    def forget(self) -> None:
        """Drop every document taken in so far, as before a fresh pass over the files."""
        self._packs = {}

    def add(self, path: str | Path, raw: object) -> None:
        """Take in a pack file that the caller has already read and parsed.

        Args:
            path: The file, somewhere under a pack directory of this lookup's
                root. Anything else is ignored.
            raw: The parsed JSON. What is not a document is remembered as read
                and otherwise ignored.
        """
        try:
            relative = Path(path).relative_to(self._root)
        except ValueError:
            return
        if len(relative.parts) < 2:
            return
        pack = self._packs.setdefault(relative.parts[0], _Pack())
        key = relative.as_posix()
        if key not in pack.seen:
            pack.seen.add(key)
            pack.take(raw)

    def find(self, uuid: str) -> Document:
        """Find the document a compendium UUID names.

        Accepts the forms the compendium itself uses: with or without the
        document-type segment, by id or by name, and reaching into a journal
        entry (`...JournalEntry.<id>.JournalEntryPage.<id>`).

        Args:
            uuid: For example `Compendium.pf2e.actionspf2e.Item.ZL5o9c4jV5fRwTGR`.

        Returns:
            The document.

        Raises:
            DocumentNotFound: Nothing in the checkout has that UUID.
        """
        parts = uuid.strip().split(".")
        if tuple(parts[:2]) != _PREFIX or len(parts) < 4:
            raise DocumentNotFound("not a pf2e compendium document")
        pack_id, path = parts[2], parts[3:]
        pack = self._pack(pack_id)
        if pack is None:
            raise DocumentNotFound(f"no pack named {pack_id}")
        if path[0] in _DOCUMENT_TYPES:
            path = path[1:]
        # A name may itself contain a dot ("Mr. Fix It"), so the whole of what
        # is left is tried as one name before it is read as a path.
        found = pack.get(".".join(path)) or self._walk(pack, path)
        if found is None:
            raise DocumentNotFound(f"no such document in pack {pack_id}")
        return found

    @staticmethod
    def _walk(pack: _Pack, path: list[str]) -> Document | None:
        found = pack.get(path[0]) if path else None
        for segment in path[1:]:
            if found is None:
                return None
            if segment not in _DOCUMENT_TYPES:
                found = found.children.get(segment)
        return found

    def _pack(self, pack_id: str) -> _Pack | None:
        directory = self._pack_dirs.get(pack_id, pack_id)
        # Pack ids come from descriptions and directory names from the
        # manifest; both are downloaded content and must stay inside the tree.
        if not directory or Path(directory).name != directory or directory in (".", ".."):
            return None
        pack = self._packs.get(directory)
        if pack is None or not pack.complete:
            folder = self._root / directory
            if pack is None and not folder.is_dir():
                return None
            pack = self._packs.setdefault(directory, _Pack())
            self._read_rest(folder, pack)
        return pack

    def _read_rest(self, folder: Path, pack: _Pack) -> None:
        """Take in the files of a pack directory that nobody has handed over."""
        pack.complete = True
        if not folder.is_dir():
            return
        for path in sorted(folder.rglob("*.json")):
            key = path.relative_to(self._root).as_posix()
            if path.name == "_folders.json" or key in pack.seen:
                continue
            pack.seen.add(key)
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            pack.take(raw)


def load_documents(foundry_dir: str | Path) -> FoundryDocuments:
    """Set up document lookup for a foundryvtt/pf2e checkout.

    Args:
        foundry_dir: The root of the checkout (the directory holding `packs/`).

    Returns:
        A lookup that maps pack ids to directories as the system manifest
        does. With no readable manifest, a pack is only found if its directory
        has the same name as its id.
    """
    root = Path(foundry_dir)
    try:
        manifest = json.loads((root / _MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = None
    pack_dirs: dict[str, str] = {}
    for pack in _as_list(_get(manifest, "packs")):
        name, path = _get(pack, "name"), _get(pack, "path")
        if isinstance(name, str) and isinstance(path, str):
            pack_dirs[name] = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return FoundryDocuments(root.joinpath(*_PACKS), pack_dirs)
