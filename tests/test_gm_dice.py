import random

import pytest

from pf_helper.gm import GMInputError, roll
from pf_helper.gm.dice import MAX_DICE_PER_TERM, MAX_DIE_SIZE, MAX_EXPRESSION_LENGTH, MAX_TERMS


class _Scripted(random.Random):
    """Hands out the given numbers in order and records what was asked for."""

    def __init__(self, values: list[int]) -> None:
        super().__init__(0)
        self._values = list(values)
        self.asked: list[tuple[int, int]] = []

    def randint(self, a: int, b: int) -> int:
        self.asked.append((a, b))
        value = self._values.pop(0)
        assert a <= value <= b, f"scripted {value} is not on a d{b}"
        return value


def test_a_single_die_plus_a_modifier():
    result = roll("1d20+5", rng=_Scripted([13]))
    assert result.total == 18
    assert result.modifier == 5
    assert len(result.dice) == 1
    die = result.dice[0]
    assert (die.count, die.sides, die.rolls, die.kept, die.dropped) == (1, 20, (13,), (13,), ())
    assert die.subtotal == 13
    assert result.expression == "1d20 + 5"


def test_dice_are_rolled_on_the_size_asked_for():
    rng = _Scripted([3, 4, 2])
    result = roll("2d6+1d4", rng=rng)
    assert rng.asked == [(1, 6), (1, 6), (1, 4)]
    assert [d.rolls for d in result.dice] == [(3, 4), (2,)]
    assert result.total == 9 and result.modifier == 0


def test_subtraction_and_several_constants():
    result = roll("2d8 - 1d4 + 3 - 1", rng=_Scripted([8, 1, 4]))
    assert result.total == 8 + 1 - 4 + 2
    assert result.modifier == 2
    assert [d.subtotal for d in result.dice] == [9, -4]
    assert result.dice[1].negative is True
    assert result.expression == "2d8 - 1d4 + 3 - 1"


def test_keep_highest():
    result = roll("4d6kh3", rng=_Scripted([1, 6, 3, 5]))
    die = result.dice[0]
    assert die.rolls == (1, 6, 3, 5)
    assert die.kept == (6, 3, 5)
    assert die.dropped == (1,)
    assert result.total == 14
    assert die.keep == "highest" and die.keep_count == 3


def test_keep_lowest():
    result = roll("2d20kl1 + 4", rng=_Scripted([17, 9]))
    die = result.dice[0]
    assert die.kept == (9,) and die.dropped == (17,)
    assert result.total == 13
    assert die.keep == "lowest"


def test_keep_with_tied_dice_drops_only_as_many_as_asked():
    result = roll("3d6kh2", rng=_Scripted([4, 4, 4]))
    assert result.dice[0].kept == (4, 4)
    assert result.dice[0].dropped == (4,)


def test_whitespace_and_case_are_ignored_and_the_count_may_be_left_out():
    result = roll("  D20 + 2D6KH1 +3 ", rng=_Scripted([10, 2, 5]))
    assert result.total == 10 + 5 + 3
    assert result.expression == "1d20 + 2d6kh1 + 3"


def test_a_leading_minus_and_a_bare_constant():
    assert roll("-2 + 1d4", rng=_Scripted([3])).total == 1
    constant = roll("7", rng=_Scripted([]))
    assert constant.total == 7 and constant.dice == () and constant.modifier == 7


def test_fortune_rolls_the_d20_twice_and_keeps_the_higher():
    result = roll("1d20+7", fortune="fortune", rng=_Scripted([4, 15]))
    die = result.dice[0]
    assert die.rolls == (4, 15) and die.kept == (15,) and die.dropped == (4,)
    assert result.total == 22
    assert result.fortune == "fortune"
    assert str(result.citations[0]) == "Fortune trait, Player Core"


def test_misfortune_keeps_the_lower():
    result = roll("d20 + 2d6", fortune="misfortune", rng=_Scripted([4, 15, 1, 1]))
    assert result.dice[0].kept == (4,)
    assert result.total == 6
    assert str(result.citations[0]) == "Misfortune trait, Player Core"


@pytest.mark.parametrize("expression", ["2d6+3", "2d20", "1d20+1d20", "2d20kh1", "5", "-1d20"])
def test_fortune_needs_exactly_one_plain_d20(expression):
    with pytest.raises(GMInputError, match="exactly one d20"):
        roll(expression, fortune="fortune", rng=_Scripted([1] * 10))


def test_unknown_fortune_is_refused():
    with pytest.raises(GMInputError, match="misfortune"):
        roll("1d20", fortune="lucky", rng=_Scripted([1]))


def test_a_plain_roll_cites_nothing():
    result = roll("1d6", rng=_Scripted([2]))
    assert result.citations == () and result.fortune is None


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "   ",
        "abc",
        "1d",
        "d",
        "1d6+",
        "+",
        "1d6 1d6",
        "1d6++2",
        "2x3",
        "1d6kh",
        "1d6k1",
        "1.5d6",
        "1d6; import os",
        "(1d6)",
        "1d6*2",
    ],
)
def test_what_is_not_a_dice_expression_is_refused(expression):
    with pytest.raises(GMInputError):
        roll(expression, rng=_Scripted([1] * 10))


@pytest.mark.parametrize(
    ("expression", "match"),
    [
        (f"{MAX_DICE_PER_TERM + 1}d6", "dice"),
        ("0d6", "dice"),
        (f"1d{MAX_DIE_SIZE + 1}", "sides"),
        ("1d1", "sides"),
        ("1d0", "sides"),
        ("4d6kh5", "keep"),
        ("4d6kh0", "keep"),
        ("+".join(["1"] * (MAX_TERMS + 1)), "terms"),
        ("1d6+" + "9" * 30, "number"),
        ("1" + " " * MAX_EXPRESSION_LENGTH + "+1", "long"),
    ],
)
def test_the_caps(expression, match):
    rng = _Scripted([])
    with pytest.raises(GMInputError, match=match):
        roll(expression, rng=rng)
    # Refused before a single die is rolled.
    assert rng.asked == []


def test_the_largest_allowed_roll_works():
    result = roll(f"{MAX_DICE_PER_TERM}d{MAX_DIE_SIZE}", rng=random.Random(1))
    assert len(result.dice[0].rolls) == MAX_DICE_PER_TERM
    assert result.total == sum(result.dice[0].rolls)


def test_a_seeded_generator_gives_the_same_roll_again():
    assert roll("3d6+2", rng=random.Random(42)) == roll("3d6+2", rng=random.Random(42))


def test_the_default_generator_stays_on_the_die():
    for _ in range(50):
        result = roll("1d4")
        assert 1 <= result.total <= 4
