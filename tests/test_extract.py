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
        "details": {"level": {"value": 23}},
        "attributes": {"ac": {"value": 45}, "hp": {"value": 300}, "stealth": {"value": 40}},
    }
    stats = dict(extract_stats("hazard", system))
    assert stats["AC"] == "45"
    assert stats["Stealth"] == "40"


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
    assert dict(extract_stats("hazard", system))["Stealth"] == "10 (trained)"
    system = {"attributes": {"stealth": {"details": "", "value": 8}}}
    assert dict(extract_stats("hazard", system))["Stealth"] == "8"
