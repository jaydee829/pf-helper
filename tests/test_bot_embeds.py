import pytest

from pf_helper.answer.base import Answer
from pf_helper.bot.config import BotConfig
from pf_helper.bot.embeds import (
    answer_embed,
    lookup_embed,
    lookup_miss_embed,
    search_embeds,
    split_message,
    truncate,
)
from pf_helper.bot.main import _close_names
from pf_helper.models import EntryDetail, EntryRef, RemasteredIn, SearchHit


def test_bot_config_requires_token(monkeypatch):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    with pytest.raises(ValueError, match="DISCORD_BOT_TOKEN"):
        BotConfig.from_env()


def test_bot_config_reads_env(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")
    monkeypatch.setenv("PF_HELPER_DISCORD_GUILD_ID", "123")
    cfg = BotConfig.from_env()
    assert cfg.token == "tok"
    assert cfg.guild_id == 123


def test_truncate_and_split():
    assert truncate("abcdef", 4).endswith("...") and len(truncate("abcdef", 4)) <= 4 + 3
    chunks = split_message("x" * 4500, limit=2000)
    assert all(len(c) <= 2000 for c in chunks) and "".join(chunks) == "x" * 4500


def test_lookup_embed_links_title_and_shows_stats():
    d = EntryDetail(
        id="creature:goblin",
        name="Goblin",
        category="creature",
        level=1,
        traits=["humanoid"],
        source_book="Monster Core",
        stats={"AC": "16", "HP": "6"},
        text="A goblin.",
        source_url="https://2e.aonprd.com/Monsters.aspx?ID=1",
    )
    e = lookup_embed(d)
    assert e.title == "Goblin"
    assert e.url == "https://2e.aonprd.com/Monsters.aspx?ID=1"
    field_text = " ".join(f"{f.name}:{f.value}" for f in e.fields)
    assert "creature" in field_text and "AC" in field_text


def test_search_embed_lists_hits_with_links():
    hits = [
        SearchHit(
            id="spell:heal",
            name="Heal",
            category="spell",
            excerpt="heal...",
            source_url="https://2e.aonprd.com/Spells.aspx?ID=1",
        )
    ]
    e = search_embeds(hits)
    assert "Heal" in e.description and "Spells.aspx?ID=1" in e.description


def test_answer_embed_has_sources_field():
    ans = Answer(
        text="Yes you can.",
        sources=[("Flanking", "https://2e.aonprd.com/x")],
        engine="agent",
    )
    e = answer_embed(ans)
    assert "Yes you can." in e.description
    src = " ".join(f"{f.name}:{f.value}" for f in e.fields)
    assert "Flanking" in src and "https://2e.aonprd.com/x" in src


def _field_text(embed) -> str:
    return " ".join(f"{f.name}:{f.value}" for f in embed.fields)


def test_answer_embed_without_sources_says_so():
    # An agent that answered without calling a tool has nothing behind its ruling.
    e = answer_embed(Answer(text="Sure, it works.", sources=[], engine="agent"))
    assert "verify against AON" in _field_text(e)


def test_answer_embed_with_sources_or_from_the_cache_has_no_such_note():
    grounded = answer_embed(Answer(text="x", sources=[("n", "https://u")], engine="agent"))
    cached = answer_embed(Answer(text="x", sources=[], engine="cache"))
    for e in (grounded, cached):
        assert "verify against AON" not in _field_text(e)


def test_answer_embed_fuzzy_footer():
    ans = Answer(
        text="x", sources=[("n", "u")], engine="cache", match_score=0.83, matched_question="flank"
    )
    e = answer_embed(ans)
    assert "cache" in e.footer.text and "0.83" in e.footer.text


def test_answer_embed_cache_footer_names_the_engine_that_wrote_it():
    exact = Answer(text="x", sources=[("n", "u")], engine="cache", cached_engine="agent")
    assert answer_embed(exact).footer.text.startswith("answered via cache (agent) · ")
    fuzzy = Answer(
        text="x", sources=[("n", "u")], engine="cache", cached_engine="rag", match_score=0.83
    )
    assert answer_embed(fuzzy).footer.text.startswith(
        "answered via cache (rag) · similar question (0.83) · "
    )


def test_answer_embed_cache_footer_without_a_recorded_engine():
    # rows cached before the engine was recorded
    e = answer_embed(Answer(text="x", sources=[("n", "u")], engine="cache"))
    assert e.footer.text.startswith("answered via cache · ")


def test_answer_embed_plain_footer_leads_with_engine():
    e = answer_embed(Answer(text="x", sources=[("n", "u")], engine="agent"))
    assert e.footer.text.startswith("answered via agent · ")


def test_lookup_miss_embed_suggestions_and_hits():
    hits = [
        SearchHit(
            id="action:grab",
            name="Grab",
            category="action",
            excerpt="grab...",
            source_url="https://2e.aonprd.com/Grab",
        ),
        SearchHit(
            id="action:grapple",
            name="Grapple",
            category="action",
            excerpt="grapple...",
            source_url="https://2e.aonprd.com/Grapple",
        ),
    ]
    e = lookup_miss_embed("Grabbing", ["Grab"], hits)
    assert "Grabbing" in e.title
    assert "Grab" in e.description
    assert "Grapple" in e.description  # listed even if not a "did you mean"


def test_lookup_miss_embed_no_hits():
    e = lookup_miss_embed("Zxqwv", [], [])
    assert "/search" in e.description


def test_close_names_picks_very_close_only():
    names = ["Grab", "Grapple", "Trip"]
    assert _close_names("Grabbing", names) == ["Grab"]  # Grapple/Trip below cutoff


def test_close_names_empty_when_nothing_close():
    assert _close_names("Zxqwv", ["Grab", "Trip"]) == []


def test_lookup_embed_says_what_a_renamed_entry_used_to_be_called():
    d = EntryDetail(
        id="trait:spellshape",
        name="Spellshape",
        category="trait",
        text="Actions with the spellshape trait tweak your spells.",
        former_names=["Metamagic"],
        license="ORC",
    )
    e = lookup_embed(d)
    assert e.description.startswith("*Formerly: Metamagic*\n\n")
    assert "tweak your spells" in e.description
    assert e.footer.text.startswith("ORC License · ")


def test_lookup_embed_has_no_formerly_line_for_an_entry_that_kept_its_name():
    d = EntryDetail(id="trait:x", name="X", category="trait", text="Body.")
    assert lookup_embed(d).description == "Body."


def test_search_embed_marks_licence_and_former_names_per_hit():
    hits = [
        SearchHit(
            id="trait:spellshape",
            name="Spellshape",
            category="trait",
            excerpt="tweak...",
            source_url="https://2e.aonprd.com/Traits.aspx?ID=1",
            license="ORC",
            former_names=["Metamagic"],
        ),
        SearchHit(id="feat:old", name="Old Feat", category="feat", excerpt="old...", license="OGL"),
        SearchHit(id="rules:r", name="Rule", category="rules", excerpt="r..."),
    ]
    first, second, third = search_embeds(hits).description.splitlines()[:3]
    assert first.startswith(
        "- [Spellshape](https://2e.aonprd.com/Traits.aspx?ID=1) (formerly Metamagic) · trait · ORC"
    )
    # No link to give: the name is shown plain rather than as an empty link.
    assert second.startswith("- **Old Feat** · feat · OGL")
    assert third.startswith("- **Rule** · rules — ")


_CHAMPION = RemasteredIn(
    name="Champion", category="class", source_url="https://2e.aonprd.com/Classes.aspx?ID=56"
)


def _legacy_detail(**overrides) -> EntryDetail:
    base = dict(
        id="class-feature:divine-ally",
        name="Divine Ally",
        category="class-feature",
        text="Your devotion attracts a spirit of your deity's alignment.",
        license="OGL",
        remastered_in=_CHAMPION,
    )
    base.update(overrides)
    return EntryDetail(**base)


def test_lookup_embed_points_legacy_text_at_the_remastered_class():
    e = lookup_embed(_legacy_detail())
    assert e.description.startswith(
        "*Legacy text. Remastered class: [Champion](https://2e.aonprd.com/Classes.aspx?ID=56)*\n\n"
    )
    assert "attracts a spirit" in e.description
    assert e.title == "Divine Ally"
    assert e.footer.text.startswith("OGL (legacy) · ")


def test_lookup_embed_names_the_remastered_class_plainly_without_a_link():
    pointer = RemasteredIn(name="Champion", category="class")
    e = lookup_embed(_legacy_detail(remastered_in=pointer))
    assert e.description.startswith("*Legacy text. Remastered class: Champion*\n\n")
    # A link too long to show whole is dropped rather than cut in half.
    long_url = RemasteredIn(
        name="Champion", category="class", source_url="https://2e.aonprd.com/x?" + "q" * 400
    )
    e = lookup_embed(_legacy_detail(remastered_in=long_url))
    assert e.description.startswith("*Legacy text. Remastered class: Champion*\n\n")


def test_lookup_embed_keeps_the_pointer_whole_within_discord_limits():
    line = "*Legacy text. Remastered class: [Champion](https://2e.aonprd.com/Classes.aspx?ID=56)*"
    for stats in (
        {f"Stat {i}": "x" * 60 for i in range(12)},
        # Large enough that the description has to give way to stay under 6,000.
        {f"Stat {i}": "x" * 900 for i in range(30)},
    ):
        e = lookup_embed(
            _legacy_detail(
                text="rules " * 5000,
                traits=["huge"] * 40,
                stats=stats,
                source_book="Core Rulebook",
                source_url="https://2e.aonprd.com/Classes.aspx?ID=4",
                former_names=["Old Name"],
            )
        )
        assert e.description.startswith(line)
        assert len(e.description) <= 4096
        assert len(e) <= 6000


def test_search_embed_marks_a_legacy_hit_with_its_remastered_class():
    hits = [
        SearchHit(
            id="class-feature:divine-ally",
            name="Divine Ally",
            category="class-feature",
            excerpt="Your devotion...",
            license="OGL",
            remastered_in=_CHAMPION,
        ),
        SearchHit(id="rules:r", name="Rule", category="rules", excerpt="r..."),
    ]
    first, second = search_embeds(hits).description.splitlines()[:2]
    assert first.startswith(
        "- **Divine Ally** · class-feature · OGL · legacy, see Champion — Your devotion"
    )
    assert "legacy" not in second


# --- /lookup of a name several entries share (#9) ---


def _swim(**overrides) -> EntryDetail:
    base = dict(
        id="action:swim",
        name="Swim",
        category="action",
        text="You propel yourself through water.",
        source_url="https://2e.aonprd.com/Actions.aspx?ID=2390",
        license="ORC",
        other_matches=[
            EntryRef(
                id="rules:swim",
                name="Swim",
                category="rules",
                source_book="Player Core",
                license="ORC",
                source_url="https://2e.aonprd.com/Rules.aspx?ID=1",
            ),
            EntryRef(id="feat:swim-old", name="Swim", category="feat", level=1, license="OGL"),
        ],
        other_match_count=2,
    )
    base.update(overrides)
    return EntryDetail(**base)


def _field(embed, start: str):
    return next((f for f in embed.fields if f.name.startswith(start)), None)


def test_lookup_embed_shows_the_pick_and_lists_the_other_entries_of_that_name():
    e = lookup_embed(_swim())
    # Still the one entry, as for any hit; the others are a field beneath it.
    assert e.title == "Swim" and e.description == "You propel yourself through water."
    field = _field(e, "Other entries named")
    assert field.name == "Other entries named Swim"
    first, second, hint = field.value.splitlines()
    assert first == "- [Swim](https://2e.aonprd.com/Rules.aspx?ID=1) · rules · ORC · Player Core"
    # No link to give: the name is shown plain rather than as an empty link.
    assert second == "- **Swim** · feat · level 1 · OGL"
    assert "category" in hint and "/lookup" in hint
    assert [f.name for f in e.fields][-1] == "Links"


def test_lookup_embed_of_an_unambiguous_name_has_no_such_field():
    e = lookup_embed(_swim(other_matches=[], other_match_count=0))
    assert _field(e, "Other entries named") is None


def test_lookup_embed_does_not_suggest_a_category_when_the_others_share_it():
    others = [
        EntryRef(id=f"action:swim-{i}", name="Swim", category="action", source_url=f"https://x/{i}")
        for i in range(2)
    ]
    field = _field(lookup_embed(_swim(other_matches=others)), "Other entries named")
    assert field.value.splitlines() == [
        "- [Swim](https://x/0) · action",
        "- [Swim](https://x/1) · action",
    ]


def test_lookup_embed_says_how_many_namesakes_it_did_not_list():
    others = [
        EntryRef(
            id=f"class-feature:skill-increases-{i}",
            name="Skill Increases",
            category="class-feature",
            level=3,
            source_book="Player Core",
            license="ORC",
            source_url=f"https://2e.aonprd.com/Classes.aspx?ID={i}",
        )
        for i in range(10)
    ]
    e = lookup_embed(
        _swim(
            name="Skill Increases",
            category="class-feature",
            other_matches=others,
            other_match_count=26,
        )
    )
    field = _field(e, "Other entries named")
    *listed, last = field.value.splitlines()
    # As many whole lines as the field holds; the count covers the rest of the
    # ten it was given as well as the sixteen it never was.
    assert 6 <= len(listed) <= 10 and all(line.startswith("- [Skill") for line in listed)
    assert last == f"…and {26 - len(listed)} more. `/search` lists them."
    assert len(field.value) <= 1024


def test_lookup_embed_with_namesakes_stays_within_discord_limits():
    long_url = "https://2e.aonprd.com/Rules.aspx?ID=1&" + "x" * 150
    others = [
        EntryRef(
            id=f"rules:{i}",
            name="A Very Long Entry Name " * 4,
            category="rules",
            level=20,
            source_book="A Very Long Book Title " * 4,
            license="ORC",
            source_url=long_url,
        )
        for i in range(10)
    ]
    e = lookup_embed(
        _swim(
            name="A Very Long Entry Name " * 12,
            text="rules " * 5000,
            traits=["huge"] * 40,
            stats={f"Stat {i}": "x" * 900 for i in range(30)},
            source_book="Core Rulebook",
            former_names=["Old Name"],
            other_matches=others,
            other_match_count=29,
        )
    )
    field = _field(e, "Other entries named")
    assert len(field.name) <= 256 and len(field.value) <= 1024
    # Whole lines only: a masked link cut short shows as raw markdown.
    listed = [line for line in field.value.splitlines() if line.startswith("- ")]
    assert listed and all(
        line.count("](") == 1 and line.count(long_url + ")") == 1 for line in listed
    )
    assert f"…and {29 - len(listed)} more" in field.value
    assert len(e.fields) <= 25 and len(e) <= 6000
    assert [f.name for f in e.fields][-1] == "Links"
