"""Character build planning (#45): what a class or a tradition offers, in one call each.

The index is built through the real ingest path from documents cut down from
the foundryvtt/pf2e compendium and AON, so the tests cover what a client is given
after `pf-helper ingest`.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from pf_helper import server as srv
from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import AonSource, FoundrySource
from pf_helper.models import Category
from pf_helper.retrieval.fts5 import Fts5Retriever

_CORE = {"license": "ORC", "remaster": True, "title": "Pathfinder Player Core"}
_CORE_2 = {"license": "ORC", "remaster": True, "title": "Pathfinder Player Core 2"}


def _spell(doc_id: str, name: str, rank: int, traditions: list[str], traits: list[str]) -> dict:
    return {
        "_id": doc_id,
        "name": name,
        "type": "spell",
        "system": {
            "description": {"value": f"<p>The text of {name}.</p>"},
            "level": {"value": rank},
            "publication": _CORE,
            "time": {"value": "2"},
            "traits": {"rarity": "common", "traditions": traditions, "value": traits},
        },
    }


def _feat(
    doc_id: str,
    name: str,
    level: int,
    traits: list[str],
    prerequisites: list[str],
    category: str = "class",
) -> dict:
    return {
        "_id": doc_id,
        "name": name,
        "type": "feat",
        "system": {
            "actionType": {"value": "passive"},
            "actions": {"value": None},
            "category": category,
            "description": {"value": f"<p>The text of {name}.</p>"},
            "level": {"value": level},
            "prerequisites": {"value": [{"value": p} for p in prerequisites]},
            "publication": _CORE_2,
            "traits": {"rarity": "common", "value": traits},
        },
    }


# spells/spells/rank-3/{fireball,haste,wall-of-thorns,heroism}.json,
# spells/spells/rank-1/heal.json, spells/spells/rank-4/fire-shield.json and
# spells/focus/lay-on-hands.json.
_SPELLS = (
    _spell("sxQZ6yqTn0czJxVd", "Fireball", 3, ["arcane", "primal"], ["concentrate", "fire"]),
    _spell("o6YCGx4lycsYpww4", "Haste", 3, ["arcane", "occult", "primal"], ["concentrate"]),
    _spell("KsWhliKfUs3IpW3c", "Wall of Thorns", 3, ["arcane", "primal"], ["plant", "wood"]),
    _spell("KqvqNAfGIE5a9wSv", "Heroism", 3, ["divine", "occult"], ["concentrate", "mental"]),
    _spell("rfZpqmj0AIIdkVIs", "Heal", 1, ["divine", "primal"], ["healing", "vitality"]),
    _spell("YrzBLPLd3r9m6t1p", "Fire Shield", 4, ["arcane", "primal"], ["concentrate", "fire"]),
    _spell("zNN9212H2FGfM7VS", "Lay on Hands", 1, [], ["champion", "focus", "healing"]),
)

# feats/class/champion/level-{1,2,4,6,8}/ (deitys-domain, brilliant-flash,
# divine-grace, aura-of-courage, loyal-warhorse, smite, heal-mount),
# feats/class/shared-class-feats/level-6/shield-warden.json and
# feats/archetype/living-nexus/level-2/living-nexus-dedication.json, whose
# prerequisite is broken over two lines in the compendium.
_FEATS = (
    _feat("FXKIALDXAzEBfj5A", "Deity's Domain", 1, ["champion"], []),
    _feat("BA7fzRbqpmeWrgqg", "Brilliant Flash", 1, ["champion"], ["grandeur cause"]),
    _feat("tJduF6N83l5khRow", "Divine Grace", 2, ["champion"], []),
    _feat("TIwk07T0OxSbcOpJ", "Aura of Courage", 4, ["champion"], ["champion's aura", "holy"]),
    _feat("axvGLVoAvuD9jU78", "Loyal Warhorse", 6, ["champion"], ["Faithful Steed"]),
    _feat("xgvKXeTxns0gIdAn", "Smite", 6, ["champion", "concentrate"], []),
    _feat(
        "5vXc2s2siR1ihpBT",
        "Shield Warden",
        6,
        ["champion", "commander", "fighter"],
        ["shield block"],
    ),
    _feat("LnSMRHjMArCkE4w1", "Heal Mount", 8, ["champion"], ["Faithful Steed", "lay on hands"]),
    _feat(
        "nexus00000000001",
        "Living Nexus Dedication",
        2,
        ["archetype", "dedication"],
        ["trained in Arcana, Nature, Occultism, or\nReligion"],
    ),
    # feats/skill/level-1/arcane-sense.json
    _feat(
        "blMeVamjGz4ODWxq",
        "Arcane Sense",
        1,
        ["general", "skill"],
        ["trained in Arcana"],
        category="skill",
    ),
)


@pytest.fixture(scope="module")
def cfg(tmp_path_factory: pytest.TempPathFactory) -> Config:
    root = tmp_path_factory.mktemp("planning")
    for folder, docs in (("spells", _SPELLS), ("feats", _FEATS)):
        pack = root / "packs" / "pf2e" / folder
        pack.mkdir(parents=True)
        for doc in docs:
            (pack / f"{doc['_id']}.json").write_text(json.dumps(doc), encoding="utf-8")
    for category, name, prerequisite in (
        ("archetype", "Barbarian", "Strength 14;  Constitution 14"),
        ("relic", "Feather Steps", "The relic is a worn item."),
    ):
        doc = {
            "id": f"{category}-1",
            "name": name,
            "category": category,
            "prerequisite": prerequisite,
            "markdown": f"The text of {name}.",
        }
        (root / f"{category}.json").write_text(json.dumps([doc]), encoding="utf-8")
    config = Config(data_dir=root / "data")
    build_index(config, [FoundrySource(root / "packs"), AonSource(root)])
    return config


@pytest.fixture
def index(cfg: Config, tmp_path: Path) -> Iterator[Config]:
    srv.configure(cfg)
    yield cfg
    # Release the file before pytest removes the folder (Windows keeps it locked).
    srv.configure(Config(data_dir=tmp_path / "none"))


def test_all_rank_3_primal_spells_is_one_call(index):
    listed = srv.list_entries(category=Category.SPELL, traits=["primal"], min_level=3, max_level=3)
    assert [e.name for e in listed.result] == ["Fireball", "Haste", "Wall of Thorns"]
    assert listed.total == 3
    assert listed.result[1].traits == ["concentrate", "arcane", "occult", "primal"]
    # A spell asks nothing of whoever learns it.
    assert all(e.prerequisites is None for e in listed.result)


def test_champion_class_feats_up_to_level_6_with_prerequisites_is_one_call(index):
    listed = srv.list_entries(category=Category.FEAT, traits=["champion"], max_level=6)
    assert [(e.name, e.level, e.prerequisites) for e in listed.result] == [
        ("Brilliant Flash", 1, "grandeur cause"),
        ("Deity's Domain", 1, None),
        ("Divine Grace", 2, None),
        ("Aura of Courage", 4, "champion's aura; holy"),
        ("Loyal Warhorse", 6, "Faithful Steed"),
        ("Shield Warden", 6, "shield block"),
        ("Smite", 6, None),
    ]
    assert listed.total == 7


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        (Category.ARCHETYPE, "Strength 14; Constitution 14"),
        (Category.RELIC, "The relic is a worn item."),
    ],
)
def test_aon_prerequisites_in_listing_and_header(
    index: Config, category: Category, expected: str
) -> None:
    """AON requirements survive ingest in both views of the entry."""
    (row,) = srv.list_entries(category=category).result
    assert row.prerequisites == expected
    entry = srv.get_entry(id=row.id)
    assert entry is not None
    assert entry.stats == {"Prerequisites": expected}


def test_a_focus_spell_is_of_no_tradition(index):
    listed = srv.list_entries(category=Category.SPELL, traits=["focus"])
    assert [e.traits for e in listed.result] == [["champion", "focus", "healing"]]


def test_the_header_of_the_entry_says_the_same_as_its_listing_row(index):
    (row,) = srv.list_entries(category=Category.FEAT, traits=["dedication"]).result
    assert row.prerequisites == "trained in Arcana, Nature, Occultism, or Religion"
    assert srv.get_entry(id=row.id).stats == {
        "Level": "2",
        "Activity": "passive",
        "Prerequisites": row.prerequisites,
    }
    fireball = srv.get_entry(name="Fireball")
    assert fireball.stats["Traditions"] == "arcane, primal"


def test_a_tradition_searched_for_still_leads_with_the_entry_named_for_it(cfg):
    # Traits are searched, so "arcane" now matches every arcane spell as well.
    # An entry the query names comes before any of them.
    r = Fts5Retriever(cfg.db_path)
    try:
        arcane = [h.name for h in r.search("arcane", None, 10)]
        assert arcane[0] == "Arcane Sense"
        assert sorted(arcane[1:]) == ["Fire Shield", "Fireball", "Haste", "Wall of Thorns"]
        assert r.search("arcane sense", None, 10)[0].name == "Arcane Sense"
        assert [h.name for h in r.search("heal", None, 10)][:2] == ["Heal", "Heal Mount"]
    finally:
        r.close()
