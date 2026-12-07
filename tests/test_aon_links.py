import json

from pf_helper.ingest.aon_links import build_link_index


def _write(dirpath, category, docs):
    (dirpath / f"{category}.json").write_text(json.dumps(docs), encoding="utf-8")


def test_unique_name_maps_to_exact_url(tmp_path):
    _write(tmp_path, "creature", [{"name": "Goblin Warrior", "url": "/Monsters.aspx?ID=1"}])
    idx = build_link_index(tmp_path)
    assert idx.url_for("creature", "Goblin Warrior") == "https://2e.aonprd.com/Monsters.aspx?ID=1"


def test_remaster_preferred_over_legacy(tmp_path):
    _write(
        tmp_path,
        "creature",
        [
            {"name": "Arbiter", "url": "/Monsters.aspx?ID=6", "remaster_id": ["creature-2791"]},
            {"name": "Arbiter", "url": "/Monsters.aspx?ID=2791"},
        ],
    )
    idx = build_link_index(tmp_path)
    assert idx.url_for("creature", "Arbiter") == "https://2e.aonprd.com/Monsters.aspx?ID=2791"


def test_ambiguous_after_remaster_filter_returns_none(tmp_path):
    _write(
        tmp_path,
        "creature",
        [
            {"name": "Python", "url": "/Monsters.aspx?ID=10"},
            {"name": "Python", "url": "/Monsters.aspx?ID=11"},
        ],
    )
    idx = build_link_index(tmp_path)
    assert idx.url_for("creature", "Python") is None


def test_unknown_name_and_category_return_none(tmp_path):
    _write(tmp_path, "spell", [{"name": "Heal", "url": "/Spells.aspx?ID=1"}])
    idx = build_link_index(tmp_path)
    assert idx.url_for("spell", "Fireball") is None
    assert idx.url_for("feat", "Heal") is None


def test_normalization_matches_varied_casing_and_spacing(tmp_path):
    _write(tmp_path, "spell", [{"name": "Heal", "url": "/Spells.aspx?ID=1"}])
    idx = build_link_index(tmp_path)
    assert idx.url_for("spell", "  heal ") == "https://2e.aonprd.com/Spells.aspx?ID=1"


def test_empty_dir_is_safe(tmp_path):
    idx = build_link_index(tmp_path)
    assert idx.url_for("creature", "Anything") is None


def test_heritage_entries_indexed_under_ancestry(tmp_path):
    _write(tmp_path, "ancestry", [{"name": "Elf", "url": "/Ancestries.aspx?ID=1"}])
    _write(tmp_path, "heritage", [{"name": "Versatile Heritage", "url": "/Heritages.aspx?ID=5"}])
    idx = build_link_index(tmp_path)
    # Foundry puts heritages in the 'ancestry' category; both resolve under it.
    assert idx.url_for("ancestry", "Elf") == "https://2e.aonprd.com/Ancestries.aspx?ID=1"
    assert (
        idx.url_for("ancestry", "Versatile Heritage") == "https://2e.aonprd.com/Heritages.aspx?ID=5"
    )


def test_heritage_in_link_categories():
    from pf_helper.ingest.aon_links import AON_LINK_CATEGORIES

    assert "heritage" in AON_LINK_CATEGORIES  # so the fetch loop pulls heritage.json


def test_zero_placeholder_remaster_id_is_not_treated_as_superseded(tmp_path):
    # AON writes remaster_id ["0"] on legacy entries that were never replaced.
    # Foundry still ships them, so they need their exact link.
    _write(
        tmp_path,
        "feat",
        [{"name": "Necrotic Infusion", "url": "/Feats.aspx?ID=280", "remaster_id": ["0"]}],
    )
    idx = build_link_index(tmp_path)
    assert idx.url_for("feat", "Necrotic Infusion") == "https://2e.aonprd.com/Feats.aspx?ID=280"


def test_renames_pair_a_legacy_name_with_its_remaster_name(tmp_path):
    _write(
        tmp_path,
        "spell",
        [
            {"name": "Magic Missile", "url": "/Spells.aspx?ID=180", "remaster_id": ["spell-1536"]},
            {"name": "Force Barrage", "url": "/Spells.aspx?ID=1536"},
            # Same name in both editions: not a rename.
            {"name": "Heal", "url": "/Spells.aspx?ID=148", "remaster_id": ["spell-1550"]},
            {"name": "Heal", "url": "/Spells.aspx?ID=1550"},
        ],
    )
    assert build_link_index(tmp_path).renames() == {("spell", "force-barrage"): ("Magic Missile",)}


def test_renames_use_an_explicit_id_when_the_cache_has_one(tmp_path):
    # A cache fetched with `id` in the projection; the url number is not used.
    _write(
        tmp_path,
        "condition",
        [
            {
                "id": "condition-16",
                "name": "Flat-Footed",
                "url": "/Conditions.aspx?ID=999",
                "remaster_id": ["condition-58"],
            },
            {"id": "condition-58", "name": "Off-Guard", "url": "/Conditions.aspx?ID=111"},
        ],
    )
    assert build_link_index(tmp_path).renames() == {("condition", "off-guard"): ("Flat-Footed",)}


def test_renames_join_creature_ids_across_monster_and_npc_pages(tmp_path):
    _write(
        tmp_path,
        "creature",
        [
            {"name": "Granny Hu", "url": "/NPCs.aspx?ID=2735", "remaster_id": ["creature-4652"]},
            {"name": "Auntie Hu", "url": "/Monsters.aspx?ID=4652"},
        ],
    )
    assert build_link_index(tmp_path).renames() == {("creature", "auntie-hu"): ("Granny Hu",)}


def test_renamed_heritage_is_filed_under_foundrys_ancestry_category(tmp_path):
    _write(
        tmp_path,
        "heritage",
        [
            {"name": "Half-Elf", "url": "/Heritages.aspx?ID=1", "remaster_id": ["heritage-90"]},
            {"name": "Aiuvarin", "url": "/Heritages.aspx?ID=90"},
        ],
    )
    assert build_link_index(tmp_path).renames() == {("ancestry", "aiuvarin"): ("Half-Elf",)}


def test_old_name_that_became_two_different_entries_is_not_a_rename(tmp_path):
    _write(
        tmp_path,
        "feat",
        [
            {"name": "Empyreal Blessing", "url": "/Feats.aspx?ID=1", "remaster_id": ["feat-10"]},
            {"name": "Empyreal Blessing", "url": "/Feats.aspx?ID=2", "remaster_id": ["feat-11"]},
            {"name": "Extraplanar Supplication", "url": "/Feats.aspx?ID=10"},
            {"name": "Celestial Magic", "url": "/Feats.aspx?ID=11"},
            # Several old names folding into one entry is fine.
            {"name": "Razor Claws", "url": "/Feats.aspx?ID=3", "remaster_id": ["feat-12"]},
            {"name": "Sharp Fangs", "url": "/Feats.aspx?ID=4", "remaster_id": ["feat-12"]},
            {"name": "Iruxi Armaments", "url": "/Feats.aspx?ID=12"},
        ],
    )
    assert build_link_index(tmp_path).renames() == {
        ("feat", "iruxi-armaments"): ("Razor Claws", "Sharp Fangs")
    }


def test_rename_needs_a_live_replacement_in_the_cache(tmp_path):
    _write(
        tmp_path,
        "spell",
        [
            # Replaced by a ritual, which the link cache does not hold.
            {"name": "Planar Binding", "url": "/Spells.aspx?ID=1", "remaster_id": ["ritual-70"]},
            # AON's placeholder for "never replaced".
            {"name": "Old Spell", "url": "/Spells.aspx?ID=2", "remaster_id": ["0"]},
            # The replacement is itself superseded.
            {"name": "First Name", "url": "/Spells.aspx?ID=3", "remaster_id": ["spell-4"]},
            {"name": "Second Name", "url": "/Spells.aspx?ID=4", "remaster_id": ["spell-5000"]},
        ],
    )
    assert build_link_index(tmp_path).renames() == {}


def test_unreplaced_legacy_entry_does_not_make_a_current_entrys_link_ambiguous(tmp_path):
    # The legacy Aasimar ancestry was never replaced as an ancestry; today's
    # Aasimar is a heritage, and Foundry files both under 'ancestry'.
    _write(
        tmp_path,
        "ancestry",
        [{"name": "Aasimar", "url": "/Ancestries.aspx?ID=20", "remaster_id": ["0"]}],
    )
    _write(tmp_path, "heritage", [{"name": "Aasimar", "url": "/Heritages.aspx?ID=300"}])
    idx = build_link_index(tmp_path)
    assert idx.url_for("ancestry", "Aasimar") == "https://2e.aonprd.com/Heritages.aspx?ID=300"


def test_live_entry_resolves_an_aon_id_to_the_current_entry(tmp_path):
    _write(
        tmp_path,
        "class",
        [
            {"id": "class-56", "name": "Champion", "url": "/Classes.aspx?ID=56"},
            # A cache fetched before `id` was projected: the id comes from the link.
            {"name": "Cleric", "url": "/Classes.aspx?ID=33"},
            {
                "id": "class-4",
                "name": "Champion",
                "url": "/Classes.aspx?ID=4",
                "remaster_id": ["class-56"],
            },
        ],
    )
    _write(tmp_path, "heritage", [{"id": "heritage-9", "name": "Aasimar", "url": "/H.aspx?ID=9"}])
    idx = build_link_index(tmp_path)
    assert idx.live_entry("class-56") == (
        "class",
        "Champion",
        "https://2e.aonprd.com/Classes.aspx?ID=56",
    )
    assert idx.live_entry("class-33") == (
        "class",
        "Cleric",
        "https://2e.aonprd.com/Classes.aspx?ID=33",
    )
    # A superseded entry is not somewhere to send a reader for current rules.
    assert idx.live_entry("class-4") is None
    assert idx.live_entry("class-999") is None
    # Foundry files heritages under 'ancestry', and that is where the index has them.
    assert idx.live_entry("heritage-9")[0] == "ancestry"
