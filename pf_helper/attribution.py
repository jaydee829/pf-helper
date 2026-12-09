"""Attribution shown wherever indexed rules content is served.

The full notices (ORC Notice, Open Game License copy, per-book credits) live in
`NOTICE.md` and `licenses/` at the repository root. A Discord embed or an MCP
tool result cannot hold them. The MCP server carries one paragraph that names
the owner, the licences and the sources; a Discord embed carries a one-line
footer and, in its body, a link to the notices.

Paizo's Community Use Policy notice is the exception: it is short, and the
policy asks for it "in a legible/accessible form in each project, product, or
on each website". So each served product carries it whole, once: the MCP
server in its instructions, the Discord bot in its `/about` reply.
"""

from __future__ import annotations

from pf_helper.models import LICENSE_OGL, LICENSE_ORC

# Deliberately the upstream repository even for a fork or a private deployment:
# the notices describe the content, which is the same whoever hosts it.
NOTICE_URL = "https://github.com/jaydee829/pf-helper/blob/main/NOTICE.md"

# The notice of Paizo's Community Use Policy (as last updated 2024-08-22), with
# PF_Helper as the product name. The policy gives this wording and no shorter
# form, so it is not to be reworded or cut; tests hold it to the policy's text
# and to the copy in NOTICE.md.
COMMUNITY_USE_NOTICE = (
    "PF_Helper uses trademarks and/or copyrights owned by Paizo Inc., used under "
    "Paizo's Community Use Policy (paizo.com/licenses/communityuse). We are "
    "expressly prohibited from charging you to use or access this content. "
    "PF_Helper is not published, endorsed, or specifically approved by Paizo. "
    "For more information about Paizo Inc. and Paizo products, visit paizo.com."
)

# The policy asks for "up-to-date contact information in a visible location".
# Like NOTICE_URL this is the upstream project's, and the same one NOTICE.md gives.
CONTACT_URL = "https://github.com/jaydee829/pf-helper/issues"

# A Discord footer shows neither markdown nor links, so the link to the notices
# goes in the embed body, where a masked link is clickable.
NOTICE_LINK = f"[Licences & credits]({NOTICE_URL})"

FOOTER_ATTRIBUTION = "Unofficial fan tool · Rules © Paizo Inc. & credited publishers"

# It sits under every reply, so it has to stay one short line. A test holds
# `footer_text` to this for every licence tag.
FOOTER_MAX_LENGTH = 80

_FOOTER_LICENSE_TAGS = {LICENSE_ORC: "ORC License", LICENSE_OGL: "OGL (legacy)"}


def footer_text(license: str | None = None) -> str:
    """Footer line for a Discord embed that shows rules text.

    Args:
        license: Licence tag of the single entry the embed shows (`ORC` or
            `OGL`). Leave it out for an embed that draws on several entries, or
            when the entry's licence is unknown.

    Returns:
        The attribution line, led by the licence where one is known.
    """
    tag = _FOOTER_LICENSE_TAGS.get(license or "")
    return f"{tag} · {FOOTER_ATTRIBUTION}" if tag else FOOTER_ATTRIBUTION


SERVER_INSTRUCTIONS = (
    "PF_Helper serves Pathfinder Second Edition rules text for lookup. "
    f"{COMMUNITY_USE_NOTICE} Contact for this project: {CONTACT_URL}. "
    "The rules content is owned by Paizo Inc. and the other "
    "publishers credited in the notices, and is published under the ORC License "
    "(remastered content) or the Open Game License 1.0a (legacy content). It "
    "reaches this server through the FoundryVTT pf2e system and Archives of "
    "Nethys. Each entry's `license` field says which of the two licences it is "
    "under (`ORC` or `OGL`; null when unknown): tell the user when you answer "
    "from a legacy (OGL) entry. `former_names` lists what a renamed entry used "
    "to be called. `remastered_in`, when set, marks legacy text whose class was "
    "remastered without a feature of that name: look up the entry it names for "
    "the current rules and say that the text is legacy. Many names are shared "
    "by several entries, so to read a search hit in full pass its `id` to "
    "`get_entry`, not its name. An entry fetched by name lists the other entries "
    "of that name in `other_matches`: check that list, and fetch by `id` when "
    "one of them is the entry meant. Cite each entry's "
    "`source_url` when you answer from it. For a number that the books print "
    "in a table, call the reference tool instead of recalling it: `dc_by_level` "
    "(level-based, spell-rank and simple DCs), `encounter_budget` (XP budgets "
    "and what creatures and hazards cost), `treasure_by_level` and "
    "`earn_income`; `roll` rolls dice. Their results name the rule each number "
    "comes from in `citations`: cite it. The "
    f"required notices and credits are at {NOTICE_URL}; point people there if "
    "they ask about licensing or reuse."
)
