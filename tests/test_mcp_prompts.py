"""The MCP prompts: what a client lists, what they render, and what they refuse."""

import inspect
import re
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from starlette.testclient import TestClient

from pf_helper import mcp_prompts
from pf_helper import server as srv
from pf_helper.models import Category

# Tools of issue #44, which the prompts name before that issue is merged. Once
# they are registered they are also found by `_registered_tools`.
PLANNED_TOOLS = {"dc_by_level", "encounter_budget", "treasure_by_level", "earn_income", "roll"}

ENCOUNTER = {"party_level": "5", "party_size": "4", "threat": "moderate", "theme": "swamp ruins"}
SESSION = {"party_level": "5", "party_size": "4", "description": "a heist in a flooded vault"}
BUILD = {
    "class_name": "fighter",
    "level": "5",
    "concept": "shield wall bodyguard",
    "ancestry": "dwarf",
}
EXAMPLES = {"encounter_prep": ENCOUNTER, "session_prep": SESSION, "build_plan": BUILD}

_CODE = re.compile(r"`([^`]*)`")
_MENTION = re.compile(r"([a-z_]+)(?:\((.*)\))?", re.DOTALL)


async def _render(name: str, arguments: dict[str, str]) -> str:
    result = await srv.mcp.get_prompt(name, arguments)
    assert [m.role for m in result.messages] == ["user"]
    return result.messages[0].content.text


async def _registered_tools() -> dict[str, set[str]]:
    """Each registered tool's name and the arguments its schema accepts."""
    return {t.name: set(t.input_schema["properties"]) for t in await srv.mcp.list_tools()}


async def test_a_client_is_offered_the_three_prompts_with_their_arguments():
    prompts = {p.name: p for p in await srv.mcp.list_prompts()}
    assert set(prompts) == set(EXAMPLES)
    listed = {
        name: [(a.name, bool(a.required)) for a in p.arguments] for name, p in prompts.items()
    }
    assert listed == {
        "encounter_prep": [
            ("party_level", True),
            ("party_size", False),
            ("threat", False),
            ("theme", False),
        ],
        "session_prep": [("party_level", True), ("description", True), ("party_size", False)],
        "build_plan": [
            ("class_name", True),
            ("level", True),
            ("concept", True),
            ("ancestry", False),
        ],
    }
    for p in prompts.values():
        # A picker shows these; an argument with no description is a blank box.
        assert p.title and p.description
        assert all(a.description for a in p.arguments)


@pytest.mark.parametrize("name", sorted(EXAMPLES))
async def test_a_rendered_prompt_carries_the_arguments_it_was_given(name):
    text = await _render(name, EXAMPLES[name])
    for value in EXAMPLES[name].values():
        assert value in text


@pytest.mark.parametrize("name", sorted(EXAMPLES))
async def test_a_prompt_names_only_tools_and_arguments_that_exist(name):
    # The prompts are instructions to call tools. A tool that was renamed, or an
    # argument one never had, would send the model after something that is not
    # there. Everything in backticks is a tool or a call of one.
    tools = await _registered_tools()
    text = await _render(name, EXAMPLES[name])
    mentions = _CODE.findall(text)
    assert mentions
    for mention in mentions:
        match = _MENTION.fullmatch(mention)
        assert match, f"`{mention}` is neither a tool name nor a call of one"
        tool, call = match.groups()
        assert tool in tools or tool in PLANNED_TOOLS, f"`{mention}` names an unknown tool"
        if call is None:
            continue
        # A planned tool's arguments are not known here, so none may be spelt out.
        assert tool in tools, f"`{mention}` spells out arguments of a tool not yet registered"
        keywords = set(re.findall(r"(\w+)=", call))
        assert keywords <= tools[tool], f"`{mention}` passes arguments {tool} does not take"
        for category in re.findall(r'category="([^"]*)"', call):
            assert category in set(Category), f"`{mention}` names an unknown category"


@pytest.mark.parametrize("name", sorted(EXAMPLES))
async def test_every_prompt_demands_tool_results_and_citations(name):
    text = await _render(name, EXAMPLES[name])
    assert "never from memory" in text
    assert "by name" in text
    assert "`get_entry`" in text


async def test_encounter_prep_searches_the_level_band_around_the_party():
    text = await _render("encounter_prep", ENCOUNTER)
    assert "min_level=1, max_level=9" in text
    assert "`encounter_budget`" in text
    assert 'category="hazard"' in text


async def test_encounter_prep_defaults_to_a_moderate_encounter_for_four():
    text = await _render("encounter_prep", {"party_level": "3"})
    assert "moderate" in text
    assert "4 characters" in text
    assert "Theme" not in text


def test_the_level_band_does_not_go_below_the_lowest_creature_level():
    assert "min_level=-1, max_level=5" in mcp_prompts.encounter_prep("1")


async def test_session_prep_covers_treasure_dcs_and_conditions():
    text = await _render("session_prep", SESSION)
    for tool in ("encounter_budget", "treasure_by_level", "dc_by_level"):
        assert f"`{tool}`" in text
    assert 'category="condition"' in text


async def test_build_plan_enumerates_the_legal_options_with_list_entries():
    text = await _render("build_plan", BUILD)
    assert '`list_entries(category="feat", traits=["fighter"], max_level=5)`' in text
    assert '`list_entries(category="feat", traits=["dwarf"], max_level=5)`' in text
    assert '`list_entries(category="spell"' in text
    assert "prerequisites" in text
    assert '`get_entry(name="Classes: Fighter", category="rules")`' in text


def test_build_plan_without_an_ancestry_asks_for_one_to_be_proposed():
    text = mcp_prompts.build_plan("Wizard", "2", "blaster")
    assert '`list_entries(category="ancestry")`' in text


def test_a_trait_is_written_as_the_index_stores_it():
    text = mcp_prompts.build_plan(" Fighter ", "2", "tracker", "Awakened Animal")
    assert 'traits=["fighter"]' in text
    assert 'traits=["awakened-animal"]' in text


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("encounter_prep", {"party_level": "0"}, "party_level"),
        ("encounter_prep", {"party_level": "21"}, "1 to 20"),
        ("encounter_prep", {"party_level": "five"}, "'five'"),
        ("encounter_prep", {"party_level": "5.5"}, "whole number"),
        ("encounter_prep", {"party_level": "5", "party_size": "0"}, "party_size"),
        ("encounter_prep", {"party_level": "5", "threat": "deadly"}, "severe"),
        ("encounter_prep", {"party_level": "5", "theme": "x" * 2000}, "theme"),
        ("session_prep", {"party_level": "5", "description": "   "}, "description"),
        ("session_prep", {"party_level": "-3", "description": "a heist"}, "party_level"),
        ("build_plan", {"class_name": "", "level": "5", "concept": "tank"}, "class_name"),
        ("build_plan", {"class_name": "fighter", "level": "30", "concept": "tank"}, "level"),
        ("build_plan", {"class_name": "fighter", "level": "5", "concept": ""}, "concept"),
        (
            "build_plan",
            {"class_name": 'x"], source="y', "level": "5", "concept": "tank"},
            "class_name",
        ),
    ],
)
async def test_a_bad_argument_is_refused_with_a_message_that_says_what_is_wrong(
    name, arguments, message
):
    with pytest.raises(MCPError) as ei:
        await srv.mcp.get_prompt(name, arguments)
    # The SDK replaces any other exception's text with "Error rendering prompt".
    assert ei.value.code == INVALID_PARAMS
    assert message in ei.value.message


def test_threat_is_matched_without_regard_to_case():
    assert "severe-threat" in mcp_prompts.encounter_prep("5", threat=" Severe ")


def test_the_builders_take_the_same_arguments_as_the_registered_prompts():
    # The registrations are thin wrappers; a drifted signature would only show
    # as a TypeError when a user picked the prompt.
    for name in EXAMPLES:
        builder = inspect.signature(getattr(mcp_prompts, name))
        registered = inspect.signature(getattr(srv, name))
        assert list(builder.parameters) == list(registered.parameters)


def test_prompts_are_listed_rendered_and_refused_over_http():
    # What a remote client sees. In particular a refused argument has to reach
    # it as an error with the reason, not as a failure with no text.
    app = srv.build_http_app(token=None)
    headers = {"Accept": "application/json, text/event-stream"}

    def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        response = client.post("/mcp", json=body)
        assert response.status_code == 200
        return response.json()

    with TestClient(app, base_url="http://127.0.0.1:8000", headers=headers) as client:
        initialized = rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        )
        assert "prompts" in initialized["result"]["capabilities"]

        listed = rpc("prompts/list", {})["result"]["prompts"]
        assert {p["name"] for p in listed} == set(EXAMPLES)

        rendered = rpc("prompts/get", {"name": "encounter_prep", "arguments": ENCOUNTER})
        (message,) = rendered["result"]["messages"]
        assert message["role"] == "user"
        assert "swamp ruins" in message["content"]["text"]

        refused = rpc("prompts/get", {"name": "encounter_prep", "arguments": {"party_level": "99"}})
        assert refused["error"]["code"] == INVALID_PARAMS
        assert "party_level" in refused["error"]["message"]
