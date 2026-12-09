"""What `/encounter` makes of its lists: levels, or names looked up for their level.

Discord has no option that takes a list, so creatures and hazards come as one
text with commas between the items. An item is a level (`3`, `-1`) or the exact
name of an entry, either with a count (`2x 3`, `goblin warrior x2`). Reading the
text is pure; only a name needs the index. A name is never guessed at: one that
no entry has, or that several share, is refused with what to type instead.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from pf_helper.gm.encounters import MAX_PARTICIPANTS
from pf_helper.models import EntryDetail
from pf_helper.retrieval.base import Retriever

_QUOTED_LIMIT = 60
# A name may hold commas ("Tarrasque, The Armageddon Engine"), which the list
# has already been split at. This many neighbouring items are tried as one name.
_MAX_NAME_PARTS = 3
_NAMESAKES_SHOWN = 4
_CLOSE_CUTOFF = 0.6  # difflib ratio for a "did you mean": only what is very close
_CLOSE_HITS = 6

_X = r"[x×]"
_LEVEL = re.compile(r"[+-]?\d+")
# "2x 3", "2x3" and "2 x 3" are two of level 3; "3 x2" is level 3 twice: an x
# set apart from the first number and against the second belongs to the second.
_LEVEL_THEN_COUNT = re.compile(rf"(?P<level>-?\d+)\s+{_X}(?P<count>\d+)", re.IGNORECASE)
_COUNT_THEN_LEVEL = re.compile(rf"(?P<count>\d+)\s*{_X}\s*(?P<level>-?\d+)", re.IGNORECASE)
# A negative number can only be the level.
_NEGATIVE_LEVEL_THEN_COUNT = re.compile(rf"(?P<level>-\d+)\s*{_X}\s*(?P<count>\d+)", re.IGNORECASE)
# The space is what tells a count from a name that starts with a number or ends
# in an x ("287's Ghost", "Onyx 2").
_COUNT_THEN_NAME = re.compile(rf"(?P<count>\d+)\s*{_X}?\s+(?P<name>\S.*)", re.IGNORECASE)
_NAME_THEN_COUNT = re.compile(rf"(?P<name>.*\S)\s+{_X}\s*(?P<count>\d+)", re.IGNORECASE)


class EncounterInputError(ValueError):
    """A list cannot be used as typed.

    Attributes:
        problems: One sentence for the user per thing wrong, each naming the
            item and the option it is in.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = list(problems)


@dataclass(frozen=True)
class Listed:
    """One item of a list, as read: a level, or a name still to be looked up."""

    text: str
    count: int
    level: int | None
    name: str | None


@dataclass(frozen=True)
class Participant:
    """One creature or hazard: its level, and its name when it was given by name."""

    level: int
    name: str | None = None


def _quoted(text: str) -> str:
    """What someone typed, short and safe inside a code span."""
    text = " ".join(text.replace("`", "'").split())
    return text if len(text) <= _QUOTED_LIMIT else text[: _QUOTED_LIMIT - 1] + "…"


def _read(part: str) -> Listed:
    for pattern in (_LEVEL_THEN_COUNT, _COUNT_THEN_LEVEL, _NEGATIVE_LEVEL_THEN_COUNT):
        match = pattern.fullmatch(part)
        if match:
            return Listed(part, int(match["count"]), int(match["level"]), None)
    if _LEVEL.fullmatch(part):
        return Listed(part, 1, int(part), None)
    for pattern in (_COUNT_THEN_NAME, _NAME_THEN_COUNT):
        match = pattern.fullmatch(part)
        if match:
            return Listed(part, int(match["count"]), None, match["name"])
    return Listed(part, 1, None, part)


def parse_listed(text: str | None, option: str) -> list[Listed]:
    """Read a comma-separated list of levels and names, each with an optional count.

    Args:
        text: The option as typed, or None when it was left out.
        option: The option's name, for the messages.

    Returns:
        The items in the order typed; empty for a list left out or blank.

    Raises:
        EncounterInputError: A count is not from 1 to `MAX_PARTICIPANTS`, or
            the counts come to more than that. It is checked here, before
            anything is listed, so that `1000000x 1` costs nothing.
    """
    items = [_read(part.strip()) for part in (text or "").split(",") if part.strip()]
    problems = [
        f"`{_quoted(item.text)}` in `{option}`: the count must be from 1 to {MAX_PARTICIPANTS}."
        for item in items
        if not 1 <= item.count <= MAX_PARTICIPANTS
    ]
    if not problems and sum(item.count for item in items) > MAX_PARTICIPANTS:
        problems.append(f"`{option}` lists too many: give at most {MAX_PARTICIPANTS} in all.")
    if problems:
        raise EncounterInputError(problems)
    return items


def needs_index(items: Sequence[Listed]) -> bool:
    """Whether any item is a name, which only the index can turn into a level."""
    return any(item.level is None for item in items)


def _close_names(name: str, retriever: Retriever, category: str) -> list[str]:
    names = [hit.name for hit in retriever.search(name, category, _CLOSE_HITS)]
    lowered = [n.lower() for n in names]
    close = difflib.get_close_matches(name.lower(), lowered, n=2, cutoff=_CLOSE_CUTOFF)
    return list(dict.fromkeys(names[lowered.index(c)] for c in close))


def _namesake(level: int | None, book: str | None) -> str:
    tags = ["no level" if level is None else f"level {level}"]
    if book:
        tags.append(book)
    return ", ".join(tags)


def _same_level(detail: EntryDetail) -> bool:
    """Whether every entry of this name is known and has the one level.

    A legacy creature and its remaster twin (the two Barghests) differ in ways
    that do not touch the XP, so which one was meant does not matter here.
    """
    if detail.level is None or detail.other_match_count > len(detail.other_matches):
        return False
    return all(ref.level == detail.level for ref in detail.other_matches)


def _shared_name(detail: EntryDetail, typed: str, option: str) -> str:
    """What to say of a name that several entries have."""
    count = 1 + max(detail.other_match_count, len(detail.other_matches))
    listed = [(detail.level, detail.source_book)]
    listed += [(ref.level, ref.source_book) for ref in detail.other_matches]
    shown = "; ".join(_namesake(*one) for one in listed[:_NAMESAKES_SHOWN])
    more = f"; and {count - _NAMESAKES_SHOWN} more" if count > _NAMESAKES_SHOWN else ""
    levels = sorted({level for level, _ in listed if level is not None})
    if len(levels) == 1 and count == len(listed):
        instead = f"They are all level {levels[0]}: type `{levels[0]}` instead."
    elif levels:
        instead = (
            "Type the level of the one you mean instead, such as "
            f"{' or '.join(f'`{level}`' for level in levels[:3])}."
        )
    else:
        instead = "Type the level of the one you mean instead."
    return (
        f"`{_quoted(typed)}` in `{option}` is the name of {count} {detail.category}s "
        f"({shown}{more}). {instead}"
    )


def _not_found(typed: str, option: str, category: str, retriever: Retriever) -> str:
    close = _close_names(typed, retriever, category)
    hint = f" Did you mean {' or '.join(f'`{n}`' for n in close)}?" if close else ""
    return (
        f"`{_quoted(typed)}` in `{option}` is not the exact name of a {category} in the index."
        f"{hint} Type the exact name (`/search` with `category:{category}` finds it), "
        "or its level, such as `3`."
    )


def _joined(parts: Sequence[Listed]) -> tuple[str, int] | None:
    """Neighbouring items read as one name with a comma in it, and its count."""
    counted = [part for part in parts if part.count != 1]
    if len(counted) > 1 or any(part.name is None for part in parts):
        return None
    name = ", ".join(part.name for part in parts if part.name)
    return name, (counted[0].count if counted else 1)


def resolve_listed(
    items: Sequence[Listed], option: str, category: str, retriever: Retriever | None
) -> list[Participant]:
    """Turn the items of a list into one level per creature or hazard.

    A name is looked up as `/lookup` would, within ``category``: exactly, with
    case ignored. Each name is looked up once however often it is listed. This
    blocks on the index when a name is given; call it off the event loop.

    Args:
        items: The list, as `parse_listed` read it.
        option: The option's name, for the messages.
        category: The category a name has to be in.
        retriever: The index. May be None when no item is a name.

    Returns:
        One participant per creature or hazard: an item with a count is
        repeated that often.

    Raises:
        EncounterInputError: A name is that of no entry, of several of
            different levels, or of one without a level. Every such name is reported, once.
    """
    found: dict[str, EntryDetail | None] = {}

    def get(name: str) -> EntryDetail | None:
        if retriever is None:
            raise RuntimeError("a name was listed but there is no index to look it up in")
        if name.lower() not in found:
            found[name.lower()] = retriever.get(name, category)
        return found[name.lower()]

    participants: list[Participant] = []
    # Keyed by the name in lower case, so that a name listed twice is reported
    # once. A name that was not found has no text yet: see below.
    problems: dict[str, tuple[str, str | None]] = {}
    at = 0
    while at < len(items):
        item = items[at]
        if item.level is not None:
            participants += [Participant(item.level)] * item.count
            at += 1
            continue
        detail, name, count, size = None, item.name or item.text, item.count, 1
        # The longest reading first: the head of a name with a comma in it may
        # be the name of something else.
        for span in range(min(_MAX_NAME_PARTS, len(items) - at), 0, -1):
            joined = _joined(items[at : at + span])
            candidate = get(joined[0]) if joined else None
            if joined and candidate is not None:
                detail, (name, count), size = candidate, joined, span
                break
        if detail is None:
            problems.setdefault(name.lower(), (name, None))
        elif (detail.other_matches or detail.other_match_count) and not _same_level(detail):
            problems.setdefault(name.lower(), (name, _shared_name(detail, name, option)))
        elif detail.level is None:
            no_level = (
                f"`{_quoted(name)}` in `{option}` has no level in the index. "
                "Type its level instead, such as `3`."
            )
            problems.setdefault(name.lower(), (name, no_level))
        else:
            participants += [Participant(detail.level, detail.name)] * count
        at += size
    if problems:
        if retriever is None:
            raise RuntimeError("a name was listed but there is no index to look it up in")
        # The search for close names is made only now, and once per name.
        raise EncounterInputError(
            [
                text or _not_found(typed, option, category, retriever)
                for typed, text in problems.values()
            ]
        )
    return participants
