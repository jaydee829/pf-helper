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
