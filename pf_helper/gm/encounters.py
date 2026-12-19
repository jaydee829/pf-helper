"""Encounter building: XP budgets and what creatures and hazards cost (GM Core pg. 56, 75-76)."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from pf_helper.gm._common import (
    CHOOSING_CREATURES,
    XP_AWARDS,
    XP_BUDGET,
    Citation,
    GMInputError,
    require_int,
)


class Threat(StrEnum):
    """Encounter threat levels, weakest first."""

    TRIVIAL = "trivial"
    LOW = "low"
    MODERATE = "moderate"
    SEVERE = "severe"
    EXTREME = "extreme"


# Table 10-1: Encounter Budget, GM Core pg. 75: (XP for four characters, XP
# per character more or fewer). The book prints the trivial row as "40 or
# less" and "10 or less".
ENCOUNTER_BUDGET: dict[Threat, tuple[int, int]] = {
    Threat.TRIVIAL: (40, 10),
    Threat.LOW: (60, 20),
    Threat.MODERATE: (80, 20),
    Threat.SEVERE: (120, 30),
    Threat.EXTREME: (160, 40),
}

# Table 10-2: Creature XP and Role, GM Core pg. 76, keyed by creature level
# minus party level.
CREATURE_XP: dict[int, int] = {-4: 10, -3: 15, -2: 20, -1: 30, 0: 40, 1: 60, 2: 80, 3: 120, 4: 160}

# Table 10-8: XP Awards, GM Core pg. 57. The book prints this table twice and
# the copies disagree in one row: Table 10-14: Hazard XP (pg. 99) gives 30 and
# 150 XP at party level + 4. This follows Table 10-8 (32 and 160), the only
# reading that fits the rule printed beside Table 10-14: a complex hazard is
# worth a creature of its level, and a simple hazard a fifth of that.
SIMPLE_HAZARD_XP: dict[int, int] = {-4: 2, -3: 3, -2: 4, -1: 6, 0: 8, 1: 12, 2: 16, 3: 24, 4: 32}
COMPLEX_HAZARD_XP: dict[int, int] = dict(CREATURE_XP)

BASE_PARTY_SIZE = 4
# No rule sets this. It keeps a typing slip or a prank from producing a budget
# nobody could mean, and a reply from listing creatures past what fits.
MAX_PARTY_SIZE = 20
MAX_PARTICIPANTS = 100

_CREATURE = "creature"
_SIMPLE_HAZARD = "simple hazard"
_COMPLEX_HAZARD = "complex hazard"


class ThreatBudget(BaseModel):
    """The XP budget of one threat level, for one party size."""

    model_config = ConfigDict(frozen=True)

    threat: Threat
    xp: int = Field(description="XP budget for this party; for trivial, this much or less")
    character_adjustment: int = Field(
        description="XP the budget changes by for each character more or fewer than four"
    )


class EncounterBudget(BaseModel):
    """The XP budget of every threat level, for one party size."""

    model_config = ConfigDict(frozen=True)

    party_size: int
    budgets: tuple[ThreatBudget, ...] = Field(description="One per threat level, weakest first")
    citations: tuple[Citation, ...] = Field(description="The rules the budget comes from")

    def for_threat(self, threat: Threat) -> int:
        """The XP budget of one threat level."""
        return next(b.xp for b in self.budgets if b.threat is threat)


class ParticipantXP(BaseModel):
    """What one creature or hazard costs of an encounter's XP budget."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(description="'creature', 'simple hazard' or 'complex hazard'")
    level: int
    relative_level: int = Field(description="Its level minus the party's level")
    xp: int | None = Field(
        description=(
            "Its XP. null when it is more than 4 levels from the party's level and the "
            "rules give no figure: say so rather than estimating one."
        )
    )
    note: str | None = Field(
        default=None, description="Why there is no XP figure, or why the figure is 0"
    )
    citations: tuple[Citation, ...] = Field(description="The rules the XP comes from")


class EncounterEvaluation(BaseModel):
    """An encounter priced against a party's XP budget."""

    model_config = ConfigDict(frozen=True)

    party_size: int
    party_level: int
    total_xp: int = Field(
        description=(
            "Total budget cost in XP for creatures and hazards with known costs. "
            "An individual XP award depends on how the GM scaled the encounter."
        )
    )
    threat: Threat | None = Field(
        description=(
            "The highest threat level whose budget (for this party size) `total_xp` "
            "reaches; 'trivial' below the low budget. null when a creature or hazard is "
            "more than 4 levels above the party: the encounter is then beyond what the "
            "table can rate."
        )
    )
    participants: tuple[ParticipantXP, ...] = Field(
        description="Each creature, then each simple hazard, then each complex hazard, as given"
    )
    budget: EncounterBudget = Field(description="The budgets `threat` was read from")
    notes: tuple[str, ...] = Field(
        default=(), description="Things to tell the user: anything left out of the total, and why"
    )
    citations: tuple[Citation, ...] = Field(description="The rules the figures come from")


class EncounterReport(BaseModel):
    """A party's XP budget and, when an encounter was given, how it measures up."""

    model_config = ConfigDict(frozen=True)

    budget: EncounterBudget
    evaluation: EncounterEvaluation | None = Field(
        default=None, description="Set when creature or hazard levels were given"
    )


def _party_size(party_size: int) -> int:
    return require_int("party_size", party_size, 1, MAX_PARTY_SIZE)


def _party_level(party_level: int) -> int:
    return require_int("party_level", party_level, 1, 20)


def encounter_budget(party_size: int = BASE_PARTY_SIZE) -> EncounterBudget:
    """The XP budget of each threat level for a party.

    Args:
        party_size: Number of characters, 1 to 20. The printed budget is for four;
            each character more or fewer moves it by the threat's character adjustment.

    Returns:
        The five budgets, weakest threat first.

    Raises:
        GMInputError: The party size is out of range.
    """
    party_size = _party_size(party_size)
    extra = party_size - BASE_PARTY_SIZE
    return EncounterBudget(
        party_size=party_size,
        budgets=tuple(
            ThreatBudget(
                threat=threat, xp=xp + extra * per_character, character_adjustment=per_character
            )
            for threat, (xp, per_character) in ENCOUNTER_BUDGET.items()
        ),
        citations=(XP_BUDGET,),
    )


def _priced(kind: str, party_level: int, level: int) -> ParticipantXP:
    party_level = _party_level(party_level)
    # -1 is the lowest level a creature or hazard is printed at, 25 the highest.
    level = require_int("level", level, -1, 25)
    relative = level - party_level
    table, citation = {
        _CREATURE: (CREATURE_XP, CHOOSING_CREATURES),
        _SIMPLE_HAZARD: (SIMPLE_HAZARD_XP, XP_AWARDS),
        _COMPLEX_HAZARD: (COMPLEX_HAZARD_XP, XP_AWARDS),
    }[kind]
    xp = table.get(relative)
    note = None
    if xp is None:
        side = "above" if relative > 0 else "below"
        if relative < 0 and kind != _CREATURE:
            # Hazard Experience, GM Core pg. 99: "Hazards of a lower level than
            # the party's level - 4 are trivial and award no XP." The creature
            # table has no such sentence, so a creature gets no figure at all.
            xp = 0
            note = (
                f"A level {level} {kind} is more than 4 levels below a level {party_level} "
                "party: it is trivial and awards no XP."
            )
        else:
            note = (
                f"A level {level} {kind} is more than 4 levels {side} a level {party_level} "
                "party; the rules give no XP for it."
            )
    return ParticipantXP(
        kind=kind, level=level, relative_level=relative, xp=xp, note=note, citations=(citation,)
    )


def creature_xp(party_level: int, creature_level: int) -> ParticipantXP:
    """What a creature costs of the XP budget, by its level against the party's.

    Args:
        party_level: The party's level, 1 to 20.
        creature_level: The creature's level, -1 to 25.

    Returns:
        The XP, or `xp=None` with a note when the creature is more than 4
        levels above or below the party: the table stops there.

    Raises:
        GMInputError: A level is out of range.
    """
    return _priced(_CREATURE, party_level, creature_level)


def hazard_xp(party_level: int, hazard_level: int, *, complex: bool = False) -> ParticipantXP:
    """What a hazard costs of the XP budget, by its level against the party's.

    Args:
        party_level: The party's level, 1 to 20.
        hazard_level: The hazard's level, -1 to 25.
        complex: True for a complex hazard (worth a creature of its level);
            a simple hazard is worth a fifth of that.

    Returns:
        The XP. A hazard more than 4 levels below the party awards 0, as the
        rule says; one more than 4 above has `xp=None` and a note.

    Raises:
        GMInputError: A level is out of range.
    """
    return _priced(_COMPLEX_HAZARD if complex else _SIMPLE_HAZARD, party_level, hazard_level)


def _threat_reached(total_xp: int, budget: EncounterBudget) -> Threat:
    reached = Threat.TRIVIAL
    for row in budget.budgets:
        if row.threat is not Threat.TRIVIAL and total_xp >= row.xp:
            reached = row.threat
    return reached


def evaluate_encounter(
    party_size: int,
    party_level: int,
    creature_levels: Sequence[int] = (),
    *,
    simple_hazard_levels: Sequence[int] = (),
    complex_hazard_levels: Sequence[int] = (),
) -> EncounterEvaluation:
    """Price an encounter and say what threat it amounts to for a party.

    Args:
        party_size: Number of characters, 1 to 20.
        party_level: The party's level, 1 to 20.
        creature_levels: The level of each creature, one number per creature.
        simple_hazard_levels: The level of each simple hazard.
        complex_hazard_levels: The level of each complex hazard.

    Returns:
        The XP of each participant, the total, and the threat: the highest
        threat level whose budget the total reaches. A creature or hazard more
        than 4 levels from the party is listed without XP, left out of the
        total and named in `notes`; if it is above the party, `threat` is None.

    Raises:
        GMInputError: A size or level is out of range, or more than 100
            creatures and hazards were given.
    """
    budget = encounter_budget(party_size)
    party_level = _party_level(party_level)
    groups = (
        (_CREATURE, creature_levels),
        (_SIMPLE_HAZARD, simple_hazard_levels),
        (_COMPLEX_HAZARD, complex_hazard_levels),
    )
    if sum(len(levels) for _, levels in groups) > MAX_PARTICIPANTS:
        raise GMInputError(f"Give at most {MAX_PARTICIPANTS} creatures and hazards.")
    participants = tuple(
        _priced(kind, party_level, level) for kind, levels in groups for level in levels
    )
    total = sum(p.xp or 0 for p in participants)
    # Each distinct note once: twelve identical lackeys need one sentence.
    notes = list(dict.fromkeys(p.note for p in participants if p.note))
    out_of_reach = any(p.xp is None and p.relative_level > 0 for p in participants)
    threat = None if out_of_reach else _threat_reached(total, budget)
    if out_of_reach:
        notes.append(
            "No threat level is given: with a creature or hazard that far above the party, "
            "the encounter is beyond what the table rates."
        )
    elif total > budget.for_threat(Threat.EXTREME):
        notes.append(
            f"{total} XP is over the extreme budget of {budget.for_threat(Threat.EXTREME)} XP "
            "for this party; the table has no threat level above extreme."
        )
    citations = dict.fromkeys([XP_BUDGET, *(c for p in participants for c in p.citations)])
    return EncounterEvaluation(
        party_size=budget.party_size,
        party_level=party_level,
        total_xp=total,
        threat=threat,
        participants=participants,
        budget=budget,
        notes=tuple(notes),
        citations=tuple(citations),
    )
