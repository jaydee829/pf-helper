from pf_helper.ingest.extract import extract_stats


def test_creature_stats():
    system = {
        "details": {"level": {"value": 6}},
        "attributes": {"ac": {"value": 24}, "hp": {"max": 120}, "speed": {"value": 25}},
        "perception": {"mod": 13},
        "saves": {"fortitude": {"value": 16}, "reflex": {"value": 14}, "will": {"value": 11}},
        "traits": {"size": {"value": "med"}, "value": ["humanoid"]},
    }
    stats = dict(extract_stats("creature", system))
    assert stats["AC"] == "24"
    assert stats["HP"] == "120"
    assert stats["Saves"] == "Fort +16, Ref +14, Will +11"
    assert stats["Perception"] == "+13"
    assert stats["Speed"] == "25 feet"
    assert stats["Size"] == "med"


def test_spell_stats():
    system = {
        "level": {"value": 3},
        "traits": {"traditions": ["arcane", "occult"]},
        "time": {"value": "2"},
        "range": {"value": "30 feet"},
        "area": {"type": "burst", "value": 20, "details": ""},
        "target": {"value": "1 creature"},
        "duration": {"value": "1 minute"},
        "defense": {"save": {"statistic": "will", "basic": False}},
    }
    stats = dict(extract_stats("spell", system))
    assert stats["Rank"] == "3"
    assert stats["Cast"] == "[Two Actions]"  # not a bare "2" (#102)
    assert stats["Traditions"] == "arcane, occult"
    assert stats["Area"] == "20-foot burst"
    assert stats["Range"] == "30 feet"
    assert stats["Defense"] == "will"


def test_equipment_price_formatting():
    system = {"level": {"value": 1}, "price": {"value": {"gp": 5, "sp": 2}}, "bulk": {"value": 0.1}}
    stats = dict(extract_stats("equipment", system))
    assert stats["Price"] == "5 gp, 2 sp"
    assert stats["Bulk"] == "0.1"


def test_feat_activity_symbol():
    system = {"level": {"value": 2}, "actionType": {"value": "action"}, "actions": {"value": 1}}
    stats = dict(extract_stats("feat", system))
    assert stats["Level"] == "2"
    assert stats["Activity"] == "one action"


def test_feat_header_states_its_prerequisites():
    # Cut down from feats/class/champion/level-4/aura-of-courage.json. Joined
    # as Archives of Nethys joins them ("Strength 14; Constitution 14"): one
    # prerequisite may itself hold a comma.
    system = {
        "actionType": {"value": "passive"},
        "actions": {"value": None},
        "category": "class",
        "level": {"value": 4},
        "prerequisites": {"value": [{"value": "champion's aura"}, {"value": "holy"}]},
        "traits": {"rarity": "common", "value": ["champion"]},
    }
    assert extract_stats("feat", system) == (
        ("Level", "4"),
        ("Activity", "passive"),
        ("Prerequisites", "champion's aura; holy"),
    )


def test_feat_without_prerequisites_has_no_such_line():
    # feats/class/champion/level-2/divine-grace.json has the empty list. The
    # other shapes are not in the data; one that turned up must not stop a build.
    for prerequisites in ({"value": []}, None, [], {"value": [{"value": ""}, {"value": 3}, 3]}):
        system = {"level": {"value": 2}, "prerequisites": prerequisites}
        assert extract_stats("feat", system) == (("Level", "2"),)


def test_action_reaction():
    system = {
        "actionType": {"value": "reaction"},
        "actions": {"value": None},
        "category": "defensive",
    }
    stats = dict(extract_stats("action", system))
    assert stats["Activity"] == "reaction"
    assert stats["Category"] == "defensive"


def test_hazard_stats():
    system = {
        "details": {"level": {"value": 23}, "isComplex": True},
        "attributes": {"ac": {"value": 45}, "hp": {"value": 300}, "stealth": {"value": 40}},
    }
    stats = dict(extract_stats("hazard", system))
    assert stats["AC"] == "45"
    assert stats["HP"] == "300 (BT 150)"
    assert stats["Stealth"] == "+40"


def test_category_without_statblock_returns_empty():
    assert extract_stats("condition", {"value": {"isValued": True}}) == ()
    assert extract_stats("ancestry", {}) == ()


def test_zero_values_are_not_dropped():
    # Regression: the _pairs filter drops None/"" but must keep a real 0.
    spell = dict(extract_stats("spell", {"level": {"value": 0}}))  # cantrip
    assert spell["Rank"] == "0"
    equip = dict(extract_stats("equipment", {"level": {"value": 0}, "bulk": {"value": 0}}))
    assert equip["Bulk"] == "0"
    assert equip["Level"] == "0"


def test_spell_area_details_string_takes_precedence():
    system = {"level": {"value": 1}, "area": {"type": "emanation", "value": 30, "details": "cone"}}
    assert dict(extract_stats("spell", system))["Area"] == "cone"


def test_spell_area_type_none_does_not_leak_none():
    system = {"level": {"value": 1}, "area": {"type": None, "value": 20, "details": ""}}
    assert dict(extract_stats("spell", system))["Area"] == "20-foot"


# --- Qualifiers that belong to a value the header already shows (issue #26) ---


def test_creature_speed_lists_every_movement_type():
    # pathfinder-monster-core/adamantine-dragon-adult.json
    speed = {
        "otherSpeeds": [{"type": "burrow", "value": 40}, {"type": "fly", "value": 150}],
        "value": 30,
    }
    stats = dict(extract_stats("creature", {"attributes": {"speed": speed}}))
    assert stats["Speed"] == "30 feet, burrow 40 feet, fly 150 feet"


def test_creature_without_a_land_speed_still_has_a_speed():
    # A ghost that only flies has `value: null`; the header used to show no Speed at all.
    speed = {"otherSpeeds": [{"type": "fly", "value": 25}], "value": None}
    stats = dict(extract_stats("creature", {"attributes": {"speed": speed}}))
    assert stats["Speed"] == "fly 25 feet"


def test_creature_speed_keeps_its_note():
    speed = {"details": "swamp stride", "otherSpeeds": [{"type": "swim", "value": 25}], "value": 25}
    stats = dict(extract_stats("creature", {"attributes": {"speed": speed}}))
    assert stats["Speed"] == "25 feet, swim 25 feet; swamp stride"
    only_note = {"details": "can't move", "otherSpeeds": [], "value": None}
    stats = dict(extract_stats("creature", {"attributes": {"speed": only_note}}))
    assert stats["Speed"] == "can't move"


def test_creature_speed_tolerates_malformed_other_speeds():
    speed = {"otherSpeeds": [{"type": "Air Walk", "value": 25}, {"value": 5}, "fly"], "value": 50}
    stats = dict(extract_stats("creature", {"attributes": {"speed": speed}}))
    assert stats["Speed"] == "50 feet, air walk 25 feet"
    assert "Speed" not in dict(extract_stats("creature", {"attributes": {"speed": {}}}))


def test_creature_defence_notes_are_kept():
    system = {
        "attributes": {
            "ac": {"details": "(26 with shield raised)", "value": 24},
            "hp": {"details": "void healing, rejuvenation", "max": 120, "value": 120},
            "allSaves": {"value": "+1 status to all saves vs. magic"},
        },
        "saves": {"fortitude": {"value": 16}, "reflex": {"value": 14}, "will": {"value": 11}},
    }
    stats = dict(extract_stats("creature", system))
    assert stats["AC"] == "24 (26 with shield raised)"
    assert stats["HP"] == "120 (void healing, rejuvenation)"
    assert stats["Saves"] == "Fort +16, Ref +14, Will +11; +1 status to all saves vs. magic"


def test_spell_basic_save_says_basic():
    # spells/spells/rank-3/fireball.json
    system = {"defense": {"save": {"basic": True, "statistic": "reflex"}}}
    assert dict(extract_stats("spell", system))["Defense"] == "basic reflex"


def test_spell_defence_that_is_not_a_save_is_shown():
    # Black Tentacles is resisted by Fortitude DC, Boomerang Shot by AC; neither has a save.
    system = {"defense": {"passive": {"statistic": "fortitude-dc"}, "save": None}}
    assert dict(extract_stats("spell", system))["Defense"] == "Fortitude DC"
    system = {"defense": {"passive": {"statistic": "ac"}, "save": None}}
    assert dict(extract_stats("spell", system))["Defense"] == "AC"
    both = {"passive": {"statistic": "ac"}, "save": {"basic": True, "statistic": "fortitude"}}
    assert dict(extract_stats("spell", {"defense": both}))["Defense"] == "AC, basic fortitude"
    assert "Defense" not in dict(extract_stats("spell", {"defense": None}))


def test_spell_sustained_duration_says_sustained():
    # Ancestral Form: {"sustained": true, "value": "1 minute"}
    system = {"duration": {"sustained": True, "value": "1 minute"}}
    assert dict(extract_stats("spell", system))["Duration"] == "sustained up to 1 minute"
    system = {"duration": {"sustained": True, "value": ""}}
    assert dict(extract_stats("spell", system))["Duration"] == "sustained"
    system = {"duration": {"sustained": True, "value": "sustained up to 1 minute"}}
    assert dict(extract_stats("spell", system))["Duration"] == "sustained up to 1 minute"
    system = {"duration": {"sustained": False, "value": "1 minute"}}
    assert dict(extract_stats("spell", system))["Duration"] == "1 minute"


def test_price_for_a_batch_says_how_many():
    # equipment/arrows.json: 1 sp buys ten arrows.
    system = {"price": {"per": 10, "value": {"sp": 1}}}
    assert dict(extract_stats("equipment", system))["Price"] == "1 sp (per 10)"
    system = {"price": {"per": 1, "value": {"gp": 3}}}
    assert dict(extract_stats("equipment", system))["Price"] == "3 gp"
    assert "Price" not in dict(extract_stats("equipment", {"price": {"per": 10, "value": {}}}))


def test_hazard_stealth_keeps_its_proficiency_note():
    system = {"attributes": {"stealth": {"details": "<p>(trained)</p>", "value": 10}}}
    assert dict(extract_stats("hazard", system))["Stealth"] == "DC 20 (trained)"
    system = {"attributes": {"stealth": {"details": "", "value": 8}}}
    assert dict(extract_stats("hazard", system))["Stealth"] == "DC 18"


# pathfinder-monster-core/lich.json and wolf.json, cut down.
LICH = {
    "abilities": {
        "str": {"mod": 0},
        "dex": {"mod": 4},
        "con": {"mod": 0},
        "int": {"mod": 6},
        "wis": {"mod": 4},
        "cha": {"mod": 3},
    },
    "attributes": {
        "ac": {"details": "", "value": 31},
        "allSaves": {"value": "+1 status to all saves vs. vitality"},
        "hp": {"details": "void healing, rejuvenation", "max": 190, "value": 190},
        "immunities": [
            {"exceptions": [], "type": "death-effects"},
            {"exceptions": [], "type": "disease"},
        ],
        "resistances": [
            {"type": "cold", "value": 10},
            {
                "doubleVs": [],
                "exceptions": ["adamantine", "orichalcum"],
                "type": "physical",
                "value": 5,
            },
            {
                "doubleVs": ["non-magical"],
                "exceptions": ["force", "ghost-touch", "vitality"],
                "type": "all-damage",
                "value": 10,
            },
        ],
        "weaknesses": [{"type": "cold-iron", "value": 5}],
        "hardness": {"value": 9},
        "speed": {"otherSpeeds": [], "value": 25},
    },
    "details": {
        "languages": {"details": "telepathy 100 feet", "value": ["aklo", "common", "sakvroth"]},
        "level": {"value": 12},
    },
    "perception": {
        "details": "smoke vision",
        "mod": 20,
        "senses": [
            {"type": "low-light-vision"},
            {"acuity": "imprecise", "range": 30, "type": "scent"},
        ],
    },
    "saves": {"fortitude": {"value": 17}, "reflex": {"value": 21}, "will": {"value": 23}},
    "skills": {
        "arcana": {"base": 28},
        "athletics": {
            "base": 16,
            "special": [{"base": 20, "label": "to Climb", "predicate": ["action:climb"]}],
        },
        "crafting": {"base": 24, "note": "can craft magic items"},
    },
    "traits": {"rarity": "rare", "size": {"value": "med"}, "value": ["undead", "unholy"]},
}
LICH_ITEMS = [
    {"name": "Staff of Fire (Greater)", "type": "weapon", "system": {"quantity": 1}},
    {"name": "Arrows", "type": "ammo", "system": {"quantity": 20}},
    {"name": "Warfare Lore", "type": "lore", "system": {"mod": {"value": 10}}},
    {"name": "Counterspell", "type": "action", "system": {}},
    {"name": "Fireball", "type": "spell", "system": {}},
    "not an item",
]


def test_creature_header_is_the_top_of_its_statblock():
    assert extract_stats("creature", LICH, LICH_ITEMS) == (
        ("Level", "12"),
        ("Size", "med"),
        ("Perception", "+20; low-light vision, scent (imprecise) 30 feet, smoke vision"),
        ("AC", "31"),
        ("Saves", "Fort +17, Ref +21, Will +23; +1 status to all saves vs. vitality"),
        ("HP", "190 (void healing, rejuvenation)"),
        ("Hardness", "9"),
        ("Immunities", "death effects, disease"),
        ("Weaknesses", "cold iron 5"),
        (
            "Resistances",
            "cold 10, physical 5 (except adamantine, orichalcum), all damage 10 (except force, "
            "ghost touch, vitality; double vs. non-magical)",
        ),
        ("Speed", "25 feet"),
        ("Languages", "Aklo, Common, Sakvroth; telepathy 100 feet"),
        (
            "Skills",
            "Arcana +28, Athletics +16 (+20 to Climb), Crafting +24 (can craft magic items), "
            "Warfare Lore +10",
        ),
        ("Abilities", "Str +0, Dex +4, Con +0, Int +6, Wis +4, Cha +3"),
        ("Items", "Staff of Fire (Greater), Arrows (×20)"),
    )


def test_creature_header_tolerates_malformed_lists():
    system = {
        "attributes": {"immunities": "fire", "resistances": [None, {"type": 3}, {"type": "fire"}]},
        "details": {"languages": {"value": "common"}},
        "perception": {"mod": 5, "senses": [None, {"type": None}]},
        "skills": {"stealth": None, "arcana": {"base": "high"}},
        "abilities": {"str": {"mod": 2}},
    }
    assert dict(extract_stats("creature", system, [{"type": "weapon"}, None])) == {
        "Perception": "+5",
        "Resistances": "fire",
    }


# hazards/poisoned-dart-gallery.json and hidden-pit.json, cut down.
def test_complex_hazard_header():
    system = {
        "attributes": {
            "ac": {"value": 27},
            "hardness": 14,
            "hasHealth": True,
            "hp": {
                "details": "to destroy the control panel and disable the trap",
                "max": 56,
                "value": 56,
            },
            "immunities": [{"type": "precision"}, {"type": "critical-hits"}],
            "stealth": {
                "details": "<p>(expert) or @Check[perception|dc:31|traits:action:seek] (master) "
                "to notice the control panel</p>",
                "value": 16,
            },
        },
        "details": {"isComplex": True, "level": {"value": 8}},
        "saves": {
            "fortitude": {"saveDetail": "", "value": 13},
            "reflex": {"saveDetail": "", "value": 17},
            "will": {"saveDetail": "", "value": None},
        },
    }
    assert extract_stats("hazard", system) == (
        ("Level", "8"),
        ("Complexity", "complex"),
        ("Stealth", "+16 (expert) or DC 31 Perception (master) to notice the control panel"),
        ("AC", "27"),
        ("Saves", "Fort +13, Ref +17"),
        ("Hardness", "14"),
        ("HP", "56 (BT 28) to destroy the control panel and disable the trap"),
        ("Immunities", "precision, critical hits"),
    )


def test_hazard_hit_points_state_the_broken_threshold():
    # hazards/hidden-pit.json; drowning-pit.json, whose note is about another
    # part of the trap; hallucination-powder-trap.json, too frail to be broken.
    def hp(points: int, details: str = "") -> str:
        system = {"attributes": {"hp": {"details": details, "max": points, "value": points}}}
        return dict(extract_stats("hazard", system))["HP"]

    assert hp(12) == "12 (BT 6)"
    assert hp(60, "Spout Hardness 8, Spout HP 32 (BT 16)") == (
        "60 (BT 30); Spout Hardness 8, Spout HP 32 (BT 16)"
    )
    assert hp(1) == "1"


def test_hazard_note_that_gives_the_broken_threshold_is_not_second_guessed():
    # 45 hazards state it themselves, and not always as half: thieves-lament.json
    # (58 Hit Points, "BT 36"), and a note that goes on to another part of the trap.
    def hp(points: int, details: str) -> str:
        system = {"attributes": {"hp": {"details": details, "max": points, "value": points}}}
        return dict(extract_stats("hazard", system))["HP"]

    assert hp(58, "BT 36") == "58 (BT 36)"
    assert hp(60, "(BT 30) to destroy the seal and disable the trap") == (
        "60 (BT 30) to destroy the seal and disable the trap"
    )
    assert hp(56, "Furnace BT 28, Vent Hardness 10, Vent HP 18 (BT 9)") == (
        "56 (Furnace BT 28, Vent Hardness 10, Vent HP 18 (BT 9))"
    )


def test_creature_stored_with_an_elite_or_weak_adjustment_says_so():
    # blood-lords-bestiary/book-2-graveclaw/mummy-valet.json: the numbers in
    # the document are the mummy guardian's; Foundry adds the adjustment in play.
    system = {
        "attributes": {"adjustment": "elite", "ac": {"value": 23}, "hp": {"max": 110}},
        "details": {"level": {"value": 6}},
    }
    assert extract_stats("creature", system) == (
        ("Level", "6"),
        ("Adjustment", "elite (not applied: these are the statistics before it)"),
        ("AC", "23"),
        ("HP", "110"),
    )
    system["attributes"]["adjustment"] = "weak"
    assert dict(extract_stats("creature", system))["Adjustment"].startswith("weak (not applied")
    for absent in (None, "", "other", 3):
        system["attributes"]["adjustment"] = absent
        assert "Adjustment" not in dict(extract_stats("creature", system))


def test_creature_shield_is_listed_with_its_hardness_and_hit_points():
    # pathfinder-npc-core/courtier/knight.json. A shield whose current Hit
    # Points are not its maximum (deific-champion-of-iomedae.json: 84 of 20)
    # is listed by name alone: the data does not say which is meant.
    def shield(name: str, current: int) -> dict:
        system = {"acBonus": 2, "hardness": 5, "hp": {"max": 20, "value": current}, "quantity": 1}
        return {"name": name, "type": "shield", "system": system}

    longsword = {"name": "Longsword", "type": "weapon", "system": {"quantity": 1}}
    items = [longsword, shield("Steel Shield", 20), shield("Old Shield", 84)]
    assert dict(extract_stats("creature", {}, items))["Items"] == (
        "Longsword, Steel Shield (Hardness 5, HP 20, BT 10), Old Shield"
    )


def test_simple_hazard_stealth_is_a_dc_and_absent_defences_are_not_zeroes():
    # hazards/hidden-pit.json has the DC; a haunt has no AC, Hardness or Hit Points.
    system = {
        "attributes": {
            "ac": {"value": 0},
            "hardness": 0,
            "hasHealth": False,
            "hp": {"details": "", "max": 0, "value": 0},
            "stealth": {
                "details": "<p>(or 0 if the trapdoor is disabled or broken)</p>",
                "value": 8,
            },
        },
        "details": {"isComplex": False, "level": {"value": 0}},
        "saves": {"fortitude": {"value": 0}, "reflex": {"value": 0}, "will": {"value": 0}},
    }
    assert extract_stats("hazard", system) == (
        ("Level", "0"),
        ("Complexity", "simple"),
        ("Stealth", "DC 18 (or 0 if the trapdoor is disabled or broken)"),
    )


def test_hazard_without_a_stealth_number_keeps_what_its_note_says():
    system = {
        "attributes": {"stealth": {"details": "<p>@Check[stealth|dc:23]</p>", "value": 0}},
        "details": {"isComplex": True},
    }
    assert dict(extract_stats("hazard", system))["Stealth"] == "DC 23 Stealth"


# --- Weapon, armour and shield statistics (issue #91) ---


def test_melee_weapon_header_has_its_damage_hands_group_and_traits():
    # equipment/longsword.json
    system = {
        "ammo": None,
        "baseItem": "longsword",
        "bulk": {"value": 1},
        "category": "martial",
        "damage": {"damageType": "slashing", "dice": 1, "die": "d8"},
        "group": "sword",
        "hardness": 0,
        "hp": {"max": 0, "value": 0},
        "level": {"value": 0},
        "price": {"value": {"gp": 1}},
        "range": None,
        "reload": {"value": None},
        "runes": {"potency": 0, "property": [], "striking": 0},
        "splashDamage": {"value": 0},
        "traits": {"rarity": "common", "value": ["versatile-p"]},
        "usage": {"canBeAmmo": False, "value": "held-in-one-hand"},
    }
    assert extract_stats("equipment", system, kind="weapon", name="Longsword") == (
        ("Level", "0"),
        ("Price", "1 gp"),
        ("Damage", "1d8 slashing"),
        ("Bulk", "1"),
        ("Hands", "1"),
        ("Category", "martial"),
        ("Group", "sword"),
        ("Weapon Traits", "versatile P"),
    )


def test_ranged_weapon_header_has_its_range_reload_and_ammunition():
    # equipment/longbow.json
    system = {
        "ammo": {"baseType": "arrows", "builtIn": False, "capacity": None},
        "baseItem": "longbow",
        "bulk": {"value": 2},
        "category": "martial",
        "damage": {"damageType": "piercing", "dice": 1, "die": "d8"},
        "group": "bow",
        "level": {"value": 0},
        "price": {"value": {"gp": 6}},
        "range": 100,
        "reload": {"value": "0"},
        "traits": {"rarity": "common", "value": ["deadly-d10", "volley-30"]},
        "usage": {"value": "held-in-one-plus-hands"},
    }
    assert extract_stats("equipment", system, kind="weapon", name="Longbow") == (
        ("Level", "0"),
        ("Price", "6 gp"),
        ("Damage", "1d8 piercing"),
        ("Bulk", "2"),
        ("Hands", "1+"),
        ("Range", "100 feet"),
        ("Reload", "0"),
        ("Ammunition", "arrows"),
        ("Category", "martial"),
        ("Group", "bow"),
        ("Weapon Traits", "deadly d10, volley 30 feet"),
    )


def test_bomb_damage_states_its_persistent_and_splash_damage():
    # equipment/alchemists-fire-lesser.json: a thrown weapon's reload is "-".
    system = {
        "ammo": None,
        "baseItem": "alchemical-bomb",
        "category": "martial",
        "damage": {
            "damageType": "fire",
            "dice": 1,
            "die": "d8",
            "persistent": {"faces": None, "number": 1, "type": "fire"},
        },
        "group": "bomb",
        "range": 20,
        "reload": {"value": "-"},
        "splashDamage": {"value": 1},
        "traits": {"value": ["alchemical", "bomb", "consumable", "fire", "splash"]},
        "usage": {"canBeAmmo": False, "value": "held-in-one-hand"},
    }
    stats = dict(
        extract_stats("equipment", system, kind="weapon", name="Alchemist's Fire (Lesser)")
    )
    assert stats["Damage"] == "1d8 fire plus 1 persistent fire plus 1 fire splash"
    assert stats["Range"] == "20 feet"
    assert stats["Base Weapon"] == "alchemical bomb"
    assert "Reload" not in stats
    assert "Ammunition" not in stats


def test_weapon_damage_without_a_die_or_without_any_damage():
    # equipment/acid-flask-lesser.json deals a flat 1; glue-bomb-lesser.json deals none.
    flask = {
        "damage": {
            "damageType": "acid",
            "dice": 1,
            "die": "",
            "persistent": {"faces": 6, "number": 1, "type": "acid"},
        },
        "splashDamage": {"value": 1},
    }
    stats = dict(extract_stats("equipment", flask, kind="weapon"))
    assert stats["Damage"] == "1 acid plus 1d6 persistent acid plus 1 acid splash"
    glue = {"damage": {"damageType": "bludgeoning", "dice": 0, "die": ""}, "splashDamage": None}
    assert "Damage" not in dict(extract_stats("equipment", glue, kind="weapon"))


def test_specific_magic_weapon_names_its_base_weapon_and_runes():
    # equipment/storm-flash.json: the die is the rapier's; the runes add to it.
    system = {
        "baseItem": "rapier",
        "category": "martial",
        "damage": {"damageType": "piercing", "dice": 1, "die": "d6"},
        "group": "sword",
        "level": {"value": 14},
        "runes": {"potency": 2, "property": ["shock"], "striking": 2},
        "specific": {"material": {"grade": None, "type": None}},
        "traits": {"value": ["deadly-d8", "disarm", "electricity", "finesse", "magical"]},
        "usage": {"value": "held-in-one-hand"},
    }
    stats = dict(extract_stats("equipment", system, kind="weapon", name="Storm Flash"))
    assert stats["Damage"] == "1d6 piercing"
    assert stats["Base Weapon"] == "rapier"
    assert stats["Runes"] == "+2, greater striking, shock"


def test_rune_names_are_written_as_words():
    # equipment/handwraps-of-mighty-blows.json keeps its property runes as a
    # mapping; a weapon that is not held keeps its usage.
    system = {
        "damage": {"damageType": "bludgeoning", "dice": 1, "die": "d4"},
        "runes": {"potency": 1, "property": {"0": "", "1": "greaterFlaming"}, "striking": 0},
        "usage": {"value": "worngloves"},
    }
    stats = dict(extract_stats("equipment", system, kind="weapon"))
    assert stats["Runes"] == "+1, greater flaming"
    assert stats["Usage"] == "worngloves"
    assert "Hands" not in stats


def test_combination_weapon_states_its_melee_usage():
    # equipment/gun-sword.json
    system = {
        "ammo": {"baseType": "rounds-gun-sword", "builtIn": False, "capacity": 1},
        "baseItem": "gun-sword",
        "category": "martial",
        "damage": {"damageType": "piercing", "dice": 1, "die": "d10"},
        "group": "firearm",
        "meleeUsage": {
            "damage": {"die": "d8", "type": "slashing"},
            "group": "sword",
            "traits": ["critical-fusion", "versatile-p"],
        },
        "range": 30,
        "reload": {"value": "1"},
        "traits": {"value": ["combination", "concussive", "kickback"]},
        "usage": {"value": "held-in-two-hands"},
    }
    stats = dict(extract_stats("equipment", system, kind="weapon", name="Gun Sword"))
    assert stats["Damage"] == "1d10 piercing"
    assert stats["Melee Usage"] == "1d8 slashing; sword (critical-fusion, versatile P)"
    assert stats["Hands"] == "2"
    assert stats["Weapon Traits"] == "combination, concussive, kickback"
    assert "Base Weapon" not in stats


def test_a_reload_of_ten_actions_is_a_minute():
    # equipment/backpack-ballista.json: Foundry's "10" is what is printed as 1 minute.
    system = {
        "damage": {"damageType": "piercing", "dice": 1, "die": "d12"},
        "reload": {"value": "10"},
    }
    assert dict(extract_stats("equipment", system, kind="weapon"))["Reload"] == "1 minute"


def test_armour_header_has_the_columns_of_the_armour_table():
    # equipment/full-plate.json
    system = {
        "acBonus": 6,
        "baseItem": "full-plate",
        "bulk": {"value": 4},
        "category": "heavy",
        "checkPenalty": -3,
        "dexCap": 0,
        "group": "plate",
        "hardness": 0,
        "hp": {"max": 0, "value": 0},
        "level": {"value": 2},
        "price": {"value": {"gp": 30}},
        "runes": {"potency": 0, "property": [], "resilient": 0},
        "speedPenalty": -10,
        "strength": 4,
        "traits": {"rarity": "common", "value": ["bulwark"]},
    }
    assert extract_stats("equipment", system, kind="armor", name="Full Plate") == (
        ("Level", "2"),
        ("Price", "30 gp"),
        ("AC Bonus", "+6"),
        ("Dex Cap", "+0"),
        ("Check Penalty", "-3"),
        ("Speed Penalty", "-10 feet"),
        ("Strength", "+4"),
        ("Bulk", "4"),
        ("Category", "heavy"),
        ("Group", "plate"),
    )


def test_barding_with_no_group_and_no_description_still_has_its_numbers():
    # equipment/light-barding.json: used to be a name and a price.
    system = {
        "acBonus": 1,
        "baseItem": None,
        "bulk": {"value": 2},
        "category": "light-barding",
        "checkPenalty": -1,
        "dexCap": 5,
        "group": None,
        "level": {"value": 0},
        "price": {"value": {"gp": 10}},
        "speedPenalty": -5,
        "strength": 3,
        "traits": {"rarity": "common", "value": ["barding", "companion"]},
    }
    assert extract_stats("equipment", system, kind="armor", name="Light Barding") == (
        ("Level", "0"),
        ("Price", "10 gp"),
        ("AC Bonus", "+1"),
        ("Dex Cap", "+5"),
        ("Check Penalty", "-1"),
        ("Speed Penalty", "-5 feet"),
        ("Strength", "+3"),
        ("Bulk", "2"),
        ("Category", "light barding"),
    )


def test_armour_with_no_penalty_or_no_strength_says_so():
    # equipment/explorers-clothing.json: the armour table prints a dash for "none".
    system = {
        "acBonus": 0,
        "baseItem": "explorers-clothing",
        "category": "unarmored",
        "checkPenalty": 0,
        "dexCap": 5,
        "group": "cloth",
        "speedPenalty": 0,
        "strength": None,
    }
    stats = dict(extract_stats("equipment", system, kind="armor", name="Explorer's Clothing"))
    assert stats["AC Bonus"] == "+0"
    assert stats["Check Penalty"] == "—"
    assert stats["Speed Penalty"] == "—"
    assert stats["Strength"] == "—"
    assert "Base Armor" not in stats


def test_magic_armour_names_its_base_armour_and_runes():
    # equipment/electric-eelskin.json
    system = {
        "acBonus": 1,
        "baseItem": "leather-armor",
        "category": "light",
        "checkPenalty": 0,
        "dexCap": 4,
        "group": "leather",
        "runes": {"potency": 1, "property": ["greaterSlick"], "resilient": 1},
        "speedPenalty": 0,
        "strength": 0,
    }
    stats = dict(extract_stats("equipment", system, kind="armor", name="Electric Eelskin"))
    assert stats["Base Armor"] == "leather armor"
    assert stats["Runes"] == "+1, resilient, greater slick"


def test_shield_header_has_its_hardness_hit_points_and_broken_threshold():
    # equipment/tower-shield.json
    system = {
        "acBonus": 2,
        "baseItem": "tower-shield",
        "bulk": {"value": 4},
        "hardness": 5,
        "hp": {"max": 20, "value": 20},
        "level": {"value": 0},
        "price": {"value": {"gp": 10}},
        "runes": {"reinforcing": 0},
        "speedPenalty": -5,
        "traits": {"integrated": None, "rarity": "common", "value": []},
    }
    assert extract_stats("equipment", system, kind="shield", name="Tower Shield") == (
        ("Level", "0"),
        ("Price", "10 gp"),
        ("AC Bonus", "+2"),
        ("Speed Penalty", "-5 feet"),
        ("Bulk", "4"),
        ("Hardness", "5"),
        ("HP (BT)", "20 (10)"),
    )


def test_specific_shield_names_its_base_shield():
    # equipment/sturdy-shield-minor.json
    system = {
        "acBonus": 2,
        "baseItem": "steel-shield",
        "hardness": 8,
        "hp": {"max": 64, "value": 64},
        "runes": {"reinforcing": 0},
        "speedPenalty": 0,
    }
    stats = dict(extract_stats("equipment", system, kind="shield", name="Sturdy Shield (Minor)"))
    assert stats["Speed Penalty"] == "—"
    assert stats["HP (BT)"] == "64 (32)"
    assert stats["Base Shield"] == "steel shield"
    assert "Runes" not in stats


def test_other_equipment_keeps_the_header_it_had():
    # equipment/arrows.json: ammunition has no statistics of its own. Every
    # consumable has a `damage` field too, so the kind is what decides.
    system = {
        "baseItem": "arrows",
        "bulk": {"value": 0.1},
        "damage": None,
        "hardness": 0,
        "hp": {"max": 0, "value": 0},
        "level": {"value": 0},
        "price": {"per": 10, "value": {"sp": 1}},
    }
    expected = (("Level", "0"), ("Price", "1 sp (per 10)"), ("Bulk", "0.1"))
    assert extract_stats("equipment", system, kind="ammo", name="Arrows") == expected
    assert extract_stats("equipment", system) == expected


def test_any_item_with_hardness_and_hit_points_states_them():
    # equipment/magic-equipment/weavers-wheel.json is plain equipment with both.
    system = {"hardness": 5, "hp": {"max": 20, "value": 20}, "level": {"value": 3}}
    assert extract_stats("equipment", system, kind="equipment") == (
        ("Level", "3"),
        ("Hardness", "5"),
        ("HP (BT)", "20 (10)"),
    )


def test_malformed_weapon_fields_do_not_stop_the_header():
    system = {
        "damage": "1d8",
        "meleeUsage": [],
        "range": "far",
        "reload": None,
        "runes": {"potency": "x", "property": 3, "striking": None},
        "traits": {"value": [None, "agile"]},
        "usage": None,
        "ammo": "arrows",
        "hp": 7,
    }
    assert extract_stats("equipment", system, kind="weapon") == (("Weapon Traits", "agile"),)
