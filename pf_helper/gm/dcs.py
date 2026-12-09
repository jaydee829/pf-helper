"""Difficulty classes: by level, by spell rank, by proficiency rank (GM Core pg. 52-53)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from pf_helper.gm._common import (
    ADJUSTING_DIFFICULTY,
    LEVEL_BASED_DCS,
    SIMPLE_DCS,
    Citation,
    GMInputError,
    normalise_word,
    require_int,
)

# "DCs by Level", GM Core pg. 53.
LEVEL_DCS: dict[int, int] = {
    0: 14,
    1: 15,
    2: 16,
    3: 18,
    4: 19,
    5: 20,
    6: 22,
    7: 23,
    8: 24,
    9: 26,
    10: 27,
    11: 28,
    12: 30,
    13: 31,
    14: 32,
    15: 34,
    16: 35,
    17: 36,
    18: 38,
    19: 39,
    20: 40,
    21: 42,
    22: 44,
    23: 46,
    24: 48,
    25: 50,
}

# The Spell Rank column of the same table.
SPELL_RANK_DCS: dict[int, int] = {
    1: 15,
    2: 18,
    3: 20,
    4: 23,
    5: 26,
    6: 28,
    7: 31,
    8: 34,
    9: 36,
    10: 39,
}

# Table 10-4: Simple DCs, GM Core pg. 53.
SIMPLE_DC_BY_RANK: dict[str, int] = {
    "untrained": 10,
    "trained": 15,
    "expert": 20,
    "master": 30,
    "legendary": 40,
}

# Table 10-6: DC Adjustments, GM Core pg. 53. "normal" is not a row of the
# table; it is here so a caller can say "no adjustment" by name.
DC_ADJUSTMENTS: dict[str, int] = {
    "incredibly easy": -10,
    "very easy": -5,
    "easy": -2,
    "normal": 0,
    "hard": 2,
    "very hard": 5,
    "incredibly hard": 10,
}

# The Rarity column of Table 10-6. Common things take no adjustment.
RARITY_DIFFICULTY: dict[str, str] = {
    "common": "normal",
    "uncommon": "hard",
    "rare": "very hard",
    "unique": "incredibly hard",
}


class DCResult(BaseModel):
    """A difficulty class and how it was arrived at."""

    model_config = ConfigDict(frozen=True)

    dc: int = Field(description="The DC to use: `base_dc` plus `modifier`")
    base_dc: int = Field(description="The DC the table gives before any adjustment")
    modifier: int = Field(description="What the adjustment added (negative for an easier task)")
    adjustment: str | None = Field(
        default=None,
        description=(
            "The difficulty adjustment applied, e.g. 'very hard'; a rarity is given as "
            "the difficulty it stands for (rare is 'very hard'). null when none was asked for."
        ),
    )
    level: int | None = Field(default=None, description="The level asked about, for a level DC")
    spell_rank: int | None = Field(
        default=None, description="The spell rank asked about, for a spell-rank DC"
    )
    proficiency: str | None = Field(
        default=None, description="The proficiency rank asked about, for a simple DC"
    )
    citations: tuple[Citation, ...] = Field(description="The rules the DC comes from")


def _adjustment(adjustment: str | None) -> tuple[str | None, int]:
    """The difficulty named (or stood for, by a rarity) and its modifier."""
    if adjustment is None or not adjustment.strip():
        return None, 0
    name = normalise_word(adjustment)
    name = RARITY_DIFFICULTY.get(name, name)
    if name not in DC_ADJUSTMENTS:
        raise GMInputError(
            f"Unknown adjustment {adjustment!r}. Use a difficulty ({', '.join(DC_ADJUSTMENTS)}) "
            f"or a rarity ({', '.join(RARITY_DIFFICULTY)})."
        )
    return name, DC_ADJUSTMENTS[name]


def _adjusted(base: int, adjustment: str | None, primary: Citation, **subject: object) -> DCResult:
    name, modifier = _adjustment(adjustment)
    citations = (primary,) if name is None else (primary, ADJUSTING_DIFFICULTY)
    return DCResult(
        dc=base + modifier,
        base_dc=base,
        modifier=modifier,
        adjustment=name,
        citations=citations,
        **subject,
    )


def dc_by_level(level: int, adjustment: str | None = None) -> DCResult:
    """The DC for a task, creature, item or hazard of a given level.

    Args:
        level: Level of the subject, 0 to 25.
        adjustment: A difficulty ("incredibly easy", "very easy", "easy",
            "normal", "hard", "very hard", "incredibly hard") or a rarity
            ("common", "uncommon", "rare", "unique"; uncommon is hard, rare is
            very hard, unique is incredibly hard). Case, hyphens and
            underscores do not matter. None or blank for the plain DC.

    Returns:
        The DC, the table's DC before the adjustment, and the rules cited.

    Raises:
        GMInputError: The level is outside the table or the adjustment is unknown.
    """
    level = require_int("level", level, 0, 25)
    return _adjusted(LEVEL_DCS[level], adjustment, LEVEL_BASED_DCS, level=level)


def dc_by_spell_rank(rank: int, adjustment: str | None = None) -> DCResult:
    """The DC for a check about a spell of a given rank (Identify a Spell, Learn a Spell).

    Args:
        rank: Spell rank, 1 to 10.
        adjustment: As for `dc_by_level`; a spell's rarity is the usual one.

    Returns:
        The DC, the table's DC before the adjustment, and the rules cited.

    Raises:
        GMInputError: The rank is outside the table or the adjustment is unknown.
    """
    rank = require_int("rank", rank, 1, 10)
    return _adjusted(SPELL_RANK_DCS[rank], adjustment, LEVEL_BASED_DCS, spell_rank=rank)


def simple_dc(proficiency: str) -> DCResult:
    """The simple DC for a task that a given proficiency rank could manage.

    Args:
        proficiency: "untrained", "trained", "expert", "master" or "legendary"
            (case does not matter).

    Returns:
        The DC and the rule cited. Simple DCs take no adjustment.

    Raises:
        GMInputError: The rank is not one of the five.
    """
    name = normalise_word(proficiency) if isinstance(proficiency, str) else ""
    if name not in SIMPLE_DC_BY_RANK:
        raise GMInputError(
            f"Unknown proficiency rank {proficiency!r}. Use one of: {', '.join(SIMPLE_DC_BY_RANK)}."
        )
    base = SIMPLE_DC_BY_RANK[name]
    return DCResult(dc=base, base_dc=base, modifier=0, proficiency=name, citations=(SIMPLE_DCS,))
