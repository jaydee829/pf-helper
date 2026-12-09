"""Structured filters, paging and listing: `search_page` and `list_entries`."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pf_helper.models import LICENSE_ORC, Entry, Filters
from pf_helper.retrieval.base import MAX_LIMIT
from pf_helper.retrieval.fts5 import Fts5Retriever
from pf_helper.store import db
from tests.test_search_ranking import _old_index

# The two spellings the sources give one book: Foundry's and AON's.
_CORE = "Pathfinder Player Core"
_CORE_AON = "Player Core"
_CORE_2 = "Pathfinder Player Core 2"


def _e(
    entry_id: str,
    name: str,
    level: int | None,
    traits: tuple[str, ...],
    book: str | None = _CORE,
    text: str = "",
) -> Entry:
    return Entry(
        id=entry_id,
        name=name,
        category=entry_id.split(":")[0],
        traits=traits,
        level=level,
        source_book=book,
        text=text or f"{name} deals fire damage to creatures in the area.",
        raw_json="{}",
        license=LICENSE_ORC,
    )


_ENTRIES: tuple[Entry, ...] = (
    _e("spell:breathe-fire", "Breathe Fire", 1, ("concentrate", "fire", "manipulate")),
    _e("spell:fireball", "Fireball", 3, ("concentrate", "fire", "manipulate")),
    _e("spell:wall-of-fire", "Wall of Fire", 4, ("concentrate", "fire", "manipulate")),
    _e("spell:fire-shield", "Fire Shield", 4, ("cold", "fire"), _CORE_2),
    # As AON writes it: a capitalised trait and the book without "Pathfinder".
    _e("spell:divine-immolation", "Divine Immolation", 5, ("Fire", "Spirit"), _CORE_AON),
    _e("spell:falling-stars", "Falling Stars", 9, ("fire", "manipulate")),
    _e("spell:frostbite", "Frostbite", 1, ("cold",), text="Frostbite chills, as fire does not."),
    _e("equipment:flintlock", "Flintlock Pistol", 1, ("firearm",), text="Fire a lead ball."),
    _e("equipment:fire-poi", "Fire Poi", 0, ("fire", "uncommon"), None),
    _e("feat:rock-runner", "Rock Runner", 1, ("dwarf",), text="You know stone, not fire."),
    _e("feat:fire-lung", "Fire Lung", 1, ("dwarf", "fire"), _CORE_2),
    _e("feat:molten-wit", "Molten Wit", 5, ("dwarf", "fire")),
    _e("condition:frightened", "Frightened", None, (), text="You are gripped by fear, not fire."),
    _e("condition:prone", "Prone", None, (), text="You are lying on the ground."),
    _e("condition:dying", "Dying", None, (), text="You are bleeding out."),
)


def _index(path: Path) -> Path:
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        db.insert_entries(conn, _ENTRIES)
    finally:
        conn.close()
    return path


@pytest.fixture(scope="module")
def index_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _index(tmp_path_factory.mktemp("filters") / "pf2e.db")


@pytest.fixture
def retriever(index_path: Path) -> Iterator[Fts5Retriever]:
    r = Fts5Retriever(index_path)
    yield r
    r.close()


def _found(r: Fts5Retriever, query: str, category: str | None = None, **filters: object) -> set:
    return {h.name for h in r.search_page(query, category, 50, filters=Filters(**filters)).result}


def _listed(r: Fts5Retriever, category: str | None = None, **filters: object) -> list[str]:
    return [e.name for e in r.list_entries(category, 50, filters=Filters(**filters)).result]


def test_level_range_keeps_only_entries_inside_it(retriever):
    assert _found(retriever, "fire", "spell", min_level=3, max_level=5) == {
        "Fireball",
        "Wall of Fire",
        "Fire Shield",
        "Divine Immolation",
    }
    assert _found(retriever, "fire", min_level=9) == {"Falling Stars"}
    assert _found(retriever, "fire", max_level=0) == {"Fire Poi"}


def test_level_bound_leaves_out_entries_that_have_no_level(retriever):
    assert "Frightened" in _found(retriever, "fire")
    assert "Frightened" not in _found(retriever, "fire", min_level=-5)
    assert "Frightened" not in _found(retriever, "fire", max_level=30)


def test_traits_must_all_be_there(retriever):
    assert _found(retriever, "fire", traits=("fire", "dwarf")) == {"Fire Lung", "Molten Wit"}
    assert _found(retriever, "fire", traits=("cold", "fire")) == {"Fire Shield"}
    assert _found(retriever, "fire", traits=("fire", "no-such-trait")) == set()


def test_trait_is_matched_whole_and_whatever_its_case(retriever):
    with_fire = _found(retriever, "fire", traits=("FIRE",))
    # "firearm" is another trait, not the fire trait with more letters.
    assert "Flintlock Pistol" not in with_fire
    # AON capitalises the trait; it is the same trait.
    assert "Divine Immolation" in with_fire
    assert _found(retriever, "fire", traits=(" Spirit ",)) == {"Divine Immolation"}


def test_source_matches_either_spelling_of_the_book_and_only_that_book(retriever):
    core = _found(retriever, "fire", "spell", source="Player Core")
    assert {"Fireball", "Divine Immolation"} <= core
    assert "Fire Shield" not in core  # Player Core 2
    assert _found(retriever, "fire", "spell", source="pathfinder player core") == core
    assert _found(retriever, "fire", source="Player Core 2") == {"Fire Shield", "Fire Lung"}


def test_filters_apply_to_an_entry_the_query_names(retriever):
    # A name match is found by its own query; it must not slip past the filters.
    assert "Fireball" in _found(retriever, "fireball")
    assert _found(retriever, "fireball", max_level=1) == set()
    assert _found(retriever, "how does fireball work", traits=("dwarf",)) == set()
    assert _found(retriever, "fire", "feat", traits=("fire",), max_level=1) == {"Fire Lung"}


def test_empty_filters_change_nothing(retriever):
    plain = [h.id for h in retriever.search("fire", None, 50)]
    assert plain
    blank = Filters(traits=("", "  "), source="  ")
    for filters in (Filters(), blank):
        assert [
            h.id for h in retriever.search_page("fire", None, 50, filters=filters).result
        ] == plain


def test_hits_carry_traits_and_book(retriever):
    (hit,) = retriever.search_page("fireball", None, 5, filters=Filters(max_level=3)).result
    assert hit.traits == ["concentrate", "fire", "manipulate"]
    assert hit.source_book == _CORE
    # The older call returns the same kind of hit.
    assert retriever.search("fireball", None, 1)[0].traits == hit.traits


def test_pages_follow_one_another_without_gap_or_repeat(retriever):
    everything = retriever.search_page("fire", None, 50)
    ids = [h.id for h in everything.result]
    assert everything.total == len(ids) > 6
    paged: list[str] = []
    for offset in range(0, len(ids) + 4, 4):
        page = retriever.search_page("fire", None, 4, offset=offset)
        assert (page.total, page.offset) == (everything.total, offset)
        paged += [h.id for h in page.result]
    assert paged == ids


def test_total_counts_what_matches_not_what_is_returned(retriever):
    page = retriever.search_page("fire", "spell", 2, filters=Filters(min_level=3, max_level=5))
    assert len(page.result) == 2
    assert page.total == 4
    assert retriever.search_page("no-such-word", None, 5).total == 0
    # A query that is a name is found by its name, then by its words.
    assert retriever.search_page("wall of fire", None, 1).total == len(
        retriever.search_page("wall of fire", None, 50).result
    )


def test_limit_and_offset_out_of_range_are_brought_into_it(retriever):
    assert len(retriever.search_page("fire", None, 0).result) == 1
    assert len(retriever.search_page("fire", None, 10_000).result) <= MAX_LIMIT
    assert retriever.search_page("fire", None, 3, offset=-7).offset == 0
    beyond = retriever.search_page("fire", None, 3, offset=10_000)
    assert beyond.result == [] and beyond.total > 0


def test_listing_a_category_gives_every_entry_in_it(retriever):
    page = retriever.list_entries("condition", 50)
    assert [e.name for e in page.result] == ["Dying", "Frightened", "Prone"]
    assert (page.total, page.offset) == (3, 0)
    first = page.result[0]
    assert (first.id, first.category, first.level, first.traits) == (
        "condition:dying",
        "condition",
        None,
        [],
    )


def test_listing_is_ordered_by_level_then_name(retriever):
    assert _listed(retriever, "spell") == [
        "Breathe Fire",
        "Frostbite",
        "Fireball",
        "Fire Shield",
        "Wall of Fire",
        "Divine Immolation",
        "Falling Stars",
    ]


def test_listing_takes_the_filters_a_search_takes(retriever):
    assert _listed(retriever, "spell", min_level=3, max_level=5, traits=("fire",)) == [
        "Fireball",
        "Fire Shield",
        "Wall of Fire",
        "Divine Immolation",
    ]
    assert _listed(retriever, "feat", traits=("dwarf", "fire")) == ["Fire Lung", "Molten Wit"]
    assert _listed(retriever, traits=("Fire",), source="player core 2") == [
        "Fire Lung",
        "Fire Shield",
    ]
    assert _listed(retriever, traits=("firearm",)) == ["Flintlock Pistol"]
    assert _listed(retriever, "condition", min_level=0) == []


def test_listing_pages_and_counts(retriever):
    names = _listed(retriever, traits=("fire",))
    assert len(names) == 9
    paged: list[str] = []
    for offset in range(0, 12, 4):
        page = retriever.list_entries(None, 4, offset=offset, filters=Filters(traits=("fire",)))
        assert (page.total, page.offset) == (9, offset)
        paged += [e.name for e in page.result]
    assert paged == names
    assert len(retriever.list_entries("spell", 10_000).result) == 7
    assert len(retriever.list_entries("spell", 0).result) == 1


def test_listed_entry_can_be_fetched_by_its_id(retriever):
    (entry,) = retriever.list_entries("spell", 5, filters=Filters(traits=("spirit",))).result
    assert entry.source_book == _CORE_AON and entry.traits == ["Fire", "Spirit"]
    assert retriever.get_by_id(entry.id).name == "Divine Immolation"


def test_index_built_by_an_earlier_release_takes_filters_and_lists(tmp_path):
    # No licence or former-name columns and none of the indexes added since.
    r = Fts5Retriever(_old_index(tmp_path / "old.db"))
    try:
        page = r.search_page("frightened", "feat", 5, filters=Filters(max_level=20))
        assert page.result == [] and page.total == 0  # the old rows have no level
        assert r.search_page("frightened", "feat", 5).total == 2
        listed = r.list_entries("feat", 5)
        assert [e.name for e in listed.result] == ["Mask of Fear", "Shatter Defenses"]
        assert listed.result[0].license is None
        assert listed.result[0].prerequisites is None
    finally:
        r.close()


def test_filtered_search_applies_its_conditions_once_and_apart_from_the_text_match(index_path):
    # Put in the statements that match text, a condition made SQLite start from the
    # entries it allows and look each one up in the search table: 150 to 250 ms a
    # statement on the live index, and a search makes half a dozen.
    conn = db.open_index(index_path)
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        filters = Filters(min_level=3, max_level=5, traits=("fire",), source="Player Core")
        rows, total = db.fts_search_page(conn, "how does fire work", "spell", 5, filters=filters)
    finally:
        conn.set_trace_callback(None)
        conn.close()
    assert [row["name"] for row in rows] == ["Wall of Fire", "Fireball", "Divine Immolation"]
    assert total == 3
    conditions = (
        "e.category = ",
        "e.level >= ",
        "e.level <= ",
        "lower(e.traits)",
        "lower(e.source",
    )
    conditioned = [s for s in statements if any(c in s for c in conditions)]
    assert len(conditioned) == 1 and "entries_fts" not in conditioned[0], conditioned
    assert all(c in conditioned[0] for c in conditions)


def _plans(conn: sqlite3.Connection, run: object) -> list[str]:
    """The query plan of every SELECT on ``entries`` that ``run`` makes."""
    plans: list[str] = []

    def explain(sql: str) -> None:
        if sql.startswith("SELECT") and "FROM entries e WHERE" in sql:
            marks = sql.count("?")
            plans.extend(
                row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, ["x"] * marks)
            )

    conn.set_trace_callback(explain)
    try:
        run()
    finally:
        conn.set_trace_callback(None)
    return plans


@pytest.mark.parametrize(
    ("category", "filters"),
    [
        ("feat", Filters()),
        ("spell", Filters(min_level=3, max_level=5, traits=("fire",))),
        (None, Filters(traits=("fire",))),
        (None, Filters(source="Player Core")),
        (None, Filters(min_level=20)),
    ],
)
def test_listing_does_not_read_the_entries_themselves_to_filter_them(index_path, category, filters):
    # A row of the live index is several KB of text and source JSON. Filtering by
    # reading rows took a third of a second there; from the index alone, 1 to 60 ms.
    conn = db.open_index(index_path)
    try:
        plans = _plans(conn, lambda: db.list_entries(conn, category, 50, filters=filters))
        plans += _plans(conn, lambda: db.count_entries(conn, category, filters=filters))
    finally:
        conn.close()
    # Every read of the table, but for the one that loads the page found by its rowids.
    reads = [p for p in plans if p.startswith(("SCAN", "SEARCH")) and "rowid=" not in p]
    assert len(reads) == 2 and all("COVERING INDEX" in plan for plan in reads), plans


def _feats_index(path: Path, count: int = 30) -> Path:
    """Champion feats, every other one with a prerequisite in its header."""
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                Entry(
                    id=f"feat:feat-{i:02}",
                    name=f"Feat {i:02}",
                    category="feat",
                    traits=("champion",),
                    level=2,
                    source_book=_CORE_2,
                    text="Feat text. " * 400,
                    raw_json="{}",
                    stats=(("Level", "2"), ("Activity", "passive"))
                    + (
                        (("Prerequisites", f"Feat {i - 1:02}; trained in Religion"),)
                        if i % 2
                        else ()
                    ),
                )
                for i in range(count)
            ],
        )
    finally:
        conn.close()
    return path


def test_listed_rows_carry_their_prerequisites(tmp_path):
    r = Fts5Retriever(_feats_index(tmp_path / "feats.db"))
    try:
        page = r.list_entries("feat", 4, offset=2, filters=Filters(traits=("champion",)))
    finally:
        r.close()
    assert page.total == 30
    assert [(e.name, e.prerequisites) for e in page.result] == [
        ("Feat 02", None),
        ("Feat 03", "Feat 02; trained in Religion"),
        ("Feat 04", None),
        ("Feat 05", "Feat 04; trained in Religion"),
    ]


def test_prerequisites_are_read_for_the_rows_of_the_page_and_no_others(tmp_path):
    # The headers are in the rows, beside several KB of text each. The thirty
    # feats that match are found and counted from the index; only the page's
    # four rows are read for what they hold.
    conn = db.open_index(_feats_index(tmp_path / "feats.db"))
    filters = Filters(traits=("champion",), max_level=6)
    statements: list[str] = []
    try:
        conn.set_trace_callback(statements.append)
        rows = db.list_entries(conn, "feat", 4, filters=filters)
        conn.set_trace_callback(None)
        plans = _plans(conn, lambda: db.list_entries(conn, "feat", 4, filters=filters))
        plans += _plans(conn, lambda: db.count_entries(conn, "feat", filters=filters))
    finally:
        conn.set_trace_callback(None)
        conn.close()
    assert [db.row_prerequisites(row) for row in rows] == [
        None,
        "Feat 00; trained in Religion",
        None,
        "Feat 02; trained in Religion",
    ]
    of_rows = [s for s in statements if "stats_json" in s]
    # The callback is handed the statement with its values filled in.
    assert len(of_rows) == 1 and of_rows[0].endswith("WHERE e.rowid IN (1, 2, 3, 4)"), statements
    reads = [p for p in plans if p.startswith(("SCAN", "SEARCH"))]
    assert len(reads) == 3, plans
    assert sum("COVERING INDEX idx_entries_browse" in p for p in reads) == 2, plans
    assert sum("USING INTEGER PRIMARY KEY (rowid=?)" in p for p in reads) == 1, plans


def test_index_built_by_the_previous_release_lists_without_prerequisites(tmp_path):
    # Its headers were written before feats stated their prerequisites: the
    # rows list as before and the field is empty, whatever else a header holds.
    path = tmp_path / "previous.db"
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                Entry(
                    id="feat:aura-of-courage",
                    name="Aura of Courage",
                    category="feat",
                    traits=("champion",),
                    level=4,
                    source_book=_CORE_2,
                    text="Whenever you become frightened, reduce the value by 1.",
                    raw_json="{}",
                    stats=(("Level", "4"), ("Activity", "passive")),
                ),
                Entry(
                    id="spell:fireball",
                    name="Fireball",
                    category="spell",
                    traits=("concentrate", "fire", "manipulate"),
                    level=3,
                    source_book=_CORE,
                    text="A roaring blast of fire.",
                    raw_json="{}",
                    stats=(("Rank", "3"), ("Traditions", "arcane, primal")),
                ),
            ],
        )
        conn.execute("UPDATE entries SET stats_json = 'not json' WHERE id = 'spell:fireball'")
        conn.commit()
    finally:
        conn.close()
    r = Fts5Retriever(path)
    try:
        listed = r.list_entries(None, 5, filters=Filters(max_level=20)).result
        # Its spells have no tradition among their traits either; that takes a rebuild.
        assert r.list_entries("spell", 5, filters=Filters(traits=("primal",))).total == 0
    finally:
        r.close()
    assert [(e.name, e.prerequisites) for e in listed] == [
        ("Fireball", None),
        ("Aura of Courage", None),
    ]
