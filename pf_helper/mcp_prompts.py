"""Text of the MCP prompts: planning workflows a user picks in their client.

Each builder turns the arguments a client collected into one instruction for
the model: which of the server's tools to call, in what order, to prepare an
encounter, prepare a session or plan a character. The prompts hold no rules
content. They tell the model to take every number from a tool result.

In the text, backticks are kept for tool names and tool calls, so that a test
can check each one against the tools the server has. Besides the retrieval
tools the prompts name the calculators of issue #44 (`dc_by_level`,
`encounter_budget`, `treasure_by_level`) by name only, without arguments.

The builders are plain functions so they can be tested without a server;
`pf_helper.server` registers them. (`pf_helper.answer.prompts` is unrelated:
it holds the system prompt of the bot's `/ask`.)
"""

from __future__ import annotations

import re

THREATS = ("trivial", "low", "moderate", "severe", "extreme")
MIN_LEVEL = 1
MAX_LEVEL = 20
MAX_PARTY_SIZE = 12
DEFAULT_PARTY_SIZE = "4"
DEFAULT_THREAT = "moderate"
# A prompt is a short brief, not a document: long text is more likely a paste
# into the wrong box than a theme.
MAX_TEXT = 500
MAX_NAME = 40
# How far from the party's level the listings look for creatures and hazards.
# It only bounds the listing; what a creature of each level costs comes from
# `encounter_budget`.
_LEVEL_SPREAD = 4
# No creature or hazard is of a lower level than this.
_LOWEST_CREATURE_LEVEL = -1
# A name is written into a tool call inside quotes, so it may not hold a quote
# or a bracket that would end the call early.
_NAME = re.compile(r"[^\W\d_]+(?:[ '’-][^\W\d_]+)*")

_GROUND_RULES = """\
Ground rules:
- Take every number and every rules fact from a result of this server's tools, never from memory. \
If no tool gives it, say that you could not find it.
- Cite each entry you use by name, with the Archives of Nethys link its result carries.
- If a tool named here is not available, say so, and look the rule up with `search` \
instead of recalling it."""


class PromptArgumentError(ValueError):
    """A prompt argument cannot be used; the message says which one and why."""


def _whole_number(value: str, name: str, low: int, high: int) -> int:
    """Read a prompt argument, which a client sends as text, as a number in a range."""
    text = str(value).strip()
    try:
        number = int(text)
    except ValueError:
        raise PromptArgumentError(
            f"`{name}` must be a whole number from {low} to {high}, not {text!r}."
        ) from None
    if not low <= number <= high:
        raise PromptArgumentError(f"`{name}` must be from {low} to {high}, not {number}.")
    return number


def _text(value: str, name: str, *, required: bool) -> str:
    """Free text from the user, on one line; empty when it was left out."""
    text = " ".join(str(value).split())
    if required and not text:
        raise PromptArgumentError(f"`{name}` is required: say in a few words what you want.")
    if len(text) > MAX_TEXT:
        raise PromptArgumentError(
            f"`{name}` is {len(text)} characters long; keep it to {MAX_TEXT} or fewer."
        )
    return text


def _name(value: str, name: str, *, required: bool) -> str:
    """The name of a class or an ancestry; empty when it was left out."""
    text = " ".join(str(value).split())
    if not text:
        if required:
            raise PromptArgumentError(f"`{name}` is required, e.g. fighter.")
        return ""
    if len(text) > MAX_NAME or not _NAME.fullmatch(text):
        raise PromptArgumentError(
            f"`{name}` must be one name in letters (e.g. fighter), not {text[:MAX_NAME]!r}."
        )
    return text


def _trait(name: str) -> str:
    """A class or ancestry name as the index writes the trait: awakened-animal."""
    return name.lower().replace(" ", "-")


def _threat(value: str) -> str:
    threat = str(value).strip().lower() or DEFAULT_THREAT
    if threat not in THREATS:
        raise PromptArgumentError(f"`threat` must be one of {', '.join(THREATS)}, not {threat!r}.")
    return threat


def _party(party_level: str, party_size: str) -> tuple[int, int]:
    level = _whole_number(party_level, "party_level", MIN_LEVEL, MAX_LEVEL)
    size = _whole_number(
        str(party_size).strip() or DEFAULT_PARTY_SIZE, "party_size", 1, MAX_PARTY_SIZE
    )
    return level, size


def _level_band(party_level: int) -> str:
    """The level filters, as tool-call arguments, for foes that suit the party."""
    low = max(party_level - _LEVEL_SPREAD, _LOWEST_CREATURE_LEVEL)
    return f"min_level={low}, max_level={party_level + _LEVEL_SPREAD}"


def encounter_prep(
    party_level: str,
    party_size: str = DEFAULT_PARTY_SIZE,
    threat: str = DEFAULT_THREAT,
    theme: str = "",
) -> str:
    """Build the prompt that walks the model through preparing one encounter.

    Args:
        party_level: The characters' level, 1 to 20.
        party_size: How many characters, 1 to 12. Blank means 4.
        threat: One of `THREATS`, in any case. Blank means moderate.
        theme: Optional theme or terrain, in a few words.

    Returns:
        The instruction to send to the model as a user message.

    Raises:
        PromptArgumentError: An argument is out of range, unknown or too long.
    """
    level, size = _party(party_level, party_size)
    threat = _threat(threat)
    theme = _text(theme, "theme", required=False)
    band = _level_band(level)
    theme_line = f"\nTheme or terrain: {theme}" if theme else ""
    suit = "suit the theme" if theme else "make an interesting fight together"
    return f"""\
Prepare a {threat}-threat Pathfinder 2e encounter for a party of {size} characters of \
level {level}.{theme_line}

Work through these steps with this server's tools:
1. Budget: call `encounter_budget` for {size} characters of level {level} at {threat} threat. \
It gives the XP budget.
2. Candidates: find creatures that {suit}, with \
`search(query=..., category="creature", {band})` for words that describe them, or \
`list_entries(category="creature", traits=[...], {band})` when a trait names them \
(undead, dragon, aquatic). Look for a hazard the same way: \
`list_entries(category="hazard", {band})`.
3. Check: choose a group, then call `encounter_budget` again with the levels of the creatures \
and hazards chosen. It gives their total XP and the threat that comes to. Change the group \
until it comes to {threat}.
4. Detail: call `get_entry` with the id of each creature and hazard chosen, and read its \
statistics and abilities from the result.
5. Answer with the budget and the total; each creature and hazard with its level and XP; how \
they would fight and use the place; and the abilities the GM most needs to remember.

{_GROUND_RULES}"""


def session_prep(
    party_level: str,
    description: str,
    party_size: str = DEFAULT_PARTY_SIZE,
) -> str:
    """Build the prompt that walks the model through preparing a game session.

    Args:
        party_level: The characters' level, 1 to 20.
        description: What the session is about, in a sentence or two.
        party_size: How many characters, 1 to 12. Blank means 4.

    Returns:
        The instruction to send to the model as a user message.

    Raises:
        PromptArgumentError: An argument is out of range, missing or too long.
    """
    level, size = _party(party_level, party_size)
    description = _text(description, "description", required=True)
    band = _level_band(level)
    return f"""\
Prepare a Pathfinder 2e session for a party of {size} characters of level {level}.
The session: {description}

Work through these steps with this server's tools:
1. Outline: split the session into scenes (fights, hazards, skill challenges, social and \
exploration scenes) and say which is which.
2. Encounters: for each fight pick a threat ({", ".join(THREATS)}). Call `encounter_budget` \
for {size} characters of level {level} at that threat; find creatures and hazards with \
`search(query=..., category="creature", {band})` or \
`list_entries(category="hazard", {band})`; call `encounter_budget` again with the levels \
chosen to check the total XP and the threat it comes to; then call `get_entry` with the id of \
each one chosen.
3. Treasure: call `treasure_by_level` for level {level} and {size} characters. Pick items \
that fit it with `list_entries(category="equipment", min_level=..., max_level=...)` or \
`search`, and call `get_entry` for each item you hand out.
4. Skill challenges: call `dc_by_level` for the DCs at level {level} and how they change with \
difficulty. For what a skill action does, use `search(query=..., category="action")` and \
`get_entry`.
5. At hand: the conditions and rules likely to come up. `list_entries(category="condition")` \
lists the conditions; `search(query=..., category="rules")` finds a rule; call `get_entry` for \
each one worth having open at the table.
6. Answer with a session sheet, scene by scene: each encounter with its budget and total XP, \
the DCs, the treasure, and the conditions and rules to keep at hand.

{_GROUND_RULES}"""


def build_plan(
    class_name: str,
    level: str,
    concept: str,
    ancestry: str = "",
) -> str:
    """Build the prompt that walks the model through planning a character.

    Args:
        class_name: The character's class, e.g. fighter.
        level: The level to plan up to, 1 to 20.
        concept: What the character should be good at or feel like.
        ancestry: Optional ancestry, e.g. dwarf. Blank asks the model to
            propose one.

    Returns:
        The instruction to send to the model as a user message.

    Raises:
        PromptArgumentError: An argument is out of range, missing, too long or
            not a name.
    """
    class_name = _name(class_name, "class_name", required=True)
    top = _whole_number(level, "level", MIN_LEVEL, MAX_LEVEL)
    concept = _text(concept, "concept", required=True)
    ancestry = _name(ancestry, "ancestry", required=False)
    class_trait = _trait(class_name)
    if ancestry:
        ancestry_line = f"Ancestry: {ancestry}"
        ancestry_step = (
            f'the ancestry\'s with `list_entries(category="feat", '
            f'traits=["{_trait(ancestry)}"], max_level={top})`'
        )
    else:
        ancestry_line = "Ancestry: not chosen"
        ancestry_step = (
            'propose an ancestry that suits the concept from `list_entries(category="ancestry")`, '
            "then list its feats by its name as a trait, as for the class"
        )
    return f"""\
Plan a Pathfinder 2e {class_name} from level 1 to level {top}.
Concept: {concept}
{ancestry_line}

List the legal options with this server's tools; do not recall them. Then choose.
1. Class: call `get_entry(name="Classes: {class_name.title()}", category="rules")` for what \
the class grants at each level (feats, proficiencies, any spellcasting and its tradition). \
`list_entries(category="class-feature", traits=["{class_trait}"], max_level={top})` lists its \
features by level.
2. Class feats: `list_entries(category="feat", traits=["{class_trait}"], max_level={top})`. \
Each row has the feat's level and its prerequisites. When the total is more than the rows you \
have, call again with the offset set to the number you have.
3. Other feats: {ancestry_step}; general feats with \
`list_entries(category="feat", traits=["general"], max_level={top})`; skill feats with \
`list_entries(category="feat", traits=["skill"], max_level={top})`.
4. Spells, if the class casts them: for each spell rank the class has by level {top}, \
`list_entries(category="spell", traits=[...], min_level=..., max_level=...)` with the \
tradition as the trait and the rank as both levels. Focus spells belong to no tradition: \
find them with `search`.
5. Choose only from the rows listed. A feat is legal when its level is no higher than the \
level it is taken at and the plan so far meets its prerequisites. Call `get_entry` with the \
id of each feat and spell chosen, and check its text.
6. Answer level by level, 1 to {top}: what the class grants, each choice with its level and \
prerequisites and how the plan meets them, and a line on how it serves the concept. Say which \
choices you could not check.

{_GROUND_RULES}"""
