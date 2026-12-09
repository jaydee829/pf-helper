import re
from pathlib import Path

from pf_helper import server
from pf_helper.answer.base import Answer
from pf_helper.attribution import (
    COMMUNITY_USE_NOTICE,
    CONTACT_URL,
    FOOTER_ATTRIBUTION,
    FOOTER_MAX_LENGTH,
    NOTICE_LINK,
    NOTICE_URL,
    footer_text,
)
from pf_helper.bot.embeds import (
    about_embed,
    answer_embeds,
    lookup_embeds,
    lookup_miss_embed,
    search_embeds,
)
from pf_helper.models import EntryDetail, SearchHit

REPO = Path(__file__).parent.parent


def lookup_embed(detail: EntryDetail):
    """The embed that holds the fields: the first message of an entry."""
    return lookup_embeds(detail)[0]


def answer_embed(answer: Answer):
    """The embed that holds the sources and footer: the last message of an answer."""
    return answer_embeds(answer)[-1]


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
    # The note that nothing in the index stands behind the answer comes first (#36).
    assert [f.name for f in embed.fields] == ["Sources", "Notices"]
    assert _field(embed, "Notices") == NOTICE_LINK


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


def test_mcp_server_instructions_carry_the_whole_community_use_notice_and_a_contact():
    instructions = server.mcp.instructions
    assert COMMUNITY_USE_NOTICE in instructions
    assert CONTACT_URL in instructions


def test_mcp_server_instructions_explain_the_licence_field():
    instructions = server.mcp.instructions
    assert "`license`" in instructions and "legacy (OGL)" in instructions
    assert "`former_names`" in instructions


def test_mcp_server_instructions_explain_the_remastered_in_field():
    instructions = server.mcp.instructions
    assert "`remastered_in`" in instructions and "current rules" in instructions


# The notice as Paizo's Community Use Policy (last updated 2024-08-22) words it,
# with its placeholder left in. Typed out here rather than built from the
# constant, so an edit to the constant alone fails.
_PLACEHOLDER = "[This website, product name, Twitch show title, etc.]"
_POLICY_NOTICE = (
    f"{_PLACEHOLDER} uses trademarks and/or copyrights owned by Paizo Inc., used "
    "under Paizo's Community Use Policy (paizo.com/licenses/communityuse). We are "
    "expressly prohibited from charging you to use or access this content. "
    f"{_PLACEHOLDER} is not published, endorsed, or specifically approved by Paizo. "
    "For more information about Paizo Inc. and Paizo products, visit paizo.com."
)


def _one_line(markdown: str) -> str:
    """Markdown as running text: unwrapped, with block-quote markers dropped."""
    return " ".join(markdown.replace(">", " ").split())


def test_community_use_notice_is_the_policy_wording_with_the_product_named():
    assert COMMUNITY_USE_NOTICE == _POLICY_NOTICE.replace(_PLACEHOLDER, "PF_Helper")


def test_community_use_notice_matches_notice_md_sentence_for_sentence():
    # NOTICE.md makes the last "paizo.com" a link; that does not change the wording.
    notice_md = _one_line((REPO / "NOTICE.md").read_text(encoding="utf-8"))
    notice_md = notice_md.replace("[paizo.com](https://paizo.com)", "paizo.com")
    sentences = re.split(r"(?<=\.) (?=[A-Z])", COMMUNITY_USE_NOTICE)
    assert len(sentences) == 4
    for sentence in sentences:
        assert sentence in notice_md, sentence
    assert COMMUNITY_USE_NOTICE in notice_md


def test_contact_is_the_one_notice_md_gives():
    assert CONTACT_URL.startswith("https://")
    assert f"<{CONTACT_URL}>" in (REPO / "NOTICE.md").read_text(encoding="utf-8")


def test_about_embed_carries_the_whole_notice_contact_and_notices_link():
    embed = about_embed()
    assert COMMUNITY_USE_NOTICE in embed.description
    assert CONTACT_URL in embed.description
    assert NOTICE_LINK in embed.description
    assert "MIT" in embed.description
    assert len(embed.description) <= 4096
    assert len(embed) <= 6000


def test_about_embed_says_what_the_bot_is_before_the_notice():
    first, rest = about_embed().description.split("\n", 1)
    assert "Pathfinder Second Edition" in first
    assert COMMUNITY_USE_NOTICE in rest


def test_about_embed_claims_no_endorsement_or_compliance():
    text = about_embed().description.replace(COMMUNITY_USE_NOTICE, "").lower()
    for claim in ("official", "endorsed", "approved", "compliant", "complies", "licensed by"):
        assert claim not in text


def test_setup_guide_gives_the_notice_as_the_profile_description():
    guide = _one_line((REPO / "docs" / "discord-bot-setup.md").read_text(encoding="utf-8"))
    assert COMMUNITY_USE_NOTICE in guide
    # What the guide says of Discord's 400-character application description.
    assert f"The notice is {len(COMMUNITY_USE_NOTICE)} characters" in guide
    assert len(COMMUNITY_USE_NOTICE) <= 400
    assert "`/about`" in guide
