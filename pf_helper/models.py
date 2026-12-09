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
    # Categories from the AON Elasticsearch supplement. Foundry adds to two of
    # them: its class features are CLASS_FEATURE entries and its journal pages
    # (Remaster Changes, GM Screen, Classes, Ancestries) are RULES entries.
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

# The live index has names shared by up to 30 entries. Past this many, a list of
# them costs more than the search that would show them with excerpts.
MAX_OTHER_MATCHES = 10

_ID_DESCRIPTION = (
    "Stable id of this entry. Pass it to `get_entry` as `id` to fetch exactly "
    "this entry; a name alone can be shared by several entries."
)
_OTHER_MATCHES_DESCRIPTION = (
    "Set only when the entry was fetched by `name` and other entries share that "
    "name (in the category asked for, if one was given). This entry is the "
    "default pick: current Remaster text before legacy, then by category. The "
    f"others are listed here best first, at most {MAX_OTHER_MATCHES} of them. If "
    "one of them is the entry meant, call `get_entry` again with its `id`. Empty "
    "when the name is unambiguous and when the entry was fetched by `id`."
)
_OTHER_MATCH_COUNT_DESCRIPTION = (
    "How many other entries share the name. When this is more than the length of "
    "`other_matches`, `search` for the name to see them all."
)


@dataclass(frozen=True)
class Filters:
    """Conditions an entry has to meet, on top of the text searched for and the category.

    Every condition given has to hold. The default is no condition at all.

    Attributes:
        min_level: Lowest level (or spell rank) wanted, inclusive.
        max_level: Highest level (or spell rank) wanted, inclusive. With either
            bound set, entries that have no level are left out.
        traits: Traits the entry must have, every one of them. Compared whole
            and without regard to case; blank ones are ignored.
        source: The book the entry is from, as `source_book` gives it. Case is
            ignored, and so is a leading "Pathfinder": the sources spell one
            book "Pathfinder Player Core" and "Player Core". Blank means any.
    """

    min_level: int | None = None
    max_level: int | None = None
    traits: tuple[str, ...] = ()
    source: str | None = None


NO_FILTERS = Filters()

_TRAITS_DESCRIPTION = "The entry's traits, e.g. ['fire', 'concentrate']"
_SOURCE_BOOK_DESCRIPTION = "The book the entry is from, if known"
_TOTAL_DESCRIPTION = (
    "How many entries match in all. When it is more than `offset` plus the number "
    "returned here, there are more: call again with a larger `offset`."
)
_OFFSET_DESCRIPTION = "How many matching entries come before the first one returned here"
_CORRECTED_QUERY_DESCRIPTION = (
    "Set only when a word of the query is in no entry at all and was taken for a "
    "misspelling: the query that was searched instead, with that word replaced by "
    "the closest word of an entry's name ('fireball' for 'firebal'). `result` and "
    "`total` are for this query, not the one sent; tell the user what was searched "
    "for. null when the query was searched as sent."
)


class SearchHit(BaseModel):
    """A lean search result row (token-cheap; for scanning)."""

    id: str = Field(description=_ID_DESCRIPTION)
    name: str
    category: str
    level: int | None = Field(default=None, description="Level or spell rank, if any")
    traits: list[str] = Field(default_factory=list, description=_TRAITS_DESCRIPTION)
    source_book: str | None = Field(default=None, description=_SOURCE_BOOK_DESCRIPTION)
    excerpt: str = Field(
        description=(
            "The part of the entry's text that holds the words searched for, or how "
            "the text starts when the entry was found by its name alone. '...' marks "
            "where text was left out; call `get_entry` for the whole entry."
        )
    )
    source_url: str = Field(default="", description="AON page link for this entry")
    license: str | None = Field(default=None, description=_LICENSE_DESCRIPTION)
    former_names: list[str] = Field(default_factory=list, description=_FORMER_NAMES_DESCRIPTION)
    remastered_in: RemasteredIn | None = Field(default=None, description=_REMASTERED_IN_DESCRIPTION)


class SearchResults(BaseModel):
    """One page of a search: the hits, and how many entries matched in all."""

    # Not in the docstring, which is sent to clients as the schema's description.
    # The hits are in `result` because that is where a client found them when
    # `search` returned a bare list: the MCP SDK wraps a list as {"result": [...]}.
    # A client written then reads this without change.
    result: list[SearchHit] = Field(description="The matching entries on this page, best first")
    total: int = Field(description=_TOTAL_DESCRIPTION)
    offset: int = Field(default=0, description=_OFFSET_DESCRIPTION)
    corrected_query: str | None = Field(default=None, description=_CORRECTED_QUERY_DESCRIPTION)


class EntrySummary(BaseModel):
    """An entry as a listing shows it: what it is, without any of its text."""

    id: str = Field(description=_ID_DESCRIPTION)
    name: str
    category: str
    level: int | None = Field(default=None, description="Level or spell rank, if any")
    traits: list[str] = Field(default_factory=list, description=_TRAITS_DESCRIPTION)
    source_book: str | None = Field(default=None, description=_SOURCE_BOOK_DESCRIPTION)
    license: str | None = Field(
        default=None, description="'ORC' (Remaster), 'OGL' (legacy), or null when unknown"
    )
    source_url: str = Field(default="", description="AON page link for this entry")
    prerequisites: str | None = Field(
        default=None,
        description=(
            "What a character must have before taking this (a feat's prerequisites: "
            "'trained in Athletics; Shield Block'), with '; ' between them. null when "
            "the entry asks for nothing, or the index was built before this was recorded."
        ),
    )


# The header label under which a feat states its prerequisites: written by the
# ingest, and read back for a listing's rows.
PREREQUISITES_LABEL = "Prerequisites"


class EntryList(BaseModel):
    """One page of a listing: the entries, and how many there are in all."""

    result: list[EntrySummary] = Field(
        description="The entries on this page, by level and then by name"
    )
    total: int = Field(description=_TOTAL_DESCRIPTION)
    offset: int = Field(default=0, description=_OFFSET_DESCRIPTION)


class EntryRef(BaseModel):
    """Enough of an entry to tell it from others of the same name, and to fetch it."""

    id: str = Field(description="Pass to `get_entry` as `id` to fetch this entry")
    name: str
    category: str
    level: int | None = Field(default=None, description="Level or spell rank, if any")
    source_book: str | None = None
    license: str | None = Field(
        default=None, description="'ORC' (Remaster), 'OGL' (legacy), or null when unknown"
    )
    source_url: str = Field(default="", description="AON page link for this entry")


class EntryDetail(BaseModel):
    """Full entry payload returned when a specific entry is requested."""

    id: str = Field(description=_ID_DESCRIPTION)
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
    other_matches: list[EntryRef] = Field(
        default_factory=list, description=_OTHER_MATCHES_DESCRIPTION
    )
    other_match_count: int = Field(default=0, description=_OTHER_MATCH_COUNT_DESCRIPTION)
