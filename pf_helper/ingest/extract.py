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

from pf_helper.ingest.clean import clean_text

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
        carried.append(f"{name.strip()} (×{quantity})" if many else name.strip())
    return ", ".join(carried) or None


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
    return _pairs(
        ("Level", _g(s, "details", "level", "value")),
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


def _spell(s: Mapping) -> tuple[tuple[str, str], ...]:
    area = _g(s, "area")
    area_str = None
    if isinstance(area, Mapping):
        if area.get("details"):
            area_str = area["details"]
        elif area.get("value") is not None:
            area_str = f"{area['value']}-foot {area.get('type') or ''}".strip()
    traditions = _g(s, "traits", "traditions")
    trad_str = ", ".join(traditions) if isinstance(traditions, list) and traditions else None
    return _pairs(
        ("Rank", _g(s, "level", "value")),
        ("Traditions", trad_str),
        ("Cast", _g(s, "time", "value")),
        ("Range", _g(s, "range", "value")),
        ("Area", area_str),
        ("Targets", _g(s, "target", "value")),
        ("Duration", _format_duration(_g(s, "duration"))),
        ("Defense", _format_defense(_g(s, "defense"))),
    )


def _equipment(s: Mapping) -> tuple[tuple[str, str], ...]:
    return _pairs(
        ("Level", _g(s, "level", "value")),
        ("Price", _format_price(_g(s, "price"))),
        ("Bulk", _g(s, "bulk", "value")),
        ("Usage", _g(s, "usage", "value")),
    )


def _feat(s: Mapping) -> tuple[tuple[str, str], ...]:
    return _pairs(
        ("Level", _g(s, "level", "value")),
        ("Activity", _activity(s)),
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
        ("HP", _with_note(hp, _g(s, "attributes", "hp", "details")) if hp else None),
        *_defences(_g(s, "attributes")),
    )


_EXTRACTORS = {
    "spell": _spell,
    "equipment": _equipment,
    "feat": _feat,
    "action": _action,
}


# The categories whose header also draws on the document's embedded items.
_ACTOR_EXTRACTORS = {"creature": _creature, "hazard": _hazard}


def extract_stats(
    category: str, system: Mapping, items: Sequence[object] = ()
) -> tuple[tuple[str, str], ...]:
    """Build the stat header of an entry.

    Args:
        category: The category whose header layout to use.
        system: The Foundry document's `system` data.
        items: The documents embedded in a creature or hazard (its `items`),
            for the lore skills and the gear a creature's header lists.

    Returns:
        (label, value) pairs in display order; empty for a category with no
        header. A field the document does not have is left out.
    """
    actor = _ACTOR_EXTRACTORS.get(category)
    if actor:
        return actor(system, items)
    extractor = _EXTRACTORS.get(category)
    return extractor(system) if extractor else ()
