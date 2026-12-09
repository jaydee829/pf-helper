"""Treasure a party should find over one level (GM Core pg. 59-61)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from pf_helper.gm._common import (
    TREASURE_BY_LEVEL,
    TREASURE_PARTY_SIZES,
    Citation,
    require_int,
)
from pf_helper.gm.encounters import BASE_PARTY_SIZE, MAX_PARTY_SIZE


class ItemCount(BaseModel):
    """How many items of one item level."""

    model_config = ConfigDict(frozen=True)

    item_level: int
    count: int


class TreasureRow(BaseModel):
    """One row of Party Treasure by Level: a party of four, over one level."""

    model_config = ConfigDict(frozen=True)

    level: int
    total_value_gp: int = Field(description="Approximate value of all of it, in gp")
    permanent_items: tuple[ItemCount, ...] = Field(
        description="Permanent items to hand out, by item level, highest first"
    )
    consumables: tuple[ItemCount, ...] = Field(
        description="Consumables to hand out, by item level, highest first"
    )
    currency_gp: int = Field(description="Coins, gems and other valuables for four, in gp")
    currency_per_additional_pc_gp: int = Field(
        description="Currency to add for each character beyond four, in gp"
    )


class Treasure(TreasureRow):
    """A level's treasure, with the currency worked out for the party's size."""

    party_size: int
    party_currency_gp: int = Field(
        description=(
            "Currency for a party of `party_size`: `currency_gp` plus (or, for a small "
            "party, minus) `currency_per_additional_pc_gp` per character away from four"
        )
    )
    party_size_note: str | None = Field(
        default=None,
        description=(
            "Set when the party is not four: what else changes. The item lists and "
            "`total_value_gp` here are still those for four."
        ),
    )
    note: str | None = Field(default=None, description="The table's own footnote for this level")
    citations: tuple[Citation, ...] = Field(description="The rules the figures come from")


def _row(
    level: int,
    total: int,
    permanent: dict[int, int],
    consumables: dict[int, int],
    currency: int,
    extra: int,
) -> TreasureRow:
    return TreasureRow(
        level=level,
        total_value_gp=total,
        permanent_items=tuple(ItemCount(item_level=k, count=v) for k, v in permanent.items()),
        consumables=tuple(ItemCount(item_level=k, count=v) for k, v in consumables.items()),
        currency_gp=currency,
        currency_per_additional_pc_gp=extra,
    )


def _usual(level: int, total: int, currency: int, extra: int) -> TreasureRow:
    """Levels 2 to 19 share one pattern of items; only the gp figures differ."""
    return _row(
        level,
        total,
        {level + 1: 2, level: 2},
        {level + 1: 2, level: 2, level - 1: 2},
        currency,
        extra,
    )


# Table 10-9: Party Treasure by Level, GM Core pg. 59.
PARTY_TREASURE: dict[int, TreasureRow] = {
    row.level: row
    for row in (
        _row(1, 175, {2: 2, 1: 2}, {2: 2, 1: 3}, 40, 10),
        _usual(2, 300, 70, 18),
        _usual(3, 500, 120, 30),
        _usual(4, 850, 200, 50),
        _usual(5, 1_350, 320, 80),
        _usual(6, 2_000, 500, 125),
        _usual(7, 2_900, 720, 180),
        _usual(8, 4_000, 1_000, 250),
        _usual(9, 5_700, 1_400, 350),
        _usual(10, 8_000, 2_000, 500),
        _usual(11, 11_500, 2_800, 700),
        _usual(12, 16_500, 4_000, 1_000),
        _usual(13, 25_000, 6_000, 1_500),
        _usual(14, 36_500, 9_000, 2_250),
        _usual(15, 54_500, 13_000, 3_250),
        _usual(16, 82_500, 20_000, 5_000),
        _usual(17, 128_000, 30_000, 7_500),
        _usual(18, 208_000, 48_000, 12_000),
        _usual(19, 355_000, 80_000, 20_000),
        _row(20, 490_000, {20: 4}, {20: 4, 19: 2}, 140_000, 35_000),
    )
}

_LEVEL_1_NOTE = (
    "Many 1st-level permanent items should be items from Chapter 6 of Player Core "
    "(armor, weapons and other gear worth 10 to 20 gp) instead of magic items."
)
_LEVEL_20_NOTE = (
    "The 20th-level row is a full level's worth of adventures, even though there is "
    "no 21st level to reach."
)
_LARGER_PARTY_NOTE = (
    "For each character beyond four, also add one permanent item of the party's level "
    "or 1 level higher, and two consumables (usually one of the party's level and one "
    "of 1 level higher)."
)
_SMALLER_PARTY_NOTE = (
    "For each character fewer than four you can subtract the same currency, one "
    "permanent item and two consumables; consider subtracting less, since a small "
    "party is harder to play."
)


def treasure_by_level(level: int, party_size: int = BASE_PARTY_SIZE) -> Treasure:
    """The treasure a party should find between reaching a level and the next.

    Args:
        level: The party's level, 1 to 20.
        party_size: Number of characters, 1 to 20. The table is for four; the
            currency is worked out for other sizes, and a note says how the
            items change.

    Returns:
        The table's row, the currency for this party, and the rules cited.

    Raises:
        GMInputError: The level or party size is out of range.
    """
    level = require_int("level", level, 1, 20)
    party_size = require_int("party_size", party_size, 1, MAX_PARTY_SIZE)
    row = PARTY_TREASURE[level]
    extra = party_size - BASE_PARTY_SIZE
    citations = (TREASURE_BY_LEVEL,) if extra == 0 else (TREASURE_BY_LEVEL, TREASURE_PARTY_SIZES)
    size_note = None
    if extra:
        size_note = _LARGER_PARTY_NOTE if extra > 0 else _SMALLER_PARTY_NOTE
    return Treasure(
        **row.model_dump(),
        party_size=party_size,
        party_currency_gp=row.currency_gp + extra * row.currency_per_additional_pc_gp,
        party_size_note=size_note,
        note={1: _LEVEL_1_NOTE, 20: _LEVEL_20_NOTE}.get(level),
        citations=citations,
    )
