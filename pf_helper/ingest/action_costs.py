"""How an action cost is written in an entry's text.

Foundry states a cost in two ways: as data (`actionType` and `actions` on an
ability) and, inside prose, as a character set in its action-symbol font
(`<span class="action-glyph">2</span>`). Both come out here as the words the
Archives of Nethys entries use, in brackets (`[Two Actions]`), so that a cost
reads the same wherever an entry gives one and never as a bare `2`.
"""

from __future__ import annotations

import re

_SINGLE = "Single Action"
_TWO = "Two Actions"
_THREE = "Three Actions"
_REACTION = "Reaction"
_FREE = "Free Action"

ACTION_COSTS: dict[int, str] = {1: f"[{_SINGLE}]", 2: f"[{_TWO}]", 3: f"[{_THREE}]"}
"""The cost of an action, by the number of actions an ability's data gives."""

ACTIVITIES: dict[str, str] = {"reaction": f"[{_REACTION}]", "free": f"[{_FREE}]"}
"""The cost of what is not counted in actions, by Foundry's `actionType`."""

# The characters of Foundry's action font, lower-cased. It draws the same
# symbol for a digit and for a letter (`1` and `A`, `2` and `D`, `3` and `T`),
# and authors use both, in either case.
_GLYPHS: dict[str, str] = {
    "1": _SINGLE,
    "a": _SINGLE,
    "2": _TWO,
    "d": _TWO,
    "3": _THREE,
    "t": _THREE,
    "r": _REACTION,
    "f": _FREE,
    "0": _FREE,
}
# What Foundry puts between the two ends of a variable cost: "1 – 3", "1/2".
_JOINERS: dict[str, str] = {"-": "to", "–": "to", "—": "to", "/": "or"}
_VARIABLE = re.compile(r"(\w)\s*([-–—/])\s*(\w)")


def glyph_cost(glyph: str) -> str | None:
    """Write out an action cost given in Foundry's action font.

    Args:
        glyph: The text of an action-glyph element: `1`, `A`, `r`, `1 – 3`.

    Returns:
        `[Single Action]`, `[Reaction]`, `[Single Action to Three Actions]`;
        None when the text is not a cost in that font.
    """
    text = glyph.strip().lower()
    if text in _GLYPHS:
        return f"[{_GLYPHS[text]}]"
    variable = _VARIABLE.fullmatch(text)
    if variable is None:
        return None
    least, joiner, most = variable.groups()
    if least not in _GLYPHS or most not in _GLYPHS:
        return None
    return f"[{_GLYPHS[least]} {_JOINERS[joiner]} {_GLYPHS[most]}]"


# A casting time is a cost when Foundry gives it as a count of actions or an
# activity, alone or as a choice ("1 to 3"); otherwise it is a length of time.
_CAST_WORDS: dict[str, str] = {
    "1": _SINGLE,
    "2": _TWO,
    "3": _THREE,
    "reaction": _REACTION,
    "free": _FREE,
}
_CAST_CHOICE = re.compile(r"(\S+) (to|or) (.+)")


def casting_time(time: str) -> str:
    """Write a spell's casting time, with a cost in actions in words.

    Args:
        time: Foundry's `system.time.value`: `2`, `reaction`, `1 to 3`,
            `10 minutes`.

    Returns:
        `[Two Actions]`, `[Reaction]`, `[Single Action to Three Actions]`; a
        length of time comes back as it is. A cost that runs up to a length of
        time keeps the two apart: `[Two Actions] to 2 rounds`.
    """
    text = time.strip()
    whole = _CAST_WORDS.get(text.lower())
    if whole:
        return f"[{whole}]"
    choice = _CAST_CHOICE.fullmatch(text)
    if choice is None:
        return text
    least, joiner, most = choice.groups()
    first = _CAST_WORDS.get(least.lower())
    if first is None:
        return text
    last = _CAST_WORDS.get(most.lower())
    if last is None:
        return f"[{first}] {joiner} {most}"
    return f"[{first} {joiner} {last}]"
