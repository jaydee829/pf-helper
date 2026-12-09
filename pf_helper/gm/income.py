"""Earn Income: what a day's work pays (Player Core, Table 4-2: Income Earned)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from pf_helper.gm._common import EARN_INCOME, LEVEL_BASED_DCS, Citation, require_int
from pf_helper.gm.dcs import LEVEL_DCS

_SP = 10
_GP = 100

# Table 4-2: Income Earned, in copper pieces a day:
# task level -> (failure, trained, expert, master, legendary).
INCOME_EARNED: dict[int, tuple[int, int, int, int, int]] = {
    0: (1, 5, 5, 5, 5),
    1: (2, 2 * _SP, 2 * _SP, 2 * _SP, 2 * _SP),
    2: (4, 3 * _SP, 3 * _SP, 3 * _SP, 3 * _SP),
    3: (8, 5 * _SP, 5 * _SP, 5 * _SP, 5 * _SP),
    4: (1 * _SP, 7 * _SP, 8 * _SP, 8 * _SP, 8 * _SP),
    5: (2 * _SP, 9 * _SP, 1 * _GP, 1 * _GP, 1 * _GP),
    6: (3 * _SP, 150, 2 * _GP, 2 * _GP, 2 * _GP),
    7: (4 * _SP, 2 * _GP, 250, 250, 250),
    8: (5 * _SP, 250, 3 * _GP, 3 * _GP, 3 * _GP),
    9: (6 * _SP, 3 * _GP, 4 * _GP, 4 * _GP, 4 * _GP),
    10: (7 * _SP, 4 * _GP, 5 * _GP, 6 * _GP, 6 * _GP),
    11: (8 * _SP, 5 * _GP, 6 * _GP, 8 * _GP, 8 * _GP),
    12: (9 * _SP, 6 * _GP, 8 * _GP, 10 * _GP, 10 * _GP),
    13: (1 * _GP, 7 * _GP, 10 * _GP, 15 * _GP, 15 * _GP),
    14: (150, 8 * _GP, 15 * _GP, 20 * _GP, 20 * _GP),
    15: (2 * _GP, 10 * _GP, 20 * _GP, 28 * _GP, 28 * _GP),
    16: (250, 13 * _GP, 25 * _GP, 36 * _GP, 40 * _GP),
    17: (3 * _GP, 15 * _GP, 30 * _GP, 45 * _GP, 55 * _GP),
    18: (4 * _GP, 20 * _GP, 45 * _GP, 70 * _GP, 90 * _GP),
    19: (6 * _GP, 30 * _GP, 60 * _GP, 100 * _GP, 130 * _GP),
    20: (8 * _GP, 40 * _GP, 75 * _GP, 150 * _GP, 200 * _GP),
}

# The table's last row, "20 (critical success)": a critical success pays the
# next level's income, and there is no level 21 row to read it from.
# (trained, expert, master, legendary).
LEVEL_20_CRITICAL_SUCCESS: tuple[int, int, int, int] = (50 * _GP, 90 * _GP, 175 * _GP, 300 * _GP)


class Coins(BaseModel):
    """An amount of money."""

    model_config = ConfigDict(frozen=True)

    cp: int = Field(description="The whole amount in copper pieces (10 cp = 1 sp, 100 cp = 1 gp)")
    text: str = Field(description="The amount as the book prints it, e.g. '1 gp, 5 sp'")


class IncomeByRank(BaseModel):
    """A day's income for each proficiency rank that can Earn Income."""

    model_config = ConfigDict(frozen=True)

    trained: Coins
    expert: Coins
    master: Coins
    legendary: Coins


class EarnIncome(BaseModel):
    """One task level's row of Income Earned, per day of work."""

    model_config = ConfigDict(frozen=True)

    task_level: int
    dc: int = Field(
        description="The level-based DC of the task, before any adjustment the GM makes"
    )
    critical_success: IncomeByRank = Field(
        description="Income on a critical success: the row of the task level + 1"
    )
    success: IncomeByRank = Field(description="Income on a success, by proficiency rank")
    failure: Coins = Field(description="Income on a failure, whatever the proficiency rank")
    critical_failure: str = Field(description="What a critical failure does")
    citations: tuple[Citation, ...] = Field(description="The rules the figures come from")


_CRITICAL_FAILURE = (
    "You earn nothing and are fired immediately; you can't continue at the task, and "
    "your reputation suffers, which can make rewarding jobs in that community hard to find."
)


def coins(cp: int) -> Coins:
    """An amount in copper pieces, with the gp/sp/cp wording the book uses."""
    parts = [
        f"{amount} {unit}"
        for amount, unit in ((cp // _GP, "gp"), (cp % _GP // _SP, "sp"), (cp % _SP, "cp"))
        if amount
    ]
    return Coins(cp=cp, text=", ".join(parts) or "0 cp")


def _by_rank(amounts: tuple[int, int, int, int]) -> IncomeByRank:
    trained, expert, master, legendary = (coins(cp) for cp in amounts)
    return IncomeByRank(trained=trained, expert=expert, master=master, legendary=legendary)


def earn_income(task_level: int) -> EarnIncome:
    """What one day of an Earn Income task pays, for each result and rank.

    Args:
        task_level: Level of the task, 0 to 20. The GM sets it, usually no
            higher than the settlement's level.

    Returns:
        The task's DC and the income on a critical success (the next level's
        row), a success and a failure.

    Raises:
        GMInputError: The task level is outside the table.
    """
    task_level = require_int("task_level", task_level, 0, 20)
    failure, *success = INCOME_EARNED[task_level]
    critical = INCOME_EARNED[task_level + 1][1:] if task_level < 20 else LEVEL_20_CRITICAL_SUCCESS
    return EarnIncome(
        task_level=task_level,
        dc=LEVEL_DCS[task_level],
        critical_success=_by_rank(critical),
        success=_by_rank(tuple(success)),
        failure=coins(failure),
        critical_failure=_CRITICAL_FAILURE,
        citations=(EARN_INCOME, LEVEL_BASED_DCS),
    )
