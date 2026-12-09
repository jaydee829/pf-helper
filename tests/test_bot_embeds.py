import pytest

from pf_helper.answer.base import Answer
from pf_helper.bot.config import BotConfig
from pf_helper.bot.embeds import (
    LIST_PAGE_SIZE,
    answer_embeds,
    list_embed,
    lookup_embeds,
    lookup_miss_embed,
    search_embeds,
    split_message,
    truncate,
)
from pf_helper.bot.main import _close_names
from pf_helper.models import (
    EntryDetail,
    EntryList,
    EntryRef,
    EntrySummary,
    RemasteredIn,
    SearchHit,
)


def lookup_embed(detail: EntryDetail):
    """The embed that holds the fields: the first message of an entry."""
    return lookup_embeds(detail)[0]


def answer_embed(answer: Answer):
    """The embed that holds the sources and footer: the last message of an answer."""
    return answer_embeds(answer)[-1]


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


def test_truncate():
    assert truncate("abcdef", 4).endswith("...") and len(truncate("abcdef", 4)) <= 4 + 3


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


# --- long text is continued, not cut (#33) ---


def _paragraphs(count: int, size: int = 700) -> list[str]:
    # Distinct, so that a lost or repeated one shows.
    return [f"Paragraph {i}: " + ("word " * (size // 5)).strip() for i in range(count)]


def test_split_message_breaks_between_paragraphs_and_loses_nothing():
    paragraphs = _paragraphs(12)
    parts = split_message("\n\n".join(paragraphs), limit=2000, max_parts=10)
    assert len(parts) > 1 and all(len(part) <= 2000 for part in parts)
    # Every part is whole paragraphs, and together they are the text.
    assert [p for part in parts for p in part.split("\n\n")] == paragraphs


def test_split_message_falls_back_to_lines_then_words_then_a_hard_cut():
    lines = [f"line {i} " + "x" * 90 for i in range(60)]
    by_line = split_message("\n".join(lines), limit=1000, max_parts=10)
    assert [line for part in by_line for line in part.split("\n")] == lines

    words = [f"w{i}" for i in range(2000)]
    by_word = split_message(" ".join(words), limit=1000, max_parts=20)
    assert all(len(part) <= 1000 for part in by_word)
    assert [w for part in by_word for w in part.split(" ")] == words

    unbroken = "x" * 4500
    hard = split_message(unbroken, limit=2000, max_parts=10)
    assert all(len(part) <= 2000 for part in hard) and "".join(hard) == unbroken


def test_split_message_gives_the_first_part_less_room():
    paragraphs = _paragraphs(6)
    parts = split_message("\n\n".join(paragraphs), limit=4096, first_limit=800)
    assert len(parts[0]) <= 800 and parts[0] == paragraphs[0]
    assert "\n\n".join(parts) == "\n\n".join(paragraphs)


def test_split_message_says_so_when_the_text_does_not_fit_in_the_parts_allowed():
    note = "\n\n(cut short)"
    parts = split_message("\n\n".join(_paragraphs(40)), limit=2000, max_parts=3, cut_note=note)
    assert len(parts) == 3 and all(len(part) <= 2000 for part in parts)
    assert parts[-1].endswith(note) and not any(part.endswith(note) for part in parts[:-1])
    # A text that just fits is not marked.
    fits = split_message("\n\n".join(_paragraphs(3)), limit=4096, max_parts=3, cut_note=note)
    assert not fits[-1].endswith(note)


def test_split_message_of_short_or_empty_text_is_one_part():
    assert split_message("short", cut_note="(cut)") == ["short"]
    assert split_message("") == [""]


def _creature(text: str, **overrides) -> EntryDetail:
    base = dict(
        id="creature:dragon",
        name="Ancient Dragon",
        category="creature",
        level=20,
        traits=["dragon", "fire"],
        source_book="Monster Core",
        stats={"AC": "45", "HP": "500", "Speed": "60 feet, fly 180 feet"},
        text=text,
        source_url="https://2e.aonprd.com/Monsters.aspx?ID=1",
        license="ORC",
    )
    base.update(overrides)
    return EntryDetail(**base)


def test_lookup_embeds_continue_a_long_entry_so_its_last_paragraph_is_shown():
    # Statblock first, lore last: with the text cut at one embed it was the lore
    # that went missing, with nothing to say so.
    paragraphs = _paragraphs(13) + ["Lore: it sleeps under the mountain."]
    embeds = lookup_embeds(_creature("\n\n".join(paragraphs)))
    assert 1 < len(embeds) <= 3
    shown = "\n\n".join(e.description for e in embeds)
    assert shown == "\n\n".join(paragraphs)
    assert "Cut short" not in shown
    first, *more = embeds
    assert first.title == "Ancient Dragon" and "AC" in _field_text(first)
    for number, e in enumerate(more, start=2):
        assert e.title == f"Ancient Dragon (continued, {number}/{len(embeds)})"
        assert e.url == first.url and not e.fields
        # Rules text in a message of its own still carries the attribution.
        assert e.footer.text == first.footer.text
    assert all(len(e.description) <= 4096 and len(e) <= 6000 for e in embeds)


def test_lookup_embeds_of_an_entry_too_long_for_three_messages_say_so_and_link_to_it():
    embeds = lookup_embeds(_creature("\n\n".join(_paragraphs(60))))
    assert len(embeds) == 3
    assert embeds[-1].description.endswith(
        "*(Cut short: [the full entry is on AON](https://2e.aonprd.com/Monsters.aspx?ID=1).)*"
    )
    assert all(len(e.description) <= 4096 and len(e) <= 6000 for e in embeds)
    # No link to cut in half when the entry has none, or one too long to show.
    for url in ("", "https://2e.aonprd.com/x?" + "q" * 400):
        last = lookup_embeds(_creature("\n\n".join(_paragraphs(60)), source_url=url))[-1]
        assert last.description.endswith("*(Cut short: the full entry is on Archives of Nethys.)*")
        assert len(last.description) <= 4096


def test_lookup_embeds_of_a_short_entry_are_one_embed():
    (only,) = lookup_embeds(_creature("A dragon."))
    assert only.description == "A dragon."


def test_lookup_embeds_continue_the_text_when_the_fields_leave_it_little_room():
    # The first embed's text gives way to a huge statblock (the 6,000 total);
    # what it could not take moves to the next message instead of being dropped.
    paragraphs = _paragraphs(8)
    embeds = lookup_embeds(
        _creature(
            "\n\n".join(paragraphs),
            name="A Very Long Entry Name " * 11,
            traits=["huge"] * 200,
            stats={f"Stat {i}": "x" * 100 for i in range(30)},
        )
    )
    assert len(embeds[0].description) < 4096 and len(embeds[0]) <= 6000
    assert "\n\n".join(e.description for e in embeds if e.description) == "\n\n".join(paragraphs)
    assert all(len(e.title) <= 256 and len(e) <= 6000 for e in embeds)


def test_answer_embeds_continue_a_long_answer_and_close_with_the_sources():
    paragraphs = _paragraphs(10)
    answer = Answer(
        text="\n\n".join(paragraphs),
        sources=[(f"Source {i}", f"https://2e.aonprd.com/Rules.aspx?ID={i}") for i in range(60)],
        engine="agent",
    )
    embeds = answer_embeds(answer)
    assert len(embeds) == 2
    assert "\n\n".join(e.description for e in embeds) == answer.text
    assert not embeds[0].fields and not embeds[0].footer.text
    assert [f.name for f in embeds[-1].fields] == ["Sources (Archives of Nethys)", "Notices"]
    assert embeds[-1].footer.text.startswith("answered via agent")
    assert all(len(e.description) <= 4096 and len(e) <= 6000 for e in embeds)


def test_answer_embeds_of_an_answer_too_long_for_three_messages_say_so():
    embeds = answer_embeds(Answer(text="\n\n".join(_paragraphs(60)), sources=[], engine="agent"))
    assert len(embeds) == 3
    assert embeds[-1].description.endswith("*(Cut short: the answer was too long to post whole.)*")
    assert all(len(e.description) <= 4096 and len(e) <= 6000 for e in embeds)


def test_answer_embeds_of_a_short_answer_are_one_embed():
    (only,) = answer_embeds(Answer(text="Yes.", sources=[("n", "https://u")], engine="agent"))
    assert only.description == "Yes." and only.fields


# --- totals, and the listing /browse shows (#103) ---


def _hits(count: int, **overrides) -> list[SearchHit]:
    base = dict(category="spell", excerpt="x")
    base.update(overrides)
    return [SearchHit(**{"id": f"spell:{i}", "name": f"Spell {i}"} | base) for i in range(count)]


def test_search_embed_says_how_many_matched_when_not_all_are_shown():
    description = search_embeds(_hits(6), total=1702).description
    assert "Showing 6 of 1,702 matches." in description
    # The way to fewer results is named, since there is no next page to ask for.
    assert "`traits`" in description and "`min_level`" in description
    assert description.endswith(search_embeds(_hits(6)).description[-40:])  # notices link last


@pytest.mark.parametrize("total", [None, 6, 0])
def test_search_embed_says_nothing_of_a_total_that_adds_nothing(total):
    assert "Showing" not in search_embeds(_hits(6), total=total).description


def test_search_embed_counts_what_it_really_shows_and_stays_in_the_limit():
    # Six hits whose lines cannot all fit: the count is of the lines kept.
    long = _hits(6, name="N" * 900, source_url="https://2e.aonprd.com/" + "u" * 300)
    embed = search_embeds(long, total=50)
    shown = embed.description.count("- [N")
    assert 0 < shown < 6 and f"Showing {shown} of 50 matches." in embed.description
    assert len(embed.description) <= 4096 and len(embed) <= 6000


def test_search_embed_says_what_was_searched_when_the_query_was_respelt():
    embed = search_embeds(_hits(2), searched=("firebal", "fireball"))
    first, blank, hit = embed.description.splitlines()[:3]
    assert first == "Searched for **fireball**: `firebal` has a word that is in no entry."
    assert blank == "" and hit.startswith("- **Spell 0**")
    assert "Searched for" not in search_embeds(_hits(2)).description


def test_search_embed_with_a_respelt_query_and_a_count_still_fits():
    long = _hits(6, name="N" * 600, source_url="https://2e.aonprd.com/" + "u" * 300)
    embed = search_embeds(long, total=50, searched=("q" * 500, "c" * 500))
    shown = embed.description.count("- [N")
    assert 0 < shown < 6 and f"Showing {shown} of 50 matches." in embed.description
    # What was typed is quoted at a length that cannot crowd out the hits.
    assert embed.description.startswith("Searched for **" + "c" * 97 + "...**")
    assert len(embed.description) <= 4096 and len(embed) <= 6000


def test_search_embed_for_no_match_says_when_filters_were_the_reason():
    assert "different terms" in search_embeds([]).description
    filtered = search_embeds([], filtered=True).description
    assert "filters" in filtered and "different terms" not in filtered


def _listing(count: int, total: int, offset: int = 0, **overrides) -> EntryList:
    base = dict(category="spell", level=3, source_url="https://2e.aonprd.com/Spells.aspx?ID=1")
    base.update(overrides)
    return EntryList(
        total=total,
        offset=offset,
        result=[
            EntrySummary(**{"id": f"spell:{i}", "name": f"Spell {i}"} | base) for i in range(count)
        ],
    )


def test_list_embed_shows_what_tells_entries_apart_and_no_rules_text():
    listing = _listing(
        2, 2, traits=["fire", "concentrate"], source_book="Player Core", license="ORC"
    )
    embed = list_embed(listing)
    first = embed.description.splitlines()[0]
    assert first == (
        "- [Spell 0](https://2e.aonprd.com/Spells.aspx?ID=1) · spell · level 3 · ORC"
        " · fire, concentrate · Player Core"
    )
    assert embed.title == "2 entries"
    bare = list_embed(_listing(1, 1, level=None, source_url="")).description.splitlines()[0]
    assert bare == "- **Spell 0** · spell"


def test_list_embed_says_where_the_page_is_and_how_to_get_the_next():
    embed = list_embed(_listing(LIST_PAGE_SIZE, 431, offset=LIST_PAGE_SIZE))
    assert embed.title == "Entries 11–20 of 431"
    assert "`page:3`" in embed.description
    last = list_embed(_listing(1, 21, offset=20))
    assert last.title == "Entry 21 of 21" and "`page:" not in last.description


def test_list_embed_always_has_room_for_a_whole_page():
    # A page that dropped a line would lose that entry for good: the next page
    # starts where this one was meant to end.
    worst = _listing(
        LIST_PAGE_SIZE,
        31687,
        offset=31000,
        name="N" * 300,
        category="familiar-ability",
        level=-1,
        license="ORC",
        traits=[f"trait-number-{i}" for i in range(40)],
        source_book="B" * 300,
        source_url="https://2e.aonprd.com/" + "u" * 98,
    )
    embed = list_embed(worst)
    assert embed.description.count("- [") == LIST_PAGE_SIZE
    assert len(embed.description) <= 4096 and len(embed) <= 6000
    # A link too long to keep whole is left out, not cut: half a link goes nowhere.
    unlinked = list_embed(_listing(1, 1, source_url="https://2e.aonprd.com/" + "u" * 400))
    assert unlinked.description.startswith("- **Spell 0** · spell")


def test_list_embed_closes_a_feat_s_line_with_its_prerequisites():
    # Whoever is choosing a feat needs to know whether they can take it (#45).
    listing = _listing(
        2,
        2,
        category="feat",
        level=4,
        traits=["champion"],
        source_book="Pathfinder Player Core 2",
        prerequisites="champion's aura; holy",
    )
    lines = list_embed(listing).description.splitlines()
    assert lines[0] == (
        "- [Spell 0](https://2e.aonprd.com/Spells.aspx?ID=1) · feat · level 4 · champion"
        " · Pathfinder Player Core 2 · requires champion's aura; holy"
    )
    # The longest in the compendium (staff-acrobat-dedication.json) is shown whole.
    longest = (
        "Dexterity +3; trained in Acrobatics; trained in Athletics; trained with at least "
        "one of the following weapons: staff, bo staff, halfling sling staff, or any weapon "
        'in the spear or polearm group (referred to in this archetype as "your staff")'
    )
    page = list_embed(_listing(LIST_PAGE_SIZE, 31687, category="feat", prerequisites=longest))
    assert page.description.count(f" · requires {longest}\n") == LIST_PAGE_SIZE
    assert len(page.description) <= 4096


def test_list_embed_with_prerequisites_still_has_room_for_a_whole_page():
    # Every other part of every line as long as it can be: the prerequisites
    # are then cut short, and no line is dropped to make room for them.
    worst = _listing(
        LIST_PAGE_SIZE,
        31687,
        offset=31670,
        name="N" * 300,
        category="familiar-ability",
        level=-1,
        license="ORC",
        traits=[f"trait-number-{i}" for i in range(40)],
        source_book="B" * 300,
        source_url="https://2e.aonprd.com/" + "u" * 98,
        prerequisites="trained in " + "P" * 300,
    )
    embed = list_embed(worst)
    lines = [line for line in embed.description.splitlines() if line.startswith("- [")]
    assert len(lines) == LIST_PAGE_SIZE
    assert all(" · requires trained in PPP" in line and line.endswith("...") for line in lines)
    assert len(embed.description) <= 4096 and len(embed) <= 6000


def test_list_embed_for_nothing_says_whether_it_is_the_filters_or_the_page():
    nothing = list_embed(_listing(0, 0))
    assert nothing.title == "No matches" and "filters" in nothing.description
    past = list_embed(_listing(0, 21, offset=90))
    assert "21" in past.description and "3 pages" in past.description
