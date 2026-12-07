from pathlib import Path

from pf_helper import server
from pf_helper.answer.base import Answer
from pf_helper.attribution import NOTICE_URL, SHORT_ATTRIBUTION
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


def test_short_attribution_uses_paizos_wording_and_stays_short():
    assert "not published, endorsed, or specifically approved by Paizo" in SHORT_ATTRIBUTION
    assert "ORC License" in SHORT_ATTRIBUTION and "OGL" in SHORT_ATTRIBUTION
    assert NOTICE_URL.removeprefix("https://") in SHORT_ATTRIBUTION
    # It is repeated under every reply, so it has to stay a line or two.
    assert len(SHORT_ATTRIBUTION) <= 300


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


def test_lookup_embed_carries_attribution_within_discord_limits():
    detail = EntryDetail(
        id="creature:big",
        name="Big",
        category="creature",
        level=20,
        traits=["huge"] * 40,
        source_book="Monster Core",
        stats={f"Stat {i}": "x" * 60 for i in range(12)},
        text="rules " * 5000,
        source_url="https://2e.aonprd.com/Monsters.aspx?ID=1",
    )
    embed = lookup_embed(detail)
    assert embed.footer.text == SHORT_ATTRIBUTION
    assert len(embed.footer.text) <= 2048
    assert len(embed) <= 6000


def test_search_embed_attributes_only_when_it_shows_content():
    assert search_embeds([_HIT]).footer.text == SHORT_ATTRIBUTION
    assert search_embeds([]).footer.text is None


def test_lookup_miss_embed_attributes_only_when_it_shows_content():
    assert lookup_miss_embed("Hael", ["Heal"], [_HIT]).footer.text == SHORT_ATTRIBUTION
    assert lookup_miss_embed("Zxqwv", [], []).footer.text is None


def test_answer_embed_keeps_engine_and_adds_attribution():
    embed = answer_embed(Answer(text="x", sources=[("n", "u")], engine="agent"))
    assert embed.footer.text.startswith("answered via agent")
    assert embed.footer.text.endswith(SHORT_ATTRIBUTION)


def test_answer_embed_without_engine_still_attributes():
    embed = answer_embed(Answer(text="x", sources=[], engine=""))
    assert embed.footer.text == SHORT_ATTRIBUTION


def test_mcp_server_instructions_carry_attribution():
    instructions = server.mcp.instructions
    assert "not published, endorsed, or specifically approved by Paizo" in instructions
    assert NOTICE_URL in instructions
