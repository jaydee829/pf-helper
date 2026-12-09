"""The MCP tools' filters, paging and listing, as a client sees them."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from pf_helper import server as srv
from pf_helper.config import Config
from pf_helper.models import Category, Entry
from pf_helper.store import db


def _entry(
    entry_id: str, name: str, level: int | None, traits: tuple[str, ...], book: str
) -> Entry:
    category = entry_id.split(":")[0]
    return Entry(
        id=entry_id,
        name=name,
        category=category,
        traits=traits,
        level=level,
        source_book=book,
        text="You are in trouble." if category == "condition" else f"{name} deals fire damage.",
        raw_json="{}",
        license="ORC",
        source_url=f"https://x/{entry_id}",
    )


_ENTRIES = [
    _entry("spell:breathe-fire", "Breathe Fire", 1, ("fire",), "Pathfinder Player Core"),
    _entry("spell:fireball", "Fireball", 3, ("concentrate", "fire"), "Pathfinder Player Core"),
    _entry("spell:fire-shield", "Fire Shield", 4, ("cold", "fire"), "Pathfinder Player Core 2"),
    _entry("spell:falling-stars", "Falling Stars", 9, ("fire",), "Player Core"),
    _entry("feat:fire-lung", "Fire Lung", 1, ("dwarf", "fire"), "Pathfinder Player Core 2"),
    _entry("condition:prone", "Prone", None, (), "Player Core"),
    _entry("condition:dying", "Dying", None, (), "Player Core"),
]


@pytest.fixture
def index(tmp_path):
    cfg = Config(data_dir=tmp_path)
    conn = db.connect(cfg.db_path)
    try:
        db.create_schema(conn)
        db.insert_entries(conn, _ENTRIES)
    finally:
        conn.close()
    srv.configure(cfg)
    yield cfg
    # Release the file before pytest removes the folder (Windows keeps it locked).
    srv.configure(Config(data_dir=tmp_path / "none"))


def test_search_without_the_new_arguments_finds_what_it_always_found(index):
    found = srv.search("fire")
    assert [h.id for h in found.result] == [
        h.id for h in srv._get_retriever().search("fire", category=None, limit=10)
    ]
    assert (found.total, found.offset) == (5, 0)


def _names(found) -> set[str]:
    return {hit.name for hit in found.result}


def test_search_takes_level_traits_and_source(index):
    assert _names(srv.search("fire", min_level=3, max_level=5)) == {"Fireball", "Fire Shield"}
    assert _names(srv.search("fire", traits=["fire", "dwarf"])) == {"Fire Lung"}
    assert _names(srv.search("fire", source="Player Core")) == {
        "Breathe Fire",
        "Fireball",
        "Falling Stars",
    }
    both = srv.search("fire", category=Category.SPELL, traits=["Fire"], source="player core 2")
    assert _names(both) == {"Fire Shield"} and both.total == 1


def test_search_pages_with_offset_and_says_how_many_there_are(index):
    first = srv.search("fire", limit=2)
    second = srv.search("fire", limit=2, offset=2)
    last = srv.search("fire", limit=2, offset=4)
    assert [len(p.result) for p in (first, second, last)] == [2, 2, 1]
    assert {p.total for p in (first, second, last)} == {5}
    assert second.offset == 2
    ids = [h.id for p in (first, second, last) for h in p.result]
    assert len(set(ids)) == 5


def test_search_hit_says_what_the_entry_is(index):
    (hit,) = srv.search("fireball", limit=1).result
    assert (hit.level, hit.traits, hit.source_book) == (
        3,
        ["concentrate", "fire"],
        "Pathfinder Player Core",
    )


def test_list_entries_enumerates_a_category(index):
    listed = srv.list_entries(category=Category.CONDITION)
    assert [e.name for e in listed.result] == ["Dying", "Prone"]
    assert listed.total == 2
    assert listed.result[0].source_url == "https://x/condition:dying"
    # No text: a listing is for picking, `get_entry` is for reading.
    assert not hasattr(listed.result[0], "excerpt")


def test_list_entries_takes_the_same_filters_and_pages(index):
    spells = srv.list_entries(category=Category.SPELL, min_level=3, max_level=5, traits=["fire"])
    assert [e.name for e in spells.result] == ["Fireball", "Fire Shield"]
    fire = srv.list_entries(traits=["fire"], limit=2, offset=2)
    assert (fire.total, fire.offset, len(fire.result)) == (5, 2, 2)
    assert [e.name for e in srv.list_entries(source="Player Core 2").result] == [
        "Fire Lung",
        "Fire Shield",
    ]
    assert [e.name for e in srv.list_entries(max_level=1).result] == ["Breathe Fire", "Fire Lung"]


def test_list_entries_with_nothing_to_list_by_is_a_tool_error(index):
    for blank in ({}, {"traits": []}, {"traits": [" "], "source": ""}, {"limit": 5, "offset": 5}):
        with pytest.raises(ToolError, match="category"):
            srv.list_entries(**blank)


def test_list_entries_missing_index_is_a_tool_error(tmp_path):
    srv.configure(Config(data_dir=tmp_path))
    with pytest.raises(ToolError, match="pf-helper setup"):
        srv.list_entries(category=Category.CONDITION)


async def test_tool_schemas_add_only_optional_arguments():
    tools = {t.name: t for t in await srv.mcp.list_tools()}
    assert set(tools) == {
        "search",
        "get_entry",
        "list_entries",
        "dc_by_level",
        "encounter_budget",
        "treasure_by_level",
        "earn_income",
        "roll",
    }
    search = tools["search"].input_schema
    filters = {"category", "min_level", "max_level", "traits", "source", "limit", "offset"}
    assert set(search["properties"]) == {"query"} | filters
    # A client that only ever sent `query`, `category` and `limit` is still valid.
    assert search["required"] == ["query"]
    listing = tools["list_entries"].input_schema
    assert set(listing["properties"]) == filters
    assert listing.get("required", []) == []
    for tool in (tools["search"], tools["list_entries"]):
        # The cap is not something a model can find out by asking for more.
        assert "at most 50" in tool.description
        assert "`offset`" in tool.description and "`total`" in tool.description
    assert "`list_entries`" in tools["search"].description


async def test_old_style_search_call_over_the_sdk_keeps_its_result_list(index):
    called = await srv.mcp.call_tool("search", {"query": "fire", "category": "spell", "limit": 2})
    structured = called.structured_content
    # Where a client found the hits when the tool returned a bare list.
    assert [hit["name"] for hit in structured["result"]] == [
        h.name for h in srv._get_retriever().search("fire", category="spell", limit=2)
    ]
    assert (structured["total"], structured["offset"]) == (4, 0)


async def test_search_for_a_misspelt_word_says_what_it_searched_for_instead(index):
    called = await srv.mcp.call_tool("search", {"query": "firebal"})
    structured = called.structured_content
    assert [hit["name"] for hit in structured["result"]] == ["Fireball"]
    assert (structured["total"], structured["corrected_query"]) == (1, "fireball")
    spelt = await srv.mcp.call_tool("search", {"query": "fireball"})
    # The key is always there, so a client can test it without asking whether it exists.
    assert spelt.structured_content["corrected_query"] is None
    assert [hit["name"] for hit in spelt.structured_content["result"]] == ["Fireball"]
    tools = {t.name: t for t in await srv.mcp.list_tools()}
    # A client written before the field existed is not asked to handle it.
    assert "corrected_query" not in tools["search"].output_schema.get("required", [])
    assert "`corrected_query`" in tools["search"].description


async def test_filters_and_listing_over_the_sdk(index):
    found = await srv.mcp.call_tool(
        "search", {"query": "fire", "traits": ["dwarf"], "min_level": 1, "max_level": 1}
    )
    assert [hit["id"] for hit in found.structured_content["result"]] == ["feat:fire-lung"]
    listed = await srv.mcp.call_tool("list_entries", {"category": "condition"})
    assert [e["name"] for e in listed.structured_content["result"]] == ["Dying", "Prone"]
    assert listed.structured_content["total"] == 2
    with pytest.raises(ToolError, match="category"):
        await srv.mcp.call_tool("list_entries", {})
