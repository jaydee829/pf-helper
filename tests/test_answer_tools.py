from pf_helper.answer.tools import (
    GET_ENTRY_DESCRIPTION,
    GET_ENTRY_PARAMETERS,
    SEARCH_DESCRIPTION,
    SEARCH_PARAMETERS,
    get_entry_payload,
    retrieve_details,
    search_payload,
)
from pf_helper.models import EntryDetail, EntryRef, SearchHit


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
