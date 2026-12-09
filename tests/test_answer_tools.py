from pf_helper.answer.tools import (
    GET_ENTRY_DESCRIPTION,
    GET_ENTRY_PARAMETERS,
    SEARCH_DESCRIPTION,
    SEARCH_PARAMETERS,
    get_entry_payload,
    retrieve_details,
    search_payload,
)
from pf_helper.models import (
    NO_FILTERS,
    EntryDetail,
    EntryRef,
    Filters,
    SearchHit,
    SearchResults,
)


class FakeRetriever:
    def __init__(self, hits, details):
        self._hits, self._details = hits, details
        self.calls = []

    def search(self, query, category, limit):
        return self._hits

    def get(self, name, category):
        self.calls.append(("get", name, category))
        return self._details.get(name)

    def get_by_id(self, entry_id):
        self.calls.append(("get_by_id", entry_id))
        return next((d for d in self._details.values() if d.id == entry_id), None)


def _heal() -> EntryDetail:
    return EntryDetail(
        id="spell:heal",
        name="Heal",
        category="spell",
        text="Heal a creature.",
        source_url="https://x/Heal",
    )


def test_search_payload_collects_sources_and_gives_each_hit_its_id():
    hit = SearchHit(
        id="spell:heal", name="Heal", category="spell", excerpt="h", source_url="https://x/Heal"
    )
    sources = {}
    out = search_payload(FakeRetriever([hit], {}), sources, "heal", "")
    assert out == [
        {
            "id": "spell:heal",
            "name": "Heal",
            "category": "spell",
            "source_url": "https://x/Heal",
            "excerpt": "h",
        }
    ]
    assert sources == {"Heal": "https://x/Heal"}


def test_get_entry_payload_and_miss():
    sources = {}
    r = FakeRetriever([], {"Heal": _heal()})
    payload = get_entry_payload(r, sources, "Heal", "spell")
    assert payload == {
        "id": "spell:heal",
        "name": "Heal",
        "category": "spell",
        "source_url": "https://x/Heal",
        "text": "Heal a creature.",
    }
    assert sources == {"Heal": "https://x/Heal"}
    assert get_entry_payload(r, sources, "Nope", None) is None


def test_get_entry_payload_by_id_fetches_that_entry_whatever_else_was_sent():
    legacy = EntryDetail(id="feat:swim-old", name="Swim", category="feat", text="Legacy feat.")
    current = EntryDetail(id="action:swim", name="Swim", category="action", text="The action.")
    r = FakeRetriever([], {"Swim": current, "other": legacy})
    sources = {}
    payload = get_entry_payload(r, sources, "Swim", "action", "feat:swim-old")
    assert (payload["id"], payload["text"]) == ("feat:swim-old", "Legacy feat.")
    assert r.calls == [("get_by_id", "feat:swim-old")]
    assert get_entry_payload(r, sources, None, None, "feat:no-such") is None


def test_get_entry_payload_treats_a_blank_id_as_no_id():
    r = FakeRetriever([], {"Heal": _heal()})
    assert get_entry_payload(r, {}, "Heal", "", "  ")["id"] == "spell:heal"
    assert r.calls == [("get", "Heal", None)]


def test_get_entry_payload_with_nothing_to_look_up_tells_the_model_what_to_send():
    r = FakeRetriever([], {"Heal": _heal()})
    for name in (None, ""):
        payload = get_entry_payload(r, {}, name, None)
        assert "`id`" in payload["error"] and "`name`" in payload["error"]
    assert r.calls == []


def test_get_entry_payload_lists_the_other_entries_of_an_ambiguous_name():
    picked = EntryDetail(
        id="action:swim",
        name="Swim",
        category="action",
        text="The action.",
        other_matches=[
            EntryRef(id="rules:swim", name="Swim", category="rules"),
            EntryRef(
                id="feat:swim-old",
                name="Swim",
                category="feat",
                level=1,
                source_book="Absalom",
                license="OGL",
                source_url="https://x/feat",
            ),
        ],
        other_match_count=14,
    )
    payload = get_entry_payload(FakeRetriever([], {"Swim": picked}), {}, "Swim", None)
    assert payload["id"] == "action:swim"
    assert payload["other_matches"] == [
        {"id": "rules:swim", "name": "Swim", "category": "rules"},
        {
            "id": "feat:swim-old",
            "name": "Swim",
            "category": "feat",
            "level": 1,
            "source_book": "Absalom",
            "license": "OGL",
        },
    ]
    assert payload["other_match_count"] == 14


def test_an_unambiguous_entry_payload_has_no_candidate_keys():
    payload = get_entry_payload(FakeRetriever([], {"Heal": _heal()}), {}, "Heal", None)
    assert "other_matches" not in payload and "other_match_count" not in payload


def test_retrieve_details_loads_each_hit_itself_not_another_entry_of_its_name():
    # Two hits share a name and a category; by name both would load the same entry.
    hits = [
        SearchHit(
            id=f"class-feature:evasion-{i}", name="Evasion", category="class-feature", excerpt=""
        )
        for i in (1, 2)
    ]
    details = {
        h.id: EntryDetail(id=h.id, name=h.name, category=h.category, text=f"Text {h.id}")
        for h in hits
    }
    loaded = retrieve_details(FakeRetriever(hits, details), "evasion", limit=6)
    assert [d.text for d in loaded] == [
        "Text class-feature:evasion-1",
        "Text class-feature:evasion-2",
    ]


def test_tool_descriptions_steer_the_model_to_fetch_by_id():
    assert "id" in SEARCH_DESCRIPTION and "get_entry" in SEARCH_DESCRIPTION
    assert "`id`" in GET_ENTRY_DESCRIPTION and "`other_matches`" in GET_ENTRY_DESCRIPTION
    assert set(GET_ENTRY_PARAMETERS["properties"]) == {"id", "name", "category"}
    # `name` was the one required argument; with `id` as the other way in, none is.
    assert not GET_ENTRY_PARAMETERS.get("required")
    assert SEARCH_PARAMETERS["required"] == ["query"]


def test_get_entry_payload_carries_the_stat_header_level_and_traits():
    # A creature's text has no AC or HP in it, nor a spell's its range: only the header does.
    goblin = EntryDetail(
        id="creature:goblin",
        name="Goblin Warrior",
        category="creature",
        level=-1,
        traits=["goblin", "humanoid"],
        stats={"Level": "-1", "AC": "16", "HP": "6"},
        text="Melee dogslicer +7",
    )
    r = FakeRetriever([], {"Goblin Warrior": goblin})
    payload = get_entry_payload(r, {}, None, None, goblin.id)
    assert payload["stats"] == {"Level": "-1", "AC": "16", "HP": "6"}
    assert list(payload["stats"]) == ["Level", "AC", "HP"]  # the statblock's order
    assert payload["level"] == -1
    assert payload["traits"] == ["goblin", "humanoid"]
    assert payload["text"] == "Melee dogslicer +7"


class FilteringRetriever(FakeRetriever):
    """Records the filtered search a payload asks for."""

    def search_page(self, query, category, limit, *, offset=0, filters=NO_FILTERS):
        self.calls.append(("search_page", query, category, limit, offset, filters))
        return SearchResults(result=self._hits, total=len(self._hits))


def _fireball_hit() -> SearchHit:
    return SearchHit(
        id="spell:fireball",
        name="Fireball",
        category="spell",
        level=3,
        traits=["concentrate", "fire"],
        excerpt="f",
        source_url="https://x/Fireball",
    )


def test_search_tool_offers_the_filters_the_mcp_search_has():
    properties = SEARCH_PARAMETERS["properties"]
    assert set(properties) == {"query", "category", "min_level", "max_level", "traits", "source"}
    assert properties["min_level"]["type"] == properties["max_level"]["type"] == "integer"
    assert properties["traits"] == {
        "type": "array",
        "items": {"type": "string"},
        "description": properties["traits"]["description"],
    }
    assert SEARCH_PARAMETERS["required"] == ["query"]
    # A filter the model is not told about is a filter it never uses.
    for name in ("min_level", "max_level", "traits", "source"):
        assert properties[name]["description"]


def test_search_payload_passes_the_filters_on():
    r = FilteringRetriever([_fireball_hit()], {})
    sources = {}
    asked = {"min_level": 3, "max_level": 5, "traits": ["fire"], "source": "Player Core"}
    out = search_payload(r, sources, "fire", "spell", asked)
    (call,) = r.calls
    assert call[:5] == ("search_page", "fire", "spell", 8, 0)
    assert call[5] == Filters(min_level=3, max_level=5, traits=("fire",), source="Player Core")
    # The model can only filter by what it can see on a hit.
    assert out[0]["level"] == 3 and out[0]["traits"] == ["concentrate", "fire"]
    assert sources == {"Fireball": "https://x/Fireball"}


def test_search_payload_reads_filters_the_way_models_send_them():
    r = FilteringRetriever([], {})
    search_payload(
        r, {}, "fire", None, {"min_level": "3", "max_level": 5.0, "traits": "fire, dwarf"}
    )
    assert r.calls[-1][5] == Filters(min_level=3, max_level=5, traits=("fire", "dwarf"))
    # What cannot be a filter is dropped rather than failing the whole search.
    junk = {"min_level": "low", "max_level": True, "traits": [3, "", "fire"], "source": 7}
    search_payload(r, {}, "fire", None, junk)
    assert r.calls[-1][5] == Filters(traits=("fire",))


def test_search_payload_without_filters_is_the_plain_search():
    # FakeRetriever has no `search_page`: a search that sends no filter must not need it.
    hit = _fireball_hit()
    for blank in (None, {}, {"query": "fire", "category": "spell"}, {"traits": [], "source": " "}):
        r = FakeRetriever([hit], {})
        assert [h["id"] for h in search_payload(r, {}, "fire", "spell", blank)] == [hit.id]


_ASKED = {"query": "fire", "category": "spell", "min_level": 3, "traits": ["fire"]}
_WANTED = Filters(min_level=3, traits=("fire",))


async def test_claude_engine_search_tool_filters():
    from pf_helper.answer.engines import AgentMcpAnswerer

    r = FilteringRetriever([_fireball_hit()], {})
    search_fn, _, sources = AgentMcpAnswerer(r)._build_tools()
    out = await search_fn(dict(_ASKED))
    assert r.calls == [("search_page", "fire", "spell", 8, 0, _WANTED)]
    assert '"traits": ["concentrate", "fire"]' in out["content"][0]["text"]
    assert sources == {"Fireball": "https://x/Fireball"}


def test_openai_engine_search_tool_filters():
    from pf_helper.answer.config import AnswerConfig
    from pf_helper.answer.openai_engines import OpenAiAgentAnswerer

    r = FilteringRetriever([_fireball_hit()], {})
    engine = OpenAiAgentAnswerer(r, AnswerConfig(provider="openai-compatible", model="m"))
    out = engine._run_tool("search", dict(_ASKED), {})
    assert r.calls == [("search_page", "fire", "spell", 8, 0, _WANTED)]
    assert out[0]["level"] == 3
