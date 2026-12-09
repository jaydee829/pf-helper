"""Creature and hazard text, built from fragments of real compendium documents."""

from pf_helper.ingest.clean import clean_text
from pf_helper.ingest.statblock import creature_text, format_trait, hazard_text

GLOSSARY = {
    "PF2E.NPC.Abilities.Glossary.Knockdown": "<p>The monster can knock its target prone.</p>",
    "PF2E.NPC.Abilities.Glossary.FrightfulPresence": (
        "<p>A creature that first enters the area must attempt a Will save.</p>"
    ),
}


def clean(html: str) -> str:
    return clean_text(html, GLOSSARY)


def action(
    name: str,
    html: str = "",
    kind: str = "passive",
    cost: int | None = None,
    category: str | None = "offensive",
    traits: tuple[str, ...] = (),
    **system: object,
) -> dict:
    return {
        "_id": f"id-{name}",
        "name": name,
        "type": "action",
        "system": {
            "actionType": {"value": kind},
            "actions": {"value": cost},
            "category": category,
            "description": {"value": html},
            "traits": {"rarity": "common", "value": list(traits)},
            **system,
        },
    }


def strike(
    name: str,
    bonus: int,
    damage: tuple[tuple[str, str], ...] = (),
    traits: tuple[str, ...] = (),
    effects: tuple[str, ...] = (),
    **system: object,
) -> dict:
    return {
        "_id": f"id-{name}",
        "name": name,
        "type": "melee",
        "system": {
            "attackEffects": {"custom": "", "value": list(effects)},
            "bonus": {"value": bonus},
            "damageRolls": {
                f"roll{i}": {"damage": amount, "damageType": kind}
                for i, (amount, kind) in enumerate(damage)
            },
            "description": {"value": ""},
            "range": None,
            "traits": {"rarity": "common", "value": list(traits)},
            **system,
        },
    }


def spell(
    spell_id: str,
    name: str,
    rank: int,
    entry: str | None,
    cantrip: bool = False,
    **location: object,
) -> dict:
    return {
        "_id": spell_id,
        "name": name,
        "type": "spell",
        "system": {
            "description": {
                "value": "<p>Spell text that the creature's entry must not repeat.</p>"
            },
            "level": {"value": rank},
            "location": {"value": entry, **location},
            "traits": {"value": ["cantrip", "concentrate"] if cantrip else ["concentrate"]},
        },
    }


def creature(items: list[dict], level: int = 1, **details: object) -> dict:
    return {
        "_id": "creature",
        "name": "Creature",
        "type": "npc",
        "items": items,
        "system": {"details": {"level": {"value": level}, **details}},
    }


# pathfinder-monster-core/wolf.json
WOLF = creature(
    [
        strike("Jaws", 9, (("1d6+2", "piercing"),), ("unarmed",), ("knockdown",)),
        action(
            "Pack Attack",
            "<p>The wolf's Strikes deal 1d4 extra damage to creatures within reach of at least "
            "two of the wolf's allies.</p>",
        ),
        action(
            "Knockdown",
            "<p>@Localize[PF2E.NPC.Abilities.Glossary.Knockdown]</p>",
            "action",
            1,
            slug="knockdown",
        ),
    ],
    publicNotes="<p>Wolves live and hunt in packs.</p>\n<p>Humanoids are not traditional prey.</p>",
)


def test_creature_text_is_what_it_can_do_then_its_lore():
    assert creature_text(WOLF, clean, glossary=GLOSSARY) == (
        "Melee [Single Action] Jaws +9 [+4/-1] (unarmed), Damage 1d6+2 piercing plus "
        "Knockdown\n\n"
        "Pack Attack\n"
        "The wolf's Strikes deal 1d4 extra damage to creatures within reach of at least two of "
        "the wolf's allies.\n\n"
        "Knockdown [Single Action]\n\n"
        "Wolves live and hunt in packs.\n\n"
        "Humanoids are not traditional prey."
    )


def test_glossary_ability_is_named_and_keeps_only_what_is_particular_to_the_creature():
    # pathfinder-monster-core/lich.json: the aura's size and DC are the lich's own;
    # the rule itself is the Frightful Presence entry.
    lich = creature(
        [
            action(
                "Frightful Presence",
                "<p>60 feet. @Check[will|dc:29|options:area-effect,inflicts:frightened]</p>\n"
                "<hr />\n<p>@Localize[PF2E.NPC.Abilities.Glossary.FrightfulPresence]</p>",
                category="defensive",
                traits=("aura", "emotion", "fear", "mental"),
            )
        ]
    )
    assert creature_text(lich, clean, glossary=GLOSSARY) == (
        "Frightful Presence (aura, emotion, fear, mental)\n60 feet. DC 29 Will"
    )


def test_glossary_ability_that_is_not_an_entry_keeps_its_rule():
    assert "Knockdown [Single Action]\nThe monster can knock its target prone." in creature_text(
        WOLF, clean
    ).split("\n\n")


def test_ability_paragraphs_stay_together_under_its_name():
    lich = creature(
        [
            action(
                "Counterspell",
                "<p><strong>Trigger</strong> A creature casts a spell the lich has prepared.</p>\n"
                "<hr />\n<p><strong>Effect</strong> The lich expends a prepared spell.</p>",
                "reaction",
                category="defensive",
            )
        ]
    )
    assert creature_text(lich, clean) == (
        "Counterspell [Reaction]\n"
        "Trigger A creature casts a spell the lich has prepared.\n"
        "Effect The lich expends a prepared spell."
    )


def test_abilities_are_read_in_statblock_order():
    doc = creature(
        [
            action("Swallow Whole", "<p>Swallows.</p>", "action", 1),
            strike("Jaws", 9),
            action("Ferocity", "<p>Stays up.</p>", "reaction", category="defensive"),
            action("Wild Empathy", "<p>Talks to animals.</p>", category="interaction"),
        ],
        blurb="Variant grizzly bear",
        publicNotes="<p>A bear.</p>",
    )
    lines = creature_text(doc, clean).split("\n\n")
    assert [line.split("\n")[0] for line in lines] == [
        "Variant grizzly bear",
        "Wild Empathy",
        "Ferocity [Reaction]",
        "Melee [Single Action] Jaws +9 [+4/-1]",
        "Swallow Whole [Single Action]",
        "A bear.",
    ]


def test_private_notes_are_left_out():
    # pfs-season-4-bestiary: privateNotes holds the maintainers' remarks.
    doc = creature(
        [],
        publicNotes="<p>An assassin.</p>",
        privateNotes='<p>"Sleep poison" changed per Shay on org play server</p>',
    )
    assert creature_text(doc, clean) == "An assassin."


def test_ability_frequency_is_stated_once():
    told = action(
        "Passionate Kiss",
        "<p><strong>Frequency</strong> once per round</p>\n<hr />\n<p><strong>Effect</strong> "
        "Kisses.</p>",
        "action",
        1,
        frequency={"max": 1, "per": "round", "value": 1},
    )
    untold = action(
        "Breath",
        "<p>Breathes fire.</p>",
        "action",
        2,
        frequency={"max": 3, "per": "PT10M"},
    )
    assert creature_text(creature([told, untold]), clean) == (
        "Passionate Kiss [Single Action]\nFrequency once per round\nEffect Kisses.\n\n"
        "Breath [Two Actions]\nFrequency 3 times per 10 minutes\nBreathes fire."
    )


def test_ability_with_no_text_that_the_header_already_states_is_left_out():
    doc = creature(
        [
            action("+1 Status to All Saves vs. Magic", category="defensive"),
            action("+2 to Sense Motive", category="interaction"),
        ]
    )
    header = (("Saves", "Fort +17, Ref +21, Will +23; +1 status to all saves vs. magic"),)
    assert creature_text(doc, clean, header) == "+2 to Sense Motive"


def test_strike_shows_range_traits_every_damage_roll_and_named_effects():
    doc = creature(
        [
            strike(
                "Composite Longbow",
                14,
                (("1d8+4", "piercing"),),
                ("deadly-d10", "propulsive", "volley-30", "versatile-p"),
                range={"increment": 100, "max": None},
            ),
            strike("Fangs", 11, traits=("reach-10", "two-hand-d8"), effects=("lich-siphon-life",)),
            action("Siphon Life", "<p>Draws life.</p>"),
            strike(
                "Bomb",
                9,
                traits=("thrown-20",),
                damageRolls={
                    "a": {"damage": "2d6", "damageType": "fire"},
                    "b": {"damage": "1d4", "damageType": "fire", "category": "persistent"},
                    "c": {"damage": "2", "damageType": "fire", "category": "splash"},
                },
            ),
            strike("Tentacle", 15, effects=("improved-grab",)),
        ]
    )
    assert creature_text(doc, clean).split("\n\n")[:4] == [
        "Ranged [Single Action] Composite Longbow +14 [+9/+4] (deadly d10, propulsive, volley 30 "
        "feet, versatile P, range increment 100 feet), Damage 1d8+4 piercing",
        "Melee [Single Action] Fangs +11 [+6/+1] (reach 10 feet, two-hand d8), Effect Siphon Life",
        "Melee [Single Action] Bomb +9 [+4/-1] (thrown 20 feet), Damage 2d6 fire plus 1d4 "
        "persistent fire plus 2 fire splash",
        "Melee [Single Action] Tentacle +15 [+10/+5], Effect Improved Grab",
    ]


def test_creature_strike_states_its_bonus_for_a_second_and_third_attack():
    # pathfinder-monster-core/wolf.json (Jaws) and giant-octopus.json (Arm, agile).
    doc = creature(
        [
            strike("Jaws", 9, traits=("unarmed",)),
            strike("Arm", 18, traits=("agile", "reach-15")),
            strike("Fist", 2),
        ]
    )
    assert creature_text(doc, clean).split("\n\n") == [
        "Melee [Single Action] Jaws +9 [+4/-1] (unarmed)",
        "Melee [Single Action] Arm +18 [+14/+10] (agile, reach 15 feet)",
        "Melee [Single Action] Fist +2 [-3/-8]",
    ]


def test_hazard_strike_has_no_multiple_attack_penalty_numbers():
    # A hazard's attacks are made by its routine, most of them with no penalty.
    doc = {"items": [strike("Spear", 14, (("2d6+7", "piercing"),))], "system": {"details": {}}}
    assert hazard_text(doc, clean) == "Melee [Single Action] Spear +14, Damage 2d6+7 piercing"


def test_trait_values_are_written_as_a_statblock_writes_them():
    # Weapon traits of the equipment pack: a scatter is a radius, and a
    # versatile trait can name a damage type in full (versatile-vitality).
    written = {
        "scatter-10": "scatter 10 feet",
        "versatile-vitality": "versatile vitality",
        "versatile-s": "versatile S",
        "fatal-aim-d12": "fatal-aim d12",
        "capacity-5": "capacity 5",
        "two-hand-d10": "two-hand d10",
        "attached-to-shield": "attached-to-shield",
        "free-hand": "free-hand",
    }
    assert {trait: format_trait(trait) for trait in written} == written


def test_strike_keeps_its_own_note():
    # hazards/poisoned-dart-gallery.json
    dart = strike("Poisoned Dart", 21, (("3d4", "piercing"),), effects=("flesset-poison",))
    dart["system"]["description"]["value"] = "<p>No multiple attack penalty</p>"
    assert creature_text(creature([dart]), clean) == (
        "Melee [Single Action] Poisoned Dart +21, Damage 3d4 piercing plus Flesset Poison\n"
        "No multiple attack penalty"
    )


def _entry(entry_id: str, name: str, kind: str, dc: int, attack: int, **system: object) -> dict:
    return {
        "_id": entry_id,
        "name": name,
        "type": "spellcastingEntry",
        "system": {
            "prepared": {"value": kind},
            "spelldc": {"dc": dc, "value": attack},
            "tradition": {"value": "arcane"},
            **system,
        },
    }


def test_prepared_spells_are_listed_by_the_slot_they_are_prepared_in():
    # pathfinder-monster-core/lich.json, cut down.
    slots = {
        "slot0": {"max": 5, "prepared": [{"id": "detect"}, {"id": "shield"}]},
        "slot5": {"max": 4, "prepared": [{"id": "blizzard"}, {"id": "blizzard"}, {"id": "fly"}]},
        "slot6": {"max": 3, "prepared": [{"id": "chain"}]},
    }
    lich = creature(
        [
            _entry("e", "Arcane Prepared Spells", "prepared", 36, 26, slots=slots),
            spell("chain", "Chain Lightning", 6, "e"),
            spell("blizzard", "Howling Blizzard", 5, "e"),
            spell("fly", "Fly", 4, "e"),
            spell("detect", "Detect Magic", 1, "e", cantrip=True),
            spell("shield", "Shield", 1, "e", cantrip=True),
        ],
        level=12,
    )
    assert creature_text(lich, clean) == (
        "Arcane Prepared Spells DC 36, attack +26\n"
        "6th: Chain Lightning\n"
        "5th: Howling Blizzard (×2), Fly\n"
        "Cantrips (6th): Detect Magic, Shield"
    )


def test_innate_spells_are_listed_by_the_rank_they_are_cast_at():
    # pathfinder-monster-core/succubus.json, cut down. The ritual belongs to no
    # entry; its DC is the creature's.
    succubus = creature(
        [
            _entry("e", "Divine Innate Spells", "innate", 26, 18),
            spell("a", "Dominate", 6, "e", heightenedLevel=6),
            spell("b", "Translocate", 4, "e", heightenedLevel=5),
            spell("c", "Translocate (At Will)", 4, "e", heightenedLevel=4),
            spell("d", "Charm", 1, "e", heightenedLevel=1, uses={"max": 3, "value": 3}),
            {
                **spell("r", "Demonic Pact", 1, None),
                "system": {
                    **spell("r", "Demonic Pact", 1, None)["system"],
                    "ritual": {"primary": {"check": "Religion"}},
                },
            },
        ],
        level=7,
    )
    succubus["system"]["spellcasting"] = {"rituals": {"dc": 26}}
    assert creature_text(succubus, clean) == (
        "Divine Innate Spells DC 26, attack +18\n"
        "6th: Dominate\n"
        "5th: Translocate\n"
        "4th: Translocate (At Will)\n"
        "1st: Charm (×3)\n\n"
        "Rituals DC 26\n"
        "1st: Demonic Pact"
    )


def test_spontaneous_slots_and_focus_points_are_stated():
    # pathfinder-npc-core/ancestry-npcs/dwarf/spirit-priest.json, cut down.
    slots = {"slot1": {"max": 4, "value": 4}, "slot2": {"max": 3, "value": 3}}
    doc = creature(
        [
            _entry("s", "Divine Spontaneous Spells", "spontaneous", 22, 14, slots=slots),
            spell("a", "Augury", 2, "s", heightenedLevel=2),
            spell("b", "Heal", 1, "s", heightenedLevel=2),
            spell("c", "Bless", 1, "s", heightenedLevel=1),
            spell("d", "Guidance", 1, "s", cantrip=True),
            _entry("f", "Champion Focus Spells", "focus", 22, 0),
            spell("g", "Lay on Hands", 1, "f"),
        ],
        level=5,
    )
    doc["system"]["resources"] = {"focus": {"max": 1, "value": 1}}
    assert creature_text(doc, clean) == (
        "Divine Spontaneous Spells DC 22, attack +14\n"
        "2nd (3 slots): Augury, Heal\n"
        "1st (4 slots): Bless\n"
        "Cantrips (3rd): Guidance\n\n"
        "Champion Focus Spells DC 22, 1 Focus Point\n"
        "1st: Lay on Hands"
    )


def test_malformed_items_do_not_stop_a_creature():
    doc = creature(
        [
            None,
            {"type": "action"},
            {"type": "melee", "name": "Claw", "system": {"damageRolls": [], "bonus": None}},
            {"type": "spell", "name": "Lost", "system": None},
            {"type": "spellcastingEntry", "name": "Empty", "system": {"slots": 3}},
            action("Bite", "<p>Bites.</p>"),
        ]
    )
    assert creature_text(doc, clean) == "Melee [Single Action] Claw\n\nBite\nBites."
    assert creature_text({"items": "none", "system": []}, clean) == ""


# hazards/poisoned-dart-gallery.json, cut down.
DART_GALLERY = {
    "_id": "lVqVDjXnHboMif7F",
    "name": "Poisoned Dart Gallery",
    "type": "hazard",
    "items": [
        action(
            "Dart Volley",
            "<p><strong>Trigger</strong> A creature enters the hallway</p>\n<hr />\n"
            "<p><strong>Effect</strong> The trap makes a poisoned dart Strike.</p>",
            "reaction",
            category=None,
        ),
        strike("Poisoned Dart", 21, (("3d4", "piercing"),), effects=("flesset-poison",)),
        action(
            "Flesset Poison",
            "<p><strong>Saving Throw</strong> @Check[fortitude|dc:22]</p>",
            category=None,
            traits=("poison",),
            slug="flesset-poison",
        ),
    ],
    "system": {
        "details": {
            "description": "<p>Countless holes to launch poison darts line a long hallway.</p>",
            "disable": (
                "<p>@Check[thievery|dc:21|name:Disable Trap (Control Panel)|"
                "traits:action:disable-a-device] (expert) on the control panel deactivates "
                "the trap.</p>"
            ),
            "isComplex": True,
            "reset": "<p>The trap deactivates and resets after 1 minute.</p>",
            "routine": "<p>(1 action) The trap launches one dart against every creature.</p>",
        }
    },
}


def test_hazard_text_follows_the_order_of_a_hazard_statblock():
    assert hazard_text(DART_GALLERY, clean) == (
        "Countless holes to launch poison darts line a long hallway.\n\n"
        "Disable DC 21 Thievery (expert) on the control panel deactivates the trap.\n\n"
        "Dart Volley [Reaction]\n"
        "Trigger A creature enters the hallway\n"
        "Effect The trap makes a poisoned dart Strike.\n\n"
        "Flesset Poison (poison)\n"
        "Saving Throw DC 22 Fortitude\n\n"
        "Routine (1 action) The trap launches one dart against every creature.\n\n"
        "Melee [Single Action] Poisoned Dart +21, Damage 3d4 piercing plus Flesset Poison\n\n"
        "Reset The trap deactivates and resets after 1 minute."
    )


def test_hazard_with_nothing_but_a_description_is_only_that():
    doc = {"system": {"details": {"description": "<p>A pit.</p>", "disable": "", "reset": None}}}
    assert hazard_text(doc, clean) == "A pit."
