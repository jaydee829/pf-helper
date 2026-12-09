"""What `/encounter` makes of its comma-separated lists of levels and names."""

import pytest

from pf_helper.bot.encounter_input import (
    EncounterInputError,
    Listed,
    Participant,
    needs_index,
    parse_listed,
    resolve_listed,
)
from pf_helper.models import EntryDetail, EntryRef, SearchHit


def _levels(text: str) -> list[tuple[int, int | None]]:
    return [(item.count, item.level) for item in parse_listed(text, "creatures")]


def test_levels_are_read_one_per_item_and_need_no_index():
    items = parse_listed("3, -1, +2 ,5,", "creatures")
    assert [(i.count, i.level, i.name) for i in items] == [
        (1, 3, None),
        (1, -1, None),
        (1, 2, None),
        (1, 5, None),
    ]
    assert not needs_index(items)


@pytest.mark.parametrize("blank", [None, "", "  ", " , ,"])
def test_a_list_left_out_or_blank_is_empty(blank):
    assert parse_listed(blank, "creatures") == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2x 3", [(2, 3)]),
        ("2x3", [(2, 3)]),
        ("2 x 3", [(2, 3)]),
        ("2×-1", [(2, -1)]),
        # The x goes with the number it touches.
        ("3 x2", [(2, 3)]),
        ("-1x4", [(4, -1)]),
        ("-1 x 4", [(4, -1)]),
        ("4X 1, 5", [(4, 1), (1, 5)]),
    ],
)
def test_a_level_can_carry_a_count(text, expected):
    assert _levels(text) == expected


@pytest.mark.parametrize(
    ("text", "count", "name"),
    [
        ("goblin warrior", 1, "goblin warrior"),
        ("2x goblin warrior", 2, "goblin warrior"),
        ("2 x Goblin Warrior", 2, "Goblin Warrior"),
        ("2 goblin warrior", 2, "goblin warrior"),
        ("goblin warrior x2", 2, "goblin warrior"),
        ("goblin warrior x 2", 2, "goblin warrior"),
        # Neither is a count: the x or the number is part of the name.
        ("Onyx 2", 1, "Onyx 2"),
        ("287's Ghost", 1, "287's Ghost"),
    ],
)
def test_a_name_can_carry_a_count(text, count, name):
    (item,) = parse_listed(text, "creatures")
    assert (item.count, item.level, item.name) == (count, None, name)
    assert needs_index([item])


def test_a_count_no_encounter_could_have_is_refused_with_the_item_named():
    with pytest.raises(EncounterInputError) as caught:
        parse_listed("3, 0x goblin warrior, 500x 2", "hazards")
    first, second = caught.value.problems
    assert "`0x goblin warrior`" in first and "`hazards`" in first and "1 to 100" in first
    assert "`500x 2`" in second


def test_more_than_the_most_participants_in_all_is_refused_before_anything_is_listed():
    with pytest.raises(EncounterInputError) as caught:
        parse_listed("60x 1, 60x 2", "creatures")
    assert "at most 100" in caught.value.problems[0]


# --- names ---

GOBLIN = EntryDetail(
    id="creature:goblin-warrior",
    name="Goblin Warrior",
    category="creature",
    level=-1,
    text="t",
    source_book="Pathfinder Monster Core",
)
TARRASQUE = EntryDetail(
    id="creature:tarrasque",
    name="Tarrasque, The Armageddon Engine",
    category="creature",
    level=25,
    text="t",
)
GUARD = EntryDetail(
    id="creature:guard-1",
    name="Aspis Guard",
    category="creature",
    level=2,
    text="t",
    source_book="Snakes in the Grass",
    other_matches=[
        EntryRef(
            id="creature:guard-2",
            name="Aspis Guard",
            category="creature",
            level=5,
            source_book="The Slithering",
        )
    ],
    other_match_count=1,
)
TWINS = GUARD.model_copy(
    update={
        "name": "Barghest",
        "level": 4,
        "other_matches": [
            EntryRef(id="creature:b2", name="Barghest", category="creature", level=4)
        ],
    }
)
LEVELLESS = EntryDetail(id="hazard:odd", name="Odd Thing", category="hazard", text="t")


class Index:
    """Stands in for the retriever: exact names, case-insensitive, as the real one."""

    def __init__(self, *details: EntryDetail, close: tuple[str, ...] = ()):
        self._details = {d.name.lower(): d for d in details}
        self._close = close
        self.gets: list[tuple[str, str | None]] = []
        self.searches: list[tuple[str, str | None]] = []

    def get(self, name, category):
        self.gets.append((name, category))
        return self._details.get(name.lower())

    def search(self, query, category, limit):
        self.searches.append((query, category))
        return [
            SearchHit(id=f"creature:{n}", name=n, category="creature", excerpt="e")
            for n in self._close
        ]


def _resolve(text: str, index: Index | None, option="creatures", category="creature"):
    return resolve_listed(parse_listed(text, option), option, category, index)


def test_levels_resolve_without_touching_any_index():
    assert _resolve("2x 3, -1", None) == [
        Participant(3, None),
        Participant(3, None),
        Participant(-1, None),
    ]


def test_a_name_resolves_to_the_level_of_the_creature_as_the_index_spells_it():
    index = Index(GOBLIN)
    assert _resolve("2x goblin WARRIOR, 3", index) == [
        Participant(-1, "Goblin Warrior"),
        Participant(-1, "Goblin Warrior"),
        Participant(3, None),
    ]
    assert all(category == "creature" for _, category in index.gets)


def test_a_name_is_looked_up_once_however_often_it_is_listed():
    index = Index(GOBLIN)
    _resolve("goblin warrior, Goblin Warrior x3", index)
    assert len([name for name, _ in index.gets if name.lower() == "goblin warrior"]) == 1


def test_a_name_with_a_comma_in_it_is_still_one_creature():
    index = Index(GOBLIN, TARRASQUE)
    resolved = _resolve("goblin warrior, 2x tarrasque, the armageddon engine, 4", index)
    assert resolved == [
        Participant(-1, "Goblin Warrior"),
        Participant(25, TARRASQUE.name),
        Participant(25, TARRASQUE.name),
        Participant(4, None),
    ]


def test_a_name_that_matches_nothing_is_refused_with_what_to_type_instead():
    index = Index(GOBLIN, close=("Goblin Warrior", "Zombie Shambler"))
    with pytest.raises(EncounterInputError) as caught:
        _resolve("3, 2x goblin warior", index)
    (problem,) = caught.value.problems
    assert "`goblin warior`" in problem and "`creatures`" in problem
    assert "Did you mean `Goblin Warrior`?" in problem
    assert "level" in problem
    assert index.searches == [("goblin warior", "creature")]


def test_a_name_that_matches_nothing_close_says_how_to_find_it():
    with pytest.raises(EncounterInputError) as caught:
        _resolve("xyzzy", Index(GOBLIN))
    (problem,) = caught.value.problems
    assert "Did you mean" not in problem and "/search" in problem and "level" in problem


def test_a_name_that_several_creatures_share_is_refused_and_never_guessed():
    with pytest.raises(EncounterInputError) as caught:
        _resolve("aspis guard", Index(GUARD))
    (problem,) = caught.value.problems
    assert "`aspis guard`" in problem and "2 creatures" in problem
    assert "level 2, Snakes in the Grass" in problem and "level 5, The Slithering" in problem
    assert "`2`" in problem and "`5`" in problem


def test_namesakes_of_one_level_are_refused_too_with_the_level_to_type():
    with pytest.raises(EncounterInputError) as caught:
        _resolve("barghest", Index(TWINS))
    (problem,) = caught.value.problems
    assert "2 creatures" in problem and "`4`" in problem


def test_an_entry_without_a_level_is_refused():
    with pytest.raises(EncounterInputError) as caught:
        _resolve("odd thing", Index(LEVELLESS), option="hazards", category="hazard")
    (problem,) = caught.value.problems
    assert "`odd thing`" in problem and "`hazards`" in problem and "no level" in problem


def test_every_bad_name_is_reported_at_once_and_each_only_once():
    with pytest.raises(EncounterInputError) as caught:
        _resolve("nobody, aspis guard, nobody x2, goblin warrior", Index(GOBLIN, GUARD))
    assert len(caught.value.problems) == 2


def test_what_was_typed_is_quoted_back_short_and_without_breaking_the_code_span():
    with pytest.raises(EncounterInputError) as caught:
        _resolve("`" + "z" * 300, Index())
    (problem,) = caught.value.problems
    assert "`'zzz" in problem and len(problem) < 400


def test_listed_keeps_what_was_typed_for_the_message():
    assert parse_listed(" 2x  Goblin ", "creatures") == [
        Listed(text="2x  Goblin", count=2, level=None, name="Goblin")
    ]
