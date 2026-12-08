"""Which Foundry documents are indexed, under which category, and what is said of the rest.

The documents here are cut down from real ones in the foundryvtt/pf2e packs.
"""

import json
from pathlib import Path

import pytest

from pf_helper.config import Config
from pf_helper.ingest import build as build_mod
from pf_helper.ingest.errors import IngestError
from pf_helper.ingest.sources import AonSource, FoundrySource
from pf_helper.retrieval.fts5 import Fts5Retriever


def _feature(doc_id, name, kind, classes, licence="ORC", level=1, text=None):
    return {
        "_id": doc_id,
        "name": name,
        "type": "feat",
        "system": {
            "category": kind,
            "level": {"value": level},
            "traits": {"rarity": "common", "value": list(classes)},
            "publication": {
                "license": licence,
                "remaster": True,
                "title": "Pathfinder Player Core",
            },
            "actionType": {"value": "passive"},
            "actions": {"value": None},
            "description": {"value": text or f"<p>Text of {name}.</p>"},
        },
    }


BRAVERY = _feature(
    "GJKJafDGuX4BeAeN",
    "Bravery",
    "classfeature",
    ["fighter"],
    level=3,
    text=(
        "<p>Having faced countless foes and the chaos of battle, you have learned how to stand "
        "strong in the face of fear. Your proficiency rank for Will saves increases to expert. "
        "In addition, anytime you gain the @UUID[Compendium.pf2e.conditionitems.Item.Frightened] "
        "condition, reduce its value by 1.</p>"
    ),
)
JUGGERNAUT = _feature("OMZs5y16jZRW9KQK", "Juggernaut", "classfeature", ["barbarian"], level=7)
WEAPON_SPECIALIZATION = _feature(
    "9EqIasqfI8YIM3Pt", "Weapon Specialization", "classfeature", ["fighter", "ranger"], level=7
)
# Foundry marks this shared feature OGL although the remastered classes use it.
PERCEPTION_EXPERTISE = _feature(
    "JCqACxgrm5ixX0Jy", "Perception Expertise", "classfeature", ["cleric", "druid"], "OGL", 3
)
# No class trait at all: only the Bard class document says whose it is.
PERFORMERS_HEART = _feature("nPwYSuMLkJWMB4CH", "Performer's Heart", "classfeature", [], level=9)
FANGS = _feature("dCp517IUFJk8JvQc", "Fangs", "ancestryfeature", ["anadi"], "OGL", 0)
CALLING = _feature("1FCu53hOTJrCF2iW", "Acrobat's Calling", "calling", ["calling", "mythic"])
BOON = _feature("m33aOQij1BDcArN9", "Abadar - Major Boon", "deityboon", [], "OGL", 0)
POWER_ATTACK = _feature("abc123abc123abcd", "Vicious Swing", "class", ["fighter"])


def _class(doc_id, name, grants=()):
    items = {
        f"k{i}": {"level": 9, "name": n, "uuid": f"Compendium.pf2e.classfeatures.Item.{n}"}
        for i, n in enumerate(grants)
    }
    return {
        "_id": doc_id,
        "name": name,
        "type": "class",
        "system": {
            "description": {"value": f"<p>{name} class text.</p>"},
            "publication": {"license": "ORC", "title": "Pathfinder Player Core"},
            "items": items,
        },
    }


FIGHTER = _class("8zn3cD6GSmoo1LW4", "Fighter")
BARD = _class("3gweRQ5gn7szIWAv", "Bard", grants=["Performer's Heart"])
BARBARIAN = _class("YDRiP7uVvr9WRhOI", "Barbarian", grants=["Weapon Specialization"])


def _page(page_id, name, html):
    return {
        "_id": page_id,
        "name": name,
        "type": "text",
        "text": {"content": html, "format": 1},
        "title": {"level": 2, "show": True},
    }


_TREAT_WOUNDS_HTML = (
    '<table border="1" class="pf2e remaster"><thead><tr><th>Proficiency</th><th>DC</th>'
    "<th>Success Healing</th><th>Critical Healing</th></tr></thead><tbody><tr><td>Trained</td>"
    "<td>15</td><td>2d8</td><td>4d8</td></tr><tr><td>Expert*</td><td>20</td><td>2d8+10</td>"
    "<td>4d8+10</td></tr></tbody></table><blockquote><p>* Rolling against a higher DC is "
    "optional.</p></blockquote>"
)
GM_SCREEN = {
    "_id": "S55aqwWIzpQRFhcq",
    "name": "GM Screen",
    "pages": [
        _page("ga3hoHFR4l1dqEev", "Treat Wounds", _TREAT_WOUNDS_HTML),
        # Archives of Nethys has this table word for word under `rules`.
        _page(
            "CfYcefv7nOP0H5H6", "Size and Reach", "<p>Tiny creatures have a reach of 0 feet.</p>"
        ),
        # A divider page: nothing but the names of the books.
        _page("4UWkvpoPam213lQH", "Running the Game", "<p>Sources:</p><ul><li>GM Core</li></ul>"),
    ],
}
REMASTER_CHANGES = {
    "_id": "6L2eweJuM8W7OCf2",
    "name": "Remaster Changes",
    "pages": [
        _page(
            "JYJd1xZwqUNRNsqG",
            "Remaster Changes",
            "<p>This journal is a reference for GMs or players who can't remember that "
            "<em>Scorching Ray</em> is now called <em>Blazing Bolt</em>.</p>",
        ),
        _page(
            "GRjgmsZRxLYcK7Ko",
            "Spells",
            "<table><thead><tr><th>Spell Name</th><th>Status</th><th>New Name</th></tr></thead>"
            "<tbody><tr><td>Abundant Step</td><td>Renamed</td><td>"
            "@UUID[Compendium.pf2e.spells-srd.Item.Shrink the Span]</td></tr></tbody></table>",
        ),
    ],
}
CLASSES = {
    "_id": "kzxu2dI7tFxv6Ix6",
    "name": "Classes",
    "pages": [
        _page(
            "HZbrRRVzW7w17L2W",
            "Fighter",
            "<p><strong>Hit Points:</strong> 10 plus your Constitution modifier</p>"
            "<p>Expert in martial weapons</p>",
        )
    ],
}
ANCESTRIES = {
    "_id": "45SK8rdbbxvEHfMn",
    "name": "Ancestries",
    "pages": [
        _page("XzRv30zY3UXRbBho", "Dwarf", "<p><strong>Speed</strong> 20 feet</p>"),
        # A heading page for the rarity group that follows; it has no text of its own.
        _page("fdJiL2YSVVjXf6cQ", "Common", ""),
        # The journal's table of contents: links to the other pages and nothing else.
        _page(
            "yqgXircyvQ2e56X5",
            "Index",
            "<h2>Common</h2><table><tr><td>@UUID[.XzRv30zY3UXRbBho]{Dwarf}</td></tr></table>",
        ),
    ],
}
ARCHETYPES = {
    "_id": "vx5FGEG34AxI2dow",
    "name": "Archetypes",
    "pages": [_page("rhDvoOHAhAlABiae", "Acrobat", "<p>You have trained your body.</p>")],
}
ROLL_TABLE = {
    "_id": "AIBvZzHidUXxZfEF",
    "name": "10th-Level Consumables Items",
    "formula": "1d78",
    "results": [{"_id": "jyhJwR67lpDdKiDD", "name": "Antidote (Greater)", "range": [1, 6]}],
}


def _packs(root: Path, docs, pack: str = "pack") -> Path:
    folder = root / "pf2e" / pack
    folder.mkdir(parents=True, exist_ok=True)
    start = len(list(folder.iterdir()))
    for i, doc in enumerate(docs, start=start):
        (folder / f"doc-{i}.json").write_text(json.dumps(doc), encoding="utf-8")
    return root


def _by_name(source: FoundrySource) -> dict:
    return {e.name: e for e in source.iter_entries()}


class _Links:
    """A link index that knows only the pages given to it."""

    def __init__(self, urls):
        self._urls = {(category, name.lower()): url for (category, name), url in urls.items()}

    def url_for(self, category, name):
        return self._urls.get((category, name.lower()))

    def renames(self):
        return {}


_FIGHTER_URL = "https://2e.aonprd.com/Classes.aspx?ID=35"
_BARD_URL = "https://2e.aonprd.com/Classes.aspx?ID=32"
_RANGER_URL = "https://2e.aonprd.com/Classes.aspx?ID=38"


# --- feat sub-kinds --------------------------------------------------------------------


def test_a_foundry_class_feature_is_a_class_feature_and_keeps_its_header(tmp_path):
    bravery = _by_name(FoundrySource(_packs(tmp_path, [BRAVERY])))["Bravery"]
    assert bravery.category == "class-feature"
    assert bravery.id == "class-feature:bravery-GJKJafDGuX4BeAeN"
    assert (bravery.level, bravery.license, bravery.traits) == (3, "ORC", ("fighter",))
    # The same header a feat gets: recategorising must not cost the level line.
    assert dict(bravery.stats)["Level"] == "3"
    assert "Frightened" in bravery.text and "@UUID" not in bravery.text


def test_an_ancestry_feature_goes_with_the_ancestries(tmp_path):
    fangs = _by_name(FoundrySource(_packs(tmp_path, [FANGS])))["Fangs"]
    assert (fangs.category, fangs.id) == ("ancestry", "ancestry:fangs-dCp517IUFJk8JvQc")


@pytest.mark.parametrize("doc", [CALLING, BOON, POWER_ATTACK], ids=lambda d: d["name"])
def test_the_other_kinds_of_feat_document_stay_feats(tmp_path, doc):
    entry = _by_name(FoundrySource(_packs(tmp_path, [doc])))[doc["name"]]
    assert entry.category == "feat" and entry.id.startswith("feat:")


def test_a_class_feature_is_not_matched_against_feat_links(tmp_path):
    # Bravery is also the name of nothing on the feat pages, but Reactive Strike and
    # others are: a class feature must not pick up the page of a feat that shares its name.
    links = _Links({("feat", "Bravery"): "https://2e.aonprd.com/Feats.aspx?ID=1"})
    bravery = _by_name(FoundrySource(_packs(tmp_path, [BRAVERY]), links))["Bravery"]
    assert bravery.source_url == "https://2e.aonprd.com/Search.aspx?q=Bravery"


def test_a_feature_of_one_class_links_to_that_class_page(tmp_path):
    links = _Links({("class", "Fighter"): _FIGHTER_URL, ("class", "Bard"): _BARD_URL})
    entries = _by_name(
        FoundrySource(_packs(tmp_path, [BRAVERY, PERFORMERS_HEART, FIGHTER, BARD]), links)
    )
    assert entries["Bravery"].source_url == _FIGHTER_URL
    # No class trait: the Bard class document is what says it is a bard feature.
    assert entries["Performer's Heart"].source_url == _BARD_URL


def test_a_feature_shared_by_classes_keeps_the_search_link(tmp_path):
    links = _Links({("class", "Fighter"): _FIGHTER_URL, ("class", "Ranger"): _RANGER_URL})
    entry = _by_name(FoundrySource(_packs(tmp_path, [WEAPON_SPECIALIZATION, FIGHTER]), links))[
        "Weapon Specialization"
    ]
    assert entry.source_url == "https://2e.aonprd.com/Search.aspx?q=Weapon+Specialization"


# --- journals --------------------------------------------------------------------------


def test_remaster_changes_pages_become_rules_entries(tmp_path):
    entries = _by_name(FoundrySource(_packs(tmp_path, [REMASTER_CHANGES], "journals")))
    assert set(entries) == {"Remaster Changes", "Remaster Changes: Spells"}
    spells = entries["Remaster Changes: Spells"]
    assert spells.category == "rules"
    assert spells.id == "rules:remaster-changes-spells-GRjgmsZRxLYcK7Ko"
    # The cleaner everything else goes through: table rows and resolved links.
    assert "Abundant Step | Renamed | Shrink the Span" in spells.text
    assert "@UUID" not in spells.text
    # No licence field on a journal, and no page on Archives of Nethys to link to.
    assert (spells.license, spells.source_url, spells.level, spells.stats) == (None, "", None, ())
    assert "Blazing Bolt" in entries["Remaster Changes"].text


def test_only_the_gm_screen_pages_that_add_something_are_indexed(tmp_path):
    source = FoundrySource(_packs(tmp_path, [GM_SCREEN], "journals"))
    entries = _by_name(source)
    assert set(entries) == {"GM Screen: Treat Wounds"}
    assert "Expert* | 20 | 2d8+10 | 4d8+10" in entries["GM Screen: Treat Wounds"].text
    assert source.skipped_documents["journal page not selected"] == 2


def test_class_and_ancestry_pages_link_to_their_page_on_aon(tmp_path):
    links = _Links(
        {
            ("class", "Fighter"): _FIGHTER_URL,
            ("ancestry", "Dwarf"): "https://2e.aonprd.com/Ancestries.aspx?ID=59",
        }
    )
    source = FoundrySource(_packs(tmp_path, [CLASSES, ANCESTRIES], "journals"), links)
    entries = _by_name(source)
    assert set(entries) == {"Classes: Fighter", "Ancestries: Dwarf"}
    assert entries["Classes: Fighter"].source_url == _FIGHTER_URL
    assert "Expert in martial weapons" in entries["Classes: Fighter"].text
    assert entries["Ancestries: Dwarf"].source_url == "https://2e.aonprd.com/Ancestries.aspx?ID=59"
    assert source.skipped_documents == {
        "journal page with no text": 1,
        "journal page not selected": 1,
    }
    assert source.journal_pages == {"Classes": 1, "Ancestries": 1}


def test_a_journal_that_repeats_what_the_index_has_is_left_out_and_counted(tmp_path):
    source = FoundrySource(_packs(tmp_path, [ARCHETYPES, REMASTER_CHANGES], "journals"))
    assert not [e for e in source.iter_entries() if "Acrobat" in e.name]
    assert source.skipped_documents["journal not selected"] == 1


def test_a_translation_reference_on_a_journal_page_is_filled_in(tmp_path):
    journal = {
        "_id": "S55aqwWIzpQRFhcq",
        "name": "GM Screen",
        "pages": [
            _page(
                "7sclmGmVRrNOjlNF",
                "Conditions",
                "<table><tr><td>Blinded</td><td>@Localize[PF2E.Cond.Blinded]</td></tr>"
                "<tr><td>Dazzled</td><td>@Localize[PF2E.Cond.Dazzled]</td></tr></table>",
            )
        ],
    }
    source = FoundrySource(
        _packs(tmp_path, [journal], "journals"),
        translations={"PF2E.Cond.Blinded": "<p>You can't see.</p>"},
    )
    text = _by_name(source)["GM Screen: Conditions"].text
    assert "Blinded | You can't see." in text
    assert source.missing_translations == {"PF2E.Cond.Dazzled": 1}


# --- what is left out, and why ---------------------------------------------------------


def test_documents_that_are_not_indexed_are_counted_by_reason(tmp_path):
    root = _packs(
        tmp_path,
        [
            BRAVERY,
            {"_id": "e1", "name": "Effect: Rage", "type": "effect", "system": {}},
            {"_id": "e2", "name": "Effect: Bless", "type": "effect", "system": {}},
            {"_id": "v1", "name": "Airship", "type": "vehicle", "system": {}},
            ROLL_TABLE,
            [{"_id": "x", "name": "an array, not a document"}],
            {"name": "No id", "type": "spell", "system": {}},
            {"_id": "u1", "name": "Neither typed nor a journal"},
        ],
    )
    source = FoundrySource(root)
    assert [e.name for e in source.iter_entries()] == ["Bravery"]
    assert source.skipped_types == {"effect": 2, "vehicle": 1}
    assert source.skipped_documents == {
        "roll table": 1,
        "not a single document": 1,
        "no name or no id": 1,
        "no document type": 1,
    }
    assert not source.skipped_files


def test_pack_files_that_cannot_be_parsed_are_counted_not_fatal(tmp_path):
    root = _packs(tmp_path, [BRAVERY])
    pack = root / "pf2e" / "pack"
    (pack / "truncated.json").write_text('{"_id": "abc", "name": "Cut sh', encoding="utf-8")
    (pack / "not-utf8.json").write_bytes(b'{"name": "\xff\xfe"}')
    source = FoundrySource(root)
    assert [e.name for e in source.iter_entries()] == ["Bravery"]
    assert source.skipped_files == {"not valid JSON": 2}


def test_counts_start_again_on_each_pass(tmp_path):
    root = _packs(tmp_path, [BRAVERY, ROLL_TABLE, ARCHETYPES])
    source = FoundrySource(root)
    list(source.iter_entries())
    list(source.iter_entries())
    assert source.skipped_documents == {"roll table": 1, "journal not selected": 1}


def test_an_entry_with_no_description_is_indexed_and_counted(tmp_path):
    hazard = {"_id": "h1", "name": "Bare Trap", "type": "hazard", "system": {}}
    source = FoundrySource(_packs(tmp_path, [hazard, BRAVERY]))
    assert {e.name for e in source.iter_entries()} == {"Bare Trap", "Bravery"}
    assert source.no_description == {"hazard": 1}


def test_a_missing_packs_folder_stops_the_build(tmp_path):
    # What an upstream move of `packs/pf2e/` would look like from here.
    (tmp_path / "packs" / "pathfinder").mkdir(parents=True)
    source = FoundrySource(tmp_path / "packs")
    with pytest.raises(IngestError, match="pf2e.*layout") as stopped:
        list(source.iter_entries())
    assert str(tmp_path / "packs" / "pf2e") in str(stopped.value)


def test_packs_with_nothing_to_index_stop_the_build(tmp_path):
    root = _packs(tmp_path, [{"_id": "e1", "name": "Effect: Rage", "type": "effect"}, ROLL_TABLE])
    with pytest.raises(IngestError, match="2 files.*none of them") as stopped:
        list(FoundrySource(root).iter_entries())
    assert "effect" in str(stopped.value)


# --- the same class feature from Archives of Nethys ------------------------------------


def _aon(tmp_path, docs) -> Path:
    aon_dir = tmp_path / "aon"
    aon_dir.mkdir()
    full = [
        {
            "category": "class-feature",
            "url": f"/Classes.aspx?ID={i}",
            "markdown": f"AON text of {doc['name']} ({doc['class']})",
            **doc,
        }
        for i, doc in enumerate(docs)
    ]
    (aon_dir / "class-feature.json").write_text(json.dumps(full), encoding="utf-8")
    return aon_dir


def _aon_kept(tmp_path, foundry_docs, aon_docs, link_index=None):
    foundry = FoundrySource(_packs(tmp_path / "packs", foundry_docs))
    aon = AonSource(_aon(tmp_path, aon_docs), link_index, foundry=foundry)
    return [(json.loads(e.raw_json)["class"], e.name) for e in aon.iter_entries()], aon.report


def test_aon_copy_of_a_class_feature_foundry_supplies_is_left_out(tmp_path):
    kept, report = _aon_kept(
        tmp_path,
        [BRAVERY, FIGHTER],
        [
            {"id": "class-feature-695", "name": "Bravery", "class": "Fighter", "legacy_id": ["x"]},
            {"id": "class-feature-700", "name": "Fighter Feats", "class": "Fighter"},
        ],
    )
    # "Fighter Feats" is only on AON, so AON's copy is the one there is.
    assert kept == [("Fighter", "Fighter Feats")]
    assert report.foundry_duplicates == {"class-feature": 1}


def test_aon_feature_of_another_class_with_the_same_name_is_kept(tmp_path):
    # Foundry's Juggernaut is the barbarian's; the magus gets its own text on AON.
    kept, report = _aon_kept(
        tmp_path,
        [JUGGERNAUT, BARBARIAN],
        [
            {"id": "class-feature-1", "name": "Juggernaut", "class": "Magus"},
            {"id": "class-feature-2", "name": "Juggernaut", "class": "Barbarian"},
        ],
    )
    assert kept == [("Magus", "Juggernaut")]
    assert report.foundry_duplicates == {"class-feature": 1}


def test_aon_feature_is_matched_through_the_class_document_too(tmp_path):
    # Weapon Specialization has no barbarian trait in Foundry; the Barbarian class grants it.
    kept, _ = _aon_kept(
        tmp_path,
        [WEAPON_SPECIALIZATION, BARBARIAN],
        [{"id": "class-feature-3", "name": "Weapon Specialization", "class": "Barbarian"}],
    )
    assert kept == []


def test_a_foundry_feature_marked_legacy_does_not_replace_current_aon_text(tmp_path):
    kept, report = _aon_kept(
        tmp_path,
        [PERCEPTION_EXPERTISE],
        [
            {
                "id": "class-feature-9",
                "name": "Perception Expertise",
                "class": "Cleric",
                "legacy_id": ["class-feature-90"],
            }
        ],
    )
    assert kept == [("Cleric", "Perception Expertise")]
    assert not report.foundry_duplicates


def test_a_kept_legacy_aon_feature_is_never_dropped_for_a_foundry_one(tmp_path):
    # The legacy fighter Juggernaut: AON links it to the remastered Fighter class, which
    # has no feature of that name. Even if Foundry called a fighter feature Juggernaut,
    # this is the only copy of the legacy text and it carries the pointer.
    fighter_juggernaut = _feature("x1", "Juggernaut", "classfeature", ["fighter"], level=9)
    kept, report = _aon_kept(
        tmp_path,
        [fighter_juggernaut],
        [
            {
                "id": "class-feature-77",
                "name": "Juggernaut",
                "class": "Fighter",
                "remaster_id": ["class-35"],
            }
        ],
    )
    assert kept == [("Fighter", "Juggernaut")]
    assert report.kept_legacy == {"class-feature": 1} and not report.foundry_duplicates


def test_without_a_foundry_source_every_aon_class_feature_is_kept(tmp_path):
    aon = AonSource(_aon(tmp_path, [{"id": "class-feature-695", "name": "Bravery", "class": "F"}]))
    assert [e.name for e in aon.iter_entries()] == ["Bravery"]


def test_aon_source_reads_the_foundry_packs_itself_if_nobody_has(tmp_path):
    # In a build the Foundry source is read first, but nothing should depend on that.
    foundry = FoundrySource(_packs(tmp_path / "packs", [BRAVERY]))
    aon = AonSource(
        _aon(tmp_path, [{"id": "class-feature-695", "name": "Bravery", "class": "Fighter"}]),
        foundry=foundry,
    )
    assert list(aon.iter_entries()) == []


def test_aon_cache_files_that_cannot_be_used_are_reported(tmp_path):
    aon_dir = tmp_path / "aon"
    aon_dir.mkdir()
    (aon_dir / "trait.json").write_bytes(b"\xff\xfe not valid utf-8")
    (aon_dir / "skill.json").write_text('{"hits": []}', encoding="utf-8")
    (aon_dir / "ritual.json").write_text(
        json.dumps(
            [
                {"id": "ritual-9", "name": "Test Ritual", "category": "ritual"},
                {"id": "ritual-10", "category": "ritual"},
                "not a document",
            ]
        ),
        encoding="utf-8",
    )
    source = AonSource(aon_dir)
    assert [e.name for e in source.iter_entries()] == ["Test Ritual"]
    assert source.report.skipped_files == {
        "trait.json": "not valid JSON",
        "skill.json": "not a list of documents",
    }
    assert source.report.malformed == {"ritual": 2}


# --- a whole build ---------------------------------------------------------------------


def _checkout(cfg: Config, docs, journals=()) -> None:
    _packs(cfg.foundry_packs_root, docs)
    if journals:
        _packs(cfg.foundry_packs_root, journals, "journals")


def _ingest_offline(cfg: Config, monkeypatch) -> None:
    for fetch in ("_ensure_foundry_repo", "_ensure_aon_cache", "_ensure_aon_link_cache"):
        monkeypatch.setattr(build_mod, fetch, lambda *args, **kwargs: None)
    build_mod.run_ingest(cfg)


_AON_FEATURES = [
    {"id": "class-feature-695", "name": "Bravery", "class": "Fighter", "legacy_id": ["x-1"]},
    {"id": "class-feature-700", "name": "Fighter Feats", "class": "Fighter"},
    {
        "id": "class-feature-1",
        "name": "Divine Ally",
        "class": "Champion",
        "remaster_id": ["class-56"],
    },
]
_CLASS_LINKS = [
    {"id": "class-56", "name": "Champion", "url": "/Classes.aspx?ID=56"},
    {"id": "class-35", "name": "Fighter", "url": "/Classes.aspx?ID=35"},
]


def _class_feature_build(tmp_path, monkeypatch) -> Config:
    cfg = Config(data_dir=tmp_path / "data")
    champion = _class("x8iwnpdLbfcoZkHA", "Champion")
    _checkout(cfg, [BRAVERY, FIGHTER, champion, POWER_ATTACK], [REMASTER_CHANGES, ARCHETYPES])
    _aon(cfg.data_dir, _AON_FEATURES)
    cfg.aon_links_dir.mkdir()
    (cfg.aon_links_dir / "class.json").write_text(json.dumps(_CLASS_LINKS), encoding="utf-8")
    _ingest_offline(cfg, monkeypatch)
    return cfg


def test_class_features_are_found_by_category_after_a_build(tmp_path, monkeypatch, capsys):
    cfg = _class_feature_build(tmp_path, monkeypatch)
    retriever = Fts5Retriever(cfg.db_path)
    try:
        # One Bravery, Foundry's, under the category the search filter offers for it.
        (hit,) = retriever.search("bravery", "class-feature", 5)
        assert hit.id == "class-feature:bravery-GJKJafDGuX4BeAeN"
        assert retriever.search("bravery", "feat", 5) == []
        bravery = retriever.get("Bravery", category="class-feature")
        assert (bravery.id, bravery.license, bravery.other_matches) == (hit.id, "ORC", [])
        assert bravery.source_url == "https://2e.aonprd.com/Classes.aspx?ID=35"
        assert retriever.get_by_id(hit.id).name == "Bravery"
        assert retriever.get("Bravery", category="feat") is None
        # Only AON has this one.
        assert retriever.get("Fighter Feats", category="class-feature").id.endswith("-700")
        # The kept legacy feature and its pointer are as they were.
        ally = retriever.get("Divine Ally", category="class-feature")
        assert (ally.license, ally.remastered_in.name) == ("OGL", "Champion")
        assert ally.remastered_in.category == "class"
        (legacy_hit,) = retriever.search("divine ally", "class-feature", 5)
        assert legacy_hit.remastered_in == ally.remastered_in
        # A journal page is a rules entry.
        (page,) = retriever.search("abundant step", "rules", 5)
        assert page.name == "Remaster Changes: Spells"
    finally:
        retriever.close()
    out = capsys.readouterr().out
    assert "class-feature      3" in out
    assert "Left out 1 AON class feature that Foundry supplies for the same class" in out
    assert "Indexed 2 Foundry journal pages as rules entries" in out
    assert "journal not selected" in out


def test_a_build_without_the_packs_folder_stops_and_keeps_the_index(tmp_path, monkeypatch):
    cfg = _class_feature_build(tmp_path, monkeypatch)
    before = cfg.db_path.read_bytes()
    # The layout change the source cannot follow: `packs/pf2e` under another name.
    (cfg.foundry_packs_root / "pf2e").rename(cfg.foundry_packs_root / "pathfinder")
    with pytest.raises(IngestError, match="layout"):
        _ingest_offline(cfg, monkeypatch)
    assert cfg.db_path.read_bytes() == before
    assert list(cfg.data_dir.glob(".pf2e.db.*")) == []


def test_ingest_error_is_the_one_the_commands_catch():
    assert build_mod.IngestError is IngestError


def test_selection_report_says_what_was_left_out_and_why(tmp_path):
    root = _packs(
        tmp_path / "packs",
        [
            BRAVERY,
            {"_id": "h1", "name": "Bare Trap", "type": "hazard", "system": {}},
            {"_id": "e1", "name": "Effect: Rage", "type": "effect", "system": {}},
            {"_id": "e2", "name": "Effect: Bless", "type": "effect", "system": {}},
            {"_id": "v1", "name": "Airship", "type": "vehicle", "system": {}},
            ROLL_TABLE,
            GM_SCREEN,
        ],
    )
    (root / "pf2e" / "pack" / "cut.json").write_text('{"_id": "abc"', encoding="utf-8")
    aon_dir = tmp_path / "aon"
    aon_dir.mkdir()
    (aon_dir / "trait.json").write_text("{", encoding="utf-8")
    (aon_dir / "skill.json").write_text('[{"id": "skill-1"}]', encoding="utf-8")
    foundry = FoundrySource(root)
    aon = AonSource(aon_dir, foundry=foundry)
    list(foundry.iter_entries())
    list(aon.iter_entries())
    assert build_mod.selection_report_lines(foundry, aon.report) == [
        "Indexed 1 Foundry journal page as rules entries:",
        "  GM Screen          1",
        "Left out 6 Foundry documents and journal pages that are not indexed:",
        "      3 of a type that is not indexed (effect 2, vehicle 1)",
        "      2 journal page not selected",
        "      1 roll table",
        "Could not use 1 Foundry pack file, which is left out:",
        "      1 not valid JSON",
        "Could not use 1 AON cache file; its category is missing from the index:",
        "  trait.json         not valid JSON",
        "Ignored 1 malformed AON document:",
        "  skill              1",
        "Indexed 1 Foundry entry that has no description text (hazard 1)",
    ]


def test_selection_report_is_quiet_when_nothing_was_left_out(tmp_path):
    foundry = FoundrySource(_packs(tmp_path, [BRAVERY]))
    list(foundry.iter_entries())
    assert build_mod.selection_report_lines(foundry) == []


def test_aon_report_counts_the_class_features_foundry_supplies(tmp_path):
    _, report = _aon_kept(
        tmp_path,
        [BRAVERY],
        [{"id": "class-feature-695", "name": "Bravery", "class": "Fighter"}],
    )
    assert build_mod.aon_report_lines(report) == [
        "Left out 1 AON class feature that Foundry supplies for the same class"
    ]
