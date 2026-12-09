import pytest

from pf_helper.ingest import statblock
from pf_helper.ingest.action_costs import ACTION_COSTS, ACTIVITIES, casting_time, glyph_cost


# Every form found in the compendium, most common first (10,025 in all).
@pytest.mark.parametrize(
    ("glyph", "cost"),
    [
        ("1", "[Single Action]"),
        ("2", "[Two Actions]"),
        ("3", "[Three Actions]"),
        ("A", "[Single Action]"),
        ("F", "[Free Action]"),
        ("a", "[Single Action]"),
        ("R", "[Reaction]"),
        ("r", "[Reaction]"),
        ("f", "[Free Action]"),
        ("d", "[Two Actions]"),
        ("A ", "[Single Action]"),
        ("T", "[Three Actions]"),
        ("D", "[Two Actions]"),
        # equipment/unifying-emblem-sklar-quah.json
        ("1 – 3", "[Single Action to Three Actions]"),
    ],
)
def test_glyph_is_written_as_the_cost_it_draws(glyph, cost):
    assert glyph_cost(glyph) == cost


def test_variable_costs_foundry_can_write_are_read_too():
    # Foundry's own table of glyphs has these; no document uses them yet.
    assert glyph_cost("1/2") == "[Single Action or Two Actions]"
    assert glyph_cost("2/3") == "[Two Actions or Three Actions]"
    assert glyph_cost("1 - 3") == "[Single Action to Three Actions]"


@pytest.mark.parametrize("text", ["", " ", "4", "x", "12", "1 –", "– 3", "1 – x", "Acrobatics"])
def test_text_that_is_not_a_cost_is_not_read_as_one(text):
    assert glyph_cost(text) is None


def test_statblock_and_glyphs_share_one_way_of_writing_a_cost():
    assert statblock.ACTION_COSTS is ACTION_COSTS
    assert statblock.ACTIVITIES is ACTIVITIES
    assert glyph_cost("2") == ACTION_COSTS[2]
    assert glyph_cost("r") == ACTIVITIES["reaction"]
    assert glyph_cost("f") == ACTIVITIES["free"]


# Every form of a spell's casting time in the compendium that is a cost, and
# the kinds that are a length of time (#102).
@pytest.mark.parametrize(
    ("time", "written"),
    [
        ("2", "[Two Actions]"),
        ("1", "[Single Action]"),
        ("3", "[Three Actions]"),
        ("reaction", "[Reaction]"),
        ("Reaction", "[Reaction]"),
        ("free", "[Free Action]"),
        ("1 to 3", "[Single Action to Three Actions]"),
        ("1 or 2", "[Single Action or Two Actions]"),
        ("2 to 2 rounds", "[Two Actions] to 2 rounds"),
        ("1 minute", "1 minute"),
        ("10 minutes", "10 minutes"),
        ("1 day", "1 day"),
    ],
)
def test_casting_time_is_written_as_a_cost_when_it_is_one(time, written):
    assert casting_time(time) == written
