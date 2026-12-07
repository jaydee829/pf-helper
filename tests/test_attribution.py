from pathlib import Path

from pf_helper import server
from pf_helper.answer.base import Answer
from pf_helper.attribution import (
    FOOTER_ATTRIBUTION,
    FOOTER_MAX_LENGTH,
    NOTICE_LINK,
    NOTICE_URL,
    footer_text,
)
from pf_helper.bot.embeds import answer_embed, lookup_embed, lookup_miss_embed, search_embeds
from pf_helper.models import EntryDetail, SearchHit

REPO = Path(__file__).parent.parent

_HIT = SearchHit(
    id="spell:heal",
    name="Heal",
    category="spell",
    excerpt="heal...",
    source_url="https://2e.aonprd.com/Spells.aspx?ID=1",
)


def test_footer_says_whose_content_it_is_and_that_the_tool_is_unofficial():
    assert "Unofficial" in FOOTER_ATTRIBUTION
    assert "Paizo Inc." in FOOTER_ATTRIBUTION and "credited publishers" in FOOTER_ATTRIBUTION
    # It must not read as an endorsement or a claim to meet anyone's terms.
    rest = FOOTER_ATTRIBUTION.lower().replace("unofficial", "")
    for claim in ("official", "endorsed", "approved", "compliant", "licensed by"):
        assert claim not in rest


def test_footer_stays_one_short_line_for_every_licence():
    # It is repeated under every reply; this is what stops it growing back.
    assert FOOTER_MAX_LENGTH <= 80
    for licence in (None, "ORC", "OGL", "", "something else"):
        text = footer_text(licence)
        assert len(text) <= FOOTER_MAX_LENGTH, text
        assert "\n" not in text
        assert text.endswith(FOOTER_ATTRIBUTION)


def test_footer_leads_with_the_licence_only_when_it_is_known():
    assert footer_text("ORC").startswith("ORC License · ")
    assert footer_text("OGL").startswith("OGL (legacy) · ")
    assert footer_text(None) == footer_text("") == footer_text("CC-BY") == FOOTER_ATTRIBUTION


def test_notice_link_is_a_masked_link_to_the_notices():
    # A footer cannot hold a link, so the embeds put this in their body.
    assert NOTICE_LINK == f"[Licences & credits]({NOTICE_URL})"
    assert NOTICE_URL not in FOOTER_ATTRIBUTION


def test_notice_url_points_at_a_file_the_repo_ships():
    name = NOTICE_URL.rsplit("/", 1)[-1]
    notice = (REPO / name).read_text(encoding="utf-8")
    # The ORC Notice statement of Section III.a of the ORC License.
    assert "located at the Library of Congress at TX 9-307-067" in " ".join(
        notice.replace(">", " ").split()
    )
    for upstream in (
        "ORCLicense.foundry-pf2e.md",
        "OpenGameLicense.foundry-pf2e.md",
        "aon-ogl-section-15.txt",
    ):
        assert upstream in notice
        assert (REPO / "licenses" / upstream).stat().st_size > 0


def test_readme_links_the_notice():
    assert "NOTICE.md" in (REPO / "README.md").read_text(encoding="utf-8")


def _big_detail(**overrides) -> EntryDetail:
    base = dict(
        id="creature:big",
        name="Big",
        category="creature",
        level=20,
        traits=["huge"] * 40,
        source_book="Monster Core",
        stats={f"Stat {i}": "x" * 60 for i in range(12)},
        text="rules " * 5000,
        source_url="https://2e.aonprd.com/Monsters.aspx?ID=1",
        license="ORC",
    )
    base.update(overrides)
    return EntryDetail(**base)


def _field(embed, name):
    return next(f.value for f in embed.fields if f.name == name)


def test_lookup_embed_carries_attribution_within_discord_limits():
    embed = lookup_embed(_big_detail())
    assert embed.footer.text == footer_text("ORC")
    assert len(embed.footer.text) <= FOOTER_MAX_LENGTH
    assert _field(embed, "Links").endswith(NOTICE_LINK)
    assert "[Full entry on AON](https://2e.aonprd.com/Monsters.aspx?ID=1)" in _field(embed, "Links")
    assert all(len(f.value) <= 1024 for f in embed.fields)
    assert len(embed.description) <= 4096
    assert len(embed) <= 6000


def test_lookup_embed_footer_follows_the_entry_licence():
    assert lookup_embed(_big_detail(license="OGL")).footer.text == footer_text("OGL")
    assert lookup_embed(_big_detail(license=None)).footer.text == FOOTER_ATTRIBUTION


def test_lookup_embed_links_the_notices_even_without_an_entry_link():
    embed = lookup_embed(_big_detail(source_url=""))
    assert _field(embed, "Links") == NOTICE_LINK


def test_lookup_embed_keeps_the_notice_link_whole_when_the_entry_link_is_huge():
    embed = lookup_embed(_big_detail(source_url="https://2e.aonprd.com/x?" + "q" * 1100))
    assert _field(embed, "Links") == NOTICE_LINK


def test_lookup_embed_gives_up_description_before_it_breaks_the_total_limit():
    # A statblock this large is not expected, but the dict is unbounded and an
    # embed over 6000 characters is rejected outright.
    detail = _big_detail(stats={f"Stat {i}": "x" * 900 for i in range(30)})
    embed = lookup_embed(detail)
    assert len(embed) <= 6000
    assert _field(embed, "Links").endswith(NOTICE_LINK)
    assert embed.footer.text == footer_text("ORC")


def test_search_embed_attributes_only_when_it_shows_content():
    embed = search_embeds([_HIT])
    assert embed.footer.text == FOOTER_ATTRIBUTION
    assert embed.description.endswith(NOTICE_LINK)
    empty = search_embeds([])
    assert empty.footer.text is None
    assert NOTICE_URL not in empty.description


def test_search_embed_never_cuts_a_link_and_always_ends_with_the_notices():
    hits = [
        SearchHit(
            id=f"spell:{i}",
            name=f"Spell {i} " + "n" * 60,
            category="spell",
            excerpt="e" * 300,
            source_url=f"https://2e.aonprd.com/Spells.aspx?ID={i}",
            license="OGL",
            former_names=["Old " + "o" * 40],
        )
        for i in range(50)
    ]
    embed = search_embeds(hits)
    assert len(embed.description) <= 4096
    assert embed.description.endswith(NOTICE_LINK)
    lines = embed.description.removesuffix(NOTICE_LINK).strip().splitlines()
    assert 1 < len(lines) < 50  # it had to drop some, and dropped whole lines
    assert all(line.startswith("- [") and line.count("(https://") == 1 for line in lines)
    assert len(embed) <= 6000


def test_lookup_miss_embed_attributes_only_when_it_shows_content():
    embed = lookup_miss_embed("Hael", ["Heal"], [_HIT])
    assert embed.footer.text == FOOTER_ATTRIBUTION
    assert embed.description.endswith(NOTICE_LINK)
    bare = lookup_miss_embed("Zxqwv", [], [])
    assert bare.footer.text is None
    assert NOTICE_URL not in bare.description


def test_answer_embed_keeps_engine_and_adds_attribution():
    embed = answer_embed(Answer(text="x", sources=[("n", "u")], engine="agent"))
    assert embed.footer.text == f"answered via agent · {FOOTER_ATTRIBUTION}"
    assert _field(embed, "Notices") == NOTICE_LINK


def test_answer_embed_without_engine_or_sources_still_attributes():
    embed = answer_embed(Answer(text="x", sources=[], engine=""))
    assert embed.footer.text == FOOTER_ATTRIBUTION
    assert [(f.name, f.value) for f in embed.fields] == [("Notices", NOTICE_LINK)]


def test_answer_embed_keeps_links_whole_at_the_limits():
    sources = [(f"Source {i}", f"https://2e.aonprd.com/Rules.aspx?ID={i}") for i in range(60)]
    embed = answer_embed(Answer(text="answer " * 2000, sources=sources, engine="agent"))
    assert len(embed.description) <= 4096
    sources, notices = embed.fields
    assert notices.value == NOTICE_LINK
    assert len(sources.value) <= 1024
    assert 1 < len(sources.value.splitlines()) < 60
    assert all(line.endswith(")") for line in sources.value.splitlines())
    assert len(embed) <= 6000


def test_mcp_server_instructions_carry_attribution():
    instructions = server.mcp.instructions
    assert "not published, endorsed, or specifically approved by Paizo" in instructions
    assert NOTICE_URL in instructions


def test_mcp_server_instructions_explain_the_licence_field():
    instructions = server.mcp.instructions
    assert "`license`" in instructions and "legacy (OGL)" in instructions
    assert "`former_names`" in instructions


def test_mcp_server_instructions_explain_the_remastered_in_field():
    instructions = server.mcp.instructions
    assert "`remastered_in`" in instructions and "current rules" in instructions
