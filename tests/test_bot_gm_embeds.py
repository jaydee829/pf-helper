"""The embeds of /roll, /dc and /encounter: what they show and that they fit Discord."""

import random

import pytest

from pf_helper import gm
from pf_helper.attribution import FOOTER_ATTRIBUTION, NOTICE_URL
from pf_helper.bot.embeds import dc_embed, encounter_embed, roll_embed
from pf_helper.gm.dcs import DC_ADJUSTMENTS, RARITY_DIFFICULTY


class Dice(random.Random):
    """Rolls the numbers it was given, in order."""

    def __init__(self, *rolls: int):
        super().__init__()
        self._rolls = list(rolls)

    def randint(self, a: int, b: int) -> int:
        return self._rolls.pop(0)


def _fits(embed) -> bool:
    return len(embed) <= 6000 and len(embed.description) <= 4096 and len(embed.title) <= 256


# --- /roll ---


def test_roll_embed_shows_every_die_the_modifier_and_the_total():
    embed = roll_embed(gm.roll("2d6+3", rng=Dice(4, 5)))
    assert embed.title == "2d6 + 3 = 12"
    assert "**2d6**: 4, 5 = **9**" in embed.description
    assert "Modifier: +3" in embed.description
    assert "**Total: 12**" in embed.description
    # A plain roll states no rule, so there is nothing to cite or attribute.
    assert embed.footer.text is None and NOTICE_URL not in embed.description


def test_roll_embed_marks_the_dice_that_were_dropped_in_the_order_rolled():
    embed = roll_embed(gm.roll("4d6kh3", rng=Dice(5, 1, 5, 2)))
    assert "**4d6kh3**: 5, ~~1~~, 5, 2 = **12** (dropped: 1)" in embed.description
    assert "Modifier" not in embed.description


def test_roll_embed_keeps_the_earlier_of_two_equal_dice_as_the_roll_did():
    embed = roll_embed(gm.roll("3d6kl1", rng=Dice(2, 2, 6)))
    assert "2, ~~2~~, ~~6~~ = **2** (dropped: 2, 6)" in embed.description


def test_roll_embed_shows_a_subtracted_term_and_a_negative_modifier():
    embed = roll_embed(gm.roll("1d20 - 1d4 - 2", rng=Dice(10, 3)))
    assert embed.title == "1d20 - 1d4 - 2 = 5"
    assert "**- 1d4**: 3 = **-3**" in embed.description
    assert "Modifier: -2" in embed.description


@pytest.mark.parametrize(
    ("fortune", "kept", "rule"), [("fortune", 17, "Fortune trait"), ("misfortune", 4, "Misfortune")]
)
def test_roll_embed_with_fortune_shows_both_d20s_and_cites_the_trait(fortune, kept, rule):
    embed = roll_embed(gm.roll("d20+7", fortune=fortune, rng=Dice(4, 17)))
    assert embed.title == f"1d20 + 7 = {kept + 7}"
    dropped = 4 if kept == 17 else 17
    assert f"~~{dropped}~~" in embed.description and fortune in embed.description
    assert f"[{rule}" in embed.description and "(Player Core)" in embed.description
    assert "2e.aonprd.com" in embed.description and NOTICE_URL in embed.description
    assert embed.footer.text == FOOTER_ATTRIBUTION


def test_roll_embed_of_the_most_dice_allowed_still_fits_and_still_totals():
    result = gm.roll("+".join(["100d999"] * 20), rng=random.Random(1))
    embed = roll_embed(result)
    assert _fits(embed)
    assert f"**Total: {result.total}**" in embed.description
    assert "not listed" in embed.description
    # A term short enough is still listed beside ones that are not.
    mixed = roll_embed(gm.roll("2d6 + 100d1000 + 100d1000", rng=random.Random(1)))
    assert "**2d6**: " in mixed.description and _fits(mixed)


# --- /dc ---


def test_dc_embed_for_a_level_gives_the_dc_and_cites_the_table():
    embed = dc_embed(gm.dc_by_level(5))
    assert embed.title == "DC 20"
    assert "Level 5: **DC 20**" in embed.description
    assert "[Level-Based DCs](https://2e.aonprd.com/Rules.aspx?ID=2629) (GM Core)" in (
        embed.description
    )
    assert NOTICE_URL in embed.description and embed.footer.text == FOOTER_ATTRIBUTION


def test_dc_embed_with_an_adjustment_shows_how_the_dc_was_reached():
    embed = dc_embed(gm.dc_by_level(5, "very hard"), asked="very hard")
    assert embed.title == "DC 25"
    assert "Level 5, very hard (+5): **DC 25** (base DC 20)" in embed.description
    assert "Adjusting Difficulty" in embed.description


def test_dc_embed_names_the_rarity_asked_for_and_the_difficulty_it_stands_for():
    embed = dc_embed(gm.dc_by_spell_rank(3, "rare"), asked="rare")
    assert "Spell rank 3, rare (very hard, +5): **DC 25** (base DC 20)" in embed.description


def test_dc_embed_without_an_adjustment_lists_them_all_compactly():
    names = [n for n in (*DC_ADJUSTMENTS, *RARITY_DIFFICULTY) if n not in ("normal", "common")]
    embed = dc_embed(gm.dc_by_level(5), adjusted={n: gm.dc_by_level(5, n) for n in names})
    assert (
        "Adjusted: incredibly easy 10 · very easy 15 · easy 18 · hard 22 · very hard 25 · "
        "incredibly hard 30"
    ) in embed.description
    assert "By rarity: uncommon 22 · rare 25 · unique 30" in embed.description
    # The table is a rule of its own, so it is cited when it is shown.
    assert "Adjusting Difficulty" in embed.description
    assert embed.description.count("Level-Based DCs") == 1


def test_dc_embed_for_a_simple_dc():
    embed = dc_embed(gm.simple_dc("Expert"))
    assert embed.title == "DC 20"
    assert "Simple DC, expert: **DC 20**" in embed.description
    assert "[Simple DCs]" in embed.description


# --- /encounter ---


def test_encounter_embed_prices_each_participant_and_names_the_threat():
    evaluation = gm.evaluate_encounter(4, 3, [1, 1, 5], simple_hazard_levels=[3])
    embed = encounter_embed(evaluation.budget, evaluation, ["Giant Rat", "Giant Rat", None, None])
    assert embed.title == "Severe threat: 128 XP"
    description = embed.description
    assert description is not None
    assert "Party: 4 characters of level 3" in description
    assert "- 2 × Giant Rat (creature 1, party level -2): 20 XP each, 40 XP" in description
    assert "- Creature 5 (party level +2): 80 XP" in description
    assert "- Simple hazard 3 (party level +0): 8 XP" in description
    assert "**Budget cost: 128 XP**" in description
    assert "earns" not in description
    assert (
        "Budgets for 4 characters: trivial 40 or less · low 60 · moderate 80 · "
        "**severe 120** · extreme 160"
    ) in description
    for rule in ("XP Budget", "Choosing Creatures", "XP Awards"):
        assert f"[{rule}](https://2e.aonprd.com/" in description
    assert "(GM Core)" in description
    assert NOTICE_URL in description and embed.footer.text == FOOTER_ATTRIBUTION


def test_five_character_encounter_shows_budget_cost_without_an_award() -> None:
    evaluation = gm.evaluate_encounter(5, 3, [1] * 5)
    embed = encounter_embed(evaluation.budget, evaluation)
    assert embed.title == "Moderate threat: 100 XP"
    assert embed.description is not None
    assert "Budget cost: 100 XP" in embed.description
    assert "earn" not in embed.description.lower()
    assert "per character" not in embed.description.lower()


def test_encounter_embed_scales_the_budgets_with_the_party():
    evaluation = gm.evaluate_encounter(6, 1, [1, 1])
    embed = encounter_embed(evaluation.budget, evaluation)
    # 80 XP is a moderate encounter for four, and short of low for six.
    assert embed.title == "Trivial threat: 80 XP"
    assert "Party: 6 characters of level 1" in embed.description
    assert "- 2 × Creature 1 (party level +0): 40 XP each, 80 XP" in embed.description
    assert "**trivial 60 or less** · low 100 · moderate 120" in embed.description


def test_encounter_embed_bolds_the_budget_row_the_threat_was_read_from():
    evaluation = gm.evaluate_encounter(4, 1, [1])
    embed = encounter_embed(evaluation.budget, evaluation)
    assert embed.title == "Trivial threat: 40 XP"
    assert "**trivial 40 or less**" in embed.description


def test_encounter_embed_says_what_has_no_xp_and_gives_no_threat_for_it():
    evaluation = gm.evaluate_encounter(4, 1, [10, 1], complex_hazard_levels=[1])
    embed = encounter_embed(evaluation.budget, evaluation, ["Young Dragon", None, None])
    assert embed.title == "No threat level: 80 XP counted"
    assert "- Young Dragon (creature 10, party level +9): no XP in the rules" in embed.description
    assert "- Complex hazard 1 (party level +0): 40 XP" in embed.description
    for note in evaluation.notes:
        assert note in embed.description
    assert "**" not in embed.description.split("Budgets")[1].split("\n")[0]


def test_encounter_embed_with_no_encounter_is_the_budgets_alone():
    embed = encounter_embed(gm.encounter_budget(5))
    assert embed.title == "Encounter budgets for 5 characters"
    assert embed.description is not None
    assert "trivial 50 or less · low 80 · moderate 100 · severe 150 · extreme 200" in (
        embed.description
    )
    assert "[XP Budget]" in embed.description and "Budget cost" not in embed.description


def test_encounter_embed_of_the_most_participants_fits_and_says_what_it_left_out():
    levels = [level for level in range(-1, 24) for _ in range(4)]
    names = [f"Creature With A Rather Long Name Number {i} " + "x" * 80 for i in range(100)]
    evaluation = gm.evaluate_encounter(4, 10, levels)
    embed = encounter_embed(evaluation.budget, evaluation, names)
    assert _fits(embed)
    assert embed.description is not None
    assert "more not listed" in embed.description
    assert f"**Budget cost: {evaluation.total_xp} XP**" in embed.description
    assert "Budgets for 4 characters" in embed.description and NOTICE_URL in embed.description
