# PF_Helper Roadmap

PF_Helper is a Pathfinder Second Edition (Remastered) assistant: it ingests rules
content from the FoundryVTT pf2e compendium and Archives of Nethys, indexes it
locally (SQLite FTS5), and serves it to **Claude** (MCP server) and **Discord**
(bot with `/lookup`, `/search`, `/ask`). The goal is to help GMs and players
learn the rules and plan characters, sessions, and campaigns.

This roadmap sequences the findings from the 2026-07-02 codebase review
(issues #9–#46) plus previously deferred work into releases. Each phase has a
matching GitHub milestone, so `gh issue list --milestone "<name>"` shows the
live status of any phase.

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
PR #8 (pluggable `/ask` provider via LiteLLM) is open and should land before
Phase 2 touches the answer service.

---

## Phase 0 — Stability & safe installs (milestone `v0.1.1`)

*Nothing should destroy user data, and a fresh install should just work.*

| Issue | Summary |
|---|---|
| #15 | Atomic index builds — failed ingest must not destroy the old DB or leave an empty one that passes every check |
| #11 | config.toml: emit valid TOML for control chars; never silently wipe a corrupt config (can lose the bot token) |
| #39 | `pf-helper setup`: catch ingest failures with one-line remediation; reject empty Discord tokens |
| #38 | Bot install: document `uv tool install ".[bot]"`; friendly ImportError on `pf-helper bot` |
| #40 | `pf-helper register`: resolve Windows `.cmd` shims, handle errors, register at `--scope user` |
| #41 | Packaging: lower `requires-python` to 3.12, declare pydantic, add version bounds |
| #12 | Replace stale `pf-helper-ingest` strings in tool docstring, server log, bot message |
| #43 | ORC / Paizo / AON / FoundryVTT attribution (legal prerequisite for any public bot) |

**Exit criteria:** a fresh `pipx`/`uv tool` install on Python 3.12 completes
`pf-helper setup` end-to-end; killing ingest mid-run leaves the previous index
intact; attribution ships in README + `LICENSE-CONTENT`.

## Phase 1 — Content integrity (milestone `v0.2`)

*Fix everything that corrupts or omits indexed text, then rebuild once.*
All of these change ingest output, so they batch into a single index rebuild
and can be verified together with a before/after corpus diff.

| Issue | Summary |
|---|---|
| #20 | Filter or label ~2,800 superseded legacy AON docs (remaster-first, principle 2) |
| #16 | `@Damage` cleaning: spanning regex, labelled residue, multi-instance damage |
| #17 | Inline rolls: `[[/act`, `[[/gmr`, brace formulas, `{Label}` suffixes (262 docs) |
| #18 | Resolve `@Localize` from Foundry lang files — 60 monster abilities currently index empty |
| #19 | Table-cell separators — Earn Income and other core tables are unreadable |
| #24 | Resolve `@Embed` references instead of deleting them (74 docs) |
| #23 | Recategorize class features; ingest Foundry journals (Remaster Changes, GM Screen) |
| #26 | Stat extraction: other speeds, basic-save qualifier, price per-unit |
| #21 | AON fetch error handling + 10k-cap pagination (feats at 8,390 and growing) |
| #22 | Warn on zero Foundry entries / count skipped files |
| #25 | Build perf: chunked inserts, lxml parser |
| #42 | Document Foundry clone footprint; blobless/sparse clone |

**Exit criteria:** corpus scan shows zero surviving enricher syntax
(`@Damage`, `[[/`, `]{`), zero empty-text entries, and every AON entry either
remaster-current or explicitly flagged `legacy`; rebuild documented and
measurably faster.

## Phase 2 — Serving reliability (milestone `v0.3`)

*Make the MCP server and bot robust under real, concurrent, adversarial use.*
Land PR #8 first — several of these touch the answer service it refactors.

| Issue | Summary |
|---|---|
| #9  | `get_entry` by id; disambiguate duplicate names instead of arbitrary row |
| #10 | Validate index DB on open; fix `configure()` leak/lock |
| #27 | Cap total embed size at Discord's 6,000-char limit |
| #28 | Never cache/serve empty LLM answers |
| #29 | Bot: shared retriever/cache/engines, close connections, `asyncio.to_thread` for SQLite |
| #30 | Rate-limit `/ask`; restrict `fresh:True` (protects operator quota, principle 5) |
| #31 | Bot error handling: tree-level handler, guild-id validation, operator-vs-user error wording |
| #34 | Fix guild/global command-sync duplicates |
| #35 | Answer-cache sweep, engine provenance, query-log rotation |
| #36 | Prompt-injection delimiters + "no sources" warning on ungrounded answers |

**Exit criteria:** a public-guild bot survives concurrent spam without blocking
the event loop, leaking connections, exceeding embed limits, or letting one
user drain the operator's quota; corrupt/stale DBs produce a "run
`pf-helper ingest`" message instead of tracebacks.

## Phase 3 — Search & discovery (milestone `v0.4`)

*From "keyword search" to "find exactly what I need".* This is the foundation
the Phase 4 planning features build on.

| Issue | Summary |
|---|---|
| #13 | FTS quality: bm25 name weighting, `snippet()` excerpts, AND-first matching, drop `raw_json` from hits |
| #14 | Structured filters (level/traits/rarity/source), traits in hits, pagination, browse tool |
| #32 | Discord: category choices + name autocomplete |
| #33 | Discord: paginate long entries/answers (wire up or remove `split_message`) |

**Exit criteria:** "level 3–5 fire spells", "uncommon dwarf feats", and "list
all conditions" are single tool calls; Discord users get autocomplete and
never lose truncated text.

## Phase 4 — GM & player toolkit (milestone `v0.5`)

*The features that make PF_Helper a planning assistant, not just a lookup.*

| Issue | Summary |
|---|---|
| #44 | MCP tools: `dc_by_level`, `encounter_budget`, treasure-by-level, earn income, dice roller |
| #37 | Discord: `/roll`, `/dc`, `/condition`, `/encounter` (all local, zero LLM cost) |
| #45 | Character build planning: prerequisites + spell-tradition columns, browse by class/tradition/level |
| #46 | MCP prompts: encounter prep, session prep, character concept → build plan |

**Exit criteria:** a GM can budget and populate an encounter, and a player can
enumerate legal feat/spell choices for a class + level, without the LLM
recalling a single table from training data.

---

## Beyond v0.5 (unscheduled)

Previously designed-for or deferred; promote to a milestone when reached:

- **Distribution:** PyPI/pipx publish, Docker image, prebuilt-index download
  (skip the Foundry clone entirely), OS-keyring token storage.
- **Retrieval:** vector/hybrid retrieval behind the existing `Retriever`
  interface; semantic (embedding) answer cache; cache-tuning harness consuming
  the query log (spec: `docs/superpowers/specs/2026-05-31-cache-tuning-harness-future.md`).
- **Links:** equipment exact AON links; better join keys to raise
  creature/feat/hazard/action coverage past ~68%.
- **Bot:** per-guild configuration, metered-API-key engine option, opt-in
  usage metrics.
- **Server:** HTTP transport when a concrete client needs it.
- **Campaign memory (exploratory):** persistent campaign/party context
  (party level, house rules, session notes) that `/ask` and the MCP prompts
  can draw on — the largest step toward true session/campaign planning.

## Sequencing notes

- Phases 0 and 1 are both "fix the foundation" and can interleave; everything
  in Phase 1 funnels into **one** index rebuild at the end.
- PR #8 (LiteLLM provider) merges before Phase 2's answer-service work (#28,
  #29, #35, #36) to avoid rebasing that refactor twice.
- #14 (structured filters) blocks #45 (build planning) and informs #44's
  creature filtering; do Phase 3 before Phase 4.
- #43 (attribution) is cheap and legally load-bearing — it ships in Phase 0
  regardless of anything else.
