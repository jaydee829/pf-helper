"""/roll, /dc, /condition and /encounter, driven with a stand-in for the interaction.

No test here talks to Discord, and none needs an LLM: the commands are local.
"""

import random
import sqlite3
import threading

import discord
import pytest
from discord import app_commands

import pf_helper.bot.main as botmain
from pf_helper.attribution import NOTICE_URL
from pf_helper.bot.config import BotConfig
from pf_helper.bot.main import (
    BotResources,
    build_bot,
    run_condition,
    run_dc,
    run_encounter,
    run_roll,
)
from pf_helper.models import EntryDetail, EntryRef, SearchHit
from tests.test_bot_main import (
    FakeInteraction,
    FakeNames,
    RecordingRetriever,
    _answer_cfg,
    _resources,
    _typing,
)

NO_INDEX = BotResources(retriever=None)


class Dice(random.Random):
    """Rolls the numbers it was given, in order."""

    def __init__(self, *rolls: int):
        super().__init__()
        self._rolls = list(rolls)

    def randint(self, a: int, b: int) -> int:
        return self._rolls.pop(0)


def _private_text(interaction: FakeInteraction) -> str:
    kind, args, kwargs = interaction.last
    assert kwargs["ephemeral"] is True and "embed" not in kwargs
    return args[0]


def _public_embed(interaction: FakeInteraction) -> discord.Embed:
    (sent,) = interaction.sent
    assert not sent[2].get("ephemeral")
    return sent[2]["embed"]


# --- /roll ---


async def test_roll_replies_publicly_with_the_dice_and_the_total():
    interaction = FakeInteraction()
    await run_roll(interaction, "2d6+3", rng=Dice(4, 5))
    embed = _public_embed(interaction)
    assert interaction.sent[0][0] == "response" and not interaction.deferred
    assert embed.title == "2d6 + 3 = 12" and "4, 5" in embed.description


async def test_roll_with_fortune_rolls_the_d20_twice():
    interaction = FakeInteraction()
    await run_roll(interaction, "d20+7", "fortune", rng=Dice(4, 17))
    embed = _public_embed(interaction)
    assert embed.title == "1d20 + 7 = 24" and "Fortune trait" in embed.description


@pytest.mark.parametrize(
    ("expression", "fortune", "said"),
    [
        ("2d6+banana", None, "Cannot read"),
        ("1000d6", None, "1 to 100 dice"),
        ("2d6", "misfortune", "exactly one d20"),
    ],
)
async def test_a_roll_that_cannot_be_made_is_explained_privately(expression, fortune, said):
    interaction = FakeInteraction()
    await run_roll(interaction, expression, fortune)
    assert said in _private_text(interaction) and len(interaction.sent) == 1


# --- /dc ---


async def test_dc_by_level_shows_the_base_dc_and_every_adjustment():
    interaction = FakeInteraction()
    await run_dc(interaction, level=5)
    embed = _public_embed(interaction)
    assert embed.title == "DC 20" and "Level 5: **DC 20**" in embed.description
    assert "incredibly easy 10" in embed.description and "unique 30" in embed.description
    # Neither says anything the base DC does not.
    assert "normal" not in embed.description and " common " not in embed.description
    assert "Level-Based DCs" in embed.description and "(GM Core)" in embed.description
    assert NOTICE_URL in embed.description


async def test_dc_with_an_adjustment_shows_that_dc_alone():
    interaction = FakeInteraction()
    await run_dc(interaction, level=5, adjustment="rare")
    embed = _public_embed(interaction)
    assert embed.title == "DC 25"
    assert "Level 5, rare (very hard, +5): **DC 25** (base DC 20)" in embed.description
    assert "By rarity" not in embed.description and "Adjusting Difficulty" in embed.description


async def test_dc_by_spell_rank_and_by_proficiency():
    by_rank, simple = FakeInteraction(), FakeInteraction()
    await run_dc(by_rank, spell_rank=3, adjustment="hard")
    await run_dc(simple, proficiency="master")
    assert "Spell rank 3, hard (+2): **DC 22**" in _public_embed(by_rank).description
    description = _public_embed(simple).description
    assert "Simple DC, master: **DC 30**" in description and "Simple DCs" in description
    # A simple DC takes no adjustment, so none is listed.
    assert "Adjusted" not in description


@pytest.mark.parametrize(
    ("options", "said"),
    [
        ({}, "exactly one of `level`, `spell_rank` or `proficiency`"),
        ({"level": 3, "spell_rank": 2}, "exactly one of"),
        ({"proficiency": "expert", "adjustment": "hard"}, "takes no `adjustment`"),
        ({"level": 26}, "`level` must be from 0 to 25"),
        ({"spell_rank": 0}, "`rank` must be from 1 to 10"),
        ({"proficiency": "godlike"}, "Unknown proficiency rank"),
        ({"level": 3, "adjustment": "spicy"}, "Unknown adjustment"),
    ],
)
async def test_a_dc_that_cannot_be_given_is_explained_privately(options, said):
    interaction = FakeInteraction()
    await run_dc(interaction, **options)
    assert said in _private_text(interaction) and len(interaction.sent) == 1


# --- /condition ---

BLINDED = EntryDetail(
    id="condition:blinded", name="Blinded", category="condition", text="You can't see."
)


async def test_condition_is_a_lookup_held_to_conditions():
    retriever = RecordingRetriever(details={"Blinded": BLINDED})
    interaction = FakeInteraction()
    await run_condition(interaction, _resources(retriever), "Blinded")
    assert retriever.calls == [("get", "Blinded", "condition")]
    assert interaction.deferred and interaction.sent[0][2]["embed"].title == "Blinded"
    assert threading.get_ident() not in retriever.threads


async def test_condition_miss_suggests_privately_among_conditions():
    retriever = RecordingRetriever(details={})
    interaction = FakeInteraction()
    await run_condition(interaction, _resources(retriever), "blindd")
    assert ("search", "blindd", "condition") in retriever.calls
    assert interaction.deleted_original and interaction.last[2]["ephemeral"] is True


async def test_condition_of_a_picked_suggestion_fetches_that_entry():
    retriever = RecordingRetriever(details={"Blinded": BLINDED})
    interaction = FakeInteraction()
    await run_condition(interaction, _resources(retriever), "condition:blinded")
    assert retriever.calls == [("get_by_id", "condition:blinded")]


async def test_condition_without_an_index_is_reported_privately():
    interaction = FakeInteraction()
    await run_condition(interaction, NO_INDEX, "Blinded")
    assert "not available" in _private_text(interaction)


async def test_condition_names_are_suggested_from_conditions_alone(tmp_path):
    names = FakeNames()
    resources = BotResources(retriever=RecordingRetriever(), names=names)
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), resources)
    complete = bot.tree.get_command("condition")._params["name"].autocomplete
    assert [c.value for c in await complete(_typing(), "bl")] == ["s:heal"]
    # With nothing typed there is still the category to go on.
    assert await complete(_typing(), "") != []
    assert names.calls == [("bl", "condition"), ("", "condition")]


# --- /encounter ---

GOBLIN = EntryDetail(
    id="creature:goblin-warrior", name="Goblin Warrior", category="creature", level=-1, text="t"
)
OGRE = EntryDetail(
    id="creature:ogre-warrior", name="Ogre Warrior", category="creature", level=3, text="t"
)
SLIDE = EntryDetail(id="hazard:rockslide", name="Rockslide", category="hazard", level=2, text="t")
GUARD = EntryDetail(
    id="creature:guard-1",
    name="Aspis Guard",
    category="creature",
    level=2,
    text="t",
    other_matches=[
        EntryRef(id="creature:guard-2", name="Aspis Guard", category="creature", level=5)
    ],
    other_match_count=1,
)


class CreatureIndex:
    """Stands in for the retriever: exact names within a category, case ignored."""

    def __init__(self, *details: EntryDetail, exc: Exception | None = None):
        self._details = {(d.name.lower(), d.category): d for d in details}
        self._exc = exc
        self.threads: list[int] = []
        self.gets: list[tuple[str, str | None]] = []

    def get(self, name, category):
        self.threads.append(threading.get_ident())
        self.gets.append((name, category))
        if self._exc is not None:
            raise self._exc
        return self._details.get((name.lower(), category))

    def search(self, query, category, limit):
        self.threads.append(threading.get_ident())
        return [
            SearchHit(id=d.id, name=d.name, category=d.category, excerpt="e")
            for d in self._details.values()
            if d.category == category
        ]

    def close(self):
        pass


def _with(index) -> BotResources:
    return BotResources(retriever=index)


async def test_encounter_of_levels_alone_needs_no_index_and_no_deferral():
    interaction = FakeInteraction()
    await run_encounter(interaction, NO_INDEX, 3, "1, 1, 5")
    embed = _public_embed(interaction)
    assert interaction.sent[0][0] == "response" and not interaction.deferred
    assert embed.title == "Severe threat: 120 XP"
    assert "Party: 4 characters of level 3" in embed.description
    assert "- 2 × Creature 1 (party level -2): 20 XP each, 40 XP" in embed.description
    assert "**severe 120**" in embed.description
    assert "XP Budget" in embed.description and "(GM Core)" in embed.description


async def test_encounter_counts_hazards_of_both_kinds_and_scales_with_the_party():
    interaction = FakeInteraction()
    await run_encounter(
        interaction, NO_INDEX, 3, "2x 3", party_size=5, hazards="3", complex_hazards="3 x2"
    )
    description = _public_embed(interaction).description
    assert description is not None
    assert "Party: 5 characters of level 3" in description
    assert "- 2 × Creature 3 (party level +0): 40 XP each, 80 XP" in description
    assert "- Simple hazard 3 (party level +0): 8 XP" in description
    assert "- 2 × Complex hazard 3 (party level +0): 40 XP each, 80 XP" in description
    assert "**Budget cost: 168 XP**" in description and "**severe 150**" in description


async def test_encounter_of_hazards_alone_is_an_encounter():
    interaction = FakeInteraction()
    await run_encounter(interaction, NO_INDEX, 1, hazards="1", complex_hazards="1")
    assert _public_embed(interaction).title == "Trivial threat: 48 XP"


async def test_encounter_with_nothing_in_it_shows_the_budgets():
    interaction = FakeInteraction()
    await run_encounter(interaction, NO_INDEX, 3, party_size=6)
    embed = _public_embed(interaction)
    assert embed.title == "Encounter budgets for 6 characters"
    assert "moderate 120" in embed.description


async def test_encounter_resolves_names_in_the_index_off_the_event_loop():
    index = CreatureIndex(GOBLIN, OGRE, SLIDE)
    interaction = FakeInteraction()
    await run_encounter(
        interaction, _with(index), 1, "2x goblin warrior, ogre warrior, 1", hazards="rockslide"
    )
    embed = _public_embed(interaction)
    # Deferred before the index is read, so the reply is a follow-up.
    assert interaction.deferred and interaction.sent[0][0] == "followup"
    assert index.threads and threading.get_ident() not in index.threads
    assert ("rockslide", "hazard") in index.gets and ("ogre warrior", "creature") in index.gets
    description = embed.description
    assert "- 2 × Goblin Warrior (creature -1, party level -2): 20 XP each, 40 XP" in description
    assert "- Ogre Warrior (creature 3, party level +2): 80 XP" in description
    assert "- Creature 1 (party level +0): 40 XP" in description
    assert "- Rockslide (simple hazard 2, party level +1): 12 XP" in description
    assert embed.title == "Extreme threat: 172 XP"


async def test_encounter_refuses_a_name_it_cannot_pin_down_privately_and_does_not_guess():
    index = CreatureIndex(GOBLIN, GUARD)
    interaction = FakeInteraction()
    await run_encounter(interaction, _with(index), 1, "goblin warior, aspis guard, 1")
    text = _private_text(interaction)
    # The public placeholder of the deferral is gone; only the asker sees the refusal.
    assert interaction.deleted_original and interaction.last[0] == "followup"
    assert len(interaction.sent) == 1
    assert "`goblin warior` in `creatures`" in text and "Did you mean `Goblin Warrior`?" in text
    assert "`aspis guard` in `creatures` is the name of 2 creatures" in text
    assert "`2` or `5`" in text


async def test_encounter_by_name_without_an_index_says_to_give_levels():
    interaction = FakeInteraction()
    await run_encounter(interaction, NO_INDEX, 1, "goblin warrior")
    text = _private_text(interaction)
    assert not interaction.deferred and "index" in text and "level" in text


@pytest.mark.parametrize(
    ("options", "said"),
    [
        ({"party_level": 0, "creatures": "1"}, "`party_level` must be from 1 to 20"),
        ({"party_level": 1, "creatures": "1", "party_size": 0}, "`party_size` must be from 1"),
        ({"party_level": 1, "creatures": "30"}, "`level` must be from -1 to 25"),
        ({"party_level": 1, "creatures": "0x 1"}, "the count must be from 1 to 100"),
        ({"party_level": 1, "creatures": "60x 1", "hazards": "60x 1"}, "at most 100"),
        # No encounter, but a level no party can have is still a mistake.
        ({"party_level": 21}, "`party_level` must be from 1 to 20"),
    ],
)
async def test_an_encounter_that_cannot_be_priced_is_explained_privately(options, said):
    interaction = FakeInteraction()
    await run_encounter(interaction, NO_INDEX, **options)
    assert said in _private_text(interaction) and len(interaction.sent) == 1


async def test_every_bad_list_is_reported_in_one_reply():
    interaction = FakeInteraction()
    await run_encounter(interaction, NO_INDEX, 1, "0x 1", hazards="0x 2", complex_hazards="999x 1")
    text = _private_text(interaction)
    assert "`creatures`" in text and "`hazards`" in text and "`complex_hazards`" in text


async def test_a_long_refusal_still_fits_one_message():
    index = CreatureIndex()
    interaction = FakeInteraction()
    names = ", ".join(f"nobody number {i} of a long and unlikely name" for i in range(60))
    await run_encounter(interaction, _with(index), 1, names)
    assert len(_private_text(interaction)) <= 2000


async def test_a_broken_index_under_an_encounter_removes_the_placeholder_and_raises():
    index = CreatureIndex(exc=sqlite3.DatabaseError("file is not a database"))
    interaction = FakeInteraction()
    with pytest.raises(sqlite3.DatabaseError):
        await run_encounter(interaction, _with(index), 1, "goblin warrior")
    assert interaction.deferred and interaction.deleted_original and interaction.sent == []


# --- names offered for a list ---


class ListNames:
    def __init__(self, exc=None):
        self.calls = []
        self.threads = []
        self._exc = exc

    def listed_choices(self, current, category):
        self.calls.append((current, category))
        self.threads.append(threading.get_ident())
        if self._exc is not None:
            raise self._exc
        return [app_commands.Choice(name=current + "!", value=current + "!")]


async def test_listed_names_are_read_off_the_event_loop_and_never_raise(caplog):
    names = ListNames()
    resources = BotResources(retriever=None, names=names)
    choices = await botmain.complete_listed_name(_typing(), resources, "3, gob", "creature")
    assert [c.value for c in choices] == ["3, gob!"]
    assert names.calls == [("3, gob", "creature")]
    assert threading.get_ident() not in names.threads
    assert await botmain.complete_listed_name(_typing(), NO_INDEX, "gob", "creature") == []
    broken = BotResources(retriever=None, names=ListNames(exc=sqlite3.OperationalError("disk")))
    with caplog.at_level("WARNING", logger=botmain.__name__):
        for _ in range(3):
            assert await botmain.complete_listed_name(_typing(), broken, "gob", "hazard") == []
    assert caplog.text.count("name autocomplete failed") == 1


async def test_encounter_lists_are_each_completed_within_their_own_category(tmp_path):
    names = ListNames()
    resources = BotResources(retriever=None, names=names)
    bot = build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), resources)
    params = bot.tree.get_command("encounter")._params
    for option in ("creatures", "hazards", "complex_hazards"):
        await params[option].autocomplete(_typing(), "x")
    assert names.calls == [("x", "creature"), ("x", "hazard"), ("x", "hazard")]


# --- what is registered with Discord ---


def _options(bot, name):
    return {p.name: p for p in bot.tree.get_command(name).parameters}


def _sent(bot, name):
    return {o["name"]: o for o in bot.tree.get_command(name).to_dict(bot.tree).get("options", [])}


@pytest.fixture
def bot(tmp_path):
    return build_bot(BotConfig(token="t"), _answer_cfg(tmp_path), NO_INDEX)


def test_the_gm_commands_fit_what_discord_accepts(bot):
    for name in ("roll", "dc", "condition", "encounter"):
        command = bot.tree.get_command(name)
        assert 0 < len(command.description) <= 100
        # None of them costs anything, so none is under /ask's limit.
        assert command.checks == []
        for option in command.parameters:
            assert 0 < len(option.description) <= 100, (name, option.name)
            assert len(option.choices) <= 25
            for choice in option.choices:
                assert len(choice.name) <= 100 and len(choice.value) <= 100


def test_roll_declares_its_options(bot):
    roll = _options(bot, "roll")
    assert list(roll) == ["expression", "fortune"]
    assert roll["expression"].required and not roll["fortune"].required
    assert roll["expression"].max_value == 200
    assert [c.value for c in roll["fortune"].choices] == ["fortune", "misfortune"]


def test_dc_declares_its_options_with_fixed_choices(bot):
    dc = _options(bot, "dc")
    assert list(dc) == ["level", "spell_rank", "proficiency", "adjustment"]
    assert not any(option.required for option in dc.values())
    assert (dc["level"].min_value, dc["level"].max_value) == (0, 25)
    assert (dc["spell_rank"].min_value, dc["spell_rank"].max_value) == (1, 10)
    assert [c.value for c in dc["proficiency"].choices] == [
        "untrained",
        "trained",
        "expert",
        "master",
        "legendary",
    ]
    assert [(c.name, c.value) for c in dc["adjustment"].choices] == [
        ("incredibly easy (-10)", "incredibly easy"),
        ("very easy (-5)", "very easy"),
        ("easy (-2)", "easy"),
        ("normal (+0)", "normal"),
        ("hard (+2)", "hard"),
        ("very hard (+5)", "very hard"),
        ("incredibly hard (+10)", "incredibly hard"),
        ("common (normal, +0)", "common"),
        ("uncommon (hard, +2)", "uncommon"),
        ("rare (very hard, +5)", "rare"),
        ("unique (incredibly hard, +10)", "unique"),
    ]
    sent = _sent(bot, "dc")
    assert len(sent["adjustment"]["choices"]) == 11


def test_encounter_declares_its_options(bot):
    encounter = _options(bot, "encounter")
    assert list(encounter) == [
        "party_level",
        "creatures",
        "party_size",
        "hazards",
        "complex_hazards",
    ]
    assert [name for name, option in encounter.items() if option.required] == ["party_level"]
    assert (encounter["party_level"].min_value, encounter["party_level"].max_value) == (1, 20)
    assert (encounter["party_size"].min_value, encounter["party_size"].max_value) == (1, 20)
    assert encounter["party_size"].default == 4
    for name in ("creatures", "hazards", "complex_hazards"):
        assert encounter[name].type is discord.AppCommandOptionType.string
        assert encounter[name].autocomplete


async def test_the_commands_hand_their_options_on(bot, monkeypatch):
    def choice(value):
        return app_commands.Choice(name=value, value=value)

    rolled = FakeInteraction()
    await bot.tree.get_command("roll").callback(rolled, "d20+1", choice("fortune"))
    assert "fortune" in _public_embed(rolled).description

    asked = FakeInteraction()
    await bot.tree.get_command("dc").callback(asked, 5, None, None, choice("rare"))
    assert _public_embed(asked).title == "DC 25"
    simple = FakeInteraction()
    await bot.tree.get_command("dc").callback(simple, None, None, choice("expert"))
    assert _public_embed(simple).title == "DC 20"

    priced = FakeInteraction()
    await bot.tree.get_command("encounter").callback(priced, 3, "1, 1", 5, "3", "3")
    description = _public_embed(priced).description
    assert "Party: 5 characters of level 3" in description
    assert "Simple hazard 3" in description and "Complex hazard 3" in description

    missing = FakeInteraction()
    await bot.tree.get_command("condition").callback(missing, "Blinded")
    assert "not available" in _private_text(missing)
