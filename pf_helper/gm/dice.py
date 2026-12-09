"""Dice expressions: `2d6+3`, `4d6kh3`, a d20 rolled with fortune or misfortune.

The parser is private to this module and reached only through `roll`, so it can
be replaced (by a library, or a larger grammar) without touching a caller.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from pf_helper.gm._common import FORTUNE, MISFORTUNE, Citation, GMInputError, normalise_word

# The caps bound the work one call can ask for. `roll` is reachable by anyone
# who can type in a Discord channel the bot is in, and its answer has to fit a
# reply: 20 terms of 100 dice is 2,000 numbers at the very most.
MAX_EXPRESSION_LENGTH = 200
MAX_TERMS = 20
MAX_DICE_PER_TERM = 100
MAX_DIE_SIZE = 1000
MAX_CONSTANT = 1_000_000

_KEEP_NAMES = {"kh": "highest", "kl": "lowest"}
# Anchored by `match` at each position in turn. A die's count may be left out
# ("d20"); "k" must say which end to keep.
_TERM = re.compile(
    r"(?:(?P<count>\d*)d(?P<sides>\d+)(?:(?P<keep>kh|kl)(?P<keep_count>\d+))?|(?P<constant>\d+))"
)
_SIGN = re.compile(r"[+-]")

# One for the process. SystemRandom draws from the operating system, so rolls
# cannot be predicted from earlier ones the way a seeded generator's can.
_SYSTEM_RNG = random.SystemRandom()


class DiceTerm(BaseModel):
    """One `NdM` term of an expression, as rolled."""

    model_config = ConfigDict(frozen=True)

    count: int = Field(description="How many dice the expression asks for")
    sides: int = Field(description="Size of the die")
    keep: str | None = Field(
        default=None,
        description="'highest' or 'lowest' when only some dice count, else null",
    )
    keep_count: int | None = Field(
        default=None, description="How many dice count, when `keep` is set"
    )
    negative: bool = Field(default=False, description="True when the term is subtracted")
    rolls: tuple[int, ...] = Field(
        description=(
            "Every die rolled, in the order rolled. With fortune or misfortune the "
            "d20 has two rolls here although `count` is 1."
        )
    )
    kept: tuple[int, ...] = Field(description="The rolls that count, in the order rolled")
    dropped: tuple[int, ...] = Field(description="The rolls that do not count")
    subtotal: int = Field(description="Sum of `kept`, negative when the term is subtracted")


class RollResult(BaseModel):
    """A dice expression, rolled."""

    model_config = ConfigDict(frozen=True)

    expression: str = Field(description="The expression as understood, e.g. '1d20 + 5'")
    total: int = Field(description="Sum of every term's `subtotal`, plus `modifier`")
    dice: tuple[DiceTerm, ...] = Field(description="The dice terms, in the order written")
    modifier: int = Field(description="Sum of the expression's plain numbers")
    fortune: str | None = Field(
        default=None,
        description="'fortune' or 'misfortune' when the d20 was rolled twice, else null",
    )
    citations: tuple[Citation, ...] = Field(
        default=(),
        description="The rule behind fortune or misfortune; empty for a plain roll",
    )


@dataclass(frozen=True)
class _Term:
    """A parsed term: a constant when `sides` is 0, else `count` dice of `sides`."""

    negative: bool
    count: int
    sides: int = 0
    keep: str | None = None
    keep_count: int | None = None

    def __str__(self) -> str:
        if not self.sides:
            return str(self.count)
        keep = f"k{self.keep[0]}{self.keep_count}" if self.keep else ""
        return f"{self.count}d{self.sides}{keep}"


def _number(digits: str, expression: str) -> int:
    # The length cap already bounds the digits; this bounds the value, so a
    # total stays a number someone can read.
    if int(digits) > MAX_CONSTANT:
        raise GMInputError(f"A number in {expression!r} is too large (at most {MAX_CONSTANT}).")
    return int(digits)


def _parse_term(match: re.Match[str], negative: bool, expression: str) -> _Term:
    if match["constant"] is not None:
        return _Term(negative=negative, count=_number(match["constant"], expression))
    count = _number(match["count"], expression) if match["count"] else 1
    sides = _number(match["sides"], expression)
    if not 1 <= count <= MAX_DICE_PER_TERM:
        raise GMInputError(f"Roll from 1 to {MAX_DICE_PER_TERM} dice per term; got {count}.")
    if not 2 <= sides <= MAX_DIE_SIZE:
        raise GMInputError(f"A die has from 2 to {MAX_DIE_SIZE} sides; got {sides}.")
    if match["keep"] is None:
        return _Term(negative=negative, count=count, sides=sides)
    keep_count = _number(match["keep_count"], expression)
    if not 1 <= keep_count <= count:
        raise GMInputError(
            f"Cannot keep {keep_count} of {count} dice: keep from 1 to the number rolled."
        )
    return _Term(
        negative=negative,
        count=count,
        sides=sides,
        keep=_KEEP_NAMES[match["keep"]],
        keep_count=keep_count,
    )


def _parse(expression: str) -> list[_Term]:
    """Read `[-] term ((+|-) term)*`, where a term is `[N]dM[kh|kl K]` or a number."""
    if not isinstance(expression, str):
        raise GMInputError("The dice expression must be text, such as '2d6+3'.")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise GMInputError(
            f"The dice expression is too long (at most {MAX_EXPRESSION_LENGTH} characters)."
        )
    text = "".join(expression.split()).lower()
    if not text:
        raise GMInputError("Give a dice expression, such as '2d6+3' or '4d6kh3'.")
    terms: list[_Term] = []
    position = 0
    while position < len(text):
        sign = _SIGN.match(text, position)
        if sign:
            position = sign.end()
        elif terms:
            # Without this, "1d6 1d6" (spaces are gone by now) would read as one number.
            raise GMInputError(_not_understood(expression))
        match = _TERM.match(text, position)
        if match is None:
            raise GMInputError(_not_understood(expression))
        if len(terms) == MAX_TERMS:
            raise GMInputError(f"Too many terms in the expression (at most {MAX_TERMS}).")
        terms.append(_parse_term(match, bool(sign) and sign.group() == "-", expression))
        position = match.end()
    return terms


def _not_understood(expression: str) -> str:
    return (
        f"Cannot read {expression!r} as dice. Use terms like 2d6, d20, 4d6kh3 (keep the "
        "highest 3), 2d20kl1 (keep the lowest) and whole numbers, joined by + or -."
    )


def _fortune(fortune: str | None) -> str | None:
    if fortune is None or not str(fortune).strip():
        return None
    name = normalise_word(str(fortune))
    if name not in ("fortune", "misfortune"):
        raise GMInputError(f"`fortune` must be 'fortune' or 'misfortune', not {fortune!r}.")
    return name


def _fortune_term(terms: list[_Term]) -> _Term:
    """The single d20 that fortune or misfortune rerolls."""
    d20s = [t for t in terms if t.sides == 20]
    if len(d20s) != 1 or d20s[0].count != 1 or d20s[0].keep or d20s[0].negative:
        raise GMInputError(
            "Fortune and misfortune reroll one d20: the expression must have exactly one "
            "d20 (as in '1d20+7'), added and without kh/kl."
        )
    return d20s[0]


def _keep(
    rolls: list[int], keep: str | None, keep_count: int | None
) -> tuple[list[int], list[int]]:
    """Split rolls into kept and dropped, both in the order rolled."""
    if keep is None or keep_count is None:
        return rolls, []
    # Ties go to the earlier die; which of two equal dice is kept changes nothing.
    ranked = sorted(range(len(rolls)), key=lambda i: rolls[i], reverse=keep == "highest")
    chosen = set(ranked[:keep_count])
    return (
        [r for i, r in enumerate(rolls) if i in chosen],
        [r for i, r in enumerate(rolls) if i not in chosen],
    )


def roll(
    expression: str, *, fortune: str | None = None, rng: random.Random | None = None
) -> RollResult:
    """Roll a dice expression.

    The grammar is terms joined by `+` or `-`. A term is `NdM` (N dice of M
    sides; N may be left out for one die), optionally followed by `khK` or
    `klK` to count only the K highest or lowest dice, or a whole number.
    Spaces and case are ignored: `2d6+3`, `D20 - 1`, `4d6kh3`, `2d20kl1 + 5`.

    Args:
        expression: The dice to roll. At most 200 characters and 20 terms; a
            term rolls at most 100 dice of at most 1000 sides.
        fortune: "fortune" rolls the expression's d20 twice and keeps the
            higher; "misfortune" keeps the lower. The expression must then
            have exactly one d20. None or blank for a plain roll.
        rng: Source of the rolls, for a test or a seeded replay. Defaults to
            the operating system's generator.

    Returns:
        Every die rolled, which of them counted, the modifier and the total.

    Raises:
        GMInputError: The expression cannot be read, breaks a cap, or does not
            suit the `fortune` asked for. Nothing is rolled in that case.
    """
    terms = _parse(expression)
    fortune = _fortune(fortune)
    rerolled = _fortune_term(terms) if fortune else None
    if rng is None:
        rng = _SYSTEM_RNG
    dice: list[DiceTerm] = []
    modifier = 0
    for term in terms:
        sign = -1 if term.negative else 1
        if not term.sides:
            modifier += sign * term.count
            continue
        keep, keep_count, rolled = term.keep, term.keep_count, term.count
        if term is rerolled:
            keep, keep_count, rolled = ("highest" if fortune == "fortune" else "lowest"), 1, 2
        rolls = [rng.randint(1, term.sides) for _ in range(rolled)]
        kept, dropped = _keep(rolls, keep, keep_count)
        dice.append(
            DiceTerm(
                count=term.count,
                sides=term.sides,
                keep=term.keep,
                keep_count=term.keep_count,
                negative=term.negative,
                rolls=tuple(rolls),
                kept=tuple(kept),
                dropped=tuple(dropped),
                subtotal=sign * sum(kept),
            )
        )
    shown = str(terms[0]) if not terms[0].negative else f"-{terms[0]}"
    shown += "".join(f" {'-' if t.negative else '+'} {t}" for t in terms[1:])
    return RollResult(
        expression=shown,
        total=sum(d.subtotal for d in dice) + modifier,
        dice=tuple(dice),
        modifier=modifier,
        fortune=fortune,
        citations=() if fortune is None else ((FORTUNE if fortune == "fortune" else MISFORTUNE),),
    )
