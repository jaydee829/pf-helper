"""Per-category structured stat extraction from Foundry `system` data.

Returns an ordered tuple of (label, value) string pairs for get_entry's
category-aware header. Categories without a statblock return ().
All field paths are verified against the foundryvtt/pf2e repo.

For a creature or a hazard the header is the top of its statblock: the numbers
and lists a GM reads off before anything happens (defences, senses, skills,
gear). What it can do is the entry's text (see `statblock`).
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence

from pf_helper.ingest.action_costs import casting_time
from pf_helper.ingest.clean import clean_text
from pf_helper.ingest.foundry_docs import prerequisites
from pf_helper.ingest.statblock import format_trait
from pf_helper.models import PREREQUISITES_LABEL

_TAG = re.compile(r"<[^>]*>")
# What only the cleaner can read: an enricher or an inline roll.
_ENRICHED = re.compile(r"@[A-Za-z]+\[|\[\[")


def _g(node: object, *path: str) -> object:
    cur = node
    for key in path:
        if not isinstance(cur, Mapping):
            return None
        cur = cur.get(key)
    return cur


def _pairs(*items: tuple[str, object]) -> tuple[tuple[str, str], ...]:
    return tuple((label, str(value)) for label, value in items if value is not None and value != "")


def _plain(value: object) -> str | None:
    """A short free-text field as one line of plain words, or None when empty."""
    if not isinstance(value, str):
        return None
    if _ENRICHED.search(value):
        # A hazard's Stealth note can hold a check: "@Check[perception|dc:31]".
        value = clean_text(value)
    return " ".join(html.unescape(_TAG.sub(" ", value)).split()) or None


def _note(value: object) -> str | None:
    """A free-text qualifier as plain words, or None when there is none.

    Authors write the same note bare, in parentheses or as a paragraph
    (`void healing`, `(26 with shield raised)`, `<p>(trained)</p>`).
    """
    text = _plain(value)
    if text is None:
        return None
    if text.startswith("(") and text.endswith(")") and text.count("(") == 1:
        text = text[1:-1].strip()
    return text or None


def _with_note(value: object, note: object) -> object:
    """`24` and `(26 with shield raised)` -> `24 (26 with shield raised)`."""
    text = _note(note)
    if value is None or value == "" or text is None:
        return value
    return f"{value} ({text})"


def _format_price(price: object) -> str | None:
    value = _g(price, "value")
    if not isinstance(value, Mapping):
        return None
    # Falsy guard intentionally omits zero/missing denominations (PF2e never
    # writes "0 gp, 1 sp"); a genuine integer 0 should not appear in a price.
    parts = [f"{value[c]} {c}" for c in ("pp", "gp", "sp", "cp") if value.get(c)]
    if not parts:
        return None
    # Ammunition and the like are priced by the batch: 1 sp buys ten arrows.
    per = _g(price, "per")
    batch = f" (per {per})" if isinstance(per, int) and per > 1 else ""
    return ", ".join(parts) + batch


def _format_speed(speed: object) -> str | None:
    """`30 feet, burrow 40 feet, fly 150 feet; swamp stride`, or None."""
    parts: list[str] = []
    land = _g(speed, "value")
    # A creature that only flies or swims has no land speed at all.
    if land is not None and land != "":
        parts.append(f"{land} feet")
    others = _g(speed, "otherSpeeds")
    for other in others if isinstance(others, list) else []:
        kind, distance = _g(other, "type"), _g(other, "value")
        if isinstance(kind, str) and kind and distance is not None:
            parts.append(f"{kind.lower()} {distance} feet")
    text = ", ".join(parts)
    note = _note(_g(speed, "details"))
    if note:
        text = f"{text}; {note}" if text else note
    return text or None


# Foundry's slugs for what a spell is rolled against when that is not a save.
_PASSIVE_DEFENSES = {
    "ac": "AC",
    "fortitude-dc": "Fortitude DC",
    "reflex-dc": "Reflex DC",
    "will-dc": "Will DC",
}


def _format_defense(defense: object) -> str | None:
    parts: list[str] = []
    passive = _g(defense, "passive", "statistic")
    if isinstance(passive, str) and passive:
        parts.append(_PASSIVE_DEFENSES.get(passive, passive))
    save = _g(defense, "save", "statistic")
    if isinstance(save, str) and save:
        # A basic save halves or doubles the damage by degree of success; a
        # plain one does only what the spell text says.
        parts.append(f"basic {save}" if _g(defense, "save", "basic") is True else save)
    return ", ".join(parts) or None


def _format_duration(duration: object) -> object:
    value = _g(duration, "value")
    if _g(duration, "sustained") is not True:
        return value
    if not isinstance(value, str) or not value.strip():
        return "sustained"
    return value if "sustain" in value.lower() else f"sustained up to {value}"


_ACTIVITY_WORDS = {1: "one action", 2: "two actions", 3: "three actions"}


def _activity(system: Mapping) -> str | None:
    action_type = _g(system, "actionType", "value")
    count = _g(system, "actions", "value")
    if action_type == "action" and isinstance(count, int):
        return _ACTIVITY_WORDS.get(count, f"{count} actions")
    if action_type in ("reaction", "free", "passive"):
        return action_type
    return action_type if isinstance(action_type, str) else None


def _words(slug: str) -> str:
    """`death-effects` -> `death effects`; `non-magical` keeps its hyphen."""
    return slug if slug.startswith("non-") else slug.replace("-", " ")


def _named(values: object) -> list[str]:
    return [_words(v) for v in (values if isinstance(values, list) else []) if isinstance(v, str)]


def _format_defences(entries: object) -> str | None:
    """Immunities, weaknesses or resistances: `physical 5 (except adamantine)`."""
    parts: list[str] = []
    for entry in entries if isinstance(entries, list) else []:
        kind = _g(entry, "type")
        if not isinstance(kind, str) or not kind:
            continue
        text = _words(kind)
        amount = _g(entry, "value")
        if isinstance(amount, int):
            text += f" {amount}"
        qualifiers: list[str] = []
        exceptions = _named(_g(entry, "exceptions"))
        if exceptions:
            qualifiers.append(f"except {', '.join(exceptions)}")
        doubled = _named(_g(entry, "doubleVs"))
        if doubled:
            qualifiers.append(f"double vs. {', '.join(doubled)}")
        if qualifiers:
            text += f" ({'; '.join(qualifiers)})"
        parts.append(text)
    return ", ".join(parts) or None


def _defences(attributes: object) -> tuple[tuple[str, object], ...]:
    return (
        ("Immunities", _format_defences(_g(attributes, "immunities"))),
        ("Weaknesses", _format_defences(_g(attributes, "weaknesses"))),
        ("Resistances", _format_defences(_g(attributes, "resistances"))),
    )


def _format_perception(perception: object) -> str | None:
    """`+7; low-light vision, scent (imprecise) 30 feet`."""
    mod = _g(perception, "mod")
    senses: list[str] = []
    listed = _g(perception, "senses")
    for sense in listed if isinstance(listed, list) else []:
        kind = _g(sense, "type")
        if not isinstance(kind, str) or not kind:
            continue
        # The one sense whose name keeps a hyphen.
        text = "low-light vision" if kind == "low-light-vision" else _words(kind)
        acuity, distance = _g(sense, "acuity"), _g(sense, "range")
        if isinstance(acuity, str) and acuity:
            text += f" ({acuity})"
        if isinstance(distance, int):
            text += f" {distance} feet"
        senses.append(text)
    other = _plain(_g(perception, "details"))
    if other:
        senses.append(other)
    parts = [f"{mod:+d}"] if isinstance(mod, int) else []
    if senses:
        parts.append(", ".join(senses))
    return "; ".join(parts) or None


def _format_languages(languages: object) -> str | None:
    spoken = [name.title() for name in _named(_g(languages, "value"))]
    parts = [", ".join(spoken)] if spoken else []
    note = _note(_g(languages, "details"))
    if note:
        parts.append(note)
    return "; ".join(parts) or None


def _format_skills(skills: object, items: Sequence[object]) -> str | None:
    """`Athletics +16 (+20 to Climb), Warfare Lore +10`, in alphabetical order.

    Lore skills are not among a creature's skills in Foundry: each is an
    embedded `lore` item.
    """
    found: dict[str, str] = {}
    for slug, skill in skills.items() if isinstance(skills, Mapping) else ():
        base = _g(skill, "base")
        if not isinstance(slug, str) or not isinstance(base, int):
            continue
        text = f"{base:+d}"
        special = _g(skill, "special")
        for variant in special if isinstance(special, list) else []:
            other, label = _g(variant, "base"), _g(variant, "label")
            if isinstance(other, int) and isinstance(label, str) and label:
                text += f" ({other:+d} {label})"
        note = _note(_g(skill, "note"))
        if note:
            text += f" ({note})"
        found[_words(slug).title()] = text
    for item in items:
        name, mod = _g(item, "name"), _g(item, "system", "mod", "value")
        if _g(item, "type") == "lore" and isinstance(name, str) and isinstance(mod, int):
            found[name.strip()] = f"{mod:+d}"
    return ", ".join(f"{name} {found[name]}" for name in sorted(found)) or None


_ABILITIES = ("str", "dex", "con", "int", "wis", "cha")


def _format_abilities(abilities: object) -> str | None:
    mods = [_g(abilities, key, "mod") for key in _ABILITIES]
    if not all(isinstance(mod, int) for mod in mods):
        return None
    return ", ".join(
        f"{key.capitalize()} {mod:+d}" for key, mod in zip(_ABILITIES, mods, strict=True)
    )


# The embedded item types that are things a creature carries.
_GEAR = frozenset(
    {"weapon", "armor", "shield", "equipment", "consumable", "ammo", "treasure", "backpack"}
)


def _format_gear(items: Sequence[object]) -> str | None:
    carried: list[str] = []
    for item in items:
        name = _g(item, "name")
        if _g(item, "type") not in _GEAR or not isinstance(name, str) or not name.strip():
            continue
        quantity = _g(item, "system", "quantity")
        many = isinstance(quantity, int) and quantity > 1
        listed = f"{name.strip()} (×{quantity})" if many else name.strip()
        if _g(item, "type") == "shield":
            listed += _shield_note(_g(item, "system"))
        carried.append(listed)
    return ", ".join(carried) or None


def _shield_note(system: object) -> str:
    """` (Hardness 5, HP 20, BT 10)`, as a statblock lists a creature's shield."""
    hardness, hp = _g(system, "hardness"), _g(system, "hp", "max")
    if not isinstance(hardness, int) or not isinstance(hp, int) or hp <= 0:
        return ""
    # Some shields are stored with more Hit Points left than they can have;
    # which number was meant is not for this code to guess.
    if _g(system, "hp", "value") != hp:
        return ""
    return f" (Hardness {hardness}, HP {hp}, BT {hp // 2})"


def _creature(s: Mapping, items: Sequence[object] = ()) -> tuple[tuple[str, str], ...]:
    fort, ref, will = (
        _g(s, "saves", "fortitude", "value"),
        _g(s, "saves", "reflex", "value"),
        _g(s, "saves", "will", "value"),
    )
    saves = None
    if all(isinstance(v, int) for v in (fort, ref, will)):
        saves = f"Fort {fort:+d}, Ref {ref:+d}, Will {will:+d}"
        all_saves = _note(_g(s, "attributes", "allSaves", "value"))
        if all_saves:
            saves = f"{saves}; {all_saves}"
    hp = _g(s, "attributes", "hp", "max")
    if hp is None:
        hp = _g(s, "attributes", "hp", "value")
    # The order of a statblock, except that the lists that can run long come
    # last: a reader that shows only so many fields then drops those, not AC.
    adjustment = _g(s, "attributes", "adjustment")
    return _pairs(
        ("Level", _g(s, "details", "level", "value")),
        # Foundry stores an elite or weak creature as the creature it is made
        # from and applies the adjustment in play, so every number here and in
        # the entry's text is the unadjusted one.
        (
            "Adjustment",
            f"{adjustment} (not applied: these are the statistics before it)"
            if adjustment in ("elite", "weak")
            else None,
        ),
        ("Size", _g(s, "traits", "size", "value")),
        ("Perception", _format_perception(_g(s, "perception"))),
        (
            "AC",
            _with_note(_g(s, "attributes", "ac", "value"), _g(s, "attributes", "ac", "details")),
        ),
        ("Saves", saves),
        ("HP", _with_note(hp, _g(s, "attributes", "hp", "details"))),
        ("Hardness", _g(s, "attributes", "hardness", "value")),
        *_defences(_g(s, "attributes")),
        ("Speed", _format_speed(_g(s, "attributes", "speed"))),
        ("Languages", _format_languages(_g(s, "details", "languages"))),
        ("Skills", _format_skills(_g(s, "skills"), items)),
        ("Abilities", _format_abilities(_g(s, "abilities"))),
        ("Items", _format_gear(items)),
    )


def spell_traditions(system: object) -> tuple[str, ...]:
    """The magical traditions whose casters can learn a spell.

    Args:
        system: The spell document's `system` data.

    Returns:
        The traditions (`arcane`, `divine`, `occult`, `primal`) in the order
        the compendium gives them, each once. Empty for a focus spell or a
        ritual, which belong to no tradition, and for anything not a spell.
    """
    listed = _g(system, "traits", "traditions")
    names = [t for t in (listed if isinstance(listed, list) else []) if isinstance(t, str) and t]
    return tuple(dict.fromkeys(names))


def _spell(s: Mapping) -> tuple[tuple[str, str], ...]:
    area = _g(s, "area")
    area_str = None
    if isinstance(area, Mapping):
        if area.get("details"):
            area_str = area["details"]
        elif area.get("value") is not None:
            area_str = f"{area['value']}-foot {area.get('type') or ''}".strip()
    cast = _g(s, "time", "value")
    return _pairs(
        ("Rank", _g(s, "level", "value")),
        ("Traditions", ", ".join(spell_traditions(s))),
        ("Cast", casting_time(cast) if isinstance(cast, str) else cast),
        ("Range", _g(s, "range", "value")),
        ("Area", area_str),
        ("Targets", _g(s, "target", "value")),
        ("Duration", _format_duration(_g(s, "duration"))),
        ("Defense", _format_defense(_g(s, "defense"))),
    )


def _signed(value: object) -> str | None:
    return f"{value:+d}" if isinstance(value, int) else None


def _penalty(value: object, unit: str = "") -> str | None:
    """`-3`, `-10 feet`, or the dash the armour table prints for no penalty."""
    if not isinstance(value, int):
        return None
    return f"{value:+d}{unit}" if value else _NONE


def _dice(number: object, die: object) -> str | None:
    """`2d6`, or the bare number when no die is rolled; None for no amount."""
    if not isinstance(number, int) or number <= 0:
        return None
    if isinstance(die, int) and die > 0:
        die = f"d{die}"
    return f"{number}{die}" if isinstance(die, str) and die else str(number)


def _format_weapon_damage(s: Mapping) -> str | None:
    """`1d8 fire plus 1 persistent fire plus 1 fire splash`, as a Strike is written.

    The die is the weapon's own: what a striking rune adds is in `Runes`.
    """
    damage = _g(s, "damage")
    kind = _g(damage, "damageType")
    kind = kind if isinstance(kind, str) else ""
    parts: list[str] = []
    # An acid flask or a blowgun deals a flat 1; a glue bomb deals nothing.
    amount = _dice(_g(damage, "dice"), _g(damage, "die"))
    if amount:
        parts.append(f"{amount} {kind}".strip())
    persistent = _dice(_g(damage, "persistent", "number"), _g(damage, "persistent", "faces"))
    if persistent:
        lasting = _g(damage, "persistent", "type")
        lasting = lasting if isinstance(lasting, str) else ""
        parts.append(f"{persistent} persistent {lasting}".strip())
    splash = _dice(_g(s, "splashDamage", "value"), None)
    if splash:
        parts.append(" ".join(part for part in (splash, kind, "splash") if part))
    return " plus ".join(parts) or None


def _trait_list(traits: object) -> str | None:
    listed = traits if isinstance(traits, list) else []
    return ", ".join(format_trait(t) for t in listed if isinstance(t, str) and t) or None


def _format_melee_usage(s: Mapping) -> str | None:
    """How a combination weapon is used in melee: `1d8 slashing; sword (versatile P)`."""
    usage = _g(s, "meleeUsage")
    if not isinstance(usage, Mapping):
        return None
    # It strikes with as many dice in melee as it fires.
    amount = _dice(_g(s, "damage", "dice"), _g(usage, "damage", "die"))
    kind = _g(usage, "damage", "type")
    parts = [" ".join(part for part in (amount, kind) if isinstance(part, str) and part)]
    group = _g(usage, "group")
    traits = _trait_list(_g(usage, "traits"))
    grouped = _words(group) if isinstance(group, str) else ""
    parts.append(f"{grouped} ({traits})".strip() if traits else grouped)
    return "; ".join(part for part in parts if part) or None


def _format_reload(reload: object) -> str | None:
    value = _g(reload, "value")
    # A thrown weapon's reload is written "-", and a melee weapon has none.
    if not isinstance(value, str) or not value.strip().isdigit():
        return None
    # Ten actions is how the data says what is printed as a minute.
    return "1 minute" if int(value) == 10 else str(int(value))


_HANDS = {"held-in-one-hand": "1", "held-in-one-plus-hands": "1+", "held-in-two-hands": "2"}
# What the equipment tables print where an item has no penalty or requirement.
_NONE = "\u2014"
_FUNDAMENTAL_RUNES = {
    "striking": {1: "striking", 2: "greater striking", 3: "major striking", 4: "mythic striking"},
    "resilient": {
        1: "resilient",
        2: "greater resilient",
        3: "major resilient",
        4: "mythic resilient",
    },
    "reinforcing": {
        1: "minor reinforcing",
        2: "lesser reinforcing",
        3: "moderate reinforcing",
        4: "greater reinforcing",
        5: "major reinforcing",
        6: "supreme reinforcing",
    },
}
_LOWER_TO_UPPER = re.compile(r"(?<=[a-z])(?=[A-Z])")
_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def _format_runes(runes: object) -> str | None:
    """`+2, greater striking, shock`: the runes a specific magic item is made with."""
    parts: list[str] = []
    potency = _g(runes, "potency")
    if isinstance(potency, int) and potency > 0:
        parts.append(f"+{potency}")
    for key, names in _FUNDAMENTAL_RUNES.items():
        grade = _g(runes, key)
        if isinstance(grade, int) and grade in names:
            parts.append(names[grade])
    # A list, or a mapping by slot number with the empty slots left in.
    properties = _g(runes, "property")
    if isinstance(properties, Mapping):
        properties = list(properties.values())
    for rune in properties if isinstance(properties, list) else []:
        if isinstance(rune, str) and rune:
            # Foundry's keys for these are camel case: `greaterFlaming`.
            parts.append(_LOWER_TO_UPPER.sub(" ", rune).lower())
    return ", ".join(parts) or None


def _base_item(s: Mapping, name: str) -> str | None:
    """The item a specific one is made from, unless it is that item itself."""
    base = _g(s, "baseItem")
    if not isinstance(base, str) or not base:
        return None
    # Foundry's slugs drop an apostrophe: "Explorer's Clothing" is `explorers-clothing`.
    own = _NOT_SLUG.sub("-", name.lower().replace("'", "").replace("\u2019", "")).strip("-")
    return None if base == own else _words(base)


def _durability(s: Mapping) -> tuple[tuple[str, object], ...]:
    """Hardness, and Hit Points with the Broken Threshold, for an item that has them."""
    hardness, hp = _g(s, "hardness"), _g(s, "hp", "max")
    return (
        ("Hardness", hardness if isinstance(hardness, int) and hardness > 0 else None),
        # An item is broken at half its Hit Points, rounded down.
        ("HP (BT)", f"{hp} ({hp // 2})" if isinstance(hp, int) and hp > 0 else None),
    )


def _category_and_group(s: Mapping) -> tuple[tuple[str, object], ...]:
    category, group = _g(s, "category"), _g(s, "group")
    return (
        ("Category", _words(category) if isinstance(category, str) else None),
        ("Group", _words(group) if isinstance(group, str) else None),
    )


def _weapon(s: Mapping, name: str) -> tuple[tuple[str, str], ...]:
    usage = _g(s, "usage", "value")
    hands = _HANDS.get(usage) if isinstance(usage, str) else None
    distance = _g(s, "range")
    ammunition = _g(s, "ammo", "baseType")
    # The columns of the weapon tables, then what a specific weapon adds.
    return _pairs(
        ("Level", _g(s, "level", "value")),
        ("Price", _format_price(_g(s, "price"))),
        ("Damage", _format_weapon_damage(s)),
        ("Melee Usage", _format_melee_usage(s)),
        ("Bulk", _g(s, "bulk", "value")),
        ("Hands", hands),
        ("Range", f"{distance} feet" if isinstance(distance, int) else None),
        ("Reload", _format_reload(_g(s, "reload"))),
        ("Ammunition", _words(ammunition) if isinstance(ammunition, str) else None),
        *_category_and_group(s),
        ("Weapon Traits", _trait_list(_g(s, "traits", "value"))),
        ("Base Weapon", _base_item(s, name)),
        ("Runes", _format_runes(_g(s, "runes"))),
        *_durability(s),
        # Handwraps and the like are worn, not held.
        ("Usage", None if hands else usage),
    )


def _armor(s: Mapping, name: str) -> tuple[tuple[str, str], ...]:
    strength = _g(s, "strength")
    return _pairs(
        ("Level", _g(s, "level", "value")),
        ("Price", _format_price(_g(s, "price"))),
        ("AC Bonus", _signed(_g(s, "acBonus"))),
        ("Dex Cap", _signed(_g(s, "dexCap"))),
        ("Check Penalty", _penalty(_g(s, "checkPenalty"))),
        ("Speed Penalty", _penalty(_g(s, "speedPenalty"), " feet")),
        # Null for armour that asks for no Strength at all.
        ("Strength", _signed(strength) if strength is not None else _NONE),
        ("Bulk", _g(s, "bulk", "value")),
        *_category_and_group(s),
        ("Base Armor", _base_item(s, name)),
        ("Runes", _format_runes(_g(s, "runes"))),
        *_durability(s),
    )


def _shield(s: Mapping, name: str) -> tuple[tuple[str, str], ...]:
    return _pairs(
        ("Level", _g(s, "level", "value")),
        ("Price", _format_price(_g(s, "price"))),
        ("AC Bonus", _signed(_g(s, "acBonus"))),
        ("Speed Penalty", _penalty(_g(s, "speedPenalty"), " feet")),
        ("Bulk", _g(s, "bulk", "value")),
        *_durability(s),
        ("Base Shield", _base_item(s, name)),
        ("Runes", _format_runes(_g(s, "runes"))),
    )


_EQUIPMENT_KINDS = {"weapon": _weapon, "armor": _armor, "shield": _shield}


def _equipment(s: Mapping, kind: str = "", name: str = "") -> tuple[tuple[str, str], ...]:
    # By the document's type and not by its fields: every consumable has a
    # `damage` field as well.
    specific = _EQUIPMENT_KINDS.get(kind)
    if specific:
        return specific(s, name)
    return _pairs(
        ("Level", _g(s, "level", "value")),
        ("Price", _format_price(_g(s, "price"))),
        ("Bulk", _g(s, "bulk", "value")),
        ("Usage", _g(s, "usage", "value")),
        *_durability(s),
    )


def _feat(s: Mapping) -> tuple[tuple[str, str], ...]:
    return _pairs(
        ("Level", _g(s, "level", "value")),
        ("Activity", _activity(s)),
        # Separated as Archives of Nethys separates them: a prerequisite may
        # hold commas of its own ("trained in Arcana, Nature, or Religion").
        (PREREQUISITES_LABEL, "; ".join(prerequisites(s))),
    )


def _action(s: Mapping) -> tuple[tuple[str, str], ...]:
    return _pairs(
        ("Activity", _activity(s)),
        ("Category", _g(s, "category")),
    )


def _format_stealth(s: Mapping) -> str | None:
    """`DC 18 (trained)` for a simple hazard, `+16 (expert)` for a complex one.

    Foundry stores the modifier for both. A simple hazard never rolls it: what
    is printed for one is the DC, ten higher.
    """
    value = _g(s, "attributes", "stealth", "value")
    note = _plain(_g(s, "attributes", "stealth", "details"))
    # Zero is how the data says "none", as for a hazard that is in plain sight.
    if not isinstance(value, int) or value == 0:
        return note
    stealth = f"{value:+d}" if _g(s, "details", "isComplex") is True else f"DC {value + 10}"
    if note is None:
        return stealth
    # The note opens with the proficiency in parentheses and may run on:
    # "(expert) or DC 31 Perception (master) to notice the control panel".
    return f"{stealth} {note}" if note.startswith("(") else f"{stealth} ({note})"


def _states_threshold(note: str) -> bool:
    """Whether a hazard's Hit Point note gives the Broken Threshold of those Hit Points.

    Some do, and not always as half ("BT 36" of 58). A threshold that follows
    other Hit Points in the note belongs to those: "Spout HP 32 (BT 16)".
    """
    stated, other = note.find("BT"), note.find("HP")
    return stated >= 0 and (other < 0 or stated < other)


def _format_hazard_hp(hp: object, details: object) -> object:
    """`56 (BT 28) to destroy the control panel`: Hit Points as a hazard prints them.

    A hazard is broken at half its Hit Points, which the data leaves to be
    worked out. The note is usually about what the Hit Points are of, or about
    another part of the hazard with numbers of its own.
    """
    if not hp:
        return None
    note = _note(details)
    if note and _states_threshold(note):
        # "(BT 30) to destroy the seal" already reads as the rest of the line.
        return f"{hp} {note}" if note.startswith("(BT") else _with_note(hp, details)
    # One Hit Point cannot be halved.
    if not isinstance(hp, int) or hp < 2:
        return _with_note(hp, details)
    text = f"{hp} (BT {hp // 2})"
    if note is None:
        return text
    return f"{text} {note}" if note.startswith("to ") else f"{text}; {note}"


def _hazard(s: Mapping, items: Sequence[object] = ()) -> tuple[tuple[str, str], ...]:
    complexity = _g(s, "details", "isComplex")
    # A hazard has only the saves it can be made to attempt, and the data
    # writes the ones it lacks as 0 or null. The same goes for AC, Hardness and
    # Hit Points: a haunt has none.
    saves = ", ".join(
        f"{label} {value:+d}"
        for label, key in (("Fort", "fortitude"), ("Ref", "reflex"), ("Will", "will"))
        if isinstance(value := _g(s, "saves", key, "value"), int) and value
    )
    hp = _g(s, "attributes", "hp", "max") or _g(s, "attributes", "hp", "value")
    return _pairs(
        ("Level", _g(s, "details", "level", "value")),
        ("Complexity", {True: "complex", False: "simple"}.get(complexity)),
        ("Stealth", _format_stealth(s)),
        ("AC", _g(s, "attributes", "ac", "value") or None),
        ("Saves", saves),
        ("Hardness", _g(s, "attributes", "hardness") or None),
        ("HP", _format_hazard_hp(hp, _g(s, "attributes", "hp", "details"))),
        *_defences(_g(s, "attributes")),
    )


_EXTRACTORS = {
    "spell": _spell,
    "feat": _feat,
    "action": _action,
}


# The categories whose header also draws on the document's embedded items.
_ACTOR_EXTRACTORS = {"creature": _creature, "hazard": _hazard}


def extract_stats(
    category: str,
    system: Mapping,
    items: Sequence[object] = (),
    *,
    kind: str = "",
    name: str = "",
) -> tuple[tuple[str, str], ...]:
    """Build the stat header of an entry.

    Args:
        category: The category whose header layout to use.
        system: The Foundry document's `system` data.
        items: The documents embedded in a creature or hazard (its `items`),
            for the lore skills and the gear a creature's header lists.
        kind: The document's `type`. Equipment is one category of several
            types, and a `weapon`, an `armor` and a `shield` each have
            statistics of their own.
        name: The document's name, by which a specific magic item is told
            from the base item it is made from.

    Returns:
        (label, value) pairs in display order; empty for a category with no
        header. A field the document does not have is left out.
    """
    actor = _ACTOR_EXTRACTORS.get(category)
    if actor:
        return actor(system, items)
    if category == "equipment":
        return _equipment(system, kind, name)
    extractor = _EXTRACTORS.get(category)
    return extractor(system) if extractor else ()
