# Content notices and attribution

PF_Helper is software. `pf-helper ingest` downloads Pathfinder Second Edition
rules content from two upstream sources and builds a local index from it; the
MCP server and the Discord bot then serve text from that index. The repository
itself also carries a few rules entries as test fixtures (`tests/fixtures/`).

There are two separate things here, under separate terms:

- **PF_Helper's source code** is licensed under the MIT License; see
  [`LICENSE`](LICENSE).
- **The game content it ingests and serves is not covered by the MIT
  License.** It belongs to Paizo Inc. and the other publishers credited
  below, and stays under their terms: the ORC License, the Open Game License
  1.0a and Paizo's Community Use Policy. The MIT License gives you no rights
  in it.

The rest of this file is about that content: who owns it, which licences its
publishers offer it under, and the notices those licences ask for.

It is not legal advice, and it is not a statement that any particular use of
PF_Helper meets these terms. If you run PF_Helper where other people can reach
it (a public Discord server, a hosted MCP endpoint), you are the one
distributing the content and the obligations below are yours. The open
questions at the end of this file are real; read them before you host it.

## Paizo

PF_Helper uses trademarks and/or copyrights owned by Paizo Inc., used under
Paizo's Community Use Policy (paizo.com/licenses/communityuse). We are
expressly prohibited from charging you to use or access this content.
PF_Helper is not published, endorsed, or specifically approved by Paizo. For
more information about Paizo Inc. and Paizo products, visit
[paizo.com](https://paizo.com).

Pathfinder is a trademark of Paizo Inc.

Contact for this project: <https://github.com/jaydee829/pf-helper/issues>.

## Where the content comes from

| Source | What PF_Helper takes | Upstream notices |
|---|---|---|
| [FoundryVTT pf2e system](https://github.com/foundryvtt/pf2e), by the PF2E for Foundry VTT volunteer development team | The compendium JSON under `packs/` (spells, feats, class features, creatures, equipment, ancestries, classes, backgrounds, conditions, actions, hazards, deities) and pages of four of its journals (Remaster Changes, GM Screen, Classes, Ancestries) | [`static/licenses/`](https://github.com/foundryvtt/pf2e/tree/v14-dev/static/licenses) in that repository |
| [Archives of Nethys](https://2e.aonprd.com) (Rose-Winds LLC / Blake Davis) | The categories Foundry lacks (traits, skills, archetypes, rules text and others) and the class features Foundry does not have, read from the site's search index, and the link to each entry's page | <https://2e.aonprd.com/Licenses.aspx> |

Both sources publish Paizo's rules under two different licences, and the index
holds content under both:

- **Remastered content** (Player Core, GM Core, Monster Core and later books)
  is published by Paizo under the **ORC License**.
- **Legacy content** (the 2019 Core Rulebook, the Bestiaries and other
  pre-remaster books) is published under the **Open Game License 1.0a**.

The two cannot be converted into each other. Foundry marks every compendium
entry as `ORC` or `OGL` (`publication.license`), and PF_Helper keeps that mark
with the entry and serves it: as the `license` field of an MCP tool result,
and on Discord in the footer of a looked-up entry and beside each search hit.
Foundry's journals have no such field, so an entry made from a journal page
is served with no mark.

Archives of Nethys does not mark its entries with a licence. What it does
record is the link between the two editions of an entry, and PF_Helper marks
an Archives of Nethys entry only from that: `OGL` for a legacy entry that
points at its remastered replacement, `ORC` for a remastered entry that points
back at the legacy one it replaced. An entry with neither link is served with
no mark rather than a guessed one (see "Known gaps").

Where Archives of Nethys holds both editions of an entry, PF_Helper indexes
only the remastered one. Legacy content that has no remastered replacement in
the index stays in it.

## ORC notice

For the content its publishers license under the ORC License:

> This product is licensed under the ORC License located at the Library of
> Congress at TX 9-307-067 and available online at various locations. All
> warranties are disclaimed as set forth therein.

The full licence text is at <https://paizo.com/orclicense>.

**Attribution.** The Licensed Material comes from the works credited in:

- [`licenses/ORCLicense.foundry-pf2e.md`](licenses/ORCLicense.foundry-pf2e.md),
  the attribution notice of the FoundryVTT pf2e system, copied unchanged;
- [`licenses/aon-ogl-section-15.txt`](licenses/aon-ogl-section-15.txt), the
  per-book credits Archives of Nethys publishes. That list also names the
  remastered books the Foundry notice leaves out (see "Known gaps").

It reaches PF_Helper through the FoundryVTT pf2e system and Archives of
Nethys, named above.

PF_Helper contributes no game content of its own. To the extent its cleaned,
re-formatted copy of the Licensed Material is Adapted Licensed Material, it is
offered under the ORC License as that licence requires. PF_Helper asks for no
credit for it; credit the works listed above.

**Reserved Material.** PF_Helper has none of its own. The Foundry notice
describes the publishers' Reserved Material as follows:

> Reserved Material elements in this product include all elements designated
> as Reserved Material under the ORC License. To avoid confusion, such items
> include: All trademarks, registered trademarks, proper nouns (characters,
> deities, locations, etc., as well as all adjectives, names, titles, and
> descriptive terms derived from proper nouns), artworks, characters,
> dialogue, locations, organizations, plots, storylines, and trade dress.

**Expressly Designated Licensed Material.** None.

## Open Game License notice

For the content its publishers license under the Open Game License:

- [`licenses/OpenGameLicense.foundry-pf2e.md`](licenses/OpenGameLicense.foundry-pf2e.md)
  is a complete copy of the Open Game License Version 1.0a with the Section 15
  COPYRIGHT NOTICE of the FoundryVTT pf2e system, copied unchanged.
- [`licenses/aon-ogl-section-15.txt`](licenses/aon-ogl-section-15.txt) is the
  Section 15 COPYRIGHT NOTICE that Archives of Nethys publishes.

PF_Helper adds no Open Game Content of its own. The Open Game Content in the
index is the game-mechanics content that those two sources publish under the
Open Game License; Product Identity, as that licence defines it, is not Open
Game Content.

[`licenses/README.md`](licenses/README.md) records where each of those files
was copied from and when.

## Known gaps and open questions

- **The upstream credit lists are incomplete or dated.** The Foundry notice
  files were last changed upstream on 2024-11-09. They do not credit Monster
  Core, for one, and list some authors as "TBD". The Archives of Nethys list
  is fuller but is published as an OGL Section 15; that page carries no ORC
  notice. The copies here are snapshots and go stale as books are released.
- **Some entries carry no licence mark.** Every entry taken from a Foundry
  compendium document is marked `ORC` or `OGL`; the entries made from Foundry
  journal pages (102 when they were added, 2026-12-08) are not, because a
  journal names no book and no licence. An Archives of Nethys entry is marked
  only when the site links it to its other edition; the rest are served with
  the licence unknown. When this was measured (2026-12-07) that was 2,268 of the 5,372
  Archives of Nethys entries in the index, against none of the 25,014 from
  Foundry. Legacy and remastered text are still served side by side wherever
  a legacy entry has no remastered replacement, and for those unmarked entries
  nothing says which is which.
- **An index built before the mark was added serves no marks at all** until it
  is rebuilt with `pf-helper ingest`.
- **Setting material.** Neither the ORC License nor the OGL licenses Paizo's
  trademarks, proper nouns or setting text (deities, places, organisations),
  and some indexed entries contain them. The FoundryVTT pf2e system uses that
  material under its own agreement with Paizo, which does not extend to
  PF_Helper. The Community Use Policy lets non-commercial projects
  "descriptively reference" such names; whether it covers the passages of
  setting text that appear inside indexed entries has not been established.
- **Display.** A Discord embed or an MCP tool result cannot hold all of these
  notices. The Paizo notice above is carried in full, with the contact link,
  by each of the two: the bot's `/about` command shows it, and the MCP
  server's instructions, sent once per session, include it. A reply that shows
  rules text carries a one-line footer and a link here, and the MCP server's
  instructions point here too. The ORC and OGL notices are not carried in
  either; they are reached through that link. The ORC License
  asks for its notices "in a reasonable manner based on the medium, means, and
  context"; the OGL says "You MUST include a copy of this License with every
  copy of the Open Game Content You Distribute". Whether a link meets the
  second has not been established.
- **Archives of Nethys' own terms.** Its licences page states the terms for
  Paizo's content but none for reuse of the site's own compilation or search
  index. PF_Helper has not asked for permission.
