"""The GM reference tools as the MCP server exposes them.

The numbers are pinned in the `test_gm_*` files; here it is the wrapping: the
arguments, the errors, and that none of it needs a rules index.
"""

import pytest
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult

from pf_helper import server as srv
from pf_helper.config import Config

GM_TOOLS = ("dc_by_level", "encounter_budget", "treasure_by_level", "earn_income", "roll")


@pytest.fixture(autouse=True)
def _no_index(tmp_path):
    # An empty data directory: any tool that reached for the index would fail.
    srv.configure(Config(data_dir=tmp_path))


def test_dc_by_level():
    assert srv.dc_by_level(level=1).dc == 15
    assert srv.dc_by_level(level=20, adjustment="rare").dc == 45
    assert srv.dc_by_level(spell_rank=3).dc == 20
    assert srv.dc_by_level(proficiency="master").dc == 30


def test_dc_by_level_wants_exactly_one_subject():
    with pytest.raises(ToolError, match="exactly one"):
        srv.dc_by_level()
    with pytest.raises(ToolError, match="exactly one"):
        srv.dc_by_level(level=3, spell_rank=2)
    with pytest.raises(ToolError, match="exactly one"):
        srv.dc_by_level(level=3, proficiency="expert")


def test_a_simple_dc_takes_no_adjustment():
    with pytest.raises(ToolError, match="adjustment"):
        srv.dc_by_level(proficiency="expert", adjustment="hard")


def test_a_clients_blank_placeholders_count_as_not_given():
    assert srv.dc_by_level(level=5, proficiency=" ", adjustment="").dc == 20
    assert srv.roll("1d4", fortune="").fortune is None


def test_encounter_budget_alone():
    report = srv.encounter_budget(party_size=5)
    assert {b.threat.value: b.xp for b in report.budget.budgets}["moderate"] == 100
    assert report.evaluation is None


def test_encounter_budget_with_an_encounter():
    report = srv.encounter_budget(
        party_size=4, party_level=5, creature_levels=[7, 1, 1, 1, 1], complex_hazard_levels=[5]
    )
    assert report.evaluation.total_xp == 160
    assert report.evaluation.threat.value == "extreme"
    assert report.budget == report.evaluation.budget


async def test_encounter_tool_describes_total_xp_as_budget_cost_only() -> None:
    result = await srv.mcp.call_tool(
        "encounter_budget", {"party_size": 5, "party_level": 3, "creature_levels": [1] * 5}
    )
    assert isinstance(result, CallToolResult)
    assert result.structured_content is not None
    evaluation = result.structured_content["evaluation"]
    assert evaluation["total_xp"] == 100
    assert evaluation["threat"] == "moderate"

    tool = next(t for t in await srv.mcp.list_tools() if t.name == "encounter_budget")
    assert tool.output_schema is not None
    fields = tool.output_schema["$defs"]["EncounterEvaluation"]["properties"]
    for description in (tool.description, fields["total_xp"]["description"]):
        assert description is not None
        assert "budget cost" in description.lower()
        assert "earns" not in description.lower()


def test_an_impossible_party_level_is_refused_even_with_no_encounter():
    with pytest.raises(ToolError, match="party_level"):
        srv.encounter_budget(party_level=30)
    assert srv.encounter_budget(party_level=20).evaluation is None


def test_encounter_levels_need_the_party_level():
    with pytest.raises(ToolError, match="party_level"):
        srv.encounter_budget(creature_levels=[3])


def test_treasure_and_income():
    assert srv.treasure_by_level(level=3).currency_gp == 120
    assert srv.treasure_by_level(level=3, party_size=5).party_currency_gp == 150
    assert srv.earn_income(task_level=6).success.trained.text == "1 gp, 5 sp"


def test_roll():
    result = srv.roll("3d6+2")
    assert 5 <= result.total <= 20
    assert len(result.dice[0].rolls) == 3
    twice = srv.roll("1d20+4", fortune="fortune")
    assert len(twice.dice[0].rolls) == 2 and twice.total == max(twice.dice[0].rolls) + 4


@pytest.mark.parametrize(
    ("name", "arguments", "match"),
    [
        ("dc_by_level", {"level": 26}, "0 to 25"),
        ("dc_by_level", {"level": 3, "adjustment": "tricky"}, "very hard"),
        ("encounter_budget", {"party_size": 0}, "party_size"),
        ("encounter_budget", {"party_level": 30, "creature_levels": [1]}, "party_level"),
        ("treasure_by_level", {"level": 21}, "1 to 20"),
        ("earn_income", {"task_level": 21}, "0 to 20"),
        ("roll", {"expression": "1000d6"}, "dice"),
        ("roll", {"expression": "two dice"}, "Cannot read"),
        ("roll", {"expression": "2d6", "fortune": "fortune"}, "exactly one d20"),
    ],
)
async def test_bad_input_is_a_tool_error_the_model_can_read(name, arguments, match):
    with pytest.raises(ToolError, match=match) as ei:
        await srv.mcp.call_tool(name, arguments)
    # An UnexpectedToolError would mean the SDK saw a crash and withheld the text.
    assert not isinstance(ei.value, UnexpectedToolError)


async def test_the_tools_answer_over_the_sdk_with_no_index():
    dc = await srv.mcp.call_tool("dc_by_level", {"level": 1})
    assert dc.is_error is False
    assert dc.structured_content["dc"] == 15
    assert dc.structured_content["citations"][0]["rule"] == "Level-Based DCs"
    budget = await srv.mcp.call_tool("encounter_budget", {})
    assert [b["xp"] for b in budget.structured_content["budget"]["budgets"]] == [
        40,
        60,
        80,
        120,
        160,
    ]
    treasure = await srv.mcp.call_tool("treasure_by_level", {"level": 1})
    assert treasure.structured_content["total_value_gp"] == 175
    income = await srv.mcp.call_tool("earn_income", {"task_level": 1})
    assert income.structured_content["failure"]["text"] == "2 cp"
    rolled = await srv.mcp.call_tool("roll", {"expression": "2d6"})
    assert 2 <= rolled.structured_content["total"] <= 12


async def test_the_tools_are_listed_and_tell_the_model_to_cite():
    tools = {t.name: t for t in await srv.mcp.list_tools()}
    assert set(GM_TOOLS) <= set(tools)
    for name in GM_TOOLS:
        assert "`citations`" in tools[name].description, name
    assert tools["roll"].input_schema["required"] == ["expression"]
    assert tools["dc_by_level"].input_schema.get("required", []) == []


def test_server_instructions_point_at_the_reference_tools():
    instructions = srv.mcp.instructions
    for name in ("dc_by_level", "encounter_budget", "treasure_by_level", "earn_income"):
        assert f"`{name}`" in instructions
