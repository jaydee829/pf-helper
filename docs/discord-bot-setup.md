# PF_Helper Discord Bot — Setup & Live Test

A step-by-step guide to get the bot running and verify it, assuming you've
**never set up a Discord bot before**. Should take ~15 minutes.

The bot has nine slash commands:
- `/lookup <name>` — look up one rules entry (instant, local, no AI). As you
  type the name, Discord suggests entries that start with it, each with its
  category (`Grab (action)`, `Grab (trait)`); pick one to get exactly that
  entry. You can also ignore the suggestions and type a name out: when several
  entries share it, the bot shows the likeliest one and lists the others, and a
  misspelt name gets "did you mean" suggestions.
- `/search <query>` — search the rules (instant, local, no AI). The reply shows
  the six best matches and, when there are more, how many matched in all. A
  misspelt word that is in no entry (`firebal`) is searched as the word it
  most likely means, and the reply starts by saying what was searched for.
- `/browse` — list the entries of a category, a level range, a set of traits or
  a book, ten to a page, by level and then by name (instant, local, no AI).
  It shows names, levels, traits and books, and what a feat requires, not
  rules text.
- `/condition <name>` — `/lookup` held to conditions, the category most asked
  for at a table. Discord suggests conditions as you type.
- `/roll <expression>` — roll dice (instant, local, no AI, no rules index
  needed): `2d6+3`, `d20+7`, `4d6kh3` (keep the highest 3), `2d20kl1` (keep the
  lowest). The reply is public and shows every die, the ones dropped struck
  through, the modifier and the total. `fortune` rolls the expression's one d20
  twice and keeps the higher (`fortune`) or the lower (`misfortune`).
- `/dc` — a DC from the GM Core tables (instant, local, no AI, no rules index
  needed). Give exactly one of `level` (0 to 25), `spell_rank` (1 to 10) or
  `proficiency` (a simple DC: untrained to legendary). `adjustment` is a
  difficulty (`hard`, `very easy`, …) or the subject's rarity; left out, the
  reply lists what every adjustment would make of the DC. A simple DC takes none.
- `/encounter <party_level>` — price an encounter against the party's XP budget
  (instant, local, no AI): the XP of each creature and hazard, the total, the
  threat it amounts to, and the budgets of every threat for comparison.
  See [the lists of `/encounter`](#the-lists-of-encounter) below.
- `/ask <question>` — natural-language rules answer (uses Claude on your
  subscription).

`/roll`, `/dc` and `/encounter` name the rule each number comes from (the rule,
its book and a link to its Archives of Nethys page). A mistake in what you
typed, such as dice that cannot be read, is explained in a reply only you can see.

`/lookup`, `/search` and `/browse` take an optional `category`. Discord suggests the
categories as you type (there are more of them than Discord allows as a fixed
list); something that is not a category, such as `spel`, is refused with a
private message that lists them, rather than being ignored. With a category
chosen, `/lookup` suggests names from that category only.

`/search` and `/browse` also take these filters, all optional. An entry has to
meet every one that is given:

| Option | What it takes | Example |
|---|---|---|
| `min_level`, `max_level` | Whole numbers from -1 to 30: the level, or the rank of a spell. Either can be given alone. With either one set, entries that have no level are left out. | `min_level:3 max_level:5` |
| `traits` | One or more traits, with commas between them (Discord has no option that takes a list). The entry must have all of them. Discord suggests traits as you type, and after each comma. Rarity is a trait too, a class is a trait of its feats, and a tradition (`arcane`, `divine`, `occult`, `primal`) is a trait of its spells. | `traits:fire, concentrate` |
| `source` | The book. Discord suggests the books in the index as you type, biggest first. "Player Core" and "Pathfinder Player Core" are the same book. | `source:Player Core` |
| `page` (`/browse` only) | Which page of the list to show. | `page:2` |

So `/search query:bolt category:spell max_level:3 traits:fire` searches the fire
spells of rank 3 and below, and `/browse category:feat traits:uncommon, dwarf`
lists the uncommon dwarf feats. `/browse` needs at least one of `category` and
the filters. Listing is a command of its own, rather than `/search` with the
text left out, because Discord asks for required options first: `query` would
have to become optional, and every ordinary search would then start by
picking it.

A filter that cannot be meant is refused with a message only you can see,
before anything is searched: a `min_level` above the `max_level`, a `traits`
that holds no trait (`,`), and a trait or book that nothing in the index has
(`fier`, `Player Cor`), with the closest real one suggested. Everything wrong
is reported in one reply.

The bot reads the list of traits and books once, when it starts (it logs how
many it read and how long that took), and suggests and checks them from memory
after that. If that read fails, the bot logs a warning and the filters still
work, without suggestions and without the check.

### The lists of `/encounter`

`/encounter` takes `party_level` (1 to 20), `party_size` (default 4) and three
optional lists: `creatures`, `hazards` (simple hazards) and `complex_hazards`.
With no list it shows the party's budgets alone.

A list is items with commas between them. An item is:

- a level: `3`, `-1`;
- or the exact name of a creature (of a hazard, in the two hazard lists), which
  the bot looks up in the rules index for its level: `goblin warrior`. Case
  does not matter. Discord suggests names for the item being typed;
- either one with a count: `2x 3`, `2x goblin warrior`, `goblin warrior x2`.

So `/encounter party_level:3 creatures:2x goblin warrior, ogre warrior, 4
hazards:2` is two Goblin Warriors, an Ogre Warrior, a level 4 creature and a
level 2 simple hazard. Levels alone work when the rules index is not available.

The bot never guesses at a name. One that no creature has is refused, in a
reply only you can see, with the closest names; so is a name shared by
creatures of different levels (two from different adventures), with the level
of each. Type the level instead. A name shared by creatures of one level (a
legacy creature and its remaster) is taken as that level. A creature or
hazard more than 4 levels from the party has no XP in the rules: it is listed
without one and left out of the total, and when it is above the party no threat
is given.

The reply is public, like the other commands'. To keep an encounter from your
players, run it in a channel they cannot see.

An entry or an answer too long for one Discord embed continues in up to two
further messages, split between paragraphs. Past that (about 12,000
characters) the last message says the text was cut short, with a link to the
full entry on Archives of Nethys.
- `/about` — what the bot is, Paizo's Community Use Policy notice, a contact
  link and a link to the licences and credits. Shown only to the person who
  runs it; works without the rules index and is never rate-limited.

---

## Part 1 — Create the Discord bot (in your browser)

1. Go to **https://discord.com/developers/applications** and log in with your
   Discord account.
2. Click **New Application** (top right). Name it something like `PF Helper`,
   accept the terms, and click **Create**.
3. In the left sidebar, click **Bot**.
4. Click **Reset Token** → **Yes, do it!** → **Copy**. This is your
   **bot token** — a long secret string. **Copy it somewhere safe now; Discord
   only shows it once.** Treat it like a password (anyone with it can control
   the bot). You'll paste it in Part 3.
5. Scroll down to **Privileged Gateway Intents**. You do **not** need any of
   these (Message Content, etc.) — slash commands work without them. Leave them
   off.
6. *(Suggested)* Left sidebar → **General Information** → **Description**.
   This text appears in the bot's profile when someone clicks it in Discord.
   Paste Paizo's Community Use Policy notice there, so the profile carries it
   as well as `/about`:

   > PF_Helper uses trademarks and/or copyrights owned by Paizo Inc., used
   > under Paizo's Community Use Policy (paizo.com/licenses/communityuse). We
   > are expressly prohibited from charging you to use or access this content.
   > PF_Helper is not published, endorsed, or specifically approved by Paizo.
   > For more information about Paizo Inc. and Paizo products, visit paizo.com.

   Paste it whole and unedited: the policy gives this wording and no shorter
   form. If you named your application something other than PF_Helper, put
   that name in both places. Discord allows 400 characters in this field
   ([Discord's developer docs](https://github.com/discord/discord-api-docs/blob/main/developers/discovery/best-practices.mdx),
   "App General Information Description"; its OpenAPI spec gives the same
   `maxLength`, checked 2026-12-07). The notice is 364 characters with the
   name PF_Helper, so it fits, with no room left for a contact link; `/about`
   shows that. A longer application name can push it past the limit.

## Part 2 — Invite the bot to your server

1. Left sidebar → **OAuth2** → **URL Generator**.
2. Under **Scopes**, check **`bot`** and **`applications.commands`**.
3. A **Bot Permissions** box appears below. Check **Send Messages** and
   **Embed Links** (that's all it needs).
4. Copy the **Generated URL** at the bottom, paste it into a new browser tab,
   choose your Discord server, and click **Authorize**.
5. The bot now appears in your server's member list (offline until you run it
   in Part 4).

## Part 3 — Get your Server ID (recommended)

This makes the slash commands appear **instantly**. (Without it, Discord can
take up to an hour to show them.)

1. In Discord: **User Settings** (gear icon) → **Advanced** → turn on
   **Developer Mode**.
2. Right-click your **server icon** (left edge) → **Copy Server ID**. That long
   number is your **guild ID** for Part 4.

---

## Part 4 — Set up and run the bot (on this PC)

Open **PowerShell** in the project folder (where you cloned PF_Helper).

1. **Install pf-helper with the bot's packages** (one time):
   ```powershell
   uv tool install ".[bot]"
   ```
   This puts a `pf-helper` command on your PATH that includes the bot. The
   `[bot]` part matters: a plain `uv tool install .` installs the MCP server
   only, and `pf-helper bot` then stops with a line telling you to run the
   command above. If you already installed pf-helper without it, running this
   command adds the bot's packages (quit Claude Desktop first if it is using
   pf-helper; Windows will not replace a program that is running).

   *Working on the code instead?* `uv sync --extra bot` installs the bot's
   packages into the project's own environment. Only `uv run` uses that
   environment, so put `uv run` in front of every `pf-helper` command below
   (`uv run pf-helper setup`, `uv run pf-helper bot`).

2. **Run first-time setup** — this builds the rules index, stores your bot
   token in the config file, and optionally registers the MCP server:
   ```powershell
   pf-helper setup
   ```
   When prompted for the Discord bot token, paste the token you copied in Part 1.
   When prompted for your guild/server ID, paste the number from Part 3.
   The token is saved to the config file — you won't need to re-enter it each
   session. (Alternatively, skip this and set `DISCORD_BOT_TOKEN` as an
   environment variable in your shell session instead.)

   `pf-helper setup` also offers to configure the `/ask` LLM provider. The
   default is the Claude Agent SDK (your Claude subscription — no API key). If
   you choose another provider (`openai`, `gemini`, `openrouter`, `ollama` or
   `openai-compatible`), you must also install the `openai` extra and put the
   provider's API key in its environment variable:
   ```powershell
   uv tool install ".[bot,openai]"   # working on the code: uv sync --extra bot --extra openai
   $env:GEMINI_API_KEY = "..."   # or OPENAI_API_KEY, OPENROUTER_API_KEY
   ```
   Keep `bot` in that command: it replaces the set of extras that is
   installed, so `openai` alone would take the bot's packages away.
   Local models via Ollama work without any API key.

   If you press Enter at the token prompt without pasting anything, setup
   skips the Discord settings and saves nothing; run `pf-helper setup` again
   when you have the token.

3. **Sign in to Claude** (needed only for `/ask` — it uses your Claude
   subscription, no API key). You're likely already signed in via Claude Code;
   if `/ask` later says the bot's owner needs to sign it in, run:
   ```powershell
   claude setup-token
   ```
   and export the resulting token:
   ```powershell
   $env:CLAUDE_CODE_OAUTH_TOKEN = "paste-the-setup-token-here"
   ```
   On this machine `claude login` is usually enough and no token is needed.

4. **Run the bot:**
   ```powershell
   pf-helper bot
   ```
   You should see a log line like `Logged in as PF Helper#1234`. The bot is now
   **online** in your server. Leave this window open while you test.
   - If it stops with *"the Discord bot's packages are not installed"*, this
     `pf-helper` was installed without the `[bot]` extra: go back to step 1.
   - If it stops with a line about git, a download or the index, the rules
     index was missing and could not be built; the line says what to fix.
   - Working on the code with `uv run`: if you see a *"file is being used by
     another process"* error, Claude Desktop's background server is holding the
     shared executable — either fully quit Claude Desktop, or run
     `uv run --no-sync pf-helper bot` instead.

To stop the bot, press **Ctrl+C** in that PowerShell window.

---

## Part 5 — Live test checklist

In any channel the bot can see, type each command and confirm the result:

- [ ] **`/lookup Frightened`** → an embed titled **Frightened** (the title is a
      link to Archives of Nethys), with the condition text and a "Full entry on
      AON" link.
- [ ] **`/lookup`, then type `gra` slowly** → a list of suggestions appears
      within a moment, such as **Grab (action)**. Pick one → that entry.
- [ ] **`/lookup Frightened` with `category` typed as `spel`** → a reply only
      you can see, saying `spel` is not a category and listing the real ones.
- [ ] **`/lookup` a creature with a long entry** (an ancient dragon, say) → the
      statblock embed, followed by one or two messages titled
      **… (continued, 2/3)**, ending with the creature's description.
- [ ] **`/search status penalty`** → an embed listing several matching entries,
      each name linking to its AON page, ending with a line such as
      **Showing 6 of 2,390 matches.**
- [ ] **`/search`, pick `query`, type `bolt`, then add `category:spell`,
      `max_level:3` and `traits`** → as you type `fi` under `traits`, Discord
      suggests **fire**; after `fire, c` it suggests **fire, concentrate**.
      The reply lists only fire spells of rank 3 or lower.
- [ ] **`/search heal` with `min_level:5` and `max_level:3`** → a reply only you
      can see, saying `min_level` is above `max_level`.
- [ ] **`/search heal` with `traits` typed as `fier`** → a reply only you can
      see: `fier` is not a trait, did you mean `fire`?
- [ ] **`/browse` with `category:spell` and `source`** → typing `pl` under
      `source` suggests **Pathfinder Player Core**; the reply is titled
      **Entries 1–10 of …** and ends by naming `page:2`. Run it again with
      `page:2` → the next ten.
- [ ] **`/browse` with no options** → a reply only you can see, asking for at
      least one filter.
- [ ] **`/condition`, then type `fr`** → **Frightened (condition)** is
      suggested; pick it → the same embed as `/lookup Frightened`.
- [ ] **`/roll 4d6kh3`** → a public embed titled like **4d6kh3 = 13**, listing
      the four dice with the lowest struck through. **`/roll d20+7` with
      `fortune:fortune`** → two d20s, the lower struck through, and a
      **Rules: Fortune trait (Player Core)** line.
- [ ] **`/roll 2d6+banana`** → a reply only you can see, saying how to write dice.
- [ ] **`/dc level:5`** → **DC 20**, followed by the DC under each adjustment
      and rarity and a **Rules: Level-Based DCs (GM Core)** line.
      **`/dc level:5 adjustment:rare`** → **DC 25**. **`/dc` with no options**
      → a reply only you can see, asking for one of the three.
- [ ] **`/encounter party_level:3 creatures:1, 1, 5`** → **Severe threat: 120
      XP**, a line per kind of creature, the total and the five budgets with
      severe in bold.
- [ ] **`/encounter party_level:1` with `creatures` typed as `2x gob`** →
      Discord suggests creature names; pick **2x Goblin Warrior** → two Goblin
      Warriors at 20 XP each. **`creatures:goblin warior`** → a reply only you
      can see, asking whether you meant **Goblin Warrior**.
- [ ] **`/ask How does flanking work?`** → an answer embed, with a **Sources
      (Archives of Nethys)** field of links and a footer like *answered via
      agent*. (First run may take a few seconds — that's normal.)
- [ ] **Ask the exact same `/ask` question again** → it returns almost
      instantly and the footer now says *answered via cache (agent)*: served
      from the cache, originally written by the agent engine (no Claude usage).
- [ ] **`/lookup Grabbing`** (an AON-only trait) → confirms the AON supplement
      content is reachable through the bot.
- [ ] **`/about`** → a reply only you can see, with what the bot is, Paizo's
      Community Use Policy notice in full, a contact link and a **Licences &
      credits** link.
- [ ] *(Optional)* If you ever hit your Claude rate limit, `/ask` should reply
      with a "try `/lookup` or `/search`" message rather than erroring — and
      `/lookup`/`/search` keep working (they never use Claude).

If all of those behave as described, the bot is verified. 🎉

---

## Troubleshooting

- **Slash commands don't appear:** make sure you provided your guild/server ID
  during `pf-helper setup` (or set `PF_HELPER_DISCORD_GUILD_ID` before running);
  without it they're global and take up to an hour. Try re-running the bot, and
  refresh Discord (Ctrl+R).
- **`/lookup` suggests no names, or none for a rare category:** suggestions
  need the rules index; if the bot started without one there are none (the
  commands say so when run). With a `category` chosen they also rely on a part
  of the index added in a later version: on an older index, short prefixes in
  small categories can come up empty until you rebuild it with
  `pf-helper ingest`. Typing the full name always works.
- **Every slash command shows twice:** the commands are registered both for
  your server and globally. Started with a guild/server ID, the bot fixes this
  itself: it registers the commands in that server and removes its global ones
  (refresh Discord with Ctrl+R if the extra copies linger).
- **Commands are left behind in a server:** the bot only knows the server ID it
  has now, not one it had before, so two changes leave copies it cannot remove:
  - *You changed to a different server ID:* the old server keeps its copies.
  - *You removed the server ID* (to go back to global commands): that server
    keeps its copies and shows the global ones beside them.

  The bot has no command to clear these. Try kicking the bot from that server
  and, if you still want it there, inviting it again (Part 2). The simplest way
  to avoid both is to keep the same server ID once you have set one.
- **Bot shows offline:** the `pf-helper bot` window must stay open; check it for
  an error. Re-check the bot token (re-run `pf-helper setup` if needed).
- **`/ask` says the bot's owner needs to sign it in:** run `claude setup-token`
  and set `CLAUDE_CODE_OAUTH_TOKEN` (Part 4, step 3). `/lookup` and `/search`
  work regardless.
- **`/ask` says it is not set up correctly, or a command says "Something went
  wrong":** the reason is in the `pf-helper bot` window (the log), not in
  Discord. People in the channel only ever see a short neutral message; what to
  fix (a missing API key, a model name, an extra to install) is logged for you.
- **The bot stops at start with `pf-helper bot: ...`:** a setting has a value
  the bot cannot use, and the line names it. A guild/server ID must be digits
  only (Part 3) — a common slip is pasting a channel ID or a stray character.
- **A command says the rules index is not available:** the bot could not open the index when it started; the reason is in its log. Run `pf-helper ingest`, then restart the bot.
- **The bot token leaked** (committed, shared, etc.): go back to the Developer
  Portal → Bot → **Reset Token** to invalidate the old one, then re-run
  `pf-helper setup` to store the new token.

## Limits on `/ask`

`/ask` spends the bot owner's LLM quota (and, on the Claude provider, starts a
program per question), so the bot limits it. The other commands are local and
are never limited.

| Setting (environment variable) | In `config.toml` | Default | What it does |
|---|---|---|---|
| `PF_HELPER_ASK_PER_MINUTE` | `[discord] ask_per_minute` | `3` | `/ask` uses each Discord user may make per minute. `0` = no limit. |
| `PF_HELPER_ASK_PER_HOUR` | `[discord] ask_per_hour` | `20` | `/ask` uses each Discord user may make per hour. `0` = no limit. |
| `PF_HELPER_ASK_CONCURRENCY` | `[ask] concurrency` | `auto` | How many questions the bot answers at the same time. A positive whole number, or `auto`. |

The environment variable wins over the file. A value that is not a number (or
`auto` for the last one) stops the bot at start with a message naming the
setting.

- **Per-user limits.** They count every `/ask`, including ones answered from
  the cache, and they follow the Discord user across servers and DMs. Someone
  over a limit gets a private message saying how long to wait. The counts are
  kept in memory, so restarting the bot resets them.
- **`fresh:True`** skips the answer cache, so every use costs a real LLM call.
  Only members with the **Manage Server** permission may use it; anyone else
  gets a private message asking them to retry without it. It is refused in DMs.
- **Concurrency.** The cap is on questions that are with the LLM. When more
  arrive than the cap allows, the extra ones wait their turn; the person asking
  just sees Discord's "thinking…" for longer. A question answered from the
  cache never waits. With `auto`, the bot sizes the cap once at start:

  1. Take the memory it can count on (Linux only): the smaller of the
     container's memory limit and the machine's available memory, or whichever
     one of the two can be read.
  2. Subtract 150 MiB for the bot itself.
  3. Divide by the cost of one question: 300 MiB on the Claude provider (each
     question starts a Claude program of about 250 MiB), 25 MiB on any other
     provider (no program is started; the cost is one HTTPS connection and the
     conversation).
  4. Keep the result between 1 and 8.

  On Windows and macOS, where that memory cannot be read, `auto` means 2. The
  bot logs the cap and how it got there at start, for example:
  `/ask answers at most 1 question(s) at once (auto: available memory 700 MiB,
  less 150 MiB for the bot, at 300 MiB per question, kept within 1..8)`.
  When both readings exist, the line names the one that was used and shows the
  other.
  A number you set yourself is used as given, with no upper bound.

## Running it long-term

The steps above run the bot only while the PowerShell window is open and only
in that session. To keep it always online, run it on an always-on machine (a
small VPS or a Raspberry Pi): copy the repo there, run `pf-helper setup` to
build the index and store the token, set `DISCORD_BOT_TOKEN` and
`CLAUDE_CODE_OAUTH_TOKEN` as persistent environment variables (or rely on the
config file written by setup), and run `pf-helper bot` under a process manager.
Same commands — only the host differs.

Two things matter more on a host than on your own PC:

| Setting (environment variable) | In `config.toml` | Default | What it does |
|---|---|---|---|
| `PF_HELPER_DATA_DIR` | `data_dir` (top level) | the repo's `data/` folder, or your user data folder for an installed copy | Where the rules index is. The running bot only reads it. |
| `PF_HELPER_STATE_DIR` | `state_dir` (top level) | the data directory | Where the running bot writes: the `/ask` answer cache (`ask_cache.db`) and the query log (`ask_queries.jsonl`). Created if it does not exist. |

- **Read-only index, writable state.** Leave `PF_HELPER_STATE_DIR` unset and
  everything stays in one folder, as before. Set it when the index is somewhere
  the bot cannot write, such as inside a container image or on a read-only
  disk, and point it at a folder that survives restarts (a mounted volume).
  The cache still notices a rebuilt index, wherever it is kept. Building the
  index (`pf-helper ingest`) always writes to the data directory. If the index
  is missing when the bot starts, the bot builds it there.
- **The token does not stay in the environment.** When the bot starts it reads
  `DISCORD_BOT_TOKEN`, keeps it in memory for its connection to Discord, and
  removes the variable from its own environment. The programs it starts later
  (the Claude program that answers `/ask`, `git` for an index build) therefore
  never receive it. This does not change the variable in your shell or service
  definition, and a token stored in `config.toml` is unaffected.

Alternatively, run the bot as a container with the index already inside it:
see [docker.md](docker.md). Either way, run only one bot per Discord token.
