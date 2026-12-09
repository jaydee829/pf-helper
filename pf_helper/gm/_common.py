"""What every GM reference result shares: the citation and the input error."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_AON = "https://2e.aonprd.com/"


class GMInputError(ValueError):
    """An argument is outside what the rule or table covers.

    The message is written for the person who asked (it names the argument and
    the range allowed), so a caller can show it as it is.
    """


class Citation(BaseModel):
    """The rule a number comes from, so a caller can say where it is printed."""

    model_config = ConfigDict(frozen=True)

    rule: str = Field(description="Name of the rule or table, e.g. 'Level-Based DCs'")
    book: str = Field(description="The book it is printed in, e.g. 'GM Core'")
    source_url: str = Field(description="Its Archives of Nethys (AON) page")

    def __str__(self) -> str:
        return f"{self.rule}, {self.book}"


def _cite(rule: str, book: str, page: str) -> Citation:
    return Citation(rule=rule, book=book, source_url=_AON + page)


LEVEL_BASED_DCS = _cite("Level-Based DCs", "GM Core", "Rules.aspx?ID=2629")
SIMPLE_DCS = _cite("Simple DCs", "GM Core", "Rules.aspx?ID=2628")
ADJUSTING_DIFFICULTY = _cite("Adjusting Difficulty", "GM Core", "Rules.aspx?ID=2630")
XP_BUDGET = _cite("XP Budget", "GM Core", "Rules.aspx?ID=2717")
CHOOSING_CREATURES = _cite("Choosing Creatures", "GM Core", "Rules.aspx?ID=2718")
XP_AWARDS = _cite("XP Awards", "GM Core", "Rules.aspx?ID=2649")
TREASURE_BY_LEVEL = _cite("Treasure by Level", "GM Core", "Rules.aspx?ID=2656")
TREASURE_PARTY_SIZES = _cite("Different Party Sizes", "GM Core", "Rules.aspx?ID=2661")
EARN_INCOME = _cite("Earn Income (Table 4-2: Income Earned)", "Player Core", "Actions.aspx?ID=2364")
FORTUNE = _cite("Fortune trait", "Player Core", "Traits.aspx?ID=612")
MISFORTUNE = _cite("Misfortune trait", "Player Core", "Traits.aspx?ID=654")


def require_int(name: str, value: object, lowest: int, highest: int) -> int:
    """Return `value` if it is a whole number in range.

    Args:
        name: The argument's name, for the message.
        value: What the caller sent.
        lowest: Smallest value allowed.
        highest: Largest value allowed.

    Raises:
        GMInputError: `value` is not an `int` or is out of range. `True` is
            refused too: it is an `int` to Python, but never a level.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise GMInputError(f"`{name}` must be a whole number, not {value!r}.")
    if not lowest <= value <= highest:
        raise GMInputError(f"`{name}` must be from {lowest} to {highest}; got {value}.")
    return value


def normalise_word(value: str) -> str:
    """Lower-case `value` and read `-` and `_` as spaces, so 'Very-Hard' is 'very hard'."""
    return " ".join(value.replace("-", " ").replace("_", " ").lower().split())
