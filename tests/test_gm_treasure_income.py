import pytest

from pf_helper.gm import GMInputError, earn_income, treasure_by_level
from pf_helper.gm.dcs import LEVEL_DCS
from pf_helper.gm.income import INCOME_EARNED, LEVEL_20_CRITICAL_SUCCESS
from pf_helper.gm.treasure import PARTY_TREASURE


def _counts(items) -> dict[int, int]:
    return {i.item_level: i.count for i in items}


def test_treasure_level_1():
    row = treasure_by_level(1)
    assert row.total_value_gp == 175
    assert _counts(row.permanent_items) == {2: 2, 1: 2}
    assert _counts(row.consumables) == {2: 2, 1: 3}
    assert row.currency_gp == 40
    assert row.currency_per_additional_pc_gp == 10
    assert str(row.citations[0]) == "Treasure by Level, GM Core"


def test_treasure_level_3_is_the_books_worked_example():
    # GM Core: "worth approximately 500 gp: two 4th-level permanent items, two
    # 3rd-level permanent items, two 4th-level consumables, two 3rd-level
    # consumables, two 2nd-level consumables, and 120 gp worth of currency."
    row = treasure_by_level(3)
    assert row.total_value_gp == 500
    assert _counts(row.permanent_items) == {4: 2, 3: 2}
    assert _counts(row.consumables) == {4: 2, 3: 2, 2: 2}
    assert row.currency_gp == 120


def test_treasure_level_10_and_20():
    ten = treasure_by_level(10)
    assert (ten.total_value_gp, ten.currency_gp, ten.currency_per_additional_pc_gp) == (
        8000,
        2000,
        500,
    )
    twenty = treasure_by_level(20)
    assert twenty.total_value_gp == 490_000
    assert _counts(twenty.permanent_items) == {20: 4}
    assert _counts(twenty.consumables) == {20: 4, 19: 2}
    assert (twenty.currency_gp, twenty.currency_per_additional_pc_gp) == (140_000, 35_000)


def test_treasure_table_shape():
    assert sorted(PARTY_TREASURE) == list(range(1, 21))
    totals = [PARTY_TREASURE[level].total_value_gp for level in range(1, 21)]
    currency = [PARTY_TREASURE[level].currency_gp for level in range(1, 21)]
    extra = [PARTY_TREASURE[level].currency_per_additional_pc_gp for level in range(1, 21)]
    for column in (totals, currency, extra):
        assert column == sorted(set(column))
    for level in range(1, 21):
        row = PARTY_TREASURE[level]
        # The extra character's share is a quarter of the party's currency
        # (rounded up at level 2, the one row where it does not divide).
        assert row.currency_per_additional_pc_gp == -(-row.currency_gp // 4)
        assert sum(i.count for i in row.permanent_items) == 4
        assert sum(i.count for i in row.consumables) == (5 if level == 1 else 6)
        assert all(level - 1 <= i.item_level <= min(level + 1, 20) for i in row.consumables)
        assert all(level <= i.item_level <= min(level + 1, 20) for i in row.permanent_items)
        assert row.currency_gp < row.total_value_gp


def test_treasure_for_a_larger_or_smaller_party_changes_the_currency():
    assert treasure_by_level(5).party_currency_gp == 320
    assert treasure_by_level(5, party_size=6).party_currency_gp == 320 + 2 * 80
    assert treasure_by_level(5, party_size=3).party_currency_gp == 320 - 80
    assert treasure_by_level(5, party_size=6).party_size == 6
    assert "permanent item" in treasure_by_level(5, party_size=6).party_size_note
    assert treasure_by_level(5).party_size_note is None


@pytest.mark.parametrize("level", [0, 21])
def test_treasure_level_outside_the_table_is_refused(level):
    with pytest.raises(GMInputError, match="1 to 20"):
        treasure_by_level(level)


def test_treasure_party_size_is_checked():
    with pytest.raises(GMInputError, match="party_size"):
        treasure_by_level(1, party_size=0)


def test_earn_income_level_0_and_1():
    zero = earn_income(0)
    assert zero.failure.cp == 1 and zero.failure.text == "1 cp"
    assert zero.success.trained.text == "5 cp"
    one = earn_income(1)
    assert one.failure.text == "2 cp"
    assert one.success.trained.cp == 20 and one.success.legendary.text == "2 sp"


def test_earn_income_mixed_coins():
    six = earn_income(6)
    assert six.success.trained.text == "1 gp, 5 sp"
    assert six.success.trained.cp == 150
    assert six.success.expert.cp == 200


def test_earn_income_level_20():
    row = earn_income(20)
    assert row.failure.text == "8 gp"
    assert [
        row.success.trained.text,
        row.success.expert.text,
        row.success.master.text,
        row.success.legendary.text,
    ] == ["40 gp", "75 gp", "150 gp", "200 gp"]
    # The table's own last row: there is no level 21 to read a critical success from.
    assert [
        row.critical_success.trained.text,
        row.critical_success.expert.text,
        row.critical_success.master.text,
        row.critical_success.legendary.text,
    ] == ["50 gp", "90 gp", "175 gp", "300 gp"]


def test_a_critical_success_earns_the_next_levels_income():
    for level in range(20):
        assert earn_income(level).critical_success == earn_income(level + 1).success


def test_earn_income_carries_the_dc_of_the_task_level():
    assert earn_income(1).dc == 15
    for level in range(21):
        assert earn_income(level).dc == LEVEL_DCS[level]


def test_income_table_shape():
    assert sorted(INCOME_EARNED) == list(range(21))
    previous = None
    for level in range(21):
        row = INCOME_EARNED[level]
        failure, trained, expert, master, legendary = row
        # A higher rank never earns less, and failing always pays less than succeeding.
        assert 0 < failure < trained <= expert <= master <= legendary
        if previous is not None:
            assert all(now > before for now, before in zip(row, previous, strict=True))
        previous = row
    assert all(
        crit > success
        for crit, success in zip(LEVEL_20_CRITICAL_SUCCESS, INCOME_EARNED[20][1:], strict=True)
    )


@pytest.mark.parametrize("level", [-1, 21])
def test_task_level_outside_the_table_is_refused(level):
    with pytest.raises(GMInputError, match="0 to 20"):
        earn_income(level)


def test_earn_income_cites_player_core():
    assert str(earn_income(3).citations[0]) == "Earn Income (Table 4-2: Income Earned), Player Core"
