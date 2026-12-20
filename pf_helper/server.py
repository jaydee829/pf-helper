"""MCP server (MCPServer, mcp 2.x) exposing PF2e retrieval tools.

Three retrieval tools: `search` (lean ranked hits for a text, with filters),
`list_entries` (every entry of a category or that meets the filters, without
text) and `get_entry` (full detail, by the id of a hit or by name).
Five more are GM reference tools that need no index (`dc_by_level`,
`encounter_budget`, `treasure_by_level`, `earn_income`, `roll`): lookups in the
books' tables and a dice roller, from `pf_helper.gm`.
The server performs no LLM calls — Claude reasons over what these return.

Three prompts, which a client offers its user to pick: `encounter_prep`,
`session_prep` and `build_plan`. Each is an instruction that walks the model
through a planning task with the tools; their text is in `pf_helper.mcp_prompts`.

It serves over stdio by default, for a client on the same machine, or over
HTTP behind a bearer token, for clients elsewhere (`main`, `build_http_app`).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, NoReturn

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from pydantic import Field

from pf_helper import gm, mcp_prompts
from pf_helper.attribution import SERVER_INSTRUCTIONS
from pf_helper.config import Config
from pf_helper.gm import DCResult, EarnIncome, EncounterReport, GMInputError, RollResult, Treasure
from pf_helper.http_auth import (
    ASGIApp,
    BearerTokenMiddleware,
    Receive,
    Scope,
    Send,
    normalize_token,
)
from pf_helper.models import (
    NO_FILTERS,
    Category,
    EntryDetail,
    EntryList,
    Filters,
    SearchResults,
)
from pf_helper.retrieval.base import Retriever
from pf_helper.retrieval.factory import build_retriever
from pf_helper.store.db import IndexUnavailableError, validate_index

_log = logging.getLogger(__name__)

TOKEN_ENV = "PF_HELPER_MCP_TOKEN"
GOOGLE_ENV = "PF_HELPER_GOOGLE_OAUTH"
ALLOWED_HOSTS_ENV = "PF_HELPER_MCP_ALLOWED_HOSTS"
# Not PF_HELPER-prefixed: container hosts commonly tell a service its port this way.
PORT_ENV = "PORT"
HTTP_PATH = "/mcp"
# Loopback unless told otherwise, so running HTTP mode on a PC does not expose
# the server to the network by accident. A container passes --host 0.0.0.0.
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8000
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SCHEMES = ("https", "http")
_SHORT_TOKEN = 16

_cfg: Config = Config.from_env()
_retriever: Retriever | None = None
# Guards _cfg and _retriever together. The SDK runs each sync tool call on a
# worker thread, on either transport, so calls can overlap; the lock keeps the
# lazy init a correct singleton, and stops a first use that overlaps configure()
# from caching the old config.
_lock = threading.Lock()


def configure(cfg: Config) -> None:
    """Override config and reset the cached retriever (used by tests and main).

    The previous retriever is closed, so its index file is released. A tool call
    still running against it on another thread will fail; call this at startup,
    not while serving.
    """
    global _cfg, _retriever
    with _lock:
        previous, _retriever = _retriever, None
        _cfg = cfg
        if previous is not None:
            previous.close()


def _get_retriever() -> Retriever:
    """Return the shared retriever, opening the index on first use.

    Raises:
        ToolError: The index is missing or cannot be served. Raised as a tool
            error so the reason reaches the model, and through it the user; a
            remote user cannot read this server's log, and an empty result
            would look like "nothing matched".
    """
    global _retriever
    retriever = _retriever
    if retriever is not None:
        return retriever
    with _lock:
        if _retriever is None:
            try:
                _retriever = build_retriever(_cfg)
            except IndexUnavailableError as exc:
                # Not cached: the next call looks again, so an index built while
                # the server is running is picked up without a restart.
                _log.warning("%s", exc)
                raise ToolError(str(exc)) from exc
        return _retriever


def _filters(
    min_level: int | None, max_level: int | None, traits: list[str] | None, source: str | None
) -> Filters:
    """The filters a tool call asked for; a client's blank placeholders count as not given."""
    return Filters(
        min_level=min_level,
        max_level=max_level,
        traits=tuple(t.strip() for t in traits or () if t.strip()),
        source=(source or "").strip() or None,
    )


# The arguments after `limit` are newer than the tool and all optional. A call
# that sends only `query`, `category` and `limit` finds the same hits in the same
# order as it did when the tool returned a bare list, and a client finds them
# where it did then: see `SearchResults`.
def search(
    query: str,
    category: Category | None = None,
    limit: int = 10,
    offset: int = 0,
    min_level: int | None = None,
    max_level: int | None = None,
    traits: list[str] | None = None,
    source: str | None = None,
) -> SearchResults:
    """Search Pathfinder 2e rules by text. Returns `result`, the ranked hits
    (name, category, level, traits, source_book, excerpt, id), and `total`, how
    many entries match in all.
    Narrow the search with any of: `category`; `min_level` and `max_level`
    (level or spell rank, inclusive; entries that have no level are then left
    out); `traits` (the entry has every one of them, e.g. ["fire",
    "concentrate"]); `source` (the book, as a hit's `source_book` gives it,
    e.g. "Player Core").
    `limit` is at most 50; a larger value is treated as 50. When `total` is
    more than the hits you have, call again with `offset` set to the number of
    hits you already have.
    A word of the query that is in no entry at all is taken for a misspelling
    and replaced by the closest word of an entry's name ("firebal" is searched
    as "fireball"). `corrected_query` is then the query that was searched, and
    the hits and `total` are for it: tell the user what you searched for. It is
    null when the query was searched as sent.
    To list entries without searching for words (every condition, all level
    3-5 fire spells) use `list_entries`.
    For a hit's full text call `get_entry` with that hit's `id`: names are
    shared between entries, so a name may fetch a different entry from the one
    found here.
    Fails with an error saying what is wrong if the rules index is missing or
    unusable; pass that message on to the user.
    Each hit includes a `source_url` (its Archives of Nethys / AON page) — cite
    it when you answer."""
    r = _get_retriever()
    cat = str(category) if category is not None else None
    return r.search_page(
        query,
        cat,
        limit,
        offset=offset,
        filters=_filters(min_level, max_level, traits, source),
    )


def list_entries(
    category: Category | None = None,
    min_level: int | None = None,
    max_level: int | None = None,
    traits: list[str] | None = None,
    source: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> EntryList:
    """List Pathfinder 2e entries by what they are, without searching for
    words: every condition, the level 3-5 fire spells, the dwarf feats of one
    book. Give at least one of `category`, `min_level`, `max_level`, `traits`
    and `source`; they mean what they mean in `search`, and an entry has to
    meet all of those given.
    For planning a character: a class's feats have the class as a trait
    (`category="feat"`, `traits=["champion"]`, `max_level=6`), and a spell has
    its traditions as traits (`category="spell"`, `traits=["primal"]`,
    `min_level=3`, `max_level=3` for the rank-3 primal spells). Focus spells
    and rituals belong to no tradition.
    Returns `result`, the entries (name, category, level, traits, source_book,
    id; none of their text) ordered by level and then by name, and `total`,
    how many there are in all. Feats, archetypes and relics list their
    `prerequisites` when known. The field is null when none are recorded.
    `limit` is at most 50; a larger value is treated as 50. When `total` is
    more than the entries you have, call again with `offset` set to the number
    of entries you already have.
    For an entry's text call `get_entry` with its `id`.
    Fails with an error saying what is wrong if the rules index is missing or
    unusable; pass that message on to the user.
    Each entry includes a `source_url` (its Archives of Nethys / AON page);
    cite it when you answer."""
    filters = _filters(min_level, max_level, traits, source)
    if category is None and filters == NO_FILTERS:
        raise ToolError(
            "Give at least one of `category`, `min_level`, `max_level`, `traits` or `source`."
        )
    r = _get_retriever()
    cat = str(category) if category is not None else None
    return r.list_entries(cat, limit, offset=offset, filters=filters)


# `name` lost its "required" and `id` is new and optional; a call that sends only
# `name`, as every client did before `id` existed, is answered as it always was.
def get_entry(
    name: str | None = None, category: Category | None = None, id: str | None = None
) -> EntryDetail | None:
    """Fetch the full cleaned text of one PF2e entry. Give `id` or `name`.
    After a `search`, pass the hit's `id`: that fetches exactly the entry found,
    and `name` and `category` are then ignored.
    Without an id, give the exact `name` (optionally scoped by `category`); an
    entry's former name works too. Several entries can share a name. You then
    get the most likely one (current Remaster text before legacy), and its
    `other_matches` lists the others with their ids and categories: check it,
    and if another one is the entry meant, call again with that `id`.
    Returns None if not found. Fails with an error saying what is wrong if the
    rules index is missing or unusable; pass that message on to the user.
    The result includes a `source_url` (its Archives of Nethys / AON page); cite
    it when you answer."""
    by_id = bool(id and id.strip())
    if not by_id and name is None:
        raise ToolError("Give `id` (from a search hit) or `name`.")
    r = _get_retriever()
    if by_id:
        return r.get_by_id(id)
    cat = str(category) if category is not None else None
    return r.get(name, category=cat)


# The GM reference tools below are arithmetic over tables printed in the books
# (`pf_helper.gm`). They never touch the retriever, so they answer when the
# rules index is missing or unusable.


def _given(value: str | None) -> str | None:
    """A text argument, or None for a client's blank placeholder."""
    return value if value and value.strip() else None


def dc_by_level(
    level: int | None = None,
    spell_rank: int | None = None,
    proficiency: str | None = None,
    adjustment: str | None = None,
) -> DCResult:
    """Look up a Pathfinder 2e difficulty class from the GM Core tables. Use
    this rather than recalling a DC. Give exactly one of:
    `level` (0 to 25): the level-based DC for something that has a level, e.g.
    Recall Knowledge about a creature, Earn Income at a task level, identifying
    an item;
    `spell_rank` (1 to 10): the DC for a check about a spell of that rank
    (Identify a Spell, Learn a Spell);
    `proficiency` ("untrained", "trained", "expert", "master", "legendary"):
    the simple DC for a task with no level.
    `adjustment` changes a level or spell-rank DC. It is a difficulty
    ("incredibly easy" -10, "very easy" -5, "easy" -2, "hard" +2, "very hard"
    +5, "incredibly hard" +10) or the rarity of the subject ("uncommon" counts
    as hard, "rare" as very hard, "unique" as incredibly hard). A simple DC
    takes none.
    Returns `dc`, the DC to use, with `base_dc` and `modifier` showing how it
    was reached. Needs no rules index.
    `citations` names the rule and book each number comes from, with its
    Archives of Nethys page; cite it when you answer."""
    proficiency, adjustment = _given(proficiency), _given(adjustment)
    if sum(arg is not None for arg in (level, spell_rank, proficiency)) != 1:
        raise ToolError("Give exactly one of `level`, `spell_rank` or `proficiency`.")
    try:
        if level is not None:
            return gm.dc_by_level(level, adjustment)
        if spell_rank is not None:
            return gm.dc_by_spell_rank(spell_rank, adjustment)
        if adjustment is not None:
            raise ToolError(
                "A simple DC takes no `adjustment`: pick the proficiency rank that fits "
                "the task, or use `level` for a DC that can be adjusted."
            )
        return gm.simple_dc(proficiency)
    except GMInputError as exc:
        raise ToolError(str(exc)) from exc


def encounter_budget(
    party_size: int = 4,
    party_level: int | None = None,
    creature_levels: list[int] | None = None,
    simple_hazard_levels: list[int] | None = None,
    complex_hazard_levels: list[int] | None = None,
) -> EncounterReport:
    """Budget or check a Pathfinder 2e combat encounter with the GM Core
    encounter-building tables. Use this rather than recalling XP values.
    With `party_size` alone (default 4) it returns `budget`: the XP budget of
    each threat level (trivial, low, moderate, severe, extreme) for a party of
    that size.
    To check an encounter, also give `party_level` (1 to 20) and the level of
    each creature in `creature_levels`, one number per creature (four level-1
    creatures are [1, 1, 1, 1]); hazards go in `simple_hazard_levels` and
    `complex_hazard_levels`. `evaluation` gives each participant's XP cost,
    the total budget cost (`total_xp`), and the highest threat level whose
    budget the total reaches (`threat`). Do not infer XP awards from these
    figures alone. They depend on how the GM scaled the encounter.
    A creature or hazard more than 4 levels above or below the party has no XP
    in the rules: it is listed with `xp` null, left out of the total and
    explained in `evaluation.notes`. Pass those notes on; do not estimate a
    figure. `threat` is null when one is that far above the party.
    This does not find creatures. To pick them, use `list_entries` with
    `category="creature"` and a level range, then check the levels here.
    Needs no rules index.
    `citations` names the rule and book each number comes from, with its
    Archives of Nethys page; cite it when you answer."""
    levels = (creature_levels, simple_hazard_levels, complex_hazard_levels)
    try:
        budget = gm.encounter_budget(party_size)
        if not any(levels):
            if party_level is not None:
                # Unused without an encounter, but a level no party can have is
                # still a mistake the caller should hear about.
                gm.creature_xp(party_level, party_level)
            return EncounterReport(budget=budget)
        if party_level is None:
            raise ToolError("Give `party_level` to check creatures or hazards against the budget.")
        evaluation = gm.evaluate_encounter(
            party_size,
            party_level,
            creature_levels or (),
            simple_hazard_levels=simple_hazard_levels or (),
            complex_hazard_levels=complex_hazard_levels or (),
        )
    except GMInputError as exc:
        raise ToolError(str(exc)) from exc
    return EncounterReport(budget=budget, evaluation=evaluation)


def treasure_by_level(level: int, party_size: int = 4) -> Treasure:
    """Look up the treasure a Pathfinder 2e party should find over one level,
    from GM Core's Party Treasure by Level table. Use this rather than
    recalling the table.
    `level` is the party's level, 1 to 20. The row is for a party of four:
    `total_value_gp`, the `permanent_items` and `consumables` to hand out (how
    many of each item level), `currency_gp`, and
    `currency_per_additional_pc_gp`.
    With another `party_size`, `party_currency_gp` is the currency for that
    party and `party_size_note` says how the items change; the item lists and
    the total stay those for four.
    All amounts are in gold pieces. Needs no rules index.
    `citations` names the rule and book each number comes from, with its
    Archives of Nethys page; cite it when you answer."""
    try:
        return gm.treasure_by_level(level, party_size)
    except GMInputError as exc:
        raise ToolError(str(exc)) from exc


def earn_income(task_level: int) -> EarnIncome:
    """Look up what a day of the Earn Income downtime activity pays in
    Pathfinder 2e, from Player Core's Income Earned table. Use this rather
    than recalling the table.
    `task_level` is the level of the task, 0 to 20; the GM sets it, usually no
    higher than the settlement's level.
    Returns the task's `dc` and the income per day: `success` and
    `critical_success` by the character's proficiency rank in the skill
    (trained, expert, master, legendary), and `failure`, which is the same for
    every rank. A critical success pays the next task level's income. Each
    amount has `text` as the book prints it ("1 gp, 5 sp") and `cp`, the same
    in copper pieces; multiply by the days worked.
    Needs no rules index.
    `citations` names the rule and book each number comes from, with its
    Archives of Nethys page; cite it when you answer."""
    try:
        return gm.earn_income(task_level)
    except GMInputError as exc:
        raise ToolError(str(exc)) from exc


def roll(expression: str, fortune: str | None = None) -> RollResult:
    """Roll dice. Use this whenever a roll is asked for: do not make up a
    result.
    `expression` is dice and whole numbers joined by + or -: "1d20+7",
    "2d6 + 1d4 - 1", "d20". After a dice term, "kh" or "kl" and a number keeps
    only the highest or lowest dice: "4d6kh3" rolls four d6 and counts the
    best three. Spaces and case do not matter. Limits: 100 dice per term, dice
    of 2 to 1000 sides, 20 terms.
    `fortune` is "fortune" (roll the d20 twice, keep the higher) or
    "misfortune" (keep the lower), for an effect with that trait; the
    expression must then have exactly one d20. The two cancel out, so when
    both apply leave it unset.
    Returns `total`; `dice`, with every die rolled in `rolls` and the ones
    that counted in `kept`; and `modifier`, the sum of the plain numbers. Show
    the dice with the total. A new call is a new roll.
    Needs no rules index. `citations` is empty for a plain roll and names the
    fortune or misfortune rule when one was used."""
    try:
        return gm.roll(expression, fortune=_given(fortune))
    except GMInputError as exc:
        raise ToolError(str(exc)) from exc


# Prompt arguments are all text: that is how the protocol sends them, whatever a
# client's form looks like. The builders read and check them.
_PartyLevel = Annotated[str, Field(description="The characters' level, 1 to 20.")]
_PartySize = Annotated[str, Field(description="How many characters are in the party (default 4).")]


def _prompt_text(build: Callable[..., str], *arguments: str) -> str:
    """Render a prompt, turning a refused argument into an error the client shows.

    Raises:
        MCPError: An argument cannot be used. The SDK passes this error to the
            client with its message; any other exception it replaces with
            "Error rendering prompt", which would not tell the user what to fix.
    """
    try:
        return build(*arguments)
    except mcp_prompts.PromptArgumentError as exc:
        raise MCPError(INVALID_PARAMS, str(exc)) from exc


def encounter_prep(
    party_level: _PartyLevel,
    party_size: _PartySize = mcp_prompts.DEFAULT_PARTY_SIZE,
    threat: Annotated[
        str,
        Field(description="trivial, low, moderate, severe or extreme (default moderate)."),
    ] = mcp_prompts.DEFAULT_THREAT,
    theme: Annotated[
        str, Field(description="Optional theme or terrain, e.g. undead in a flooded crypt.")
    ] = "",
) -> str:
    """Build a Pathfinder 2e encounter for a party: XP budget, creatures and
    hazards of the right levels, the total checked against the budget, and the
    statistics of what was chosen, all from the rules index."""
    return _prompt_text(mcp_prompts.encounter_prep, party_level, party_size, threat, theme)


def session_prep(
    party_level: _PartyLevel,
    description: Annotated[
        str, Field(description="What the session is about, in a sentence or two.")
    ],
    party_size: _PartySize = mcp_prompts.DEFAULT_PARTY_SIZE,
) -> str:
    """Prepare a Pathfinder 2e session: budgeted encounters, treasure for the
    level, skill-challenge DCs, and the conditions and rules to keep at hand,
    all from the rules index."""
    return _prompt_text(mcp_prompts.session_prep, party_level, description, party_size)


def build_plan(
    class_name: Annotated[str, Field(description="The character's class, e.g. fighter.")],
    level: Annotated[str, Field(description="The level to plan up to, 1 to 20.")],
    concept: Annotated[
        str, Field(description="What the character should be, e.g. shield-wall bodyguard.")
    ],
    ancestry: Annotated[
        str, Field(description="Optional ancestry, e.g. dwarf. Leave blank to have one proposed.")
    ] = "",
) -> str:
    """Plan a Pathfinder 2e character level by level from a concept, choosing
    only from the feats and spells the rules index lists as legal for the
    class and level, with their prerequisites."""
    return _prompt_text(mcp_prompts.build_plan, class_name, level, concept, ancestry)


def _make_server(*, scopes: list[str] | None = None) -> MCPServer:
    # subscriptions=False: the index never changes while the server runs, so there is
    # no change event to publish. Left on, the SDK advertises change notifications,
    # and clients on the 2026-07-28 protocol answer by POSTing `subscriptions/listen`,
    # which is held open as an event stream for as long as the host allows. On a host
    # that bills while a request is open that keeps an instance running for nothing.
    server = MCPServer("PF_Helper", instructions=SERVER_INSTRUCTIONS, subscriptions=False)
    meta = {"securitySchemes": [{"type": "oauth2", "scopes": scopes}]} if scopes else None
    for tool in (
        search,
        list_entries,
        get_entry,
        dc_by_level,
        encounter_budget,
        treasure_by_level,
        earn_income,
        roll,
    ):
        server.add_tool(tool, meta=meta)
    server.prompt(title="Prepare an encounter")(encounter_prep)
    server.prompt(title="Prepare a session")(session_prep)
    server.prompt(title="Plan a character build")(build_plan)
    return server


mcp = _make_server()


def _require_index(cfg: Config) -> None:
    try:
        validate_index(cfg.db_path)
    except IndexUnavailableError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from None


def _refuse(message: str) -> NoReturn:
    """Stop before serving, for a setting that is wrong rather than a crash."""
    print(message, file=sys.stderr)
    raise SystemExit(2)


def _resolve_port(port: int | None, environ: Mapping[str, str]) -> int:
    if port is None:
        raw = environ.get(PORT_ENV, "").strip()
        if not raw:
            return DEFAULT_HTTP_PORT
        try:
            port = int(raw)
        except ValueError:
            _refuse(f"${PORT_ENV} is not a port number: {raw!r}")
    if not 0 < port < 65536:
        _refuse(f"Port {port} is out of range (1-65535).")
    return port


def _resolve_token(no_auth: bool, environ: Mapping[str, str]) -> str | None:
    """Return the token HTTP mode must require, or None for an open server.

    Fails closed: with no usable token the server does not start unless the
    operator asked for that explicitly, so a forgotten or misnamed variable can
    never turn into an open server.
    """
    try:
        token = normalize_token(environ.get(TOKEN_ENV))
    except ValueError as exc:
        _refuse(f"{TOKEN_ENV} cannot be used: {exc}.")
    if no_auth:
        if token is not None:
            _refuse(
                f"--no-auth was given but {TOKEN_ENV} is set. Unset the variable to serve "
                "without access control, or drop --no-auth to require the token."
            )
        return None
    if token is None:
        _refuse(
            f"HTTP mode needs an access token: set {TOKEN_ENV} to a long random value "
            "(for example the output of `openssl rand -hex 32`). "
            "To serve without access control, pass --no-auth."
        )
    if len(token) < _SHORT_TOKEN:
        _log.warning(
            "%s is only %d characters long; use a long random value.", TOKEN_ENV, len(token)
        )
    return token


def _resolve_allowed_hosts(environ: Mapping[str, str]) -> list[str]:
    hosts = [h.strip() for h in environ.get(ALLOWED_HOSTS_ENV, "").split(",") if h.strip()]
    for host in hosts:
        # A URL here would never equal a Host header, and so would lock everyone out.
        if "/" in host or " " in host:
            _refuse(
                f"{ALLOWED_HOSTS_ENV} takes host names as sent in the Host header "
                f"(`rules.example.com` or `rules.example.com:*`), not {host!r}."
            )
    return hosts


class _NoEventStream:
    """Answer ``GET`` on the MCP endpoint with ``405`` instead of an event stream.

    The SDK answers that ``GET`` with an SSE stream it never closes, even in
    stateless mode. This server has nothing to push down it, and on a host that
    bills while a request is open a client holding the stream would keep an
    instance running for no benefit. The MCP specification (Streamable HTTP,
    "Listening for Messages from the Server") allows this: the server "MUST
    either return `Content-Type: text/event-stream` in response to this HTTP
    GET, or else return HTTP 405 Method Not Allowed, indicating that the server
    does not offer an SSE stream at this endpoint."

    ``POST`` is untouched. ``DELETE`` is left to the SDK, which already answers
    ``405`` because a stateless server has no session to end. Other paths are
    left to the SDK too.
    """

    _PASSED_ON = frozenset({"POST", "DELETE"})
    _BODY = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": None,
            "error": {
                "code": -32600,
                "message": "Method Not Allowed: this server offers no event stream; use POST",
            },
        }
    ).encode("utf-8")

    def __init__(self, app: ASGIApp, path: str) -> None:
        self._app = app
        self._path = path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("path") != self._path
            or scope.get("method") in self._PASSED_ON
        ):
            await self._app(scope, receive, send)
            return
        await send(
            {
                "type": "http.response.start",
                "status": 405,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(self._BODY)).encode("ascii")),
                    (b"allow", b"POST"),
                ],
            }
        )
        # A HEAD response carries the headers of the body it leaves out.
        body = b"" if scope.get("method") == "HEAD" else self._BODY
        await send({"type": "http.response.body", "body": body})


class _NoOAuthDiscovery:
    """Answer OAuth discovery requests with ``404``, token or no token.

    A client that is refused with ``401`` looks under ``/.well-known/`` for how to
    sign in with OAuth. This server has no OAuth, only the shared token, and
    ``404`` is how a server says so. Behind the token check those paths answered
    ``401`` instead, which tells a client to sign in before it may learn how to
    sign in; the deployed server's log showed a hosted client doing exactly that.

    Nothing is disclosed: the answer is the same for every path under the prefix
    and does not depend on the token, the index or the tools.
    """

    _PREFIX = "/.well-known/"
    _BODY = b"Not Found"

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not str(scope.get("path", "")).startswith(self._PREFIX):
            await self._app(scope, receive, send)
            return
        await send(
            {
                "type": "http.response.start",
                "status": 404,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(self._BODY)).encode("ascii")),
                ],
            }
        )
        body = b"" if scope.get("method") == "HEAD" else self._BODY
        await send({"type": "http.response.body", "body": body})


def build_http_app(
    *,
    token: str | None,
    host: str = DEFAULT_HTTP_HOST,
    allowed_hosts: Sequence[str] = (),
    google_oauth: str | None = None,
) -> ASGIApp:
    """Build the ASGI app that serves the tools over streamable HTTP at ``/mcp``.

    The app is stateless and answers each ``POST`` with one JSON body: the tools
    only answer calls, so no session or server-to-client stream is needed, and
    any instance can serve any request. Accordingly it offers no event stream:
    a ``GET`` on the endpoint is answered ``405`` with ``Allow: POST`` (after
    the token check, so without the token it is ``401``). ``DELETE`` is also
    ``405``, from the SDK, because there is no session to end.
    Discovery returns 404 unless Google OAuth is explicitly configured.

    Args:
        token: Shared bearer credential, or None to serve without access control.
        google_oauth: Optional Google sign-in settings from Secret Manager.
        host: The address the app will be bound to. With ``allowed_hosts``
            empty, the SDK checks ``Host`` and ``Origin`` headers only when this
            is a loopback address (it then accepts loopback names only).
        allowed_hosts: ``Host`` header values to accept, as the SDK matches
            them: an exact value, or ``name:*`` for any port. When given, every
            other ``Host`` is rejected with ``421``, and a request carrying an
            ``Origin`` is accepted only from the same hosts.

    Returns:
        The ASGI application. Its lifespan must be run (any ASGI server does),
        because that is what starts the SDK's session manager.

    Raises:
        ValueError: ``token`` is blank or cannot be sent in a header.
    """
    security: TransportSecuritySettings | None = None
    if allowed_hosts:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(allowed_hosts),
            allowed_origins=[f"{scheme}://{h}" for h in allowed_hosts for scheme in _SCHEMES],
        )
    server = mcp
    oauth_app = None
    if google_oauth is not None:
        if token is None:
            raise ValueError("Google OAuth requires the shared token and forbids --no-auth")
        try:
            from pf_helper.google_oauth import SCOPES, google_app
        except ImportError as exc:
            raise ValueError("Install the google-oauth extra for Google sign-in") from exc
        server = _make_server(scopes=SCOPES)
        oauth_app = google_app
    app: ASGIApp = server.streamable_http_app(
        streamable_http_path=HTTP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=security,
        host=host,
    )
    app = _NoEventStream(app, HTTP_PATH)
    if token is not None:
        if oauth_app is not None and google_oauth is not None:
            return BearerTokenMiddleware(app, token, oauth=oauth_app(app, google_oauth))
        # Ahead of everything the SDK does, so nothing behind it (Host checks, body
        # parsing, the session manager) runs for a caller who has not presented
        # the token.
        app = BearerTokenMiddleware(app, token)
    # Outside the token check on purpose: see the class.
    return _NoOAuthDiscovery(app)


def _serve_http(host: str | None, port: int | None, no_auth: bool) -> None:
    environ = os.environ
    token = _resolve_token(no_auth, environ)
    port = _resolve_port(port, environ)
    allowed_hosts = _resolve_allowed_hosts(environ)
    host = host or DEFAULT_HTTP_HOST
    cfg = Config.from_env()
    _require_index(cfg)
    configure(cfg)
    if token is None and host not in _LOOPBACK_HOSTS:
        _log.warning(
            "Serving on %s with no access control (--no-auth): anyone who can reach "
            "this address can use the tools.",
            host,
        )
    google_oauth = environ.get(GOOGLE_ENV)
    try:
        app = build_http_app(
            token=token, host=host, allowed_hosts=allowed_hosts, google_oauth=google_oauth
        )
    except ValueError as exc:
        _refuse(str(exc))

    import uvicorn

    # OAuth callback URLs contain short-lived authorization codes.
    uvicorn.run(app, host=host, port=port, log_level="info", access_log=google_oauth is None)


def main(
    transport: str = "stdio",
    *,
    host: str | None = None,
    port: int | None = None,
    no_auth: bool = False,
) -> None:
    """Run the server until it is stopped.

    Args:
        transport: ``"stdio"`` (the default, for a client that starts the server
            itself) or ``"http"``.
        host: HTTP only. Address to bind; loopback when omitted.
        port: HTTP only. Port to bind; ``$PORT`` when omitted, else 8000.
        no_auth: HTTP only. Serve without requiring the access token.

    Raises:
        SystemExit: The index cannot be served (status 1), or a setting is wrong
            or missing, such as HTTP mode with no access token (status 2).
    """
    if transport == "http":
        _serve_http(host, port, no_auth)
        return
    if transport != "stdio":
        _refuse(f"Unknown transport: {transport!r}")
    if host is not None or port is not None or no_auth:
        _refuse("--host, --port and --no-auth only apply with --transport http.")
    cfg = Config.from_env()
    _require_index(cfg)
    configure(cfg)
    mcp.run()  # stdio transport by default


if __name__ == "__main__":
    main()
