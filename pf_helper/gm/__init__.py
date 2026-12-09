"""Deterministic GM reference: DCs, encounter XP, treasure, Earn Income, dice.

Everything here is a pure function over tables printed in the Remaster books
(GM Core, Player Core). Nothing reads the rules index, the network or an LLM,
so the MCP server and the Discord bot can both call these with no setup, and
they work when no index has been built.

Every result carries `citations`: the rule each number comes from. A bad
argument raises `GMInputError`, whose message is fit to show to the user.
"""

from pf_helper.gm._common import Citation, GMInputError
from pf_helper.gm.dcs import DCResult, dc_by_level, dc_by_spell_rank, simple_dc
from pf_helper.gm.dice import DiceTerm, RollResult, roll
from pf_helper.gm.encounters import (
    EncounterBudget,
    EncounterEvaluation,
    EncounterReport,
    ParticipantXP,
    Threat,
    ThreatBudget,
    creature_xp,
    encounter_budget,
    evaluate_encounter,
    hazard_xp,
)
from pf_helper.gm.income import Coins, EarnIncome, IncomeByRank, earn_income
from pf_helper.gm.treasure import ItemCount, Treasure, TreasureRow, treasure_by_level

__all__ = [
    "Citation",
    "Coins",
    "DCResult",
    "DiceTerm",
    "EarnIncome",
    "EncounterBudget",
    "EncounterEvaluation",
    "EncounterReport",
    "GMInputError",
    "IncomeByRank",
    "ItemCount",
    "ParticipantXP",
    "RollResult",
    "Threat",
    "ThreatBudget",
    "Treasure",
    "TreasureRow",
    "creature_xp",
    "dc_by_level",
    "dc_by_spell_rank",
    "earn_income",
    "encounter_budget",
    "evaluate_encounter",
    "hazard_xp",
    "roll",
    "simple_dc",
    "treasure_by_level",
]
