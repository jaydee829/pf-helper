"""discord.py client wiring /lookup, /search, /browse, /ask to the retriever and answerer.

/condition is a lookup too. /roll, /dc and /encounter are arithmetic over
`pf_helper.gm` and need neither (an /encounter that names a creature reads its
level from the index). /about is wired here as well; it needs nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import logging
import math
import os
import random
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import discord
from discord import app_commands
from discord.ext import commands

from pf_helper import gm
from pf_helper.answer import AnswerError, ask
from pf_helper.answer.config import AnswerConfig
from pf_helper.answer.service import AnswerResources, open_resources
from pf_helper.bot.autocomplete import (
    FilterValues,
    NameIndex,
    category_choices,
    known_category,
)
from pf_helper.bot.concurrency import FALLBACK_CAP, ask_concurrency
from pf_helper.bot.config import BotConfig
from pf_helper.bot.embeds import (
    LIST_PAGE_SIZE,
    about_embed,
    answer_embeds,
    dc_embed,
    encounter_embed,
    list_embed,
    lookup_embeds,
    lookup_miss_embed,
    roll_embed,
    search_embeds,
    truncate,
)
from pf_helper.bot.encounter_input import (
    EncounterInputError,
    Listed,
    Participant,
    needs_index,
    parse_listed,
    resolve_listed,
)
from pf_helper.gm.dcs import (
    DC_ADJUSTMENTS,
    LEVEL_DCS,
    RARITY_DIFFICULTY,
    SIMPLE_DC_BY_RANK,
    SPELL_RANK_DCS,
)
from pf_helper.gm.dice import MAX_EXPRESSION_LENGTH
from pf_helper.gm.encounters import BASE_PARTY_SIZE, MAX_PARTY_SIZE
from pf_helper.ingest.build import IngestError, ensure_index
from pf_helper.models import NO_FILTERS, Category, Filters
from pf_helper.retrieval.base import Retriever
from pf_helper.retrieval.factory import build_retriever
from pf_helper.store.db import IndexUnavailableError
from pf_helper.userconfig import ConfigFileError

_log = logging.getLogger(__name__)
# How to rebuild it is for whoever runs the bot; that is logged when the bot starts.
_NO_INDEX = (
    "The rules index is not available right now. "
    "The bot's owner can find the reason in the bot's log."
)
# Less than the three seconds Discord waits for autocomplete choices: past it
# the reply would be refused, so an empty list is sent while it still counts.
_AUTOCOMPLETE_BUDGET = 2.0
_SUGGEST_CUTOFF = 0.6  # difflib ratio for a "did you mean" suggestion (very close only)
# What a Discord user is told when /ask fails. The reason itself (which token to set,
# which extra to install) is for whoever runs the bot, and goes to the log instead.
_ASK_FAILED = {
    "auth": (
        "`/ask` is not available right now: the bot's owner needs to sign it in again. "
        "`/lookup` and `/search` still work."
    ),
    "quota": (
        "`/ask` is unavailable right now (it may be rate-limited). "
        "Try `/lookup` or `/search`, which work without it."
    ),
}
_ASK_MISCONFIGURED = (
    "`/ask` is not set up correctly; the bot's owner can find the reason in the bot's log. "
    "`/lookup` and `/search` still work."
)
_COMMAND_FAILED = "Something went wrong running that command. Please try again in a moment."
_NOT_ALLOWED = "You are not allowed to use that command here."
_FRESH_REFUSED = (
    "`fresh:True` skips the answer cache, so it is limited to members with the "
    "Manage Server permission. Ask again without it."
)
_SEARCH_SHOWN = 6  # hits in one /search reply
# Bounds Discord holds `min_level` and `max_level` to. Creatures start at -1; the
# index goes up to 28, and a few levels are left for what is published next.
MIN_LEVEL, MAX_LEVEL = -1, 30
_Level = app_commands.Range[int, MIN_LEVEL, MAX_LEVEL]
# Discord would take 6,000 characters. A hundred is also the most a suggestion
# can submit, and no book's name in the index comes near it.
_FilterText = app_commands.Range[str, 1, 100]
# Enough for the whole index, ten entries at a time, several times over.
_Page = app_commands.Range[int, 1, 10_000]
_MESSAGE_LIMIT = 2000  # Discord's cap on the text of one message
_UNKNOWN_TRAITS_NAMED = 3  # misspelt traits explained one by one; the rest are counted
# The bounds of the tables in `pf_helper.gm`, so that Discord refuses a number
# outside them before the command is sent. The functions check them as well.
_DCLevel = app_commands.Range[int, min(LEVEL_DCS), max(LEVEL_DCS)]
_SpellRank = app_commands.Range[int, min(SPELL_RANK_DCS), max(SPELL_RANK_DCS)]
_PartyLevel = app_commands.Range[int, 1, 20]  # the levels a character can have
_PartySize = app_commands.Range[int, 1, MAX_PARTY_SIZE]
_DiceText = app_commands.Range[str, 1, MAX_EXPRESSION_LENGTH]
# Room for some thirty names. Every name is a read of the index.
_ListText = app_commands.Range[str, 1, 600]
# Every adjustment `pf_helper.gm` takes: eleven, within the 25 fixed choices
# Discord allows on an option. The value is the name the functions know.
_DC_ADJUSTMENT_LABELS = {
    **{name: f"{name} ({modifier:+d})" for name, modifier in DC_ADJUSTMENTS.items()},
    **{
        rarity: f"{rarity} ({difficulty}, {DC_ADJUSTMENTS[difficulty]:+d})"
        for rarity, difficulty in RARITY_DIFFICULTY.items()
    },
}
_DC_NEEDS_ONE = (
    "Give `/dc` exactly one of `level`, `spell_rank` or `proficiency`: the level of the "
    "thing the check is about, the rank of the spell, or the proficiency a simple task calls for."
)
_SIMPLE_DC_TAKES_NO_ADJUSTMENT = (
    "A simple DC takes no `adjustment`: pick the proficiency rank that fits the task, "
    "or use `level` for a DC that can be adjusted."
)
# The category each list of /encounter looks its names up in.
_ENCOUNTER_LISTS = {"creatures": "creature", "hazards": "hazard", "complex_hazards": "hazard"}
_NAMES_NEED_THE_INDEX = (
    "Looking a creature or hazard up by name needs the rules index, which is not "
    "available right now. Give levels instead, such as `creatures: 3, 3, 5`."
)
_BROWSE_NEEDS_A_FILTER = (
    "Give `/browse` at least one of `category`, `min_level`, `max_level`, `traits` or "
    "`source`: it lists the entries that meet them. To find entries by their text, "
    "use `/search`."
)


def _close_names(
    query: str, names: list[str], *, cutoff: float = _SUGGEST_CUTOFF, n: int = 3
) -> list[str]:
    """Names that are a very close match to query (case-insensitive), original-cased."""
    lowered = [nm.lower() for nm in names]
    matches = difflib.get_close_matches(query.lower(), lowered, n=n, cutoff=cutoff)
    return [names[lowered.index(m)] for m in matches]


def _unknown_category(category: str) -> str:
    """What to tell someone whose `category:` is not one. It is never just ignored."""
    values = [c.value for c in Category]
    close = _close_names(category, values, n=1)
    hint = f" Did you mean `{close[0]}`?" if close else ""
    shown = category if len(category) <= 60 else category[:60] + "…"
    return (
        f"`{shown}` is not a category.{hint} Pick one from the list that appears as you "
        f"type, or leave `category` out. The categories are: {', '.join(values)}."
    )


def _shown(text: str) -> str:
    """What someone typed, short enough to quote back to them."""
    return truncate(text.strip(), 60)


def _traits_asked(text: str | None, values: FilterValues | None, problems: list[str]) -> list[str]:
    """Split a `traits:` option into its traits, noting what is wrong with it.

    Discord has no option that takes a list, so the traits come as one text
    with commas between them.

    Args:
        text: The option as typed, or None when it was left out.
        values: The traits the index has, to check against, if they are known.
        problems: Gains a sentence for the user for each thing wrong.

    Returns:
        The traits, each once, spelt as the index spells them when ``values``
        is known and as typed otherwise.
    """
    if text is None or not text.strip():
        return []
    once: dict[str, str] = {}
    for part in text.split(","):
        if part.strip():
            once.setdefault(part.strip().lower(), part.strip())
    typed = list(once.values())
    if not typed:
        problems.append(
            f"`{_shown(text)}` names no trait. Give `traits` as trait names with commas "
            "between them, such as `fire, concentrate`."
        )
        return []
    if values is None:
        return typed
    unknown = [t for t in typed if values.known_trait(t) is None]
    for trait in unknown[:_UNKNOWN_TRAITS_NAMED]:
        close = values.close_traits(trait)
        hint = f" Did you mean `{close[0]}`?" if close else ""
        problems.append(f"`{_shown(trait)}` is not a trait any entry has.{hint}")
    if unknown:
        rest = len(unknown) - _UNKNOWN_TRAITS_NAMED
        also = f"Nor are {rest} more of the traits given. " if rest > 0 else ""
        problems.append(
            f"{also}Pick traits from the list that appears as you type, with a comma "
            "after each one but the last."
        )
    return [values.known_trait(t) or t for t in typed]


def _book_asked(text: str | None, values: FilterValues | None, problems: list[str]) -> str | None:
    """Resolve a `source:` option to a book, noting it in ``problems`` if it names none.

    Args:
        text: The option as typed, or None when it was left out.
        values: The books the index has, to check against, if they are known.
        problems: Gains a sentence for the user when the index has no such book.

    Returns:
        The book, spelt as the index spells it when ``values`` is known and as
        typed otherwise; None for no filter.
    """
    if text is None or not text.strip():
        return None
    if values is None:
        return text.strip()
    book = values.known_book(text)
    if book is None:
        close = values.close_books(text)
        hint = f" Did you mean {' or '.join(f'`{b}`' for b in close)}?" if close else ""
        problems.append(
            f"`{_shown(text)}` is not a book in the index.{hint} Pick one from the list "
            "that appears as you type, or leave `source` out."
        )
    return book


@dataclass(frozen=True)
class _Narrowing:
    """What a command's `category:` and filter options came to, once checked."""

    category: str | None
    filters: Filters

    @property
    def narrows(self) -> bool:
        """Whether there is any category or filter at all."""
        return self.category is not None or self.filters != NO_FILTERS


async def _narrowing_or_refusal(
    interaction: discord.Interaction,
    resources: BotResources,
    category: str | None,
    min_level: int | None,
    max_level: int | None,
    traits: str | None,
    source: str | None,
) -> _Narrowing | None:
    """Check a command's category and filter options, refusing any that cannot be meant.

    Everything wrong is reported at once, so that the command does not have to
    be sent again for each mistake.

    Returns:
        The category and filters to apply, or None when the command should not
        go on: the user has then been told why, privately, and nothing has
        been read from the index.
    """
    problems: list[str] = []
    known = None
    if category is not None and category.strip():
        known = known_category(category)
        if known is None:
            problems.append(_unknown_category(category))
    if min_level is not None and max_level is not None and min_level > max_level:
        problems.append(
            f"`min_level` ({min_level}) is above `max_level` ({max_level}), so nothing "
            "could match. Swap them, or leave one out."
        )
    values = resources.filter_values
    wanted = _traits_asked(traits, values, problems)
    book = _book_asked(source, values, problems)
    if problems:
        text = truncate("\n".join(problems), _MESSAGE_LIMIT)
        await interaction.response.send_message(text, ephemeral=True)
        return None
    return _Narrowing(known, Filters(min_level, max_level, tuple(wanted), book))


async def _category_or_refusal(
    interaction: discord.Interaction, category: str | None
) -> tuple[bool, str | None]:
    """Resolve a command's `category:` option, refusing one that names no category.

    Returns:
        Whether the command should go on, and the category to filter by (None
        for no filter). When it should not go on, the user has been told why.
    """
    if category is None or not category.strip():
        return True, None
    known = known_category(category)
    if known is None:
        await interaction.response.send_message(_unknown_category(category), ephemeral=True)
    return known is not None, known


@dataclass
class BotResources:
    """The index, cache and engines every command shares, opened once per bot run.

    Opening them per command leaked a SQLite connection each time; `main()` now opens
    one set and closes it at shutdown.
    """

    retriever: Retriever | None  # None: there is no usable rules index
    answering: AnswerResources | None = None  # None: /ask cannot run (ask_error says why)
    ask_error: AnswerError | None = None
    names: NameIndex | None = None  # None: /lookup offers no names while typing
    # None: `traits` and `source` get no suggestions and are not checked before use.
    filter_values: FilterValues | None = None
    # Autocomplete runs on every keystroke; a fault in it is logged the first time only.
    autocomplete_fault_logged: bool = False

    @classmethod
    def open(cls, answer_cfg: AnswerConfig) -> BotResources:
        """Open what the commands need. A broken /ask setup still leaves /lookup and /search."""
        # The one place the bot opens the index: a failure to open it is handled here.
        try:
            retriever = build_retriever(answer_cfg.core)
        except IndexUnavailableError as exc:
            _log.error("%s", exc)
            return cls(retriever=None)
        names = None
        values = None
        try:
            try:
                names = NameIndex(answer_cfg.core.db_path)
            except IndexUnavailableError as exc:
                # The retriever opened it a moment ago, so this is not expected;
                # the commands work without suggestions all the same.
                _log.warning("/lookup will not suggest names: %s", exc)
            values = _read_filter_values(names)
            answering = open_resources(answer_cfg, retriever)
        except AnswerError as exc:
            _log.error("/ask is unavailable: %s", exc)
            return cls(retriever=retriever, ask_error=exc, names=names, filter_values=values)
        except BaseException:
            retriever.close()
            if names is not None:
                names.close()
            raise
        return cls(retriever=retriever, answering=answering, names=names, filter_values=values)

    def close(self) -> None:
        """Close the shared connections. Safe to call twice."""
        if self.answering is not None:
            self.answering.close()  # closes the retriever too: it took it over
        elif self.retriever is not None:
            self.retriever.close()
        if self.names is not None:
            self.names.close()


def _read_filter_values(names: NameIndex | None) -> FilterValues | None:
    """Read the traits and books of the index, for `traits` and `source` to draw on.

    This is the one read of the whole index the bot makes, so it is made here,
    once, before the bot has connected to Discord: no command and no keystroke
    waits for it, and from then on both options are served from memory.
    """
    if names is None:
        return None
    started = time.monotonic()
    try:
        values = names.filter_values()
    except sqlite3.Error as exc:
        _log.warning("traits and books will be neither suggested nor checked: %s", exc)
        return None
    _log.info(
        "read %d traits and %d books from the index in %.1f s",
        len(values.traits),
        len(values.books),
        time.monotonic() - started,
    )
    return values


async def _query[T](interaction: discord.Interaction, call: Callable[..., T], *args, **kwargs) -> T:
    """Run an index query for a deferred command, off the event loop.

    Index queries are blocking; on the event loop they would hold up every other
    command. If the query fails, the public "thinking" placeholder is removed
    before the error goes on to `on_tree_error`: its apology is for the asker
    alone, and the first follow-up would otherwise take the placeholder's place
    in the channel.
    """
    try:
        return await asyncio.to_thread(call, *args, **kwargs)
    except Exception:
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        raise


async def run_lookup(
    interaction: discord.Interaction,
    resources: BotResources,
    name: str,
    category: str | None = None,
) -> None:
    """Answer /lookup: the entry with this exact name, or the closest matches.

    Args:
        interaction: The Discord interaction to reply to.
        resources: The shared index, cache and engines.
        name: A name as typed, or the id an autocomplete choice submits.
        category: Restrict a lookup by name to this category. One that is not a
            category is refused, privately, before anything is looked up.
    """
    r = resources.retriever
    if r is None:
        await interaction.response.send_message(_NO_INDEX, ephemeral=True)
        return
    go_on, category = await _category_or_refusal(interaction, category)
    if not go_on:
        return
    # Acknowledged before the index is read: Discord drops a command that has had no
    # reply within three seconds, and a query on a small host with a cold disk can
    # take longer than that.
    await interaction.response.defer()
    detail = None
    if ":" in name:
        # What a picked autocomplete choice submits: the id of exactly that entry
        # (every id holds a colon). The category option is not applied to it: the
        # choice is the more specific of the two. A typed name with a colon in it
        # finds nothing here and is looked up by name as usual.
        detail = await _query(interaction, r.get_by_id, name)
    if detail is None:
        detail = await _query(interaction, r.get, name, category=category)
    if detail is None:
        hits = await _query(interaction, r.search, name, category=category, limit=6)
        suggestions = _close_names(name, [h.name for h in hits])
        # A miss is for the asker alone, but the first follow-up takes the visibility
        # of the deferral, which had to be public for a hit. With the placeholder
        # deleted the follow-up is a message of its own and can be private. If the
        # delete fails the suggestions still go out, in the placeholder's place.
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        await interaction.followup.send(
            embed=lookup_miss_embed(name, suggestions, hits), ephemeral=True
        )
        return
    # One message per embed: Discord's 6,000-character limit is per message.
    for embed in lookup_embeds(detail):
        await interaction.followup.send(embed=embed)


async def run_search(
    interaction: discord.Interaction,
    resources: BotResources,
    query: str,
    category: str | None = None,
    *,
    min_level: int | None = None,
    max_level: int | None = None,
    traits: str | None = None,
    source: str | None = None,
) -> None:
    """Answer /search with the best-matching entries, and how many matched in all.

    An option that cannot be meant (a category, trait or book the index does
    not have, a level range the wrong way round) is refused, privately, before
    anything is searched.

    Args:
        interaction: The Discord interaction to reply to.
        resources: The shared index, cache and engines.
        query: The search text.
        category: Restrict the search to this category.
        min_level: Lowest level or spell rank wanted, inclusive.
        max_level: Highest level or spell rank wanted, inclusive.
        traits: Traits every hit must have, with commas between them.
        source: The book every hit must be from.
    """
    r = resources.retriever
    if r is None:
        await interaction.response.send_message(_NO_INDEX, ephemeral=True)
        return
    narrowing = await _narrowing_or_refusal(
        interaction, resources, category, min_level, max_level, traits, source
    )
    if narrowing is None:
        return
    # Deferred for the same reason as /lookup.
    await interaction.response.defer()
    page = await _query(
        interaction,
        r.search_page,
        query,
        narrowing.category,
        _SEARCH_SHOWN,
        filters=narrowing.filters,
    )
    # The index may have searched for another spelling of a word no entry holds;
    # the hits are then for that query, and the reply has to say so.
    searched = (query, page.corrected_query) if page.corrected_query else None
    await interaction.followup.send(
        embed=search_embeds(
            page.result, total=page.total, filtered=narrowing.narrows, searched=searched
        )
    )


async def run_browse(
    interaction: discord.Interaction,
    resources: BotResources,
    category: str | None = None,
    *,
    min_level: int | None = None,
    max_level: int | None = None,
    traits: str | None = None,
    source: str | None = None,
    page: int = 1,
) -> None:
    """Answer /browse: the entries that meet the filters, by level and then by name.

    The options are checked as `run_search` checks them, and at least one of
    them has to be given.

    Args:
        interaction: The Discord interaction to reply to.
        resources: The shared index, cache and engines.
        category: List only this category.
        min_level: Lowest level or spell rank wanted, inclusive.
        max_level: Highest level or spell rank wanted, inclusive.
        traits: Traits every entry must have, with commas between them.
        source: The book every entry must be from.
        page: Which page of the listing to show, from 1.
    """
    r = resources.retriever
    if r is None:
        await interaction.response.send_message(_NO_INDEX, ephemeral=True)
        return
    narrowing = await _narrowing_or_refusal(
        interaction, resources, category, min_level, max_level, traits, source
    )
    if narrowing is None:
        return
    if not narrowing.narrows:
        await interaction.response.send_message(_BROWSE_NEEDS_A_FILTER, ephemeral=True)
        return
    # Deferred for the same reason as /lookup.
    await interaction.response.defer()
    listing = await _query(
        interaction,
        r.list_entries,
        narrowing.category,
        LIST_PAGE_SIZE,
        offset=(max(page, 1) - 1) * LIST_PAGE_SIZE,
        filters=narrowing.filters,
    )
    await interaction.followup.send(embed=list_embed(listing))


async def run_ask(
    interaction: discord.Interaction,
    answer_cfg: AnswerConfig,
    resources: BotResources,
    limiter: asyncio.Semaphore,
    question: str,
    fuzzy: bool = True,
    fresh: bool = False,
) -> None:
    """Answer /ask with the configured LLM, grounded in the rules index.

    Args:
        interaction: The Discord interaction to reply to.
        answer_cfg: /ask provider, engine and cache settings.
        resources: The shared index, cache and engines.
        limiter: Caps how many questions are with the LLM at once, bot-wide. A question
            answered from the cache does not wait for it.
        question: The user's question.
        fuzzy: Reuse a cached answer to a similar question.
        fresh: Skip the cache read. Only for members who can manage the server.
    """
    if resources.retriever is None:
        await interaction.response.send_message(_NO_INDEX, ephemeral=True)
        return
    # A cached answer costs nothing; fresh always spends the operator's quota. In a DM
    # there are no server permissions, so fresh is refused there too.
    if fresh and not interaction.permissions.manage_guild:
        await interaction.response.send_message(_FRESH_REFUSED, ephemeral=True)
        return
    await interaction.response.defer(thinking=True)
    try:
        answering = resources.answering
        if answering is None:
            raise resources.ask_error or AnswerError("error", "/ask is unavailable.")
        # Deferred first: someone waiting for a slot sees "thinking", not a timeout.
        answer = await ask(
            question,
            answer_cfg,
            retriever=answering.retriever,
            cache=answering.cache,
            engine_a=answering.engine_a,
            engine_b=answering.engine_b,
            fuzzy=fuzzy,
            fresh=fresh,
            engine_limit=limiter,
        )
    except AnswerError as e:
        _log.error("/ask failed (%s): %s", e.reason, e)
        await interaction.followup.send(_ASK_FAILED.get(e.reason, _ASK_MISCONFIGURED))
        return
    except Exception:  # noqa: BLE001 - never let one command crash the bot
        _log.exception("ask failed")
        await interaction.followup.send("Something went wrong answering that.")
        return
    for embed in answer_embeds(answer):
        await interaction.followup.send(embed=embed)


async def _refuse(interaction: discord.Interaction, text: str) -> None:
    """Tell only the asker why a command will not run, before or after it was deferred."""
    text = truncate(text, _MESSAGE_LIMIT)
    if not interaction.response.is_done():
        await interaction.response.send_message(text, ephemeral=True)
        return
    # As for a /lookup miss: the first follow-up would take the public
    # placeholder's place, so the placeholder goes first.
    with contextlib.suppress(discord.HTTPException):
        await interaction.delete_original_response()
    await interaction.followup.send(text, ephemeral=True)


async def run_roll(
    interaction: discord.Interaction,
    expression: str,
    fortune: str | None = None,
    *,
    rng: random.Random | None = None,
) -> None:
    """Answer /roll: roll a dice expression and show every die.

    The reply is public: a roll is for the table to see. An expression that
    cannot be rolled is explained to the asker alone.

    Args:
        interaction: The Discord interaction to reply to.
        expression: The dice, such as `2d6+3` or `4d6kh3`.
        fortune: "fortune" or "misfortune" to roll the d20 twice, else None.
        rng: Source of the rolls, for a test. Defaults to the system's generator.
    """
    try:
        result = gm.roll(expression, fortune=fortune, rng=rng)
    except gm.GMInputError as exc:
        await _refuse(interaction, str(exc))
        return
    await interaction.response.send_message(embed=roll_embed(result))


async def run_dc(
    interaction: discord.Interaction,
    level: int | None = None,
    spell_rank: int | None = None,
    proficiency: str | None = None,
    adjustment: str | None = None,
) -> None:
    """Answer /dc: a level-based, spell-rank or simple DC, with its rule cited.

    Exactly one of ``level``, ``spell_rank`` and ``proficiency`` has to be
    given, as for the MCP tool `dc_by_level`. Without an adjustment, a level
    or spell-rank DC is shown with what each adjustment would make of it.

    Args:
        interaction: The Discord interaction to reply to.
        level: Level of the subject, for a level-based DC.
        spell_rank: Rank of the spell, for a spell-rank DC.
        proficiency: Proficiency rank, for a simple DC.
        adjustment: A difficulty or a rarity. A simple DC takes none.
    """
    if sum(given is not None for given in (level, spell_rank, proficiency)) != 1:
        await _refuse(interaction, _DC_NEEDS_ONE)
        return
    adjusted = None
    try:
        if proficiency is not None:
            if adjustment is not None:
                await _refuse(interaction, _SIMPLE_DC_TAKES_NO_ADJUSTMENT)
                return
            result = gm.simple_dc(proficiency)
        else:
            table = (
                partial(gm.dc_by_level, level)
                if level is not None
                else partial(gm.dc_by_spell_rank, spell_rank)
            )
            result = table(adjustment)
            if adjustment is None:
                every = {name: table(name) for name in _DC_ADJUSTMENT_LABELS}
                # "normal" and "common" change nothing: the base DC says it already.
                adjusted = {name: dc for name, dc in every.items() if dc.modifier}
    except gm.GMInputError as exc:
        await _refuse(interaction, str(exc))
        return
    await interaction.response.send_message(
        embed=dc_embed(result, asked=adjustment, adjusted=adjusted)
    )


async def run_condition(
    interaction: discord.Interaction, resources: BotResources, name: str
) -> None:
    """Answer /condition: `/lookup` held to conditions, the category most asked for at a table.

    Args:
        interaction: The Discord interaction to reply to.
        resources: The shared index, cache and engines.
        name: A condition's name as typed, or the id an autocomplete choice submits.
    """
    await run_lookup(interaction, resources, name, Category.CONDITION.value)


def _resolve_lists(
    retriever: Retriever | None, lists: dict[str, list[Listed]]
) -> tuple[dict[str, list[Participant]], list[str]]:
    """Resolve each list of /encounter, gathering what is wrong with any of them.

    Returns:
        The participants of each list, and a sentence for the user per name
        that could not be used. Nothing is raised for those, so that every
        list is gone through and the user is told everything at once.
    """
    resolved: dict[str, list[Participant]] = {}
    problems: list[str] = []
    for option, items in lists.items():
        try:
            resolved[option] = resolve_listed(items, option, _ENCOUNTER_LISTS[option], retriever)
        except EncounterInputError as exc:
            problems += exc.problems
    return resolved, problems


async def run_encounter(
    interaction: discord.Interaction,
    resources: BotResources,
    party_level: int,
    creatures: str | None = None,
    party_size: int = BASE_PARTY_SIZE,
    *,
    hazards: str | None = None,
    complex_hazards: str | None = None,
) -> None:
    """Answer /encounter: what an encounter costs of a party's XP budget, and its threat.

    Each list is levels or exact names with commas between them, an item
    optionally with a count (`2x 3`, `goblin warrior x2`). Levels alone need no
    index. A name is looked up for its level and never guessed at: one that no
    entry has, or that several share, is refused privately with what to type.
    With no list at all the reply is the party's budgets.

    Args:
        interaction: The Discord interaction to reply to.
        resources: The shared index, cache and engines.
        party_level: The party's level.
        creatures: The creatures.
        party_size: Number of characters.
        hazards: The simple hazards.
        complex_hazards: The complex hazards.
    """
    typed = {"creatures": creatures, "hazards": hazards, "complex_hazards": complex_hazards}
    lists: dict[str, list[Listed]] = {}
    problems: list[str] = []
    for option, text in typed.items():
        try:
            lists[option] = parse_listed(text, option)
        except EncounterInputError as exc:
            problems += exc.problems
    if problems:
        await _refuse(interaction, "\n".join(problems))
        return
    try:
        budget = gm.encounter_budget(party_size)
        # Checked before the index is read, and when there is no encounter to
        # check it against: a level no party can have is a mistake either way.
        gm.creature_xp(party_level, party_level)
    except gm.GMInputError as exc:
        await _refuse(interaction, str(exc))
        return
    if not any(lists.values()):
        await interaction.response.send_message(embed=encounter_embed(budget))
        return
    if any(needs_index(items) for items in lists.values()):
        if resources.retriever is None:
            await _refuse(interaction, _NAMES_NEED_THE_INDEX)
            return
        # Deferred for the same reason as /lookup.
        await interaction.response.defer()
        resolved, problems = await _query(interaction, _resolve_lists, resources.retriever, lists)
    else:
        resolved, problems = _resolve_lists(None, lists)
    if problems:
        await _refuse(interaction, "\n".join(problems))
        return
    levels = {option: [p.level for p in found] for option, found in resolved.items()}
    try:
        evaluation = gm.evaluate_encounter(
            party_size,
            party_level,
            levels["creatures"],
            simple_hazard_levels=levels["hazards"],
            complex_hazard_levels=levels["complex_hazards"],
        )
    except gm.GMInputError as exc:
        await _refuse(interaction, str(exc))
        return
    # In the order `evaluate_encounter` lists its participants, which is the
    # order of `_ENCOUNTER_LISTS`.
    names = [p.name for option in _ENCOUNTER_LISTS for p in resolved[option]]
    embed = encounter_embed(evaluation.budget, evaluation, names)
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed)
    else:
        await interaction.response.send_message(embed=embed)


def _autocomplete_fault(resources: BotResources) -> None:
    """Log a fault in autocomplete, the first time only: it recurs on every keystroke."""
    if not resources.autocomplete_fault_logged:
        resources.autocomplete_fault_logged = True
        _log.warning("name autocomplete failed; logged once per bot run", exc_info=True)


async def complete_listed_name(
    interaction: discord.Interaction, resources: BotResources, current: str, category: str
) -> list[app_commands.Choice[str]]:
    """Offer names for the last item of one of /encounter's lists as it is typed.

    Like `complete_name`, it never raises and never takes long.

    Args:
        interaction: The autocomplete interaction.
        resources: The shared index, cache and engines.
        current: The list typed so far.
        category: The category the list's names are in.

    Returns:
        At most 25 choices, each submitting the whole list with its last item
        completed to a name.
    """
    try:
        names = resources.names
        if names is None:
            return []
        return await asyncio.wait_for(
            asyncio.to_thread(names.listed_choices, current, category), _AUTOCOMPLETE_BUDGET
        )
    except Exception:  # noqa: BLE001 - there is nobody to report an autocomplete fault to
        _autocomplete_fault(resources)
        return []


async def complete_name(
    interaction: discord.Interaction,
    resources: BotResources,
    current: str,
    *,
    category: str | None = None,
) -> list[app_commands.Choice[str]]:
    """Offer entries for /lookup's or /condition's `name` as it is typed.

    Never raises and never takes long: Discord asks on every keystroke, shows
    nothing for a reply that comes after three seconds, and has no way to show
    an error. Whatever goes wrong, the user gets no suggestions and can still
    type the name out.

    Args:
        interaction: The autocomplete interaction; its namespace holds the
            other options filled in so far.
        resources: The shared index, cache and engines.
        current: The text typed so far.
        category: The category the command is held to. None for a command
            with a `category` option of its own, which is then read.

    Returns:
        At most 25 choices, each submitting the id of one entry.
    """
    try:
        names = resources.names
        prefix = current.lstrip()
        if category is None:
            # Half-typed or misspelt, the category is no filter yet; the command
            # itself is what refuses a category that is not one.
            category = known_category(getattr(interaction.namespace, "category", None))
        # With nothing typed and no category, the first names of the whole
        # index are of no use to anyone.
        if names is None or not (prefix or category):
            return []
        # Off the event loop, as every index read is.
        return await asyncio.wait_for(
            asyncio.to_thread(names.choices, prefix, category), _AUTOCOMPLETE_BUDGET
        )
    except Exception:  # noqa: BLE001 - there is nobody to report an autocomplete fault to
        _autocomplete_fault(resources)
        return []


async def run_about(interaction: discord.Interaction) -> None:
    """Answer /about: what the bot is, Paizo's Community Use notice and a contact.

    It takes no resources on purpose. The notice has to be reachable whatever
    state the index and /ask are in.

    Args:
        interaction: The Discord interaction to reply to.
    """
    # Only to the person who asked: it is a notice, not something for the channel.
    await interaction.response.send_message(embed=about_embed(), ephemeral=True)


def _wait(seconds: float) -> str:
    """A wait rounded up to whole seconds, or to whole minutes once it is a long one."""
    if seconds < 90:
        whole = max(1, math.ceil(seconds))
        return f"{whole} second{'' if whole == 1 else 's'}"
    return f"{math.ceil(seconds / 60)} minutes"


async def _reply_privately(interaction: discord.Interaction, text: str) -> None:
    """Tell only the person who ran the command, whether or not it has been answered yet."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException as exc:
        # Usually an interaction that has already expired. Nothing more can be sent to it.
        _log.warning("could not tell the user about a failed command: %s", exc)


async def on_tree_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
) -> None:
    """Reply to a command that failed before or while it ran, and log what happened.

    Without this, discord.py only logs the error and the user sees Discord's own
    "The application did not respond".
    """
    if isinstance(error, app_commands.CommandOnCooldown):
        await _reply_privately(
            interaction,
            f"You have used `/ask` a lot just now. Try again in {_wait(error.retry_after)}. "
            "`/lookup` and `/search` have no limit.",
        )
        return
    if isinstance(error, app_commands.CheckFailure):
        await _reply_privately(interaction, _NOT_ALLOWED)
        return
    name = interaction.command.name if interaction.command else "?"
    cause = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    _log.error("command %r failed", name, exc_info=cause)
    await _reply_privately(interaction, _COMMAND_FAILED)


async def _remove_guild_copies(tree: app_commands.CommandTree) -> None:
    """Remove the commands that an earlier start registered in single guilds.

    A start with a guild id leaves that guild its own copy of every command, as the
    commands were that day. Discord offers the copy beside the global command, and the
    copy still reaches the bot, so whoever picks it gets today's command without the
    options added since and nothing says why.

    Nothing here stops the bot: the global commands are already registered, and a
    guild that refuses is logged and left. It costs one request for the guilds and
    one per guild at each start, which suits a bot in a handful of servers.

    Args:
        tree: The bot's command tree, holding no guild commands of its own.
    """
    try:
        async for guild in tree.client.fetch_guilds(limit=None, with_counts=False):
            await _remove_guild_copy(tree, guild)
    except discord.HTTPException as exc:
        _log.warning("could not look for old guild commands: %s", exc)


async def _remove_guild_copy(tree: app_commands.CommandTree, guild: discord.abc.Snowflake) -> None:
    """Remove one guild's own commands, if it has any; a refusal is logged and left."""
    try:
        old = await tree.fetch_commands(guild=guild)
        if not old:
            return
        # The tree holds nothing for the guild, so this sync sends an empty list.
        await tree.sync(guild=guild)
    except discord.HTTPException as exc:
        _log.warning("could not remove the old guild commands of guild %s: %s", guild.id, exc)
        return
    _log.info(
        "removed old guild commands from guild %s: %s",
        guild.id,
        ", ".join(sorted(c.name for c in old)),
    )


async def _sync_commands(tree: app_commands.CommandTree, guild_id: int | None) -> None:
    """Register the slash commands with Discord: in one guild if given, else globally.

    With a guild, the global registration is emptied as well. A start without a guild id
    leaves global commands at Discord, and beside the guild's copies they would show
    every command twice. This costs one more request per start, and it is the same
    request whether or not there was anything to remove. Without a guild, the same is
    done the other way round: see `_remove_guild_copies`.

    Args:
        tree: The bot's command tree, with the commands defined as global ones.
        guild_id: The guild to register the commands in, or None for global commands.
    """
    if guild_id is None:
        await tree.sync()
        await _remove_guild_copies(tree)
        return
    guild = discord.Object(id=guild_id)
    tree.copy_global_to(guild=guild)
    # The guild first: if Discord refuses it (a wrong id, a server the bot is not in),
    # this raises and the global commands that still work are left alone.
    await tree.sync(guild=guild)
    # Only after the copy, or there is nothing to copy. `sync()` sends what the tree
    # holds, so the tree's own global commands have to go for the list sent to be empty.
    tree.clear_commands(guild=None)
    await tree.sync()


def build_bot(
    bot_cfg: BotConfig,
    answer_cfg: AnswerConfig,
    resources: BotResources,
    ask_concurrency: int = FALLBACK_CAP,
) -> commands.Bot:
    """Build the bot and its nine slash commands over one shared set of resources.

    Args:
        bot_cfg: Discord token and guild, and the per-user /ask limits.
        answer_cfg: /ask provider, engine and cache settings.
        resources: The index, cache and engines. The caller opens and closes them.
        ask_concurrency: How many /ask questions are with the LLM at once; the rest wait.
    """
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.tree.error(on_tree_error)
    ask_limiter = asyncio.Semaphore(ask_concurrency)

    def limit_ask[T](command: T) -> T:
        # Per Discord user, across every server and DM the bot is in. Every use counts,
        # cached or not: the check runs before the bot knows which it will be.
        for uses, per_seconds in ((bot_cfg.ask_per_minute, 60), (bot_cfg.ask_per_hour, 3600)):
            if uses > 0:
                command = app_commands.checks.cooldown(uses, per_seconds)(command)
        return command

    @bot.event
    async def setup_hook():
        await _sync_commands(bot.tree, bot_cfg.guild_id)

    async def name_choices(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await complete_name(interaction, resources, current)

    # Suggestions rather than fixed choices: Discord allows 25 of those on an
    # option and there are more categories than that. A category typed past
    # the suggestions is checked by the command.
    async def categories(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return category_choices(current)

    @bot.tree.command(name="lookup", description="Look up a PF2e rules entry by exact name.")
    @app_commands.describe(
        name="Entry name: pick a suggestion, or type the exact name",
        category="Optional category filter: pick one from the list",
    )
    @app_commands.autocomplete(name=name_choices, category=categories)
    async def lookup(interaction: discord.Interaction, name: str, category: str | None = None):
        await run_lookup(interaction, resources, name, category)

    # Served from memory (see `_read_filter_values`), so neither needs a thread
    # or a time limit as the name suggestions do.
    async def trait_lists(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        values = resources.filter_values
        return values.trait_choices(current) if values else []

    async def books(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        values = resources.filter_values
        return values.book_choices(current) if values else []

    filter_options = {
        "category": "Optional category filter: pick one from the list",
        "min_level": "Lowest level or spell rank to include",
        "max_level": "Highest level or spell rank to include",
        "traits": "Traits it must have, with commas between them: fire, concentrate",
        "source": "Book it must be from: pick one from the list",
    }
    filter_suggestions = {"category": categories, "traits": trait_lists, "source": books}

    @bot.tree.command(name="search", description="Search PF2e rules.")
    @app_commands.describe(query="Search text", **filter_options)
    @app_commands.autocomplete(**filter_suggestions)
    async def search(
        interaction: discord.Interaction,
        query: str,
        category: str | None = None,
        min_level: _Level | None = None,
        max_level: _Level | None = None,
        traits: _FilterText | None = None,
        source: _FilterText | None = None,
    ):
        await run_search(
            interaction,
            resources,
            query,
            category,
            min_level=min_level,
            max_level=max_level,
            traits=traits,
            source=source,
        )

    # A command of its own, not /search with the text left out: Discord asks for
    # a command's required options first, so `query` would have to stop being
    # one, and every plain search would then begin by picking the option.
    @bot.tree.command(
        name="browse", description="List PF2e entries by category, level, traits or book."
    )
    @app_commands.describe(
        page=f"Page of the list to show ({LIST_PAGE_SIZE} entries a page)", **filter_options
    )
    @app_commands.autocomplete(**filter_suggestions)
    async def browse(
        interaction: discord.Interaction,
        category: str | None = None,
        min_level: _Level | None = None,
        max_level: _Level | None = None,
        traits: _FilterText | None = None,
        source: _FilterText | None = None,
        page: _Page = 1,
    ):
        await run_browse(
            interaction,
            resources,
            category,
            min_level=min_level,
            max_level=max_level,
            traits=traits,
            source=source,
            page=page,
        )

    @bot.tree.command(name="ask", description="Ask a PF2e rules question (uses Claude).")
    @app_commands.describe(
        question="Your rules question",
        fuzzy="Reuse a cached answer to a similar question (default: on)",
        fresh="Ignore the cache and ask Claude fresh (Manage Server only; default: off)",
    )
    @limit_ask
    async def ask_cmd(
        interaction: discord.Interaction,
        question: str,
        fuzzy: bool = True,
        fresh: bool = False,
    ):
        await run_ask(interaction, answer_cfg, resources, ask_limiter, question, fuzzy, fresh)

    # The four below are local arithmetic and lookups: no LLM, so no `limit_ask`.
    def fixed(values: dict[str, str]) -> list[app_commands.Choice[str]]:
        return [app_commands.Choice(name=label, value=value) for value, label in values.items()]

    @bot.tree.command(name="roll", description="Roll dice, such as 2d6+3 or 4d6kh3.")
    @app_commands.describe(
        expression="Dice to roll: 2d6+3, d20+7, 4d6kh3 (keep the highest 3), 2d20kl1",
        fortune="Roll the d20 twice: fortune keeps the higher, misfortune the lower",
    )
    @app_commands.choices(fortune=fixed({"fortune": "fortune", "misfortune": "misfortune"}))
    async def roll(
        interaction: discord.Interaction,
        expression: _DiceText,
        fortune: app_commands.Choice[str] | None = None,
    ):
        await run_roll(interaction, expression, fortune.value if fortune else None)

    @bot.tree.command(
        name="dc", description="The DC for a level, a spell rank or a proficiency rank."
    )
    @app_commands.describe(
        level="Level of the creature, item, hazard or task the check is about",
        spell_rank="Rank of the spell the check is about (Identify a Spell, Learn a Spell)",
        proficiency="Simple DC: the proficiency rank a task with no level calls for",
        adjustment="How much harder or easier, or the subject's rarity (not for a simple DC)",
    )
    @app_commands.choices(
        proficiency=fixed({rank: rank for rank in SIMPLE_DC_BY_RANK}),
        adjustment=fixed(_DC_ADJUSTMENT_LABELS),
    )
    async def dc(
        interaction: discord.Interaction,
        level: _DCLevel | None = None,
        spell_rank: _SpellRank | None = None,
        proficiency: app_commands.Choice[str] | None = None,
        adjustment: app_commands.Choice[str] | None = None,
    ):
        await run_dc(
            interaction,
            level,
            spell_rank,
            proficiency.value if proficiency else None,
            adjustment.value if adjustment else None,
        )

    async def condition_choices(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await complete_name(
            interaction, resources, current, category=Category.CONDITION.value
        )

    @bot.tree.command(name="condition", description="Look up a PF2e condition by name.")
    @app_commands.describe(name="Condition: pick a suggestion, or type the exact name")
    @app_commands.autocomplete(name=condition_choices)
    async def condition(interaction: discord.Interaction, name: str):
        await run_condition(interaction, resources, name)

    async def creature_lists(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await complete_listed_name(interaction, resources, current, "creature")

    async def hazard_lists(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await complete_listed_name(interaction, resources, current, "hazard")

    @bot.tree.command(
        name="encounter", description="Price an encounter against the party's XP budget."
    )
    @app_commands.describe(
        party_level="The party's level",
        creatures="Levels or exact names, with commas: 3, -1, 2x goblin warrior",
        party_size="Number of characters (default: 4)",
        hazards="Simple hazards, as levels or exact names with commas: 2, 2x 4",
        complex_hazards="Complex hazards, as levels or exact names with commas",
    )
    @app_commands.autocomplete(
        creatures=creature_lists, hazards=hazard_lists, complex_hazards=hazard_lists
    )
    async def encounter(
        interaction: discord.Interaction,
        party_level: _PartyLevel,
        creatures: _ListText | None = None,
        party_size: _PartySize = BASE_PARTY_SIZE,
        hazards: _ListText | None = None,
        complex_hazards: _ListText | None = None,
    ):
        await run_encounter(
            interaction,
            resources,
            party_level,
            creatures,
            party_size,
            hazards=hazards,
            complex_hazards=complex_hazards,
        )

    # Not under `limit_ask`: it costs nothing, and the notice must stay reachable.
    @bot.tree.command(name="about", description="About this bot: notices, licences and contact.")
    async def about(interaction: discord.Interaction):
        await run_about(interaction)

    return bot


def _drop_token_from_environment() -> None:
    """Remove the Discord token from this process's environment, if it is there.

    A child process inherits the whole environment, and the bot starts some: the Claude
    CLI for each /ask (the Agent SDK passes on everything in `os.environ`), and `git`
    when the index has to be built. None of them needs the bot's token, and the CLI is
    answering text typed by Discord users.

    This is done by `main()` and not by `BotConfig.from_env()`: reading a setting should
    not change it for whoever reads next (setup, tests, a second call), while `main()`
    owns the process and knows the token has been read for the last time.
    """
    os.environ.pop("DISCORD_BOT_TOKEN", None)


def main() -> None:
    """Run the Discord bot until it is stopped."""
    logging.basicConfig(level=logging.INFO)
    try:
        bot_cfg = BotConfig.from_env()
        answer_cfg = AnswerConfig.from_env()
        cap, how = ask_concurrency(answer_cfg.concurrency, answer_cfg.provider)
    except (ValueError, ConfigFileError) as exc:
        # A bad setting, or a config.toml that cannot be read: one line saying which,
        # not a traceback, and a non-zero exit.
        raise SystemExit(f"pf-helper bot: {exc}") from exc
    # Before anything below can start a child process; bot_cfg keeps the token.
    _drop_token_from_environment()
    try:
        ensure_index(answer_cfg.core)
    except IngestError as exc:
        # There is no index and it could not be built: say why in one line, as for a
        # bad setting. Starting anyway would leave a bot whose rules commands all fail.
        raise SystemExit(f"pf-helper bot: {exc}") from exc
    _log.info("/ask answers at most %d question(s) at once (%s)", cap, how)
    resources = BotResources.open(answer_cfg)
    try:
        bot = build_bot(bot_cfg, answer_cfg, resources, cap)
        bot.run(bot_cfg.token)
    finally:
        resources.close()


if __name__ == "__main__":
    main()
