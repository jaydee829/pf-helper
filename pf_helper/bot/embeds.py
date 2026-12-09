"""Pure render helpers: build discord.Embed objects (no Discord I/O, no network)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence

import discord

from pf_helper.answer.base import Answer
from pf_helper.attribution import (
    COMMUNITY_USE_NOTICE,
    CONTACT_URL,
    NOTICE_LINK,
    footer_text,
)
from pf_helper.gm import (
    Citation,
    DCResult,
    DiceTerm,
    EncounterBudget,
    EncounterEvaluation,
    RollResult,
    Threat,
)
from pf_helper.models import (
    EntryDetail,
    EntryList,
    EntryRef,
    EntrySummary,
    RemasteredIn,
    SearchHit,
)

_DESC_LIMIT = 4096
_FIELD_LIMIT = 1024
_FIELD_NAME_LIMIT = 256
# Discord's cap on the number of fields in one embed.
_MAX_FIELDS = 25
_TITLE_LIMIT = 256
# Discord's cap on title + description + field names and values + footer. It
# holds for all the embeds of one message together, so text too long for one
# embed goes out as further messages, not as further embeds of the same one.
_EMBED_LIMIT = 6000
# The most messages one entry or one answer is spread over. Three hold about
# 12,000 characters, which is all but the very longest entries; a channel
# should not get a wall of embeds for one command.
_MAX_PARTS = 3
# Room for statblock fields in a lookup embed. With every other part at its
# largest, a full list of same-named entries included, this still leaves the
# description over a thousand characters.
_STATS_LIMIT = 1500
# Room kept in the same-named-entries field for the lines after the list.
_NAMESAKE_TAIL_ROOM = 120
_NAMESAKE_CATEGORY_HINT = "`/lookup` with `category:` picks one from another category."

# The notices link closes a description as its own paragraph. It is added after
# the text above it has been cut to size, never before: a masked link cut in
# half shows as raw markdown and goes nowhere.
_NOTICE_SUFFIX = f"\n\n{NOTICE_LINK}"
_NO_SOURCES_NOTE = "No rules-index sources — verify against AON."
# A note above the entry text (former names, the pointer to remastered rules).
_NOTE_LIMIT = 300
# Entries on one page of a listing. Every part of a line is cut to a fixed
# length (below), so that this many lines always fit in a description: a line
# dropped for want of room would be an entry no page shows.
LIST_PAGE_SIZE = 10
_LISTED_NAME_LIMIT = 60
_LISTED_URL_LIMIT = 120
_LISTED_TRAITS_LIMIT = 60
_LISTED_BOOK_LIMIT = 50
# A feat's prerequisites close its line. The longest in the compendium is 241
# characters, and a page of ordinary lines has room for that on every one. A
# page that would not fit is written again with them cut to the floor, which
# is what each line has left when every other part of it is at its limit.
_LISTED_PREREQUISITES_LIMIT = 250
_LISTED_PREREQUISITES_FLOOR = 35
_NARROW_HINT = "Add `category`, `min_level`, `max_level`, `traits` or `source` to narrow it."
# A query quoted back above the hits it led to; Discord takes one of 6,000 characters.
_QUOTED_QUERY_LIMIT = 100
# Room in an /encounter reply for the notes on what has no XP. Each level out
# of the table's reach has a note of its own, and the creatures need the rest.
_ENCOUNTER_NOTES_LIMIT = 1000


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 3)].rstrip() + "..."


def _cut(text: str, limit: int) -> tuple[str, str]:
    """Split ``text`` into at most ``limit`` characters and the rest.

    The cut is made at the last paragraph break that fits, else the last line
    break, else the last space. A break in the first half of the room is passed
    over for the next kind: it would leave a part mostly empty.
    """
    if len(text) <= limit:
        return text, ""
    if limit <= 0:
        return "", text
    for separator in ("\n\n", "\n", " "):
        at = text.rfind(separator, limit // 2, limit + len(separator))
        if at != -1:
            return text[:at].rstrip(), text[at:].lstrip()
    return text[:limit], text[limit:]


def split_message(
    text: str,
    limit: int = _DESC_LIMIT,
    *,
    first_limit: int | None = None,
    max_parts: int = _MAX_PARTS,
    cut_note: str = "",
) -> list[str]:
    """Split text too long for one embed description into parts that each fit.

    Parts end on a paragraph break where there is one, so a statblock line or
    a sentence is not broken across two messages.

    Args:
        text: The text to split.
        limit: The most characters in a part.
        first_limit: The most characters in the first part, when it has less
            room than the others. May be 0.
        max_parts: The most parts to return.
        cut_note: Appended to the last part, within its limit, when the text
            does not fit in ``max_parts`` parts. The reader must be told that
            there is more, and where.

    Returns:
        At least one part. Only the first can be empty.
    """
    parts: list[str] = []
    rest = text.strip()
    for number in range(1, max_parts + 1):
        room = limit if parts or first_limit is None else first_limit
        if number == max_parts and len(rest) > room:
            head, _ = _cut(rest, max(0, room - len(cut_note)))
            parts.append(head + cut_note)
            break
        head, rest = _cut(rest, room)
        parts.append(head)
        if not rest:
            break
    return parts


def _fitting(lines: list[str], limit: int) -> list[str]:
    """The lines from the start that fit in ``limit`` once joined by line breaks."""
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = len(line) + (1 if kept else 0)
        if used + cost > limit:
            break
        kept.append(line)
        used += cost
    return kept


def _fit_lines(lines: list[str], limit: int) -> str:
    """Join as many whole lines as fit in ``limit``, so no link is cut mid-way."""
    return "\n".join(_fitting(lines, limit))


def _hit_line(hit: SearchHit) -> str:
    name = f"[{hit.name}]({hit.source_url})" if hit.source_url else f"**{hit.name}**"
    tags = [hit.category]
    if hit.license:
        tags.append(hit.license)
    if hit.remastered_in:
        tags.append(f"legacy, see {truncate(hit.remastered_in.name, 60)}")
    former = f" (formerly {', '.join(hit.former_names)})" if hit.former_names else ""
    return f"- {name}{former} · {' · '.join(tags)} — {truncate(hit.excerpt, 120)}"


def _remastered_note(pointer: RemasteredIn) -> str:
    """One line saying the text is legacy and where the remastered rules are."""
    lead = f"Legacy text. Remastered {pointer.category}: "
    linked = f"*{lead}[{pointer.name}]({pointer.source_url})*"
    if pointer.source_url and len(linked) <= _NOTE_LIMIT:
        return linked
    # Without the link rather than with half of one: a masked link cut short
    # shows as raw markdown and goes nowhere.
    return f"*{truncate(lead + pointer.name, _NOTE_LIMIT - 2)}*"


def _ref_line(ref: EntryRef) -> str:
    name = f"[{ref.name}]({ref.source_url})" if ref.source_url else f"**{ref.name}**"
    tags = [ref.category]
    if ref.level is not None:
        tags.append(f"level {ref.level}")
    if ref.license:
        tags.append(ref.license)
    if ref.source_book:
        tags.append(ref.source_book)
    return f"- {name} · {' · '.join(tags)}"


def _namesakes(detail: EntryDetail) -> str:
    """The other entries that share the looked-up name, for a reader to choose from.

    A Discord user cannot fetch by id, so each line links to the entry's page,
    and the closing lines say what `/lookup` and `/search` can still do.
    """
    listed = _fit_lines(
        [_ref_line(m) for m in detail.other_matches], _FIELD_LIMIT - _NAMESAKE_TAIL_ROOM
    )
    lines = listed.splitlines()
    unlisted = max(detail.other_match_count, len(detail.other_matches)) - len(lines)
    if unlisted > 0:
        lines.append(f"…and {unlisted} more. `/search` lists them.")
    if any(m.category != detail.category for m in detail.other_matches):
        lines.append(_NAMESAKE_CATEGORY_HINT)
    return "\n".join(lines)


def _entry_cut_note(source_url: str) -> str:
    """What closes the last part of an entry too long to show whole."""
    linked = f"\n\n*(Cut short: [the full entry is on AON]({source_url}).)*"
    if source_url and len(linked) <= _NOTE_LIMIT:
        return linked
    return "\n\n*(Cut short: the full entry is on Archives of Nethys.)*"


def lookup_embeds(detail: EntryDetail) -> list[discord.Embed]:
    """Embeds for one entry: its text, statblock fields, links and licence.

    The first embed holds the fields and as much of the text as fits. When
    other entries share the name it was looked up by, they are listed in a
    field there. Text that does not fit continues in further embeds, each to
    be sent as a message of its own (see `_EMBED_LIMIT`), up to `_MAX_PARTS`
    in all; past that the last one says the entry was cut short and links to it.

    Args:
        detail: The entry to show.

    Returns:
        One embed per message, in the order to send them. Never empty.
    """
    notes = ""
    if detail.remastered_in:
        notes += _remastered_note(detail.remastered_in) + "\n\n"
    if detail.former_names:
        notes += truncate(f"*Formerly: {', '.join(detail.former_names)}*", _NOTE_LIMIT) + "\n\n"
    # The description is filled in last: how much of the text it can take
    # depends on everything else in the embed.
    embed = discord.Embed(title=detail.name, url=detail.source_url or None, description=notes)
    embed.add_field(name="Category", value=detail.category, inline=True)
    if detail.level is not None:
        embed.add_field(name="Level", value=str(detail.level), inline=True)
    if detail.traits:
        embed.add_field(
            name="Traits", value=truncate(", ".join(detail.traits), _FIELD_LIMIT), inline=False
        )
    stats_room = _STATS_LIMIT
    # Source, the same-named entries and Links come after the statblock.
    stats_fields_end = _MAX_FIELDS - 3
    for label, value in detail.stats.items():
        # Stay under Discord's field limit, reserving room for the fields
        # below (PF2e stats are few, but the dict is unbounded).
        value = truncate(value, _FIELD_LIMIT)
        stats_room -= len(label) + len(value)
        if len(embed.fields) >= stats_fields_end or stats_room < 0:
            break
        embed.add_field(name=label, value=value, inline=True)
    if detail.source_book:
        embed.add_field(name="Source", value=detail.source_book, inline=False)
    if detail.other_matches:
        embed.add_field(
            name=truncate(f"Other entries named {detail.name}", _FIELD_NAME_LIMIT),
            value=_namesakes(detail),
            inline=False,
        )
    links = NOTICE_LINK
    if detail.source_url:
        with_entry = f"[Full entry on AON]({detail.source_url}) · {NOTICE_LINK}"
        # The title already links to the entry, so that link is the one to drop.
        links = with_entry if len(with_entry) <= _FIELD_LIMIT else NOTICE_LINK
    embed.add_field(name="Links", value=links, inline=False)
    embed.set_footer(text=footer_text(detail.license))
    # The description is what gives way to the total limit: the fields hold the
    # statblock and the notices link, and the footer is the attribution. Its
    # text goes first, so that the notes above it (one may hold a link) stay whole.
    room = min(_DESC_LIMIT - len(notes), _EMBED_LIMIT - len(embed))
    if room < 0:
        embed.description = truncate(notes, max(0, len(notes) + room))
        notes = embed.description
    first, *more = split_message(
        detail.text, first_limit=max(0, room), cut_note=_entry_cut_note(detail.source_url)
    )
    embed.description = notes + first
    embeds = [embed]
    for number, part in enumerate(more, start=2):
        # Its position, so that a part read on its own (or after someone else's
        # message has landed in between) is recognisably the rest of an entry.
        position = f" (continued, {number}/{len(more) + 1})"
        continued = discord.Embed(
            title=truncate(detail.name, _TITLE_LIMIT - len(position)) + position,
            url=detail.source_url or None,
            description=part,
        )
        # Each message shows rules text, so each carries the attribution.
        continued.set_footer(text=footer_text(detail.license))
        embeds.append(continued)
    return embeds


def search_embeds(
    hits: list[SearchHit],
    *,
    total: int | None = None,
    filtered: bool = False,
    searched: tuple[str, str] | None = None,
) -> discord.Embed:
    """Embed listing search hits, or a "no matches" embed when there are none.

    Args:
        hits: The hits to show, best first.
        total: How many entries matched in all, when that is known. It is
            mentioned only when it is more than the embed shows.
        filtered: Whether the search was narrowed by a category or a filter,
            which is then the first thing to change when nothing matched.
        searched: Set when a misspelt word was searched as the word it most
            likely means: the query as typed, and the query the hits are for.
    """
    if not hits:
        advice = (
            "Nothing matched both the text and the filters. Try fewer or wider filters."
            if filtered
            else "Nothing found. Try different terms."
        )
        return discord.Embed(title="No matches", description=advice)
    lines = [_hit_line(h) for h in hits]
    respelt = ""
    if searched is not None:
        # A backtick typed in the query would end the code span it is quoted in.
        typed, instead = (
            truncate(text.replace("`", "'"), _QUOTED_QUERY_LIMIT) for text in searched
        )
        respelt = f"Searched for **{instead}**: `{typed}` has a word that is in no entry.\n\n"
    room = _DESC_LIMIT - len(respelt) - len(_NOTICE_SUFFIX)
    shown = _fitting(lines, room)
    count = ""
    if total is not None and total > len(shown):
        wording = "\n\nShowing {} of {:,} matches. " + _NARROW_HINT
        # Room for the count is set aside before the hits are fitted, so that
        # the number it gives is the number of hits really shown.
        shown = _fitting(lines, room - len(wording.format(len(lines), total)))
        count = wording.format(len(shown), total)
    embed = discord.Embed(
        title="Search results", description=respelt + "\n".join(shown) + count + _NOTICE_SUFFIX
    )
    embed.set_footer(text=footer_text())
    return embed


def _summary_line(entry: EntrySummary, prerequisites_limit: int) -> str:
    """One line of a listing. Its length is bounded whatever the entry holds."""
    name = truncate(entry.name, _LISTED_NAME_LIMIT)
    # A link is kept whole or left out: one cut short shows as raw markdown.
    linked = entry.source_url and len(entry.source_url) <= _LISTED_URL_LIMIT
    tags = [f"[{name}]({entry.source_url})" if linked else f"**{name}**", entry.category]
    if entry.level is not None:
        tags.append(f"level {entry.level}")
    if entry.license:
        tags.append(entry.license)
    if entry.traits:
        tags.append(truncate(", ".join(entry.traits), _LISTED_TRAITS_LIMIT))
    if entry.source_book:
        tags.append(truncate(entry.source_book, _LISTED_BOOK_LIMIT))
    if entry.prerequisites:
        tags.append(f"requires {truncate(entry.prerequisites, prerequisites_limit)}")
    return "- " + " · ".join(tags)


def list_embed(listing: EntryList, *, page_size: int = LIST_PAGE_SIZE) -> discord.Embed:
    """Embed for one page of a listing: names, levels, traits, books and what a feat
    requires, no rules text.

    Args:
        listing: The page, with at most ``page_size`` entries, and the total.
        page_size: How many entries a full page has, which is what says which
            page this is and whether another follows.

    Returns:
        The embed. When the page is empty it says whether nothing meets the
        filters or the page is past the last one.
    """
    if not listing.result:
        if listing.total == 0:
            return discord.Embed(
                title="No matches",
                description="No entry meets those filters. Try fewer or wider ones.",
            )
        pages = -(-listing.total // page_size)
        return discord.Embed(
            title="No such page",
            description=(
                f"There are {listing.total:,} entries, which is "
                f"{pages:,} page{'' if pages == 1 else 's'}."
            ),
        )
    first, last = listing.offset + 1, listing.offset + len(listing.result)
    if first == 1 and last == listing.total:
        title = f"{last:,} entr{'y' if last == 1 else 'ies'}"
    elif first == last:
        title = f"Entry {first:,} of {listing.total:,}"
    else:
        title = f"Entries {first:,}–{last:,} of {listing.total:,}"
    more = ""
    if last < listing.total:
        next_page = listing.offset // page_size + 2
        more = f"\n\nBy level, then name. `page:{next_page}` shows the next ones. {_NARROW_HINT}"
    room = _DESC_LIMIT - len(more) - len(_NOTICE_SUFFIX)
    lines = [_summary_line(entry, _LISTED_PREREQUISITES_LIMIT) for entry in listing.result]
    if len("\n".join(lines)) > room:
        # Short prerequisites on every line, before any line is lost.
        lines = [_summary_line(entry, _LISTED_PREREQUISITES_FLOOR) for entry in listing.result]
    embed = discord.Embed(
        title=title,
        description=_fit_lines(lines, room) + more + _NOTICE_SUFFIX,
    )
    embed.set_footer(text=footer_text())
    return embed


def lookup_miss_embed(name: str, suggestions: list[str], hits: list[SearchHit]) -> discord.Embed:
    """Embed for a /lookup exact-name miss: 'did you mean' + closest search hits."""
    lines: list[str] = []
    if suggestions:
        lines.append("Did you mean: " + ", ".join(f"**{s}**" for s in suggestions) + "?")
    if hits:
        if lines:
            lines.append("")
        lines.append("Closest matches:")
        lines += [_hit_line(h) for h in hits]
    else:
        lines.append("Nothing found. Try `/search`.")
    # The excerpts are rules text; a bare list of suggested names is not.
    suffix = _NOTICE_SUFFIX if hits else ""
    embed = discord.Embed(
        title=truncate(f"No exact match for '{name}'", 256),
        description=_fit_lines(lines, _DESC_LIMIT - len(suffix)) + suffix,
    )
    if hits:
        embed.set_footer(text=footer_text())
    return embed


_ANSWER_CUT_NOTE = "\n\n*(Cut short: the answer was too long to post whole.)*"


def answer_embeds(answer: Answer) -> list[discord.Embed]:
    """Embeds for an /ask answer: the text, its sources, and how it was answered.

    A long answer is spread over up to `_MAX_PARTS` embeds, each to be sent as
    a message of its own (see `_EMBED_LIMIT`). The sources, the notices link
    and the footer close the last one, where a reader finishes.

    Args:
        answer: The answer to show.

    Returns:
        One embed per message, in the order to send them. Never empty.
    """
    embeds = [
        discord.Embed(description=part)
        for part in split_message(answer.text, cut_note=_ANSWER_CUT_NOTE)
    ]
    embed = embeds[-1]
    if answer.sources:
        links = _fit_lines([f"[{name}]({url})" for name, url in answer.sources], _FIELD_LIMIT)
        if links:
            embed.add_field(name="Sources (Archives of Nethys)", value=links, inline=False)
    elif answer.engine != "cache":
        # No entry was read for this answer (the model answered without its
        # tools), so nothing in the index stands behind it. With the field just
        # missing, it would look the same as a grounded ruling.
        embed.add_field(name="Sources", value=_NO_SOURCES_NOTE, inline=False)
    # Its own field rather than the end of the description: the answer is the
    # model's markdown and can end in a list or a code block.
    embed.add_field(name="Notices", value=NOTICE_LINK, inline=False)
    footer = [footer_text()]
    via = f"{answer.engine} ({answer.cached_engine})" if answer.cached_engine else answer.engine
    if answer.engine == "cache" and answer.match_score is not None:
        footer.insert(0, f"answered via {via} · similar question ({answer.match_score:.2f})")
    elif answer.engine:
        footer.insert(0, f"answered via {via}")
    embed.set_footer(text=" · ".join(footer))
    return embeds


def about_embed() -> discord.Embed:
    """Embed for /about: what the bot is, Paizo's notice, a contact and the notices.

    It is built from constants alone, so it can be sent when there is no index.

    Returns:
        The embed. It has no footer: the footer is a pointer to the notice, and
        this embed holds the notice itself.
    """
    return discord.Embed(
        title="About PF_Helper",
        description="\n\n".join(
            (
                "PF_Helper is a fan-made bot that looks up Pathfinder Second Edition rules.",
                # Whole and unedited: the Community Use Policy offers no short form.
                COMMUNITY_USE_NOTICE,
                f"Contact: {CONTACT_URL}",
                NOTICE_LINK,
                "PF_Helper's code is under the MIT License. The game content it shows "
                "is not: it stays under its publishers' licences.",
            )
        ),
    )


def _rules_suffix(citations: Sequence[Citation]) -> str:
    """What closes a reply that states a number from the books: where it is printed.

    The rules are named in the body, not the footer: a footer shows no links,
    and each rule links to its page. The notices link follows, as under any
    other rules content.
    """
    if not citations:
        return ""
    rules = " · ".join(f"[{c.rule}]({c.source_url}) ({c.book})" for c in dict.fromkeys(citations))
    return f"\n\nRules: {rules}{_NOTICE_SUFFIX}"


def _reference_embed(title: str, lines: list[str], citations: Sequence[Citation]) -> discord.Embed:
    """An embed whose lines give way to the rules line that closes it."""
    suffix = _rules_suffix(citations)
    embed = discord.Embed(
        title=truncate(title, _TITLE_LIMIT),
        description=_fit_lines(lines, _DESC_LIMIT - len(suffix)) + suffix,
    )
    if citations:
        embed.set_footer(text=footer_text())
    return embed


def _term_line(term: DiceTerm, fortune: str | None, *, listed: bool) -> str:
    """One dice term of a roll: its dice, the dropped ones struck through, its sum."""
    keep = f"k{term.keep[0]}{term.keep_count}" if term.keep else ""
    label = f"**{'- ' if term.negative else ''}{term.count}d{term.sides}{keep}**"
    if fortune and len(term.rolls) != term.count:
        which = "higher" if fortune == "fortune" else "lower"
        label += f" ({fortune}: rolled twice, {which} kept)"
    if not listed:
        dropped = f", {len(term.dropped)} dropped" if term.dropped else ""
        return f"{label}: {len(term.rolls)} dice, not listed{dropped} = **{term.subtotal}**"
    # Which of two equal dice was dropped is not recorded. The roll keeps the
    # earlier one, so the first of them here is shown as kept.
    left = Counter(term.kept)
    shown = []
    for value in term.rolls:
        shown.append(str(value) if left[value] > 0 else f"~~{value}~~")
        left[value] -= 1
    dropped = f" (dropped: {', '.join(map(str, term.dropped))})" if term.dropped else ""
    return f"{label}: {', '.join(shown)} = **{term.subtotal}**{dropped}"


def roll_embed(result: RollResult) -> discord.Embed:
    """Embed for /roll: every die, what was dropped, the modifier and the total.

    Args:
        result: The roll.

    Returns:
        The embed. A term with more dice than there is room to list gives
        their number and its sum; the total is always shown. A plain roll
        states no rule and so carries no rules line and no footer.
    """
    tail = [f"**Total: {result.total}**"]
    if result.modifier:
        tail.insert(0, f"Modifier: {result.modifier:+d}")
    room = _DESC_LIMIT - len(_rules_suffix(result.citations)) - sum(len(line) + 1 for line in tail)
    lines = [_term_line(term, result.fortune, listed=True) for term in result.dice]
    if sum(len(line) + 1 for line in lines) > room:
        # Every term has the same share of the room; one that needs more is summed up.
        share = room // len(lines) - 1
        lines = [
            line if len(line) <= share else _term_line(term, result.fortune, listed=False)
            for term, line in zip(result.dice, lines, strict=True)
        ]
    total = f" = {result.total}"
    return _reference_embed(
        truncate(result.expression, _TITLE_LIMIT - len(total)) + total,
        lines + tail,
        result.citations,
    )


def dc_embed(
    result: DCResult,
    *,
    asked: str | None = None,
    adjusted: Mapping[str, DCResult] | None = None,
) -> discord.Embed:
    """Embed for /dc: the DC, how it was reached, and the rule it is printed in.

    Args:
        result: The DC.
        asked: The adjustment as it was asked for. A rarity is shown with the
            difficulty it stands for; ``result`` alone names only the latter.
        adjusted: The same DC under each adjustment, by the adjustment's name,
            to list under a DC that was asked for without one.
    """
    if result.level is not None:
        subject = f"Level {result.level}"
    elif result.spell_rank is not None:
        subject = f"Spell rank {result.spell_rank}"
    else:
        subject = f"Simple DC, {result.proficiency}"
    if result.adjustment:
        how = f"{result.adjustment} ({result.modifier:+d})"
        if asked and asked != result.adjustment:
            how = f"{asked} ({result.adjustment}, {result.modifier:+d})"
        lines = [f"{subject}, {how}: **DC {result.dc}** (base DC {result.base_dc})"]
    else:
        lines = [f"{subject}: **DC {result.dc}**"]
    citations = list(result.citations)
    if adjusted:
        by_difficulty = [f"{n} {r.dc}" for n, r in adjusted.items() if r.adjustment == n]
        by_rarity = [f"{n} {r.dc}" for n, r in adjusted.items() if r.adjustment != n]
        if by_difficulty:
            lines.append("Adjusted: " + " · ".join(by_difficulty))
        if by_rarity:
            lines.append("By rarity: " + " · ".join(by_rarity))
        citations += [c for r in adjusted.values() for c in r.citations]
    return _reference_embed(f"DC {result.dc}", lines, citations)


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _participant_lines(evaluation: EncounterEvaluation, names: Sequence[str | None]) -> list[str]:
    """One line per kind of participant: how many, their level and what they cost."""
    padded = [*names, *[None] * len(evaluation.participants)]
    counts = Counter(
        (name, participant)
        for participant, name in zip(evaluation.participants, padded, strict=False)
    )
    lines = []
    for (name, participant), count in counts.items():
        relative = f"party level {participant.relative_level:+d}"
        what = f"{participant.kind.capitalize()} {participant.level} ({relative})"
        if name:
            shown = truncate(name, _LISTED_NAME_LIMIT)
            what = f"{shown} ({participant.kind} {participant.level}, {relative})"
        if participant.xp is None:
            cost = "no XP in the rules"
        elif count == 1:
            cost = f"{participant.xp} XP"
        else:
            cost = f"{participant.xp} XP each, {participant.xp * count} XP"
        lines.append(f"- {f'{count} × ' if count > 1 else ''}{what}: {cost}")
    return lines


def _fit_or_count(lines: list[str], limit: int, left_out: str) -> list[str]:
    """The lines that fit, closed by ``left_out`` (given how many) when some do not."""
    if len("\n".join(lines)) <= limit:
        return lines
    kept = _fitting(lines, limit - len(left_out.format(len(lines))) - 1)
    return [*kept, left_out.format(len(lines) - len(kept))]


def encounter_embed(
    budget: EncounterBudget,
    evaluation: EncounterEvaluation | None = None,
    names: Sequence[str | None] = (),
) -> discord.Embed:
    """Embed for /encounter: what each participant costs, the total, the threat, the budgets.

    Args:
        budget: The party's XP budgets, shown for comparison.
        evaluation: The encounter, priced. None shows the budgets alone.
        names: The name each participant was given by, in the order of
            ``evaluation.participants``; None for one given by level.

    Returns:
        The embed. Participants alike in name, kind and level share a line.
        The total, the budgets and the rules line are always shown; the list
        of participants is what gives way, and says how many it left out.
    """
    threat = evaluation.threat if evaluation else None
    rows = []
    for row in budget.budgets:
        text = f"{row.threat} {row.xp}{' or less' if row.threat is Threat.TRIVIAL else ''}"
        # The row the title's threat was read from.
        rows.append(f"**{text}**" if row.threat is threat else text)
    budgets = f"Budgets for {_counted(budget.party_size, 'character')}: {' · '.join(rows)}"
    if evaluation is None:
        return _reference_embed(
            f"Encounter budgets for {_counted(budget.party_size, 'character')}",
            [budgets],
            budget.citations,
        )
    total = evaluation.total_xp
    title = f"No threat level: {total} XP counted"
    if threat is not None:
        title = f"{threat.capitalize()} threat: {total} XP"
    head = [
        f"Party: {_counted(evaluation.party_size, 'character')} of level {evaluation.party_level}"
    ]
    notes = _fit_or_count(
        list(evaluation.notes), _ENCOUNTER_NOTES_LIMIT, "…and {} more notes like these."
    )
    tail = ["", f"**Total: {total} XP** (each character earns {total} XP)", budgets, *notes]
    suffix = _rules_suffix(evaluation.citations)
    room = _DESC_LIMIT - len(suffix) - sum(len(line) + 1 for line in head + tail)
    listed = _fit_or_count(
        _participant_lines(evaluation, names),
        room,
        "…and {} more not listed. They are counted in the total.",
    )
    return _reference_embed(title, head + listed + tail, evaluation.citations)
