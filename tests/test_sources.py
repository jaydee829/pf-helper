import json
from pathlib import Path

from pf_helper.ingest.foundry_docs import FoundryDocuments
from pf_helper.ingest.sources import AonSource, FoundrySource
from tests.test_foundry_docs import INITIATE_BELL, item, write_doc

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "foundry"


def test_iter_entries_yields_known_entries():
    src = FoundrySource(FIXTURE_ROOT)
    by_name = {e.name: e for e in src.iter_entries()}
    assert "Frightened" in by_name
    assert "Test Feat" in by_name


def test_folders_file_is_skipped():
    src = FoundrySource(FIXTURE_ROOT)
    names = [e.name for e in src.iter_entries()]
    assert "Cantrip" not in names  # came from _folders.json


def test_entry_fields_are_mapped_and_cleaned():
    src = FoundrySource(FIXTURE_ROOT)
    feat = next(e for e in src.iter_entries() if e.name == "Test Feat")
    assert feat.category == "feat"
    assert feat.level == 4
    assert feat.source_book == "Player Core"
    assert feat.traits == ("general", "skill")
    assert feat.id == "feat:test-feat-abc123"  # slug + Foundry _id for uniqueness
    assert "Sickened 1" in feat.text  # enricher resolved
    assert "@UUID" not in feat.text


def test_condition_level_is_none():
    src = FoundrySource(FIXTURE_ROOT)
    cond = next(e for e in src.iter_entries() if e.name == "Frightened")
    assert cond.level is None
    assert cond.category == "condition"


def test_creature_stats_are_populated():
    src = FoundrySource(FIXTURE_ROOT)
    beast = next(e for e in src.iter_entries() if e.name == "Test Beast")
    assert beast.category == "creature"
    stats = dict(beast.stats)
    assert stats["AC"] == "24"
    assert stats["Saves"] == "Fort +16, Ref +14, Will +11"


def test_foundry_entry_has_aon_search_url():
    src = FoundrySource(FIXTURE_ROOT)
    feat = next(e for e in src.iter_entries() if e.name == "Test Feat")
    assert feat.source_url == "https://2e.aonprd.com/Search.aspx?q=Test+Feat"


AON_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "aon"


def test_aon_source_maps_fields_and_cleans_text():
    src = AonSource(AON_FIXTURE_DIR)
    by_name = {e.name: e for e in src.iter_entries()}
    trait = by_name["Aberration"]
    assert trait.category == "trait"
    assert trait.id == "trait:aberration-trait-1"
    assert trait.source_book == "Core Rulebook"
    assert trait.source_url == "https://2e.aonprd.com/Traits.aspx?ID=1"
    assert "Aberrations are creatures from beyond the planes." in trait.text
    assert "<title" not in trait.text and "[Aberration]" not in trait.text


def test_aon_source_maps_traits_and_level():
    src = AonSource(AON_FIXTURE_DIR)
    ritual = next(e for e in src.iter_entries() if e.name == "Animate Object")
    assert ritual.category == "ritual"
    assert ritual.level == 2
    assert ritual.traits == ("Transmutation", "Uncommon")
    assert ritual.source_url == "https://2e.aonprd.com/Rituals.aspx?ID=1"


def test_aon_source_skips_corrupt_cache_file(tmp_path):
    # Invalid UTF-8 in one category file must be skipped, not crash the build.
    (tmp_path / "trait.json").write_bytes(b"\xff\xfe not valid utf-8")
    (tmp_path / "ritual.json").write_text(
        '[{"id":"ritual-9","name":"Test Ritual","category":"ritual",'
        '"url":"/Rituals.aspx?ID=9","markdown":"A test ritual."}]',
        encoding="utf-8",
    )
    names = [e.name for e in AonSource(tmp_path).iter_entries()]
    assert names == ["Test Ritual"]  # corrupt trait.json skipped, ritual still read


def test_aon_source_url_tolerates_missing_leading_slash(tmp_path):
    (tmp_path / "trait.json").write_text(
        '[{"id":"trait-9","name":"Oddurl","category":"trait",'
        '"url":"Traits.aspx?ID=9","markdown":"x"}]',
        encoding="utf-8",
    )
    entry = next(iter(AonSource(tmp_path).iter_entries()))
    assert entry.source_url == "https://2e.aonprd.com/Traits.aspx?ID=9"


class _FakeLinkIndex:
    def __init__(self, mapping):
        self._m = mapping  # {(category, name): url}

    def url_for(self, category, name):
        return self._m.get((category, name))

    def renames(self):
        return {}


def test_foundry_uses_exact_link_when_index_matches():
    idx = _FakeLinkIndex({("feat", "Test Feat"): "https://2e.aonprd.com/Feats.aspx?ID=99"})
    src = FoundrySource(FIXTURE_ROOT, link_index=idx)
    feat = next(e for e in src.iter_entries() if e.name == "Test Feat")
    assert feat.source_url == "https://2e.aonprd.com/Feats.aspx?ID=99"


def test_foundry_falls_back_to_search_link_when_index_misses():
    idx = _FakeLinkIndex({})  # knows nothing
    src = FoundrySource(FIXTURE_ROOT, link_index=idx)
    cond = next(e for e in src.iter_entries() if e.name == "Frightened")
    assert cond.source_url == "https://2e.aonprd.com/Search.aspx?q=Frightened"


def test_foundry_item_license_comes_from_system_publication():
    feat = next(e for e in FoundrySource(FIXTURE_ROOT).iter_entries() if e.name == "Test Feat")
    assert feat.license == "ORC"


def test_foundry_actor_license_and_source_come_from_details_publication():
    # Creatures and hazards are actors: Foundry keeps their publication block
    # under `system.details`, not beside it as items do.
    by_name = {e.name: e for e in FoundrySource(FIXTURE_ROOT).iter_entries()}
    assert by_name["Test Beast"].license == "ORC"
    assert by_name["Test Beast"].source_book == "Monster Core"
    # The hazard's embedded action is ORC; the hazard itself is what is indexed.
    assert by_name["Test Haunt"].license == "OGL"
    assert by_name["Test Haunt"].source_book == "Pathfinder Bestiary"


def test_foundry_entry_without_a_license_is_unknown():
    cond = next(e for e in FoundrySource(FIXTURE_ROOT).iter_entries() if e.name == "Frightened")
    assert cond.license is None


def test_foundry_rarity_is_a_trait_unless_common(tmp_path):
    # Foundry keeps rarity beside the traits, not among them; left there, "uncommon
    # dwarf feats" finds nothing (#101).
    pack = tmp_path / "pf2e" / "feats"
    pack.mkdir(parents=True)
    for i, rarity in enumerate(["uncommon", "common", "rare", None, 7]):
        doc = {
            "_id": f"id{i}",
            "name": f"Feat {i}",
            "type": "feat",
            "system": {"traits": {"rarity": rarity, "value": ["dwarf"]}},
        }
        (pack / f"feat-{i}.json").write_text(json.dumps(doc), encoding="utf-8")
    assert [e.traits for e in FoundrySource(tmp_path).iter_entries()] == [
        ("uncommon", "dwarf"),
        ("dwarf",),
        ("rare", "dwarf"),
        ("dwarf",),
        ("dwarf",),
    ]


def test_a_spell_s_traditions_are_among_its_traits(tmp_path):
    # Foundry keeps a spell's traditions beside its traits, as it does rarity.
    # Left there, "the rank-3 primal spells" lists nothing (#45).
    # Cut down from spells/spells/rank-3/fireball.json, spells/focus/lay-on-hands.json
    # (a focus spell has no tradition) and spells/rituals/resurrect.json (nor has a ritual).
    pack = tmp_path / "pf2e" / "spells"
    pack.mkdir(parents=True)
    spells = {
        "Fireball": {
            "rarity": "common",
            "traditions": ["arcane", "primal"],
            "value": ["concentrate", "fire", "manipulate"],
        },
        "Lay on Hands": {
            "rarity": "uncommon",
            "traditions": [],
            "value": ["champion", "focus", "healing", "manipulate", "vitality"],
        },
        "Resurrect": {"rarity": "uncommon", "traditions": [], "value": ["healing"]},
        # Shapes the data does not have: what is not a list of names adds
        # nothing, and a tradition is never listed twice.
        "Odd One": {"rarity": "common", "traditions": ["occult", 7, "", "occult"], "value": []},
        "Odd Two": {"rarity": "common", "traditions": "divine", "value": ["divine"]},
        "Odd Three": {"rarity": "common", "traditions": ["divine"], "value": ["divine"]},
    }
    for i, (name, traits) in enumerate(spells.items()):
        doc = {"_id": f"id{i}", "name": name, "type": "spell", "system": {"traits": traits}}
        (pack / f"spell-{i}.json").write_text(json.dumps(doc), encoding="utf-8")
    by_name = {e.name: e for e in FoundrySource(tmp_path).iter_entries()}
    assert by_name["Fireball"].traits == ("concentrate", "fire", "manipulate", "arcane", "primal")
    # The header line stays: it is where a reader of the entry looks for them.
    assert dict(by_name["Fireball"].stats)["Traditions"] == "arcane, primal"
    assert by_name["Lay on Hands"].traits == (
        "uncommon",
        "champion",
        "focus",
        "healing",
        "manipulate",
        "vitality",
    )
    assert by_name["Resurrect"].traits == ("uncommon", "healing")
    assert by_name["Odd One"].traits == ("occult",)
    assert by_name["Odd Two"].traits == ("divine",)
    assert by_name["Odd Three"].traits == ("divine",)


def test_foundry_unrecognised_license_value_is_unknown(tmp_path):
    pack = tmp_path / "pf2e" / "feats"
    pack.mkdir(parents=True)
    for i, value in enumerate(["CC-BY", "", None, 3, "orc"]):
        doc = {
            "_id": f"id{i}",
            "name": f"Feat {i}",
            "type": "feat",
            "system": {"publication": {"license": value, "title": "X"}},
        }
        (pack / f"feat-{i}.json").write_text(json.dumps(doc), encoding="utf-8")
    assert [e.license for e in FoundrySource(tmp_path).iter_entries()] == [None] * 5


def _aon_dir(tmp_path, category, docs):
    for doc in docs:
        doc.setdefault("category", category)
        doc.setdefault("markdown", f"Text of {doc['name']}.")
    (tmp_path / f"{category}.json").write_text(json.dumps(docs), encoding="utf-8")
    return tmp_path


def test_aon_license_follows_the_edition_link(tmp_path):
    _aon_dir(
        tmp_path,
        "language",
        [
            # Legacy and superseded by an entry this cache does not hold.
            {"id": "language-1", "name": "Oldspeak", "remaster_id": ["language-900"]},
            # A remastered entry that replaced a legacy one.
            {"id": "language-2", "name": "Fey", "legacy_id": ["language-901"]},
            # Neither link: nothing in the data says which licence it is under.
            {"id": "language-3", "name": "Tanuki"},
            # AON's "0" placeholder is not a link to anything.
            {"id": "language-4", "name": "Wayang", "remaster_id": ["0"]},
        ],
    )
    licenses = {e.name: e.license for e in AonSource(tmp_path).iter_entries()}
    assert licenses == {"Oldspeak": "OGL", "Fey": "ORC", "Tanuki": None, "Wayang": None}


def _aon_entries(tmp_path, docs_by_category):
    for category, docs in docs_by_category.items():
        _aon_dir(tmp_path, category, docs)
    src = AonSource(tmp_path)
    return {e.id: e for e in src.iter_entries()}, src.report


def test_aon_superseded_duplicate_is_left_out(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {
            "trait": [
                {"id": "trait-1", "name": "Aberration", "remaster_id": ["trait-500"]},
                {"id": "trait-500", "name": "Aberration", "legacy_id": ["trait-1"]},
            ]
        },
    )
    assert list(entries) == ["trait:aberration-trait-500"]
    assert entries["trait:aberration-trait-500"].former_names == ()
    assert report.skipped == {"trait": 1}
    assert report.duplicates == {"trait": 1} and not report.renamed


def test_aon_name_differing_only_in_case_or_punctuation_is_a_duplicate(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {
            "heritage": [
                {"id": "heritage-1", "name": "Fey-Touched Gnome", "remaster_id": ["heritage-2"]},
                {"id": "heritage-2", "name": "Fey-touched Gnome"},
            ]
        },
    )
    assert [e.former_names for e in entries.values()] == [()]
    assert report.duplicates == {"heritage": 1}


def test_aon_renamed_entry_keeps_its_old_name_on_the_replacement(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {
            "trait": [
                {"id": "trait-10", "name": "Metamagic", "remaster_id": ["trait-600"]},
                {"id": "trait-600", "name": "Spellshape", "legacy_id": ["trait-10"]},
            ],
            "archetype": [
                # Two legacy entries folded into one.
                {"id": "archetype-1", "name": "Hellknight Armiger", "remaster_id": ["archetype-9"]},
                {
                    "id": "archetype-2",
                    "name": "Hellknight Signifer",
                    "remaster_id": ["archetype-9"],
                },
                {"id": "archetype-9", "name": "Hellknight"},
            ],
        },
    )
    assert {e.name: e.former_names for e in entries.values()} == {
        "Spellshape": ("Metamagic",),
        "Hellknight": ("Hellknight Armiger", "Hellknight Signifer"),
    }
    assert report.renamed == {"trait": 1, "archetype": 2}
    assert report.former_names == {"trait": 1, "archetype": 2}
    # The legacy text itself is gone.
    assert not any("Metamagic" == e.name for e in entries.values())


def test_aon_former_name_never_shadows_a_live_entry_of_that_name(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {
            "domain": [
                # Legacy "Void" became "Nothingness", but a different, current
                # domain is called "Void" today.
                {"id": "domain-1", "name": "Void", "remaster_id": ["domain-50"]},
                {"id": "domain-50", "name": "Nothingness"},
                {"id": "domain-60", "name": "Void"},
            ]
        },
    )
    assert {e.name: e.former_names for e in entries.values()} == {"Nothingness": (), "Void": ()}
    assert report.renamed == {"domain": 1} and not report.former_names


def test_aon_former_name_shared_by_two_replacements_is_dropped(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {
            "curse": [
                {"id": "curse-1", "name": "Old Hex", "remaster_id": ["curse-10"]},
                {"id": "curse-2", "name": "Old Hex", "remaster_id": ["curse-11"]},
                {"id": "curse-10", "name": "Hex of Ash"},
                {"id": "curse-11", "name": "Hex of Salt"},
            ]
        },
    )
    assert all(e.former_names == () for e in entries.values())
    assert not report.former_names


def test_aon_rules_sections_get_no_former_names(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {
            "rules": [
                {"id": "rules-1", "name": "Rolling Initiative", "remaster_id": ["rules-9"]},
                {"id": "rules-9", "name": "Starting Encounters"},
            ]
        },
    )
    assert [(e.name, e.former_names) for e in entries.values()] == [("Starting Encounters", ())]
    assert report.skipped == {"rules": 1}


def test_aon_legacy_entry_without_a_replacement_in_the_caches_is_kept_as_ogl(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {
            "ritual": [
                # The replacement is in a category this source does not fetch.
                {"id": "ritual-1", "name": "Planar Rite", "remaster_id": ["spell-77"]},
                # The replacement is itself superseded, so it is not in the index.
                {"id": "ritual-2", "name": "Old Rite", "remaster_id": ["ritual-3"]},
                {"id": "ritual-3", "name": "Newer Rite", "remaster_id": ["spell-78"]},
            ]
        },
    )
    assert {e.name: e.license for e in entries.values()} == {
        "Planar Rite": "OGL",
        "Old Rite": "OGL",
        "Newer Rite": "OGL",
    }
    assert report.kept_legacy == {"ritual": 3} and not report.skipped


def test_aon_zero_placeholder_is_not_a_replacement(tmp_path):
    entries, report = _aon_entries(
        tmp_path,
        {"language": [{"id": "language-1", "name": "Tanuki", "remaster_id": ["0"]}]},
    )
    assert [e.name for e in entries.values()] == ["Tanuki"]
    assert not report.skipped and not report.kept_legacy


def test_aon_legacy_class_feature_is_matched_within_its_remastered_class(tmp_path):
    # AON points a legacy class feature at the remastered *class*, which this
    # source never fetches, so the match is by class and feature name.
    entries, report = _aon_entries(
        tmp_path,
        {
            "class-feature": [
                {
                    "id": "class-feature-1",
                    "name": "Alchemy",
                    "class": "Alchemist",
                    "remaster_id": ["class-56"],
                },
                {
                    "id": "class-feature-2",
                    "name": "Alertness",
                    "class": "Alchemist",
                    "remaster_id": ["class-56"],
                },
                {
                    "id": "class-feature-300",
                    "name": "Alchemy",
                    "class": "Alchemist",
                    "legacy_id": ["class-1"],
                },
                # Same feature name in another class is not a replacement.
                {
                    "id": "class-feature-400",
                    "name": "Alertness",
                    "class": "Fighter",
                    "legacy_id": ["class-7"],
                },
            ]
        },
    )
    kept = {(e.name, e.id.rsplit("-", 1)[-1], e.license) for e in entries.values()}
    assert kept == {
        ("Alchemy", "300", "ORC"),
        ("Alertness", "2", "OGL"),
        ("Alertness", "400", "ORC"),
    }
    assert report.duplicates == {"class-feature": 1}
    assert report.kept_legacy == {"class-feature": 1}


def test_aon_report_is_reset_between_passes(tmp_path):
    _aon_dir(
        tmp_path,
        "trait",
        [
            {"id": "trait-1", "name": "Aberration", "remaster_id": ["trait-500"]},
            {"id": "trait-500", "name": "Aberration"},
        ],
    )
    src = AonSource(tmp_path)
    list(src.iter_entries())
    list(src.iter_entries())
    assert src.report.skipped == {"trait": 1}


def test_aon_malformed_documents_are_ignored(tmp_path):
    (tmp_path / "trait.json").write_text(
        json.dumps(
            [
                "not a dict",
                {"id": "trait-1", "category": "trait"},
                {"id": 7, "name": "Numeric Id", "category": "trait"},
                {"id": "trait-2", "name": "Good", "category": "trait", "remaster_id": "junk"},
            ]
        ),
        encoding="utf-8",
    )
    assert [e.name for e in AonSource(tmp_path).iter_entries()] == ["Good"]


def _foundry_pack(tmp_path, docs):
    pack = tmp_path / "pf2e" / "spells"
    pack.mkdir(parents=True)
    for i, (doc_type, name) in enumerate(docs):
        doc = {"_id": f"id{i}", "name": name, "type": doc_type, "system": {}}
        (pack / f"doc-{i}.json").write_text(json.dumps(doc), encoding="utf-8")
    return tmp_path


class _RenameIndex(_FakeLinkIndex):
    def __init__(self, renames):
        super().__init__({})
        self._renames = renames

    def renames(self):
        return self._renames


def test_foundry_entry_gets_its_former_name_from_the_link_index(tmp_path):
    root = _foundry_pack(tmp_path, [("spell", "Force Barrage"), ("spell", "Heal")])
    src = FoundrySource(root, _RenameIndex({("spell", "force-barrage"): ("Magic Missile",)}))
    assert {e.name: e.former_names for e in src.iter_entries()} == {
        "Force Barrage": ("Magic Missile",),
        "Heal": (),
    }
    assert src.former_names == {"spell": 1}
    assert not src.former_names_skipped


def test_foundry_old_name_that_is_still_an_entry_is_not_a_former_name(tmp_path):
    # Foundry ships the legacy Acid Arrow beside the remastered Acid Grip.
    root = _foundry_pack(tmp_path, [("spell", "Acid Grip"), ("spell", "Acid Arrow")])
    src = FoundrySource(root, _RenameIndex({("spell", "acid-grip"): ("Acid Arrow", "Old Grip")}))
    assert {e.name: e.former_names for e in src.iter_entries()} == {
        "Acid Grip": ("Old Grip",),
        "Acid Arrow": (),
    }
    assert src.former_names_skipped["old name is still an entry"] == 1


def test_foundry_former_name_needs_exactly_one_entry_with_the_current_name(tmp_path):
    root = _foundry_pack(
        tmp_path,
        [("npc", "Orc Scrapper"), ("npc", "Orc Scrapper"), ("spell", "Calm")],
    )
    src = FoundrySource(
        root,
        _RenameIndex(
            {
                ("creature", "orc-scrapper"): ("Orc Brute",),
                ("creature", "cinder-dragon"): ("Red Dragon",),
                # Right name, wrong category.
                ("feat", "calm"): ("Calm Emotions",),
            }
        ),
    )
    assert all(e.former_names == () for e in src.iter_entries())
    assert src.former_names_skipped == {
        "current name not unique in Foundry": 1,
        "current name not in Foundry": 2,
    }
    assert not src.former_names


def _class_links(tmp_path, docs):
    from pf_helper.ingest.aon_links import build_link_index

    links = tmp_path / "links"
    links.mkdir()
    (links / "class.json").write_text(json.dumps(docs), encoding="utf-8")
    return build_link_index(links)


_CHAMPION_LINKS = [
    {"id": "class-56", "name": "Champion", "url": "/Classes.aspx?ID=56"},
    {"id": "class-57", "name": "Cleric", "url": "/Classes.aspx?ID=57"},
    {"id": "class-4", "name": "Champion", "url": "/Classes.aspx?ID=4", "remaster_id": ["class-56"]},
]

_CHAMPION_FEATURES = [
    # Kept: the remastered Champion has no feature called Divine Ally.
    {
        "id": "class-feature-1",
        "name": "Divine Ally",
        "class": "Champion",
        "remaster_id": ["class-56"],
    },
    # Left out: the remastered class has a feature of the same name.
    {
        "id": "class-feature-2",
        "name": "Deity and Cause",
        "class": "Champion",
        "remaster_id": ["class-56"],
    },
    {"id": "class-feature-3", "name": "Deity and Cause", "class": "Champion"},
]


def test_kept_legacy_class_feature_points_at_its_remastered_class(tmp_path):
    aon = tmp_path / "aon"
    aon.mkdir()
    _aon_dir(aon, "class-feature", [dict(d) for d in _CHAMPION_FEATURES])
    src = AonSource(aon, _class_links(tmp_path, _CHAMPION_LINKS))
    entries = {e.name: e for e in src.iter_entries()}
    assert set(entries) == {"Divine Ally", "Deity and Cause"}
    pointer = entries["Divine Ally"].remastered_in
    assert (pointer.name, pointer.category, pointer.source_url) == (
        "Champion",
        "class",
        "https://2e.aonprd.com/Classes.aspx?ID=56",
    )
    # The legacy text is still there, still marked legacy, and not an alias.
    assert entries["Divine Ally"].license == "OGL"
    assert entries["Divine Ally"].former_names == ()
    assert entries["Deity and Cause"].remastered_in is None
    assert entries["Deity and Cause"].former_names == ()
    assert src.report.kept_legacy == {"class-feature": 1}
    assert not src.report.pointer_unresolved


def test_kept_legacy_entry_has_no_pointer_without_a_link_index(tmp_path):
    _aon_dir(tmp_path, "class-feature", [dict(d) for d in _CHAMPION_FEATURES])
    src = AonSource(tmp_path)
    entries = {e.name: e for e in src.iter_entries()}
    assert entries["Divine Ally"].remastered_in is None
    assert sum(src.report.pointer_unresolved.values()) == 1


def test_pointer_needs_exactly_one_live_target(tmp_path):
    aon = tmp_path / "aon"
    aon.mkdir()
    _aon_dir(
        aon,
        "class-feature",
        [
            # Its target is not a live entry in the link cache.
            {"id": "class-feature-1", "name": "Gone", "class": "X", "remaster_id": ["class-999"]},
            # Its target is itself a superseded entry.
            {"id": "class-feature-2", "name": "Stale", "class": "X", "remaster_id": ["class-4"]},
            # Two different targets: nothing says which one to read.
            {
                "id": "class-feature-3",
                "name": "Split",
                "class": "X",
                "remaster_id": ["class-56", "class-57"],
            },
            # AON's placeholder is not a link, so there is nothing to resolve or count.
            {"id": "class-feature-4", "name": "Never", "class": "X", "remaster_id": ["0"]},
        ],
    )
    src = AonSource(aon, _class_links(tmp_path, _CHAMPION_LINKS))
    entries = {e.name: e for e in src.iter_entries()}
    assert set(entries) == {"Gone", "Stale", "Split", "Never"}
    assert all(e.remastered_in is None for e in entries.values())
    assert sum(src.report.pointer_unresolved.values()) == 3
    assert len(src.report.pointer_unresolved) == 2


def _glossary_pack(root, name: str, key: str) -> None:
    pack = root / "pf2e" / "bestiary-ability-glossary-srd"
    pack.mkdir(parents=True, exist_ok=True)
    doc = {
        "_id": f"id{name.replace(' ', '')}",
        "name": name,
        "type": "action",
        "system": {"description": {"value": f"<p>@Localize[{key}]</p>"}},
    }
    (pack / f"{name.lower().replace(' ', '-')}.json").write_text(json.dumps(doc), encoding="utf-8")


def test_foundry_description_that_is_only_a_translation_key_gets_its_text(tmp_path):
    # bestiary-ability-glossary-srd/all-around-vision.json
    key = "PF2E.NPC.Abilities.Glossary.AllAroundVision"
    _glossary_pack(tmp_path, "All-Around Vision", key)
    table = {
        key: "<p>This monster can see in all directions simultaneously and "
        "therefore can't be flanked.</p>"
    }
    source = FoundrySource(tmp_path, translations=table)
    (entry,) = source.iter_entries()
    assert entry.text == (
        "This monster can see in all directions simultaneously and therefore can't be flanked."
    )
    assert source.missing_translations == {}


def test_foundry_translation_key_without_a_table_is_never_empty_text(tmp_path):
    key = "PF2E.NPC.Abilities.Glossary.AllAroundVision"
    _glossary_pack(tmp_path, "All-Around Vision", key)
    source = FoundrySource(tmp_path)
    (entry,) = source.iter_entries()
    assert entry.text == "All Around Vision"
    assert source.missing_translations == {key: 1}


def test_foundry_missing_translations_are_counted_per_pass(tmp_path):
    _glossary_pack(tmp_path, "Aura", "PF2E.NPC.Abilities.Glossary.Aura")
    source = FoundrySource(tmp_path, translations={"PF2E.Other": "x"})
    list(source.iter_entries())
    list(source.iter_entries())
    assert source.missing_translations == {"PF2E.NPC.Abilities.Glossary.Aura": 1}


def test_foundry_missing_translations_include_keys_inside_other_translations(tmp_path):
    _glossary_pack(tmp_path, "Aura", "PF2E.NPC.Abilities.Glossary.Aura")
    table = {"PF2E.NPC.Abilities.Glossary.Aura": "<p>As @Localize[PF2E.Shared.Emanation].</p>"}
    source = FoundrySource(tmp_path, translations=table)
    (entry,) = source.iter_entries()
    assert entry.text == "As Emanation."
    assert source.missing_translations == {"PF2E.Shared.Emanation": 1}


# --- @Embed (issue #24) ---

BELL_UUID = "Compendium.pf2e.class-features.Item.M0UnQTqofeg1npcl"


def _bell_implement(root: Path) -> None:
    # equipment/bell-implement.json: the description is nothing but an embed.
    html = f"<p>@Embed[{BELL_UUID} inline]</p>"
    write_doc(root, "equipment", item("f0A1zqCFiUJuXc9U", "Bell Implement", html, "equipment"))
    write_doc(root, "class-features", INITIATE_BELL)


def test_foundry_description_that_is_only_an_embed_gets_the_embedded_text(tmp_path):
    _bell_implement(tmp_path)
    source = FoundrySource(tmp_path, documents=FoundryDocuments(tmp_path / "pf2e"))
    entries = {e.name: e for e in source.iter_entries()}
    assert entries["Bell Implement"].text == entries["Initiate Benefit (Bell)"].text
    assert entries["Bell Implement"].text.startswith("You can use your bell implement")
    assert source.unresolved_documents == {}


def test_foundry_embed_without_documents_is_never_empty_text_and_is_counted(tmp_path):
    _bell_implement(tmp_path)
    source = FoundrySource(tmp_path)
    list(source.iter_entries())
    entries = {e.name: e for e in source.iter_entries()}
    assert entries["Bell Implement"].text == "M0UnQTqofeg1npcl"
    # Counted per pass, not added up over two.
    assert source.unresolved_documents == {f"{BELL_UUID} (no Foundry documents to look in)": 1}


def test_foundry_translation_missing_inside_an_embedded_document_is_counted(tmp_path):
    html = f"<p>@Embed[{BELL_UUID} inline]</p>"
    write_doc(tmp_path, "equipment", item("f0A1zqCFiUJuXc9U", "Bell Implement", html, "equipment"))
    write_doc(
        tmp_path,
        "class-features",
        item("M0UnQTqofeg1npcl", "Initiate Benefit (Bell)", "@Localize[PF2E.Gone]", "effect"),
    )
    source = FoundrySource(tmp_path, documents=FoundryDocuments(tmp_path / "pf2e"))
    (entry,) = source.iter_entries()
    assert entry.text == "Gone"
    assert source.missing_translations == {"PF2E.Gone": 1}


def test_foundry_journal_page_names_the_features_it_embeds_instead_of_repeating_them(tmp_path):
    # journals/classes.json, Magus: each feature is a heading over an embed.
    # The features are entries of their own, so the page points at them.
    spellstrike = item(
        "KVj5ofUwu3VJSrVw",
        "Spellstrike",
        "<p>You've learned the fundamental magus technique.</p>",
        "feat",
        category="classfeature",
        level={"value": 1},
    )
    uuid = "Compendium.pf2e.class-features.Item.KVj5ofUwu3VJSrVw"
    gone = "Compendium.pf2e.class-features.Item.09iL38CZZEa0q0Mt"
    journal = {
        "_id": "kiG1ICrzPzjHzlpW",
        "name": "Classes",
        "pages": [
            {
                "_id": "YVoyzV9v4QyP2UIC",
                "name": "Magus",
                "type": "text",
                "text": {
                    "content": f"<h2>Spellstrike</h2><p>@Embed[{uuid} inline hr=false]</p>"
                    f"<h2>Arcane Cascade</h2><p>@Embed[{gone} inline hr=false]</p>"
                },
            }
        ],
    }
    write_doc(tmp_path, "journals", journal)
    write_doc(tmp_path, "class-features", spellstrike)
    source = FoundrySource(tmp_path, documents=FoundryDocuments(tmp_path / "pf2e"))
    entries = {e.name: e for e in source.iter_entries()}
    assert entries["Classes: Magus"].text == (
        "Spellstrike\n\nSee the class feature Spellstrike.\n\nArcane Cascade\n\n09iL38CZZEa0q0Mt"
    )
    assert entries["Spellstrike"].category == "class-feature"
    assert source.unresolved_documents == {f"{gone} (no such document in pack class-features)": 1}


def test_foundry_reads_each_pack_file_once_when_the_embedded_pack_comes_first(
    tmp_path, monkeypatch
):
    # Packs are read in name order; class-features is before equipment, so by
    # the time the implement asks for its feature the file has been read.
    _bell_implement(tmp_path)
    reads: list[Path] = []

    def counting(original):
        def read(self, *args, **kwargs):
            reads.append(self)
            return original(self, *args, **kwargs)

        return read

    # The source reads bytes and the document lookup reads text.
    monkeypatch.setattr(Path, "read_text", counting(Path.read_text))
    monkeypatch.setattr(Path, "read_bytes", counting(Path.read_bytes))
    source = FoundrySource(tmp_path, documents=FoundryDocuments(tmp_path / "pf2e"))
    entries = {e.name: e for e in source.iter_entries()}
    assert entries["Bell Implement"].text.startswith("You can use your bell implement")
    assert len(reads) == 2


def test_foundry_embed_of_a_document_in_a_later_pack_is_resolved(tmp_path):
    html = f"<p>@Embed[{BELL_UUID} inline]</p>"
    write_doc(tmp_path, "actions", item("f0A1zqCFiUJuXc9U", "Ring It", html))
    write_doc(tmp_path, "class-features", INITIATE_BELL)
    source = FoundrySource(tmp_path, documents=FoundryDocuments(tmp_path / "pf2e"))
    entries = {e.name: e for e in source.iter_entries()}
    assert entries["Ring It"].text.startswith("You can use your bell implement")
    # A second pass starts from the files again, not from the first pass's documents.
    (tmp_path / "pf2e" / "class-features" / "M0UnQTqofeg1npcl.json").unlink()
    entries = {e.name: e for e in source.iter_entries()}
    assert entries["Ring It"].text == "M0UnQTqofeg1npcl"


# --- Creatures and hazards keep their text outside `system.description` (issue #87) ---

GRAB_KEY = "PF2E.NPC.Abilities.Glossary.Grab"
ANTIMAGIC_KEY = "PF2E.NPC.Abilities.Glossary.GolemAntimagic"
GLOSSARY_TEXT = {
    GRAB_KEY: "<p>The monster automatically Grabs the target.</p>",
    ANTIMAGIC_KEY: "<p>A golem is immune to spells and magical abilities.</p>",
}


def _ability(name: str, html: str, cost: int | None = None) -> dict:
    return {
        "_id": f"id{name}",
        "name": name,
        "type": "action",
        "system": {
            "actionType": {"value": "action" if cost else "passive"},
            "actions": {"value": cost},
            "category": "offensive",
            "description": {"value": html},
            "traits": {"value": []},
        },
    }


# pathfinder-monster-core/giant-octopus.json, cut down; the golem's ability is
# from pathfinder-bestiary/stone-golem.json.
OCTOPUS = {
    "_id": "octopus1",
    "name": "Giant Octopus",
    "type": "npc",
    "items": [
        {
            "_id": "arm",
            "name": "Arm",
            "type": "melee",
            "system": {
                "attackEffects": {"value": ["grab"]},
                "bonus": {"value": 18},
                "damageRolls": {"a": {"damage": "2d8+7", "damageType": "bludgeoning"}},
                "description": {"value": ""},
                "traits": {"value": ["agile", "reach-15"]},
            },
        },
        _ability("Grab", f"<p>@Localize[{GRAB_KEY}]</p>", 1),
        _ability("Antimagic", f"<p>harmed by cold</p><p>@Localize[{ANTIMAGIC_KEY}]</p>"),
        {"_id": "lore", "name": "Ocean Lore", "type": "lore", "system": {"mod": {"value": 12}}},
    ],
    "system": {
        "attributes": {"ac": {"value": 27}, "hp": {"max": 135}},
        "details": {
            "level": {"value": 8},
            "privateNotes": "<p>Corrected per the org play server.</p>",
            "publicNotes": "<p>Giant octopuses are crafty hunters.</p>",
        },
        "skills": {"athletics": {"base": 20}},
    },
}


def test_creature_text_is_its_notes_and_what_its_items_say_it_can_do(tmp_path):
    write_doc(tmp_path, "pathfinder-monster-core", OCTOPUS)
    _glossary_pack(tmp_path, "Grab", GRAB_KEY)
    source = FoundrySource(tmp_path, translations=GLOSSARY_TEXT)
    octopus = next(e for e in source.iter_entries() if e.category == "creature")
    # Grab is an entry of its own (the glossary pack has it), so the octopus
    # names it; nothing else in the index has the golem's rule, so that stays.
    assert octopus.text == (
        "Melee [Single Action] Arm +18 [+14/+10] (agile, reach 15 feet), "
        "Damage 2d8+7 bludgeoning plus Grab\n\n"
        "Grab [Single Action]\n\n"
        "Antimagic\nharmed by cold\nA golem is immune to spells and magical abilities.\n\n"
        "Giant octopuses are crafty hunters."
    )
    assert dict(octopus.stats)["Skills"] == "Athletics +20, Ocean Lore +12"
    assert source.no_description == {}


def test_creature_glossary_ability_keeps_its_text_when_the_glossary_is_not_indexed(tmp_path):
    write_doc(tmp_path, "pathfinder-monster-core", OCTOPUS)
    source = FoundrySource(tmp_path, translations=GLOSSARY_TEXT)
    (octopus,) = source.iter_entries()
    assert "Grab [Single Action]\nThe monster automatically Grabs the target." in octopus.text


def test_hazard_text_is_its_details_and_its_items(tmp_path):
    # hazards/hidden-pit.json
    pit = {
        "_id": "BHq5wpQU8hQEke8D",
        "name": "Hidden Pit",
        "type": "hazard",
        "items": [
            _ability(
                "Pitfall",
                "<p><strong>Trigger</strong> A creature walks onto the trapdoor.</p>\n<hr />\n"
                "<p><strong>Effect</strong> The triggering creature falls in and takes falling "
                "damage (typically @Damage[10[bludgeoning]|options:fall-damage] damage).</p>",
            )
        ],
        "system": {
            "attributes": {"stealth": {"value": 8}},
            "details": {
                "description": "<p>A wooden trapdoor covers a pit.</p>",
                "disable": "@Check[thievery|dc:12|name:Remove the Trapdoor] to remove the trapdoor",
                "isComplex": False,
                "reset": "<p>The trapdoor must be reset manually.</p>",
                "routine": "",
            },
        },
    }
    write_doc(tmp_path, "hazards", pit)
    source = FoundrySource(tmp_path)
    (entry,) = source.iter_entries()
    assert entry.text == (
        "A wooden trapdoor covers a pit.\n\n"
        "Disable DC 12 Thievery to remove the trapdoor\n\n"
        "Pitfall\n"
        "Trigger A creature walks onto the trapdoor.\n"
        "Effect The triggering creature falls in and takes falling damage (typically 10 "
        "bludgeoning damage).\n\n"
        "Reset The trapdoor must be reset manually."
    )
    assert dict(entry.stats)["Stealth"] == "DC 18"
    assert source.no_description == {}


def test_only_an_entry_with_no_text_at_all_counts_as_having_no_description(tmp_path):
    # equipment/agate.json: a gem is a name and a price.
    agate = item("agate1", "Agate", "", "treasure", price={"value": {"sp": 5}})
    write_doc(tmp_path, "equipment", agate)
    write_doc(tmp_path, "pathfinder-monster-core", OCTOPUS)
    source = FoundrySource(tmp_path)
    entries = {e.name: e for e in source.iter_entries()}
    assert entries["Agate"].text == ""
    assert dict(entries["Agate"].stats) == {"Price": "5 sp"}
    assert source.no_description == {"equipment": 1}


def test_weapon_entry_has_its_statistics_and_its_activation_cost_in_words(tmp_path):
    # equipment/shears.json has no description: it used to be a name and a
    # price. equipment/alchemists-fire-lesser.json read "Activate A Strike".
    shears = item(
        "Vnn4WdMQXXEaKnhV",
        "Shears",
        "",
        "weapon",
        baseItem="shears",
        bulk={"value": 0.1},
        category="simple",
        damage={"damageType": "slashing", "dice": 1, "die": "d4"},
        group="knife",
        level={"value": 0},
        price={"value": {"sp": 5}},
        range=None,
        reload={"value": None},
        traits={"rarity": "uncommon", "value": ["deadly-d8", "finesse", "versatile-p"]},
        usage={"value": "held-in-one-hand"},
    )
    fire = item(
        "fire1",
        "Alchemist's Fire (Lesser)",
        '<p><strong>Activate</strong> <span class="action-glyph">A</span> Strike</p>',
        "weapon",
        baseItem="alchemical-bomb",
        damage={"damageType": "fire", "dice": 1, "die": "d8"},
    )
    write_doc(tmp_path, "equipment", shears)
    write_doc(tmp_path, "equipment", fire)
    entries = {e.name: e for e in FoundrySource(tmp_path).iter_entries()}
    assert entries["Shears"].stats == (
        ("Level", "0"),
        ("Price", "5 sp"),
        ("Damage", "1d4 slashing"),
        ("Bulk", "0.1"),
        ("Hands", "1"),
        ("Category", "simple"),
        ("Group", "knife"),
        ("Weapon Traits", "deadly d8, finesse, versatile P"),
    )
    fire_entry = entries["Alchemist's Fire (Lesser)"]
    assert fire_entry.text == "Activate [Single Action] Strike"
    assert dict(fire_entry.stats) == {"Damage": "1d8 fire", "Base Weapon": "alchemical bomb"}
