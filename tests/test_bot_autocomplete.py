"""What the bot offers while an option is typed: categories, and names from the index."""

import sqlite3

import pytest

from pf_helper.bot.autocomplete import (
    MAX_CHOICES,
    NameIndex,
    category_choices,
    known_category,
)
from pf_helper.models import Category, Entry
from pf_helper.store import db


def _entry(entry_id: str, name: str, category: str, **kw) -> Entry:
    base = dict(traits=(), level=None, source_book=None, text="text", raw_json="{}")
    base.update(kw)
    return Entry(id=entry_id, name=name, category=category, **base)


@pytest.fixture
def index_path(tmp_path):
    path = tmp_path / "pf2e.db"
    conn = db.connect(path)
    db.create_schema(conn)
    entries = [
        _entry("action:grab", "Grab", "action"),
        _entry("trait:grab", "Grab", "trait"),
        _entry("action:grapple", "Grapple", "action"),
        # Three class features of one name, as each class has its own: two can
        # be told apart by level and book, two cannot.
        _entry("class-feature:alertness-1", "Alertness", "class-feature", level=3),
        _entry(
            "class-feature:alertness-2",
            "Alertness",
            "class-feature",
            level=9,
            source_book="Player Core",
        ),
        _entry(
            "class-feature:alertness-3",
            "Alertness",
            "class-feature",
            level=9,
            source_book="Player Core",
        ),
        _entry(
            "equipment:long",
            "Platinum image of a fey noble with a bit of orichalcum and far too many words " * 2,
            "equipment",
        ),
    ]
    entries += [_entry(f"spell:summon-{i:02}", f"Summon Thing {i:02}", "spell") for i in range(40)]
    db.insert_entries(conn, entries)
    conn.close()
    return path


@pytest.fixture
def names(index_path):
    index = NameIndex(index_path)
    yield index
    index.close()


def _pairs(choices) -> list[tuple[str, str]]:
    return [(c.name, c.value) for c in choices]


def test_there_are_more_categories_than_discord_allows_as_fixed_choices():
    # Why `category` is autocompleted and then checked, not declared with
    # `app_commands.choices`. Should this ever fail, fixed choices become possible.
    assert len(Category) > MAX_CHOICES


def test_category_choices_offer_a_full_list_before_anything_is_typed():
    choices = category_choices("")
    assert len(choices) == MAX_CHOICES
    assert [c.value for c in choices[:3]] == ["spell", "feat", "creature"]


def test_every_category_can_be_reached_by_typing_it():
    for category in Category:
        first = category_choices(category.value)[0]
        assert first.name == first.value == category.value
        assert len(first.name) <= 100


def test_category_choices_put_what_starts_with_the_text_first():
    assert [c.value for c in category_choices("feat")] == ["feat", "class-feature"]
    assert [c.value for c in category_choices("Class F")] == ["class-feature"]
    assert category_choices("nonsense") == []


def test_known_category_accepts_how_people_type_it_but_not_a_misspelling():
    assert known_category("spell") == "spell"
    assert known_category(" Class Feature ") == "class-feature"
    assert known_category("animal_companion") == "animal-companion"
    assert known_category("spel") is None
    assert known_category("") is None and known_category(None) is None


def test_choices_tell_same_named_entries_apart_and_submit_the_id(names):
    assert _pairs(names.choices("gra", None)) == [
        ("Grab (action)", "action:grab"),
        ("Grab (trait)", "trait:grab"),
        ("Grapple (action)", "action:grapple"),
    ]


def test_choices_keep_to_the_selected_category(names):
    assert _pairs(names.choices("gra", "trait")) == [("Grab (trait)", "trait:grab")]
    # Nothing typed yet, but a category chosen: its first names.
    assert [c.name for c in names.choices("", "action")] == ["Grab (action)", "Grapple (action)"]


def test_entries_sharing_name_and_category_show_level_and_book_and_are_not_repeated(names):
    # Two of the three read the same even so; offering both would be a coin toss.
    assert _pairs(names.choices("alert", None)) == [
        ("Alertness (class-feature, level 3)", "class-feature:alertness-1"),
        ("Alertness (class-feature, level 9, Player Core)", "class-feature:alertness-2"),
    ]


def test_choices_stay_within_discords_limits(names):
    many = names.choices("summon", None)
    assert len(many) == MAX_CHOICES
    assert many[0].name == "Summon Thing 00 (spell)"
    (long,) = names.choices("platinum", None)
    # The name gives way, not the category that tells namesakes apart.
    assert len(long.name) <= 100 and long.name.endswith("… (equipment)")
    assert long.value == "equipment:long"


def test_a_closed_name_index_fails_rather_than_hangs(index_path):
    index = NameIndex(index_path)
    index.close()
    index.close()  # closing twice is harmless
    with pytest.raises(sqlite3.Error):
        index.choices("gra", None)
    index_path.unlink()  # Windows: nothing may still hold the file


# --- traits and books for /search and /browse (#103) ---


@pytest.fixture
def filter_index(tmp_path):
    path = tmp_path / "pf2e.db"
    conn = db.connect(path)
    db.create_schema(conn)
    core, short = "Pathfinder Player Core", "Player Core"
    entries = [
        # The sources spell traits "fire" and "Fire", and one book two ways.
        _entry("spell:a", "A", "spell", traits=("fire", "concentrate"), source_book=core),
        _entry("spell:b", "B", "spell", traits=("Fire", "manipulate"), source_book=core),
        _entry("spell:c", "C", "spell", traits=("fire",), source_book=short),
        _entry("feat:d", "D", "feat", traits=("fighter", "flourish"), source_book="GM Core"),
        _entry("feat:e", "E", "feat", traits=("firearm",), source_book="Pathfinder Guns & Gears"),
        _entry("rules:f", "F", "rules"),
    ]
    db.insert_entries(conn, entries)
    conn.close()
    return path


@pytest.fixture
def values(filter_index):
    index = NameIndex(filter_index)
    try:
        yield index.filter_values()
    finally:
        index.close()


def test_filter_values_hold_each_trait_and_book_once_most_used_first(values):
    assert values.traits[0] == "fire"
    assert len(values.traits) == 6 and set(values.traits) == {
        "concentrate",
        "fighter",
        "fire",
        "firearm",
        "flourish",
        "manipulate",
    }
    # One book under two spellings is one book, shown the way most entries spell it.
    assert values.books == ("Pathfinder Player Core", "GM Core", "Pathfinder Guns & Gears")


def test_a_trait_or_book_is_known_however_it_is_typed_but_not_misspelt(values):
    assert values.known_trait(" FIRE ") == "fire"
    assert values.known_trait("fir") is None and values.known_trait("") is None
    for typed in ("player core", "Pathfinder Player Core", " PLAYER CORE "):
        assert values.known_book(typed) == "Pathfinder Player Core"
    assert values.known_book("guns & gears") == "Pathfinder Guns & Gears"
    assert values.known_book("Player Cor") is None and values.known_book("pathfinder ") is None


def test_trait_choices_complete_the_trait_being_typed_and_keep_the_ones_before_it(values):
    assert [c.value for c in values.trait_choices("")][0] == "fire"
    assert _pairs(values.trait_choices("FI")) == [
        ("fire", "fire"),
        ("fighter", "fighter"),
        ("firearm", "firearm"),
    ]
    # What is submitted is the whole list, so picking a choice loses nothing typed.
    assert _pairs(values.trait_choices("fire, con")) == [("fire, concentrate", "fire, concentrate")]
    # A trait already in the list is not offered a second time.
    after_comma = [c.value for c in values.trait_choices("Fire,")]
    assert after_comma and "Fire, fire" not in after_comma
    assert all(v.startswith("Fire, ") for v in after_comma)
    assert values.trait_choices("zzz") == []


def test_trait_choices_stay_within_discords_limits():
    from pf_helper.bot.autocomplete import FilterValues

    many = FilterValues([(",".join(f"trait-{i:03}" for i in range(60)), None)])
    assert len(many.trait_choices("")) == MAX_CHOICES
    # A list that has no room left for another trait gets no suggestion it cannot submit.
    full = ", ".join(f"trait-{i:03}" for i in range(9))
    assert len(full) < 100
    assert many.trait_choices(full + ", trait-05") == []
    assert all(len(c.value) <= 100 for c in many.trait_choices("trait-001, trait-002, "))


def test_book_choices_match_either_spelling_and_put_the_biggest_book_first(values):
    assert [c.value for c in values.book_choices("")] == list(values.books)
    assert _pairs(values.book_choices("pl")) == [
        ("Pathfinder Player Core", "Pathfinder Player Core")
    ]
    assert [c.value for c in values.book_choices("Pathfinder G")] == [
        "GM Core",
        "Pathfinder Guns & Gears",
    ]
    assert [c.value for c in values.book_choices("core")] == ["Pathfinder Player Core", "GM Core"]
    assert values.book_choices("bestiary") == []


def test_book_choices_stay_within_discords_limits():
    from pf_helper.bot.autocomplete import FilterValues

    rows = [("", f"Book {i:03}") for i in range(40)] + [("", "Long " * 30)]
    many = FilterValues(rows)
    assert len(many.book_choices("")) == MAX_CHOICES
    # Discord refuses a choice over 100 characters, and with it the whole list.
    assert many.book_choices("long") == []
    assert many.known_book("Long " * 30) is not None


def test_every_choice_offered_is_a_filter_that_finds_something(filter_index, values):
    # What ties this module's idea of "the same book" to the index's.
    from pf_helper.models import Filters
    from pf_helper.retrieval.fts5 import Fts5Retriever

    retriever = Fts5Retriever(filter_index)
    try:
        for choice in values.book_choices(""):
            found = retriever.list_entries(None, 5, filters=Filters(source=choice.value))
            assert found.total > 0, choice.value
        assert retriever.list_entries(None, 5, filters=Filters(source="player core")).total == 3
        for choice in values.trait_choices(""):
            found = retriever.list_entries(None, 5, filters=Filters(traits=(choice.value,)))
            assert found.total > 0, choice.value
    finally:
        retriever.close()


# --- names for /encounter's lists (#37) ---


@pytest.fixture
def creatures(tmp_path):
    path = tmp_path / "pf2e.db"
    conn = db.connect(path)
    db.create_schema(conn)
    entries = [
        _entry("creature:goblin-dog", "Goblin Dog", "creature", level=1),
        _entry("creature:goblin-warrior", "Goblin Warrior", "creature", level=-1),
        # Two of one name: it is offered once, as a name is all a list can hold.
        _entry("creature:guard-1", "Goblin Guard", "creature", level=2),
        _entry("creature:guard-2", "Goblin Guard", "creature", level=5),
        _entry("hazard:goblin-trap", "Goblin Trap", "hazard", level=1),
        _entry("creature:tarrasque", "Tarrasque, The Armageddon Engine", "creature", level=25),
        _entry("creature:long", "Thing " * 20, "creature", level=1),
    ]
    db.insert_entries(conn, entries)
    conn.close()
    index = NameIndex(path)
    yield index
    index.close()


def test_listed_choices_complete_the_first_item_to_a_name_of_the_category(creatures):
    assert _pairs(creatures.listed_choices("gob", "creature")) == [
        ("Goblin Dog", "Goblin Dog"),
        ("Goblin Guard", "Goblin Guard"),
        ("Goblin Warrior", "Goblin Warrior"),
    ]
    assert _pairs(creatures.listed_choices("gob", "hazard")) == [("Goblin Trap", "Goblin Trap")]


def test_listed_choices_complete_the_last_item_and_keep_the_rest_and_its_count(creatures):
    choices = creatures.listed_choices("3,  -1 , 2x goblin w", "creature")
    assert _pairs(choices) == [("3, -1, 2x Goblin Warrior", "3, -1, 2x Goblin Warrior")]
    assert [c.value for c in creatures.listed_choices("2 tarr", "creature")] == [
        "2 Tarrasque, The Armageddon Engine"
    ]


@pytest.mark.parametrize(
    "typed", ["", "3, ", "3", "goblin warrior, -1", "2x 3", "2x ", "goblin, 2x"]
)
def test_listed_choices_offer_nothing_for_a_level_or_before_a_name_is_begun(creatures, typed):
    assert creatures.listed_choices(typed, "creature") == []


def test_listed_choices_leave_out_a_list_too_long_to_submit(creatures):
    assert creatures.listed_choices("thing", "creature") == []
    assert creatures.listed_choices("1, " * 35 + "gob", "creature") == []
