"""discord.py client wiring /lookup, /search, /ask to the retriever and answerer."""

from __future__ import annotations

import asyncio
import difflib
import logging
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

from pf_helper.answer import AnswerError, ask
from pf_helper.answer.config import AnswerConfig
from pf_helper.answer.service import AnswerResources, open_resources
from pf_helper.bot.config import BotConfig
from pf_helper.bot.embeds import answer_embed, lookup_embed, lookup_miss_embed, search_embeds
from pf_helper.ingest.build import ensure_index
from pf_helper.models import Category
from pf_helper.retrieval.base import Retriever
from pf_helper.retrieval.factory import build_retriever

_log = logging.getLogger(__name__)
_NO_INDEX = "Rules index not found — run `pf-helper-ingest` first."
_VALID_CATEGORIES = frozenset(c.value for c in Category)
_SUGGEST_CUTOFF = 0.6  # difflib ratio for a "did you mean" suggestion (very close only)


def _close_names(
    query: str, names: list[str], *, cutoff: float = _SUGGEST_CUTOFF, n: int = 3
) -> list[str]:
    """Names that are a very close match to query (case-insensitive), original-cased."""
    lowered = [nm.lower() for nm in names]
    matches = difflib.get_close_matches(query.lower(), lowered, n=n, cutoff=cutoff)
    return [names[lowered.index(m)] for m in matches]


def _category_filter(category: str | None) -> str | None:
    """Pass through a known category; treat anything else (incl. None) as no filter."""
    return category if category in _VALID_CATEGORIES else None


@dataclass
class BotResources:
    """The index, cache and engines every command shares, opened once per bot run.

    Opening them per command leaked a SQLite connection each time; `main()` now opens
    one set and closes it at shutdown.
    """

    retriever: Retriever | None  # None: there is no rules index to read
    answering: AnswerResources | None = None  # None: /ask cannot run (ask_error says why)
    ask_error: AnswerError | None = None

    @classmethod
    def open(cls, answer_cfg: AnswerConfig) -> BotResources:
        """Open what the commands need. A broken /ask setup still leaves /lookup and /search."""
        if not answer_cfg.core.db_path.exists():
            return cls(retriever=None)
        # The one place the bot opens the index: a failure to open it is handled here.
        retriever = build_retriever(answer_cfg.core)
        try:
            answering = open_resources(answer_cfg, retriever)
        except AnswerError as exc:
            _log.error("/ask is unavailable: %s", exc)
            return cls(retriever=retriever, ask_error=exc)
        except BaseException:
            retriever.close()
            raise
        return cls(retriever=retriever, answering=answering)

    def close(self) -> None:
        """Close the shared connections. Safe to call twice."""
        if self.answering is not None:
            self.answering.close()  # closes the retriever too: it took it over
        elif self.retriever is not None:
            self.retriever.close()


async def run_lookup(
    interaction: discord.Interaction,
    resources: BotResources,
    name: str,
    category: str | None = None,
) -> None:
    """Answer /lookup: the entry with this exact name, or the closest matches."""
    r = resources.retriever
    if r is None:
        await interaction.response.send_message(_NO_INDEX, ephemeral=True)
        return
    # Index queries are blocking; on the event loop they would hold up every other command.
    detail = await asyncio.to_thread(r.get, name, category=_category_filter(category))
    if detail is None:
        hits = await asyncio.to_thread(r.search, name, category=_category_filter(category), limit=6)
        suggestions = _close_names(name, [h.name for h in hits])
        await interaction.response.send_message(
            embed=lookup_miss_embed(name, suggestions, hits), ephemeral=True
        )
        return
    await interaction.response.send_message(embed=lookup_embed(detail))


async def run_search(
    interaction: discord.Interaction,
    resources: BotResources,
    query: str,
    category: str | None = None,
) -> None:
    """Answer /search with the best-matching entries."""
    r = resources.retriever
    if r is None:
        await interaction.response.send_message(_NO_INDEX, ephemeral=True)
        return
    hits = await asyncio.to_thread(r.search, query, category=_category_filter(category), limit=6)
    await interaction.response.send_message(embed=search_embeds(hits))


async def run_ask(
    interaction: discord.Interaction,
    answer_cfg: AnswerConfig,
    resources: BotResources,
    question: str,
    fuzzy: bool = True,
    fresh: bool = False,
) -> None:
    """Answer /ask with the configured LLM, grounded in the rules index."""
    if resources.retriever is None:
        await interaction.response.send_message(_NO_INDEX, ephemeral=True)
        return
    await interaction.response.defer(thinking=True)
    try:
        answering = resources.answering
        if answering is None:
            raise resources.ask_error or AnswerError("error", "/ask is unavailable.")
        answer = await ask(
            question,
            answer_cfg,
            retriever=answering.retriever,
            cache=answering.cache,
            engine_a=answering.engine_a,
            engine_b=answering.engine_b,
            fuzzy=fuzzy,
            fresh=fresh,
        )
    except AnswerError as e:
        await interaction.followup.send(str(e))
        return
    except Exception:  # noqa: BLE001 - never let one command crash the bot
        _log.exception("ask failed")
        await interaction.followup.send("Something went wrong answering that.")
        return
    await interaction.followup.send(embed=answer_embed(answer))


def build_bot(
    bot_cfg: BotConfig, answer_cfg: AnswerConfig, resources: BotResources
) -> commands.Bot:
    """Build the bot and its three slash commands over one shared set of resources.

    Args:
        bot_cfg: Discord token and guild.
        answer_cfg: /ask provider, engine and cache settings.
        resources: The index, cache and engines. The caller opens and closes them.
    """
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)

    @bot.event
    async def setup_hook():
        if bot_cfg.guild_id:
            guild = discord.Object(id=bot_cfg.guild_id)
            bot.tree.copy_global_to(guild=guild)
            await bot.tree.sync(guild=guild)
        else:
            await bot.tree.sync()

    @bot.tree.command(name="lookup", description="Look up a PF2e rules entry by exact name.")
    @app_commands.describe(name="Exact entry name", category="Optional category filter")
    async def lookup(interaction: discord.Interaction, name: str, category: str | None = None):
        await run_lookup(interaction, resources, name, category)

    @bot.tree.command(name="search", description="Search PF2e rules.")
    @app_commands.describe(query="Search text", category="Optional category filter")
    async def search(interaction: discord.Interaction, query: str, category: str | None = None):
        await run_search(interaction, resources, query, category)

    @bot.tree.command(name="ask", description="Ask a PF2e rules question (uses Claude).")
    @app_commands.describe(
        question="Your rules question",
        fuzzy="Reuse a cached answer to a similar question (default: on)",
        fresh="Ignore the cache and ask Claude fresh (default: off)",
    )
    async def ask_cmd(
        interaction: discord.Interaction,
        question: str,
        fuzzy: bool = True,
        fresh: bool = False,
    ):
        await run_ask(interaction, answer_cfg, resources, question, fuzzy, fresh)

    return bot


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    bot_cfg = BotConfig.from_env()
    answer_cfg = AnswerConfig.from_env()
    ensure_index(answer_cfg.core)
    resources = BotResources.open(answer_cfg)
    try:
        bot = build_bot(bot_cfg, answer_cfg, resources)
        bot.run(bot_cfg.token)
    finally:
        resources.close()


if __name__ == "__main__":
    main()
