import pytest

from pf_helper.gm import GMInputError, dc_by_level, dc_by_spell_rank, simple_dc
from pf_helper.gm.dcs import LEVEL_DCS, SPELL_RANK_DCS


def test_well_known_level_dcs():
    assert dc_by_level(0).dc == 14
    assert dc_by_level(1).dc == 15
    assert dc_by_level(10).dc == 27
    assert dc_by_level(20).dc == 40
    assert dc_by_level(25).dc == 50


def test_level_table_covers_0_to_25_and_never_goes_down():
    assert sorted(LEVEL_DCS) == list(range(26))
    dcs = [LEVEL_DCS[level] for level in range(26)]
    # The table climbs by 1 or 2 a level; anything else would be a typing slip.
    assert {later - earlier for earlier, later in zip(dcs, dcs[1:], strict=False)} == {1, 2}


@pytest.mark.parametrize(
    ("adjustment", "modifier"),
    [
        ("incredibly easy", -10),
        ("very easy", -5),
        ("easy", -2),
        ("normal", 0),
        ("hard", 2),
        ("very hard", 5),
        ("incredibly hard", 10),
        ("common", 0),
        ("uncommon", 2),
        ("rare", 5),
        ("unique", 10),
    ],
)
def test_adjustments(adjustment, modifier):
    result = dc_by_level(5, adjustment)
    assert result.base_dc == 20
    assert result.modifier == modifier
    assert result.dc == 20 + modifier


def test_adjustment_spelling_is_forgiving():
    assert dc_by_level(3, " Very-Hard ").dc == 23
    assert dc_by_level(3, "INCREDIBLY_HARD").adjustment == "incredibly hard"


def test_rarity_is_reported_as_the_difficulty_it_stands_for():
    result = dc_by_level(3, "rare")
    assert result.adjustment == "very hard"
    assert result.dc == 23


def test_no_adjustment_means_the_base_dc():
    result = dc_by_level(7)
    assert (result.dc, result.base_dc, result.modifier, result.adjustment) == (23, 23, 0, None)
    assert dc_by_level(7, "  ") == result


@pytest.mark.parametrize("level", [-1, 26, 100])
def test_level_outside_the_table_is_refused(level):
    with pytest.raises(GMInputError, match="0 to 25"):
        dc_by_level(level)


def test_unknown_adjustment_is_refused_with_the_choices():
    with pytest.raises(GMInputError, match="very hard"):
        dc_by_level(3, "tricky")


def test_spell_rank_dcs():
    assert sorted(SPELL_RANK_DCS) == list(range(1, 11))
    assert dc_by_spell_rank(1).dc == 15
    assert dc_by_spell_rank(3).dc == 20
    assert dc_by_spell_rank(10).dc == 39
    assert dc_by_spell_rank(4, "uncommon").dc == 25
    ranks = [SPELL_RANK_DCS[r] for r in range(1, 11)]
    assert ranks == sorted(set(ranks))


def test_a_spell_of_rank_n_has_the_dc_of_level_2n_minus_1():
    # The book's Spell Rank column is the level column read at the level a
    # caster first gets that rank; the two tables must agree.
    for rank, dc in SPELL_RANK_DCS.items():
        assert dc == LEVEL_DCS[2 * rank - 1]


@pytest.mark.parametrize("rank", [0, 11])
def test_spell_rank_outside_the_table_is_refused(rank):
    with pytest.raises(GMInputError, match="1 to 10"):
        dc_by_spell_rank(rank)


def test_simple_dcs():
    ranks = ("untrained", "trained", "expert", "master", "legendary")
    assert [simple_dc(p).dc for p in ranks] == [10, 15, 20, 30, 40]
    assert simple_dc(" Master ").proficiency == "master"
    with pytest.raises(GMInputError, match="untrained"):
        simple_dc("novice")


def test_results_say_where_the_number_comes_from():
    assert str(dc_by_level(1).citations[0]) == "Level-Based DCs, GM Core"
    assert [str(c) for c in dc_by_level(1, "hard").citations] == [
        "Level-Based DCs, GM Core",
        "Adjusting Difficulty, GM Core",
    ]
    assert str(simple_dc("expert").citations[0]) == "Simple DCs, GM Core"
    assert dc_by_spell_rank(2).citations[0].source_url.startswith("https://2e.aonprd.com/")
