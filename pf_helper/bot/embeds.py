"""Pure render helpers: build discord.Embed objects (no Discord I/O, no network)."""

from __future__ import annotations

import discord

from pf_helper.answer.base import Answer
from pf_helper.attribution import (
    COMMUNITY_USE_NOTICE,
    CONTACT_URL,
    NOTICE_LINK,
    footer_text,
)
from pf_helper.models import EntryDetail, EntryRef, RemasteredIn, SearchHit

_DESC_LIMIT = 4096
_FIELD_LIMIT = 1024
_FIELD_NAME_LIMIT = 256
# Discord's cap on the number of fields in one embed.
_MAX_FIELDS = 25
_MSG_LIMIT = 2000
# Discord's cap on title + description + field names and values + footer.
_EMBED_LIMIT = 6000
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


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 3)].rstrip() + "..."


def split_message(text: str, limit: int = _MSG_LIMIT) -> list[str]:
    return [text[i : i + limit] for i in range(0, len(text), limit)] or [""]


def _fit_lines(lines: list[str], limit: int) -> str:
    """Join as many whole lines as fit in ``limit``, so no link is cut mid-way."""
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = len(line) + (1 if kept else 0)
        if used + cost > limit:
            break
        kept.append(line)
        used += cost
    return "\n".join(kept)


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


def lookup_embed(detail: EntryDetail) -> discord.Embed:
    """Embed for one entry: its text, statblock fields, links and licence.

    When other entries share the name it was looked up by, they are listed in a
    field under the entry.
    """
    notes = ""
    if detail.remastered_in:
        notes += _remastered_note(detail.remastered_in) + "\n\n"
    if detail.former_names:
        notes += truncate(f"*Formerly: {', '.join(detail.former_names)}*", _NOTE_LIMIT) + "\n\n"
    body = truncate(detail.text, _DESC_LIMIT - 200 - len(notes))
    embed = discord.Embed(
        title=detail.name,
        url=detail.source_url or None,
        description=notes + body,
    )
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
    overflow = len(embed) - _EMBED_LIMIT
    if overflow > 0:
        # The description is what gives way: the fields hold the statblock and
        # the notices link, and the footer is the attribution. Its text goes
        # first, so that the notes above it (one may hold a link) stay whole.
        embed.description = notes + truncate(body, max(0, len(body) - overflow))
        overflow = len(embed) - _EMBED_LIMIT
        if overflow > 0:
            embed.description = truncate(notes, max(0, len(notes) - overflow))
    return embed


def search_embeds(hits: list[SearchHit]) -> discord.Embed:
    """Embed listing search hits, or a "no matches" embed when there are none."""
    if not hits:
        return discord.Embed(title="No matches", description="Nothing found. Try different terms.")
    lines = [_hit_line(h) for h in hits]
    embed = discord.Embed(
        title="Search results",
        description=_fit_lines(lines, _DESC_LIMIT - len(_NOTICE_SUFFIX)) + _NOTICE_SUFFIX,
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


def answer_embed(answer: Answer) -> discord.Embed:
    """Embed for an /ask answer: the text, its sources, and how it was answered."""
    embed = discord.Embed(description=truncate(answer.text, _DESC_LIMIT - 200))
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
    return embed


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
