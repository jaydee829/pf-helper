# PF_Helper Roadmap

PF_Helper is a Pathfinder Second Edition (Remastered) assistant: it ingests rules
content from the FoundryVTT pf2e compendium and Archives of Nethys, indexes it
locally (SQLite FTS5), and serves it to **Claude** (MCP server) and **Discord**
(bot with `/lookup`, `/search`, `/ask`). The goal is to help GMs and players
learn the rules and plan characters, sessions, and campaigns.

This roadmap sequences the findings from the 2026-07-02 codebase review
(issues #9–#46) plus previously deferred work into releases. Each phase has a
matching GitHub milestone, so `gh issue list --milestone "<name>"` shows the
live status of any phase. Hosting on Google Cloud runs alongside the phases as
its own track (see "Hosting track").

Last updated 2026-12-08.

## Guiding principles

1. **Deterministic data beats LLM recall.** Anything that is a table lookup
   (DCs, XP budgets, treasure) should be a tool, not a prompt.
2. **Remaster-first.** Legacy (pre-remaster) content must be filtered or
   clearly labeled — never silently mixed with current rules.
3. **The index is the product.** Text-cleaning bugs and silent ingest failures
   corrupt every answer downstream; content integrity outranks features.
4. **Turnkey or bust.** `pf-helper setup` on a fresh machine (Windows, macOS,
   Linux, small VPS) must succeed or fail with a one-line remediation.
5. **The bot runs on someone's quota.** Every Discord-facing feature needs
   abuse protection and zero-LLM-cost paths where possible.

## Where we are (v0.1)

Shipped across PRs #1–#7: FTS5 index over Foundry + AON content (~33k entries),
MCP server (`search`, `get_entry`) registered with Claude Desktop/Code, Discord
bot with fuzzy-cached LLM answers on the Claude Agent SDK, AON deep links
(~68% exact), and a turnkey CLI (`setup`/`register`/`serve`/`bot`/`ingest`).

Since the review:

- **PR #8:** pluggable `/ask` provider. Claude on the Agent SDK stays the
  default; any OpenAI-compatible endpoint can be configured instead (see
  `docs/ask-providers.md`). Also fixed #28.
- **PR #48:** MCP server migrated to `mcp` 2.x; CI and automated PR review added.
- **PR #49:** `/ask` can no longer read files on the host.
- **PR #50:** atomic index builds (#15).
- **PR #51:** CI reviews the real PR diff and runs pytest on Windows.
- **PRs #54–#67 (2026-12-07):** index validation, packaging, bot reliability and
  rate limits, attribution and the MIT licence, HTTP transport, the container
  image, legacy-content filtering with licence markers and former-name aliases,
  `/about`, and the first Google Cloud deployment. The MCP server is live on
  Cloud Run; see the hosting track.

---

## Phase 0 — Stability & safe installs (milestone `v0.1.1`)

*Nothing should destroy user data, and a fresh install should just work.*

| Issue | Summary |
|---|---|
| #15 | ✅ Done (PR #50). Atomic index builds — failed ingest must not destroy the old DB or leave an empty one that passes every check |
| #11 | config.toml: emit valid TOML for control chars; never silently wipe a corrupt config (can lose the bot token) |
| #39 | `pf-helper setup`: catch ingest failures with one-line remediation; reject empty Discord tokens |
| #38 | Bot install: document `uv tool install ".[bot]"`; friendly ImportError on `pf-helper bot` |
| #40 | `pf-helper register`: resolve Windows `.cmd` shims, handle errors, register at `--scope user` |
| #41 | ✅ Done (PR #55). Packaging: lower `requires-python` to 3.12, declare pydantic, add version bounds |
| #12 | Replace stale `pf-helper-ingest` strings in tool docstring, server log, bot message |
| #43 | ✅ Done (PR #56). ORC / Paizo / AON / FoundryVTT attribution (legal prerequisite for any public bot); the project's code is MIT |

**Exit criteria:** a fresh `pipx`/`uv tool` install on Python 3.12 completes
`pf-helper setup` end-to-end; killing ingest mid-run leaves the previous index
intact; attribution ships in README + `LICENSE-CONTENT`.

## Phase 1 — Content integrity (milestone `v0.2`)

*Fix everything that corrupts or omits indexed text, then rebuild once.*
All of these change ingest output, so they batch into a single index rebuild
and can be verified together with a before/after corpus diff.

| Issue | Summary |
|---|---|
| #20 | ✅ Done (PRs #65, #67). Superseded legacy AON docs dropped (2,719); old names kept as aliases; 126 legacy class features with no remastered counterpart kept, marked OGL and pointed at their remastered class |
| #59 | ✅ Done (PR #65). Carry the ORC/OGL licence marker through to served entries |
| #16 | `@Damage` cleaning: spanning regex, labelled residue, multi-instance damage |
| #17 | Inline rolls: `[[/act`, `[[/gmr`, brace formulas, `{Label}` suffixes (262 docs) |
| #18 | Resolve `@Localize` from Foundry lang files — 60 monster abilities currently index empty |
| #19 | Table-cell separators — Earn Income and other core tables are unreadable |
| #24 | ✅ Done (PR #86). `@Embed` replaced by the embedded document's text in item entries, resolved from the pack tree (82 entries, 102 embeds, none unresolved; 16 had no text at all); journal pages name the entries they embed instead of repeating them (30 Classes pages, 497 embeds); id-only links read as the document's name |
| #23 | ✅ Done (PR #85). Foundry class features (866) moved from `feat` to `class-feature` and ancestry features (56) to `ancestry`; 456 AON class features that Foundry supplies for the same class dropped; 102 pages of four Foundry journals (Remaster Changes, GM Screen, Classes, Ancestries) indexed as `rules` |
| #26 | ✅ Done (PR #86). Stat header keeps other speeds, the basic-save qualifier and the price batch, plus speed, AC, HP and all-saves notes, sustained durations, non-save defenses and hazard Stealth proficiency (5,776 headers) |
| #21 | ✅ Done (PRs #80, #88). Every AON category is read to the end with `search_after` (feat is at 9,081); a count short of the total AON reports stops the build; cache files are written whole or not at all, and a damaged one is reported and fetched again |
| #22 | ✅ Done (PR #85). A missing packs folder or zero Foundry entries stops the build; skipped files and documents are counted by reason in the build output |
| #25 | ✅ Done (PR #88), without lxml, which measured slower through Beautiful Soup. Entries stream into the index 1,000 at a time in one transaction; pack files are read eight at a time; descriptions without a table become text without a parse tree. Measured build 281 s to 39 s, peak memory 357 MB to 163 MB, same index |
| #42 | ✅ Done (PR #88). Shallow, blobless, sparse clone of `packs/` and `static/lang/`: 49 MB to download and 470 MB on disk, from 105 MB and 640 MB; existing clones are narrowed in place; footprint documented in the README |
| #87 | ✅ Done (PR #89). Creature and hazard entries have their text, built from the notes and the embedded items Foundry keeps it in: a creature's description, abilities, Strikes and spell lists by rank (6,568 of 6,570; median 2,086 characters, largest 10,989), a hazard's description, disable, reactions, routine, attacks and reset (all 1,264). Glossary abilities (Grab, Knockdown) are given by name, as a printed statblock gives them. The creature header gains senses, hardness, immunities, weaknesses, resistances, languages, skills, ability modifiers and gear; the hazard header gains complexity, saves, hardness and defences, and shows Stealth as a DC or a modifier. Index 226 MB to 253 MB. 205 entries still have no text because Foundry has none (199 items that are a name and a price, 3 rituals, 2 creatures, 1 glossary ability); the build output counts them |

**Exit criteria:** corpus scan shows zero surviving enricher syntax
(`@Damage`, `[[/`, `]{`), no entry without text except the 205 for which Foundry
has none (counted in the build output), and every AON entry either
remaster-current or explicitly flagged `legacy`; rebuild documented and
measurably faster.

## Phase 2 — Serving reliability (milestone `v0.3`)

*Make the MCP server and bot robust under real, concurrent, adversarial use.*
PR #8 has landed, so the answer-service items are unblocked.

| Issue | Summary |
|---|---|
| #9  | ✅ Done (PR #82). `get_entry` by id; disambiguate duplicate names instead of arbitrary row |
| #10 | ✅ Done (PR #54). Validate index DB on open; fix `configure()` leak/lock |
| #27 | ✅ Done (PR #65). Cap total embed size at Discord's 6,000-char limit |
| #28 | ✅ Done (PR #8). Never cache/serve empty LLM answers |
| #29 | ✅ Done (PR #57). Bot: shared retriever/cache/engines, close connections, `asyncio.to_thread` for SQLite |
| #30 | ✅ Done (PR #57). Rate-limit `/ask`; restrict `fresh:True` (protects operator quota, principle 5) |
| #31 | ✅ Done (PR #57). Bot error handling: tree-level handler, guild-id validation, operator-vs-user error wording |
| #34 | ✅ Done (PR #93). Fix guild/global command-sync duplicates |
| #35 | ✅ Done (PR #94). Answer-cache sweep, engine provenance, query-log rotation |
| #36 | ✅ Done (PR #95). Prompt-injection delimiters + "no sources" warning on ungrounded answers |
| #90 | ✅ Done (PR #95). `/ask` engines receive the stat header; per-entry cut raised from 1,500 to 8,000 characters |

**Exit criteria:** a public-guild bot survives concurrent spam without blocking
the event loop, leaking connections, exceeding embed limits, or letting one
user drain the operator's quota; corrupt/stale DBs produce a "run
`pf-helper ingest`" message instead of tracebacks.

## Phase 3 — Search & discovery (milestone `v0.4`)

*From "keyword search" to "find exactly what I need".* This is the foundation
the Phase 4 planning features build on.

| Issue | Summary |
|---|---|
| #13 | ✅ Done (PRs #71, #98). FTS quality: bm25 name weighting, `snippet()` excerpts, AND-first matching, drop `raw_json` from hits; the entry a question names ranks first |
| #14 | ✅ Done (PR #100). Structured filters (level/traits/source), traits in hits, pagination with a total, `list_entries` browse tool. |
| #101 | ✅ Done (PR #105). Rarity is a trait on Foundry entries too, so "uncommon dwarf feats" can be filtered |
| #45 | ✅ Done (PR #110). Character build planning as single `list_entries` calls: a spell's traditions are among its traits (1,313 spells; focus spells and rituals have none), a feat's prerequisites are in its header (4,075 feats) and on its listing row, and `/browse` shows them. No new columns, tool or bot commands: traits, the header and `list_entries` already serve |
| #102 | ✅ Done (PR #107). Spell headers: write the casting cost as `[Two Actions]`, not `Cast: 2` |
| #103 | ✅ Done (PR #109). Discord `/search` takes the level, trait and source filters from #14 (traits and books suggested from memory; impossible filters refused privately) and says how many matched in all; `/browse` lists by the same filters, as `list_entries` does |
| #104 | ✅ Done (PR #108). Find a misspelt word (`firebal`, `grappel`, `suddden charge`, `how does grappel work`): a word no entry holds is searched as the closest word of an entry's name, and `corrected_query` says so |
| #32 | ✅ Done (PR #97). Discord: category choices + name autocomplete |
| #33 | ✅ Done (PR #97). Discord: paginate long entries/answers (wire up or remove `split_message`) |
| #91 | ✅ Done (PR #99). Weapon, armour and shield statistics in equipment headers (1,379 entries: damage, hands, range, reload, group, traits with values; AC bonus, Dex cap, penalties, Strength; Hardness, HP and BT; base item and runes); action glyphs in descriptions written as their cost (`[Two Actions]`, not `2`; 10,082 glyphs); hazard BT, creature shields, Strike bonuses on later attacks, elite/weak flag |

**Exit criteria:** "level 3–5 fire spells", "uncommon dwarf feats", and "list
all conditions" are single tool calls; Discord users get autocomplete and
never lose truncated text.

## Phase 4 — GM & player toolkit (milestone `v0.5`)

*The features that make PF_Helper a planning assistant, not just a lookup.*

| Issue | Summary |
|---|---|
| #44 | ✅ Done (PR #114). MCP tools `dc_by_level`, `encounter_budget`, `treasure_by_level`, `earn_income` and `roll`, over pure functions in `pf_helper/gm/` (Remaster tables checked against Archives of Nethys, each result citing its rule; own dice parser with caps, keep-highest/lowest and fortune/misfortune). They need no index. #37 builds its Discord commands on the same functions |
| #37 | ✅ Done (PR #PRNUM). Discord `/roll` (every die shown, fortune and misfortune), `/dc` (level, spell rank or proficiency; fixed choices for the adjustment), `/condition` (`/lookup` held to conditions) and `/encounter` (XP per participant, total, threat and the budgets; creatures and hazards by level, or by exact name looked up in the index and never guessed). All local, no LLM, over `pf_helper/gm/`; each reply cites its rule |
| #46 | ✅ Done (PR #113). MCP prompts `encounter_prep`, `session_prep` and `build_plan`: each walks the model through the task with the tools (the #44 calculators by name, `list_entries` for the legal feats and spells) and tells it to take every number from a tool result. Not yet tried in a real client's prompt picker |

**Exit criteria:** a GM can budget and populate an encounter, and a player can
enumerate legal feat/spell choices for a class + level, without the LLM
recalling a single table from training data.

---

## Hosting track — Google Cloud deployment

*Run the bot always-on and make the MCP server reachable remotely, without
changing how PF_Helper works locally.* Design spec:
`docs/superpowers/specs/2026-12-06-gcp-deployment-design.md`. This track has no
milestone; it runs alongside the phases above and depends on a few of their
issues.

| Step | Work | Status |
|---|---|---|
| H0 | `/ask` cannot read host files (PR #49) | ✅ Done |
| H1 | Pluggable `/ask` provider (PR #8) | ✅ Done |
| H2 | Core hosting features: `serve --transport http` with a bearer token, separate state directory, `/ask` concurrency cap sized from host memory, Discord token dropped from the environment | ✅ Done (PRs #57, #61, #62) |
| H3 | Generic `Dockerfile` with `mcp` and `bot` targets, index baked in at build time | ✅ Done (PR #63) |
| H4 | MCP server on Cloud Run | ✅ Done 2026-12-07 (PR #64): live, and verified from Claude Code and a claude.ai connector |
| H5 | `deploy/gcp/`: bootstrap script, secret-fetching entrypoint, bot on an e2-micro VM | **Run for real on 2026-12-07 and working** (defect found on the way fixed in PR #77): the bot is online from the VM and the owner has used `/about`, `/lookup`, `/search` and `/ask`. Not fully verified. Still unverified: rollback, secret rotation, IAP SSH, memory headroom during asks and under sustained use, the registry-outage fallback, stop-signal handling, a restart by the deploy identity, and the Artifact Registry cleanup policy (`deploy/gcp/README.md`, "Not yet verified"). The PC bot is still to be retired |
| H6 | Deploy workflow, weekly index refresh, runbook | **Set up and run for real once by hand on 2026-12-07, and working** for the MCP server: the owner's GitHub setup is done except the image cleanup policy, and a manually started, approved run deployed through the pipeline with the index gate and smoke test passing. The unattended weekly refresh has not fired yet; the first is the next Monday at 09:17 UTC and should be checked. Also unverified: a push-triggered deploy, a failing gate, rollback (`deploy/gcp/README.md`, step 9). The bot's deploy job is not built yet |

H4 needs only the MCP parts of H2 and H3, so the MCP server can go live before
the bot.

Issues from the phases above that this track depends on:

| Issue | Needed before | Why |
|---|---|---|
| #41 | H3 | ✅ Done. pydantic is used but undeclared; a clean container install must not rely on it arriving transitively |
| #10 | H4 | ✅ Done. HTTP transport can dispatch tools concurrently; the `configure()` lock and connection leak matter once it does |
| #43 | H4 | ✅ Done. Attribution is a prerequisite for serving rules text from a public endpoint |
| #20 | H4 | ✅ Done. A public endpoint should not serve superseded legacy text beside its remaster replacement |
| #59 | H4 | ✅ Done. The OGL asks that Open Game Content be identified as such |
| #29 | H5 | ✅ Done. An always-on bot must not block the event loop or leak connections |
| #30 | H5 | ✅ Done. The concurrency cap protects memory; per-user rate limiting is still needed to protect the operator's quota |
| #31 | H5 | ✅ Done. Errors on an unattended host must not crash the bot or leak operator guidance |

The index is built in CI and baked into the image, so nothing in Phase 1
blocks this track; a content fix reaches the hosted bot on the next image build.

**Exit criteria:** the bot answers `/lookup`, `/search` and `/ask` from the VM
with the PC switched off; `search` and `get_entry` work from Claude Code and a
Claude Desktop connector; a request without the token gets `401`; no secret is
stored in the repo, an image or instance metadata.

---

## Beyond v0.5 (unscheduled)

Previously designed-for or deferred; promote to a milestone when reached:

- **Distribution:** PyPI/pipx publish, prebuilt-index download (skip the
  Foundry clone entirely), OS-keyring token storage. The Docker image moved
  to the hosting track.
- **Retrieval:** vector/hybrid retrieval behind the existing `Retriever`
  interface; semantic (embedding) answer cache; cache-tuning harness consuming
  the query log (spec: `docs/superpowers/specs/2026-05-31-cache-tuning-harness-future.md`).
- **Links:** equipment exact AON links; better join keys to raise
  creature/feat/hazard/action coverage past ~68%.
- **Bot:** per-guild configuration, opt-in usage metrics.
- **Campaign memory (exploratory):** persistent campaign/party context
  (party level, house rules, session notes) that `/ask` and the MCP prompts
  can draw on — the largest step toward true session/campaign planning.

## Sequencing notes

- Phases 0 and 1 are both "fix the foundation" and can interleave; everything
  in Phase 1 funnels into **one** index rebuild at the end.
- PR #8 (pluggable `/ask` provider) has merged, so Phase 2's remaining
  answer-service work (#35, #36) can start.
- The hosting track pulled #41, #10 and #43 ahead of their phases for the MCP
  server, and #29, #30 and #31 for the bot. All six are done; the rest of
  Phases 0 and 2 can follow the move.
- #14 (structured filters) blocks #45 (build planning) and informs #44's
  creature filtering; do Phase 3 before Phase 4.
- #43 (attribution) is cheap and legally load-bearing — it ships in Phase 0
  regardless of anything else.
