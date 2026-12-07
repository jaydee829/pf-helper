"""Attribution shown wherever indexed rules content is served.

The full notices (ORC Notice, Open Game License copy, per-book credits) live in
`NOTICE.md` and `licenses/` at the repository root. A Discord embed or an MCP
tool result cannot hold them, so the bot and the server each carry one short
line that names the owner, the licences and the sources, and links to the rest.
"""

from __future__ import annotations

# Deliberately the upstream repository even for a fork or a private deployment:
# the notices describe the content, which is the same whoever hosts it.
NOTICE_URL = "https://github.com/jaydee829/pf-helper/blob/main/NOTICE.md"

# "not published, endorsed, or specifically approved by Paizo" is the wording of
# Paizo's Community Use Policy notice; keep it intact if this line is edited.
_UNOFFICIAL = "PF_Helper is not published, endorsed, or specifically approved by Paizo."

# Discord does not turn a footer URL into a link, so the scheme only costs space.
SHORT_ATTRIBUTION = (
    f"{_UNOFFICIAL} Pathfinder rules content © Paizo Inc. and other credited "
    "publishers, under the ORC License or OGL 1.0a, via FoundryVTT pf2e and "
    f"Archives of Nethys. Notices: {NOTICE_URL.removeprefix('https://')}"
)

SERVER_INSTRUCTIONS = (
    "PF_Helper serves Pathfinder Second Edition rules text for lookup. "
    f"{_UNOFFICIAL} The rules content is owned by Paizo Inc. and the other "
    "publishers credited in the notices, and is published under the ORC License "
    "(remastered content) or the Open Game License 1.0a (legacy content). It "
    "reaches this server through the FoundryVTT pf2e system and Archives of "
    "Nethys. Cite each entry's `source_url` when you answer from it. The "
    f"required notices and credits are at {NOTICE_URL}; point people there if "
    "they ask about licensing or reuse."
)
