"""Per-category structured stat extraction from Foundry `system` data.

Returns an ordered tuple of (label, value) string pairs for get_entry's
category-aware header. Categories without a statblock return ().
All field paths are verified against the foundryvtt/pf2e repo.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping

_TAG = re.compile(r"<[^>]*>")


def _g(node: object, *path: str) -> object:
    cur = node
    for key in path:
        if not isinstance(cur, Mapping):
            return None
        cur = cur.get(key)
    return cur


def _pairs(*items: tuple[str, object]) -> tuple[tuple[str, str], ...]:
    return tuple((label, str(value)) for label, value in items if value is not None and value != "")


def _note(value: object) -> str | None:
    """A free-text qualifier as plain words, or None when there is none.

    Authors write the same note bare, in parentheses or as a paragraph
    (`void healing`, `(26 with shield raised)`, `<p>(trained)</p>`).
    """
    if not isinstance(value, str):
        return None
    text = " ".join(html.unescape(_TAG.sub(" ", value)).split())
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


def _creature(s: Mapping) -> tuple[tuple[str, str], ...]:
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
    perception = _g(s, "perception", "mod")
    perception = f"{perception:+d}" if isinstance(perception, int) else None
    hp = _g(s, "attributes", "hp", "max")
    if hp is None:
        hp = _g(s, "attributes", "hp", "value")
    return _pairs(
        ("Level", _g(s, "details", "level", "value")),
        ("Size", _g(s, "traits", "size", "value")),
        (
            "AC",
            _with_note(_g(s, "attributes", "ac", "value"), _g(s, "attributes", "ac", "details")),
        ),
        ("HP", _with_note(hp, _g(s, "attributes", "hp", "details"))),
        ("Perception", perception),
        ("Saves", saves),
        ("Speed", _format_speed(_g(s, "attributes", "speed"))),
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


def _hazard(s: Mapping) -> tuple[tuple[str, str], ...]:
    return _pairs(
        ("Level", _g(s, "details", "level", "value")),
        ("AC", _g(s, "attributes", "ac", "value")),
        ("HP", _g(s, "attributes", "hp", "value")),
        (
            "Stealth",
            _with_note(
                _g(s, "attributes", "stealth", "value"), _g(s, "attributes", "stealth", "details")
            ),
        ),
    )


_EXTRACTORS = {
    "creature": _creature,
    "spell": _spell,
    "equipment": _equipment,
    "feat": _feat,
    "action": _action,
    "hazard": _hazard,
}


def extract_stats(category: str, system: Mapping) -> tuple[tuple[str, str], ...]:
    extractor = _EXTRACTORS.get(category)
    return extractor(system) if extractor else ()
