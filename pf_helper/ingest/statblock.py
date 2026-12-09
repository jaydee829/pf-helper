"""The text of a creature or hazard entry, built from a Foundry actor document.

Foundry keeps an actor's rules in two places that an item never uses. Prose is
in `system.details` (`publicNotes` for a creature; `description`, `disable`,
`routine` and `reset` for a hazard). What the actor can do is a list of
embedded documents under `items`: abilities (`action`), attacks (`melee`),
spell lists (`spellcastingEntry` and `spell`), and gear. This module turns both
into the body of a statblock, in the order one is read in a bestiary.

The numbers at the top of a statblock (AC, saves, immunities, skills, gear) are
the entry's stat header (see `extract`), and are not repeated here.

Three things are left out on purpose:

* `privateNotes`. Foundry shows it to the GM alone, and what is in it is mostly
  the compendium maintainers' remarks on their own data.
* The rules of an ability every monster shares. A creature's Grab holds only a
  reference to the bestiary glossary (`@Localize[PF2E.NPC.Abilities.Glossary.Grab]`);
  the glossary ability is an entry of its own, and a printed statblock gives
  such an ability by name. What the creature adds (an aura's size, a DC) stays,
  and so does the rule itself when the caller does not list it as an entry.
* The text of spells. Each is an entry of its own, and a statblock lists
  spells by name.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping

from pf_helper.ingest.action_costs import ACTION_COSTS, ACTIVITIES

Cleaner = Callable[[str], str]

# A reference to a glossary ability, with the paragraph around it when it is
# the whole of one.
_GLOSSARY = re.compile(
    r"(<p>\s*)?@Localize\[\s*(PF2E\.NPC\.Abilities\.Glossary\.[^\[\]]*?)\s*\](?(1)\s*</p>)"
)
# A character of text: one that is not inside a tag.
_TEXT = re.compile(r"[^\s<>](?![^<>]*>)")
_BLANK_LINES = re.compile(r"\n\s*\n")
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
# The value a trait carries after its name: a distance, a die or a damage letter.
_TRAIT_VALUE = re.compile(r"(.+)-(\d+|\d*d\d+|[a-z])")
_TRAITS_IN_FEET = frozenset({"reach", "range", "range-increment", "scatter", "thrown", "volley"})

# Foundry writes a frequency's period as a word or as an ISO 8601 duration.
_PERIODS = {
    "PT1M": "minute",
    "PT10M": "10 minutes",
    "PT1H": "hour",
    "PT24H": "day",
    "P1W": "week",
    "P1M": "month",
    "P1Y": "year",
}
_TIMES = {1: "once", 2: "twice"}
_ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}


def _get(node: object, *path: str) -> object:
    for key in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _has_text(html: str) -> bool:
    return _TEXT.search(html) is not None


def _slug(name: str) -> str:
    return _NOT_SLUG.sub("-", name.lower()).strip("-")


def _items(doc: Mapping, kind: str) -> list[Mapping]:
    """The embedded documents of one type that have a name and a `system`."""
    return [
        item
        for item in _list(doc.get("items"))
        if isinstance(item, Mapping)
        and item.get("type") == kind
        and _str(item.get("name")).strip()
        and isinstance(item.get("system"), Mapping)
    ]


def glossary_keys(html: str) -> list[str]:
    """List the bestiary-glossary abilities a description refers to.

    Args:
        html: A Foundry description, before cleaning.

    Returns:
        Their translation keys (`PF2E.NPC.Abilities.Glossary.Grab`), in order.
    """
    return [match.group(2) for match in _GLOSSARY.finditer(html or "")]


def _block(head: str, text: str) -> str:
    """One statblock entry: its heading line, then its text with no blank lines.

    Blank lines separate one ability from the next, so the paragraphs of a
    single ability (Trigger, Effect) are kept on consecutive lines.
    """
    text = _BLANK_LINES.sub("\n", text).strip()
    return f"{head}\n{text}" if text else head


def format_trait(trait: str) -> str:
    """Write a trait slug the way a statblock does.

    Args:
        trait: Foundry's slug, such as `reach-10`, `deadly-d10` or `versatile-p`.

    Returns:
        `reach 10 feet`, `deadly d10`, `versatile P`; a trait with no value is
        returned as it is.
    """
    match = _TRAIT_VALUE.fullmatch(trait)
    if match is None:
        # The one trait whose value can be a word: `versatile-vitality`.
        name, _, value = trait.partition("-")
        return f"{name} {value}" if name == "versatile" and value else trait
    name, value = match.groups()
    if value.isdigit():
        return f"{name} {value} feet" if name in _TRAITS_IN_FEET else f"{name} {value}"
    return f"{name} {value.upper() if len(value) == 1 else value}"


def _traits(system: Mapping, *more: str) -> str:
    listed = [format_trait(t) for t in _list(_get(system, "traits", "value")) if isinstance(t, str)]
    listed += more
    return f" ({', '.join(listed)})" if listed else ""


def _frequency(frequency: object) -> str:
    times, period = _get(frequency, "max"), _get(frequency, "per")
    if not isinstance(times, int) or not isinstance(period, str) or not period:
        return ""
    return f"Frequency {_TIMES.get(times, f'{times} times')} per {_PERIODS.get(period, period)}"


def _ability(item: Mapping, clean: Cleaner, glossary: Collection[str]) -> str:
    system = item["system"]
    kind = _get(system, "actionType", "value")
    cost = _get(system, "actions", "value")
    activity = ACTION_COSTS.get(cost, "") if kind == "action" else ACTIVITIES.get(kind, "")
    head = " ".join(part for part in (item["name"].strip(), activity) if part) + _traits(system)
    html = _GLOSSARY.sub(
        lambda match: "" if match.group(2) in glossary else match.group(0),
        _str(_get(system, "description", "value")),
    )
    lines = []
    frequency = _frequency(system.get("frequency"))
    # Most descriptions open with the frequency; the field is then a repeat.
    if frequency and "Frequency" not in html:
        lines.append(frequency)
    if _has_text(html):
        lines.append(clean(html))
    return _block(head, "\n".join(lines))


def _abilities(
    actions: Iterable[Mapping],
    clean: Cleaner,
    glossary: Collection[str],
    header: str = "",
    category: object = ...,
) -> list[str]:
    blocks = []
    for item in actions:
        system = item["system"]
        if category is not ... and system.get("category") != category:
            continue
        # A bonus the authors also entered as an ability so that it shows on the
        # sheet ("+1 Status to All Saves vs. Magic"): the header has said it.
        said = not _has_text(_str(_get(system, "description", "value")))
        if said and header and item["name"].strip().casefold() in header:
            continue
        blocks.append(_ability(item, clean, glossary))
    return blocks


def _effect_name(effect: str, actions: list[Mapping]) -> str:
    """The name of the ability a Strike's effect slug stands for.

    The slug is the ability's own (`knockdown`), or its name's with the
    creature's in front (`lich-siphon-life`); a glossary ability the creature
    does not list separately has only the slug.
    """
    best = ""
    for item in actions:
        name = item["name"].strip()
        slugs = {_slug(name), _str(item["system"].get("slug"))} - {""}
        if effect in slugs:
            return name
        if any(effect.endswith(f"-{slug}") for slug in slugs) and len(name) > len(best):
            best = name
    return best or " ".join(word.capitalize() for word in effect.split("-"))


def _damage(roll: object) -> str:
    amount, kind = _str(_get(roll, "damage")).strip(), _str(_get(roll, "damageType"))
    category = _get(roll, "category")
    parts = [amount]
    if category in ("persistent", "precision"):
        parts.append(category)
    if kind and kind != "untyped":
        parts.append(kind)
    if category == "splash":
        parts.append("splash")
    return " ".join(part for part in parts if part)


def _strike(item: Mapping, actions: list[Mapping], clean: Cleaner, penalties: bool = False) -> str:
    """One Strike. With `penalties`, its bonus on a second and a third attack too."""
    system = item["system"]
    reach = system.get("range")
    increment, maximum = _get(reach, "increment"), _get(reach, "max")
    ranged = []
    if isinstance(increment, int):
        ranged.append(f"range increment {increment} feet")
    elif isinstance(maximum, int):
        ranged.append(f"range {maximum} feet")
    head = f"{'Ranged' if ranged else 'Melee'} {ACTION_COSTS[1]} {item['name'].strip()}"
    bonus = _get(system, "bonus", "value")
    html = _str(_get(system, "description", "value"))
    if isinstance(bonus, int):
        head += f" {bonus:+d}"
        # A Strike whose own note is about the penalty ("no multiple attack
        # penalty") is not given numbers that contradict it.
        if penalties and "multiple attack penalty" not in html.lower():
            step = 4 if "agile" in _list(_get(system, "traits", "value")) else 5
            head += f" [{bonus - step:+d}/{bonus - 2 * step:+d}]"
    head += _traits(system, *ranged)
    rolls = system.get("damageRolls")
    dealt = [_damage(roll) for roll in (rolls.values() if isinstance(rolls, Mapping) else [])]
    effects = [
        _effect_name(effect, actions)
        for effect in _list(_get(system, "attackEffects", "value"))
        if isinstance(effect, str) and effect
    ]
    dealt = [part for part in dealt if part]
    if dealt:
        head += f", Damage {' plus '.join(dealt + effects)}"
    elif effects:
        head += f", Effect {' plus '.join(effects)}"
    return _block(head, clean(html) if _has_text(html) else "")


def _ordinal(rank: int) -> str:
    return _ORDINALS.get(rank, f"{rank}th")


def _counted(names: list[str]) -> str:
    """`Fly, Fly, Blur` -> `Fly (×2), Blur`, in order of first appearance."""
    counts: dict[str, int] = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    return ", ".join(name if n == 1 else f"{name} (×{n})" for name, n in counts.items())


def _spell_rank(spell: Mapping) -> int | None:
    """The rank a spell is cast at, or None for a cantrip."""
    system = spell["system"]
    if "cantrip" in _list(_get(system, "traits", "value")):
        return None
    for rank in (_get(system, "location", "heightenedLevel"), _get(system, "level", "value")):
        if isinstance(rank, int):
            return rank
    return 1


def _spell_name(spell: Mapping) -> str:
    name = spell["name"].strip()
    uses = _get(spell["system"], "location", "uses", "max")
    return f"{name} (×{uses})" if isinstance(uses, int) and uses > 1 else name


def _by_rank(entry: Mapping, spells: list[Mapping]) -> dict[int | None, list[str]]:
    """Spell names by rank. A prepared caster's are read from its slots."""
    by_id = {spell.get("_id"): spell for spell in spells}
    slots = _get(entry["system"], "slots")
    ranked: dict[int | None, list[str]] = {}
    for key, slot in slots.items() if isinstance(slots, Mapping) else ():
        rank = key.removeprefix("slot") if isinstance(key, str) else ""
        for prepared in _list(_get(slot, "prepared")):
            spell = by_id.get(_get(prepared, "id"))
            if spell is not None and rank.isdigit():
                ranked.setdefault(int(rank) or None, []).append(_spell_name(spell))
    if ranked:
        return ranked
    # Spontaneous, innate and focus spells, and a prepared list whose slots
    # were never filled in, carry their rank themselves.
    for spell in spells:
        ranked.setdefault(_spell_rank(spell), []).append(_spell_name(spell))
    return ranked


def _rank_lines(
    ranked: Mapping[int | None, list[str]], cantrip_rank: int, slots: object = None
) -> list[str]:
    lines = []
    for rank in sorted((r for r in ranked if r is not None), reverse=True):
        label = _ordinal(rank)
        available = _get(slots, f"slot{rank}", "max")
        if isinstance(available, int) and available > 0:
            label += f" ({available} slot{'s' if available != 1 else ''})"
        lines.append(f"{label}: {_counted(ranked[rank])}")
    if None in ranked:
        lines.append(f"Cantrips ({_ordinal(cantrip_rank)}): {_counted(ranked[None])}")
    return lines


def _spellcasting(doc: Mapping) -> list[str]:
    spells = _items(doc, "spell")
    level = _get(doc, "system", "details", "level", "value")
    # A creature's cantrips are heightened to half its level, rounded up.
    by_level = max(1, -(-level // 2)) if isinstance(level, int) else 1
    blocks = []
    for entry in _items(doc, "spellcastingEntry"):
        system = entry["system"]
        mine = [s for s in spells if _get(s["system"], "location", "value") == entry.get("_id")]
        if not mine:
            continue
        kind = _get(system, "prepared", "value")
        head = [entry["name"].strip()]
        dc, attack = _get(system, "spelldc", "dc"), _get(system, "spelldc", "value")
        stated = []
        if isinstance(dc, int) and dc:
            stated.append(f"DC {dc}")
        if isinstance(attack, int) and attack:
            stated.append(f"attack {attack:+d}")
        points = _get(doc, "system", "resources", "focus", "max")
        if kind == "focus" and isinstance(points, int) and points > 0:
            stated.append(f"{points} Focus Point{'s' if points != 1 else ''}")
        if stated:
            head.append(", ".join(stated))
        heightened = _get(system, "autoHeightenLevel", "value")
        cantrip_rank = heightened if isinstance(heightened, int) and heightened else by_level
        slots = system.get("slots") if kind == "spontaneous" else None
        lines = _rank_lines(_by_rank(entry, mine), cantrip_rank, slots)
        blocks.append(_block(" ".join(head), "\n".join(lines)))
    rituals = [s for s in spells if s["system"].get("ritual")]
    if rituals:
        ranked: dict[int | None, list[str]] = {}
        for ritual in rituals:
            rank = _get(ritual["system"], "level", "value")
            ranked.setdefault(rank if isinstance(rank, int) else 1, []).append(_spell_name(ritual))
        dc = _get(doc, "system", "spellcasting", "rituals", "dc")
        head = f"Rituals DC {dc}" if isinstance(dc, int) and dc else "Rituals"
        blocks.append(_block(head, "\n".join(_rank_lines(ranked, by_level))))
    return blocks


def _prose(html: object, clean: Cleaner, label: str = "") -> list[str]:
    if not isinstance(html, str) or not _has_text(html):
        return []
    text = clean(html)
    return [f"{label} {text}" if label else text] if text else []


def _header_text(header: Iterable[tuple[str, str]]) -> str:
    return " ".join(value for _, value in header).casefold()


def creature_text(
    doc: Mapping,
    clean: Cleaner,
    header: Iterable[tuple[str, str]] = (),
    glossary: Collection[str] = (),
) -> str:
    """Build the text of a creature entry from its Foundry `npc` document.

    The statblock comes in a bestiary's order: the abilities that go with the
    creature's senses and skills, its defensive abilities and reactions, its
    Strikes, its spells, and its other actions. The lore comes after it, not
    before as in a bestiary: a reader that cuts a long entry short should lose
    the lore, not the Strikes.

    Args:
        doc: The parsed document.
        clean: Turns a Foundry description into plain text.
        header: The entry's stat header. An ability that has no text and
            whose name the header already states is not shown again.
        glossary: The translation keys of the glossary abilities that are
            entries of their own. An ability that refers to one of them is
            given by name, without the glossary's text.

    Returns:
        Plain text, one statblock entry per paragraph. Empty when the document
        has neither notes nor items.
    """
    details = _get(doc, "system", "details")
    blurb = _str(_get(details, "blurb")).strip()
    parts = [blurb] if blurb else []
    actions = _items(doc, "action")
    said = _header_text(header)
    parts += _abilities(actions, clean, glossary, said, "interaction")
    parts += _abilities(actions, clean, glossary, said, "defensive")
    parts += [_strike(item, actions, clean, penalties=True) for item in _items(doc, "melee")]
    parts += _spellcasting(doc)
    rest = [a for a in actions if a["system"].get("category") not in ("interaction", "defensive")]
    parts += _abilities(rest, clean, glossary, said)
    parts += _prose(_get(details, "publicNotes"), clean)
    return "\n\n".join(parts)


def hazard_text(doc: Mapping, clean: Cleaner, glossary: Collection[str] = ()) -> str:
    """Build the text of a hazard entry from its Foundry `hazard` document.

    The order is that of a printed hazard: what it is, how to disable it, its
    reactions and passive effects, its routine with the attacks and actions
    the routine uses, and how it resets.

    Args:
        doc: The parsed document.
        clean: Turns a Foundry description into plain text.
        glossary: As for `creature_text`.

    Returns:
        Plain text, one statblock entry per paragraph. Empty when the document
        has no details and no items.
    """
    details = _get(doc, "system", "details")
    actions = _items(doc, "action")
    in_routine = [a for a in actions if _get(a["system"], "actionType", "value") == "action"]
    parts = _prose(_get(details, "description"), clean)
    parts += _prose(_get(details, "disable"), clean, "Disable")
    parts += _abilities([a for a in actions if a not in in_routine], clean, glossary)
    parts += _prose(_get(details, "routine"), clean, "Routine")
    parts += [_strike(item, actions, clean) for item in _items(doc, "melee")]
    parts += _abilities(in_routine, clean, glossary)
    parts += _prose(_get(details, "reset"), clean, "Reset")
    return "\n\n".join(parts)
