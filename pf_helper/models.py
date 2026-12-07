"""Core data types shared across ingestion, storage, retrieval, and server."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Category(StrEnum):
    """Canonical PF2e content categories exposed to the search tool's enum."""

    SPELL = "spell"
    FEAT = "feat"
    CREATURE = "creature"
    EQUIPMENT = "equipment"
    ANCESTRY = "ancestry"
    CLASS = "class"
    BACKGROUND = "background"
    CONDITION = "condition"
    ACTION = "action"
    HAZARD = "hazard"
    DEITY = "deity"
    # AON Elasticsearch supplement categories (not in the Foundry compendium).
    TRAIT = "trait"
    SKILL = "skill"
    ARCHETYPE = "archetype"
    RULES = "rules"
    CLASS_FEATURE = "class-feature"
    HERITAGE = "heritage"
    BLOODLINE = "bloodline"
    MYSTERY = "mystery"
    PATRON = "patron"
    LESSON = "lesson"
    ARCANE_SCHOOL = "arcane-school"
    DOMAIN = "domain"
    IMPLEMENT = "implement"
    IKON = "ikon"  # AON/PF2e spelling (Exemplar class), not "icon"
    ANIMAL_COMPANION = "animal-companion"
    FAMILIAR_ABILITY = "familiar-ability"
    RITUAL = "ritual"
    RELIC = "relic"
    CURSE = "curse"
    DISEASE = "disease"
    LANGUAGE = "language"
    PLANE = "plane"
    VEHICLE = "vehicle"


class RemasteredIn(BaseModel):
    """Where the current rules are for a legacy entry that was kept in the index.

    Not an alias: the entry that carries this is still served under its own
    name with its own legacy text. This only names the entry to read next.
    """

    # Frozen so that `Entry`, a frozen dataclass, stays hashable with one inside.
    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Name of the remastered entry; look it up by this name")
    category: str = Field(description="Category of the remastered entry, e.g. 'class'")
    source_url: str = Field(default="", description="AON page link for the remastered entry")


@dataclass(frozen=True)
class Entry:
    """A fully-cleaned rules entry, ready to index and serve."""

    id: str
    name: str
    category: str
    traits: tuple[str, ...]
    level: int | None
    source_book: str | None
    text: str
    raw_json: str
    # Ordered (label, value) pairs for the statblock header; empty for
    # non-statblock categories (condition, ancestry, ...).
    stats: tuple[tuple[str, str], ...] = ()
    # AON page link: exact deep link (AON entries) or search-by-name link
    # (Foundry entries). Defaults empty for older construction sites.
    source_url: str = ""
    # "ORC", "OGL", or None when the source does not say (see LICENSE_* below).
    license: str | None = None
    # Names this entry was published under before it was renamed; a lookup or a
    # search for one of them lands on this entry.
    former_names: tuple[str, ...] = ()
    # Set on a legacy entry that was kept because nothing in the index replaces
    # it by name; names the remastered entry its rules now live in.
    remastered_in: RemasteredIn | None = None


LICENSE_ORC = "ORC"
LICENSE_OGL = "OGL"

_LICENSE_DESCRIPTION = (
    "Content licence of this entry: 'ORC' (ORC License; Pathfinder Second Edition "
    "Remaster content) or 'OGL' (Open Game License 1.0a; legacy, pre-Remaster "
    "content, which may differ from the current rules). null means the source does "
    "not say, or the index was built before licences were recorded; do not assume "
    "either. When you answer from an entry, tell the user if it is legacy (OGL)."
)
_FORMER_NAMES_DESCRIPTION = (
    "Names this entry had before the Remaster renamed it (e.g. 'Spellshape' was "
    "'Metamagic'). A lookup or search for a former name returns this entry; say "
    "what it is called now."
)
_REMASTERED_IN_DESCRIPTION = (
    "Set only on legacy (pre-Remaster) text that is kept because the Remaster has "
    "no feature of the same name (e.g. the legacy Champion feature 'Divine Ally'). "
    "The class it belongs to was remastered, so this text may no longer apply: "
    "look up the entry named here (by `name` and `category`) for the current rules, "
    "and tell the user that this text is legacy. It is not a rename: the named "
    "entry is the remastered class as a whole, not a feature that replaces this "
    "one, and this entry still holds the only copy of the legacy text. null "
    "means there is no such pointer, or the index was built before pointers were "
    "recorded."
)


class SearchHit(BaseModel):
    """A lean search result row (token-cheap; for scanning)."""

    id: str = Field(description="Stable entry id, e.g. 'spell:heal'")
    name: str
    category: str
    level: int | None = Field(default=None, description="Level or spell rank, if any")
    excerpt: str = Field(description="Short snippet of the entry text")
    source_url: str = Field(default="", description="AON page link for this entry")
    license: str | None = Field(default=None, description=_LICENSE_DESCRIPTION)
    former_names: list[str] = Field(default_factory=list, description=_FORMER_NAMES_DESCRIPTION)
    remastered_in: RemasteredIn | None = Field(default=None, description=_REMASTERED_IN_DESCRIPTION)


class EntryDetail(BaseModel):
    """Full entry payload returned when a specific entry is requested."""

    id: str
    name: str
    category: str
    level: int | None = None
    traits: list[str] = Field(default_factory=list)
    source_book: str | None = None
    # Flattened from Entry.stats (a tuple of pairs) to a dict for the response;
    # insertion order is preserved (dict + json both keep order).
    stats: dict[str, str] = Field(
        default_factory=dict,
        description="Category-aware header fields (e.g. creature AC/HP/saves, spell range/area)",
    )
    text: str = Field(description="Full cleaned plain-text rules content")
    source_url: str = Field(default="", description="AON page link for this entry")
    license: str | None = Field(default=None, description=_LICENSE_DESCRIPTION)
    former_names: list[str] = Field(default_factory=list, description=_FORMER_NAMES_DESCRIPTION)
    remastered_in: RemasteredIn | None = Field(default=None, description=_REMASTERED_IN_DESCRIPTION)
