import pytest

from pf_helper.gm import (
    GMInputError,
    Threat,
    creature_xp,
    encounter_budget,
    evaluate_encounter,
    hazard_xp,
)
from pf_helper.gm.encounters import CREATURE_XP, SIMPLE_HAZARD_XP


def _budgets(party_size: int) -> dict[str, int]:
    return {b.threat.value: b.xp for b in encounter_budget(party_size).budgets}


def test_budget_for_four_characters():
    assert _budgets(4) == {
        "trivial": 40,
        "low": 60,
        "moderate": 80,
        "severe": 120,
        "extreme": 160,
    }


def test_budget_grows_by_the_character_adjustment_per_extra_character():
    assert _budgets(5) == {
        "trivial": 50,
        "low": 80,
        "moderate": 100,
        "severe": 150,
        "extreme": 200,
    }
    assert _budgets(6)["severe"] == 180


def test_budget_shrinks_the_same_way_for_a_small_party():
    assert _budgets(3) == {
        "trivial": 30,
        "low": 40,
        "moderate": 60,
        "severe": 90,
        "extreme": 120,
    }


def test_budget_rows_carry_the_adjustment_and_are_in_rising_order():
    budget = encounter_budget(4)
    assert [b.threat for b in budget.budgets] == list(Threat)
    assert [b.character_adjustment for b in budget.budgets] == [10, 20, 20, 30, 40]
    assert str(budget.citations[0]) == "XP Budget, GM Core"


@pytest.mark.parametrize("party_size", [0, -1, 1000])
def test_impossible_party_size_is_refused(party_size):
    with pytest.raises(GMInputError, match="party_size"):
        encounter_budget(party_size)


def test_creature_xp_by_relative_level():
    assert [creature_xp(5, 5 + d).xp for d in range(-4, 5)] == [
        10,
        15,
        20,
        30,
        40,
        60,
        80,
        120,
        160,
    ]
    assert sorted(CREATURE_XP) == list(range(-4, 5))


def test_creature_outside_the_table_is_reported_not_guessed():
    weak = creature_xp(10, 5)
    assert weak.xp is None and weak.relative_level == -5
    assert "4 levels" in weak.note
    strong = creature_xp(1, 6)
    assert strong.xp is None and strong.relative_level == 5
    assert "4 levels" in strong.note


def test_hazard_xp():
    assert hazard_xp(5, 5).xp == 8
    assert hazard_xp(5, 5, complex=True).xp == 40
    assert hazard_xp(5, 1).xp == 2
    assert hazard_xp(5, 9, complex=True).xp == 160
    assert hazard_xp(5, 7).kind == "simple hazard"
    assert hazard_xp(5, 7, complex=True).kind == "complex hazard"


def test_a_complex_hazard_is_worth_a_creature_and_a_simple_one_a_fifth():
    # Hazard Experience, GM Core: "The XP for a complex hazard is equal to the
    # XP for a monster of the same level, and the XP for a simple hazard is
    # one-fifth of that."
    for delta, xp in CREATURE_XP.items():
        assert hazard_xp(10, 10 + delta, complex=True).xp == xp
        assert SIMPLE_HAZARD_XP[delta] == xp // 5


def test_hazard_far_below_the_party_awards_nothing_and_far_above_is_not_guessed():
    low = hazard_xp(10, 5)
    assert low.xp == 0 and "no XP" in low.note
    high = hazard_xp(1, 6, complex=True)
    assert high.xp is None


def test_levels_no_creature_or_party_can_have_are_refused():
    with pytest.raises(GMInputError, match="party_level"):
        creature_xp(0, 1)
    with pytest.raises(GMInputError, match="party_level"):
        creature_xp(21, 1)
    with pytest.raises(GMInputError, match="level"):
        creature_xp(1, -2)
    with pytest.raises(GMInputError, match="level"):
        hazard_xp(1, 26)


def test_evaluate_boss_and_lackeys():
    # GM Core's "Boss and Lackeys (120 XP)": one creature of party level + 2,
    # four of party level - 4.
    result = evaluate_encounter(4, 5, [7, 1, 1, 1, 1])
    assert result.total_xp == 120
    assert result.threat is Threat.SEVERE
    assert [p.xp for p in result.participants] == [80, 10, 10, 10, 10]
    assert [p.relative_level for p in result.participants] == [2, -4, -4, -4, -4]
    assert result.budget.party_size == 4


def test_evaluate_counts_hazards():
    result = evaluate_encounter(4, 3, [3], simple_hazard_levels=[4], complex_hazard_levels=[2])
    assert [(p.kind, p.xp) for p in result.participants] == [
        ("creature", 40),
        ("simple hazard", 12),
        ("complex hazard", 30),
    ]
    assert result.total_xp == 82
    assert result.threat is Threat.MODERATE


@pytest.mark.parametrize(
    ("levels", "threat"),
    [
        ([], Threat.TRIVIAL),
        ([5], Threat.TRIVIAL),  # 40
        ([5, 1], Threat.TRIVIAL),  # 50: short of low
        ([5, 3], Threat.LOW),  # 60
        ([5, 5], Threat.MODERATE),  # 80
        ([5, 5, 4], Threat.MODERATE),  # 110: short of severe
        ([5, 5, 5], Threat.SEVERE),  # 120
        ([5, 5, 5, 5], Threat.EXTREME),  # 160
        ([5] * 6, Threat.EXTREME),  # 240: past the table
    ],
)
def test_threat_is_the_highest_budget_the_total_reaches(levels, threat):
    assert evaluate_encounter(4, 5, levels).threat is threat


def test_threat_depends_on_party_size_but_xp_does_not():
    four = evaluate_encounter(4, 1, [1, 1, 1])
    six = evaluate_encounter(6, 1, [1, 1, 1])
    assert four.total_xp == six.total_xp == 120
    assert four.threat is Threat.SEVERE
    assert six.threat is Threat.MODERATE  # a severe budget for six is 180


def test_past_extreme_is_said():
    result = evaluate_encounter(4, 1, [1] * 6)
    assert any("extreme" in note.lower() for note in result.notes)


def test_creature_too_strong_leaves_the_threat_unstated():
    result = evaluate_encounter(4, 1, [6, 1])
    assert result.participants[0].xp is None
    assert result.total_xp == 40
    assert result.threat is None
    assert any("level 6" in note for note in result.notes)


def test_creature_too_weak_is_reported_and_left_out_of_the_total():
    result = evaluate_encounter(4, 10, [10, 10, 3])
    assert result.participants[2].xp is None
    assert result.total_xp == 80
    assert result.threat is Threat.MODERATE
    assert any("level 3" in note for note in result.notes)


def test_evaluate_refuses_a_list_long_enough_to_flood_a_reply():
    with pytest.raises(GMInputError, match="at most"):
        evaluate_encounter(4, 1, [1] * 101)


def test_evaluation_cites_the_rules_it_used():
    cited = [str(c) for c in evaluate_encounter(4, 1, [1], simple_hazard_levels=[1]).citations]
    assert cited == ["XP Budget, GM Core", "Choosing Creatures, GM Core", "XP Awards, GM Core"]
    assert [str(c) for c in evaluate_encounter(4, 1, [1]).citations] == [
        "XP Budget, GM Core",
        "Choosing Creatures, GM Core",
    ]
