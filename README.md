# PF_Helper

A local [MCP](https://modelcontextprotocol.io) server that gives Claude fast,
accurate access to Pathfinder Second Edition rules, sourced from the
[FoundryVTT PF2e](https://github.com/foundryvtt/pf2e) compendium. Pure
retrieval — Claude reasons; this server searches.

PF_Helper is an unofficial fan project and is not published, endorsed, or
specifically approved by Paizo. See
[Content, licences and attribution](#content-licences-and-attribution).

## Requirements
- Python 3.12+
- [uv](https://docs.astral.sh/uv/) or [pipx](https://pipx.pypa.io/)
- git
- Claude Desktop and/or Claude Code

## Install & setup (any OS)

1. Clone, then install the CLI from the repository folder. Pick one:
   - MCP server only:  `uv tool install .`  (or `pipx install .`)
   - MCP server and the [Discord bot](#discord-bot-optional):
     `uv tool install ".[bot]"`  (or `pipx install ".[bot]"`)

   The bot's packages are an optional extra, and `pf-helper bot` needs them.
   To add the bot to an existing install, run the second command (with pipx,
   add `--force`).
2. Run setup:  `pf-helper setup`
   - builds the rules index (first run, a few minutes; see
     [Disk and download](#disk-and-download) for what it fetches),
   - optionally stores your Discord bot token,
   - registers the MCP server with Claude Desktop and/or Claude Code.

   If a step fails (no git, no network, a client that is not installed), setup
   says what to do, carries on with the remaining steps, and lists what it
   could not do at the end.
3. Restart Claude Desktop. If you installed the bot, run it with `pf-helper bot`.

Manual MCP config (other clients): `pf-helper print-config`.
Rebuild the index later: `pf-helper ingest --refresh` (quit Claude Desktop and stop the bot first — they hold the index DB open).
The existing index stays in place if the rebuild fails.

### Disk and download

The first build downloads about 80 MB and leaves about 0.75 GB in the data
directory (measured 2026-12-08 on Windows, NTFS):

| What | Download | On disk |
|---|---|---|
| FoundryVTT pf2e compendium (`foundry-pf2e/`), fetched with git | 49 MB | 470 MB in 36,000 small files |
| Archives of Nethys entries (`aon/`, `aon_links/`), 34 categories | 31 MB | 31 MB |
| The index (`pf2e.db`) | | 230 MB |

Only the parts of the Foundry repository the index is built from are cloned
(`packs/`, `static/lang/` and the top-level files, at the latest commit), which
needs git 2.25 or later. An older git clones the whole repository at the latest
commit instead: 105 MB to download and 640 MB on disk. A checkout made that way
by an earlier version of PF_Helper is trimmed in place the next time the index
is built; nothing is downloaded again.

A rebuild fetches only what changed in the Foundry repository, and reuses the
Archives of Nethys downloads unless `--refresh` is given. While it runs it needs
room for a second copy of the index, which replaces the first when it is
complete.

Only `pf2e.db` is needed to serve. Once the index is built, `foundry-pf2e/`,
`aon/` and `aon_links/` can be deleted to get the space back; the next
`pf-helper ingest` downloads them again.

## Register with Claude Desktop
`pf-helper setup` handles this automatically. For manual setup, run:
```bash
pf-helper register --client desktop
```
Or print the JSON to paste manually:
```bash
pf-helper print-config
```

**Where is the config file?**
- Windows (.exe installer build): `%APPDATA%\Claude\claude_desktop_config.json`
- Windows (Microsoft Store / MSIX build): the app reads a *redirected* path,
  `%LOCALAPPDATA%\Packages\<PackageFamilyName>\LocalCache\Roaming\Claude\claude_desktop_config.json`.
  Find `<PackageFamilyName>` with PowerShell:
  `(Get-AppxPackage *Claude*).PackageFamilyName`. Editing the plain
  `%APPDATA%\Claude` path has **no effect** on the Store build.
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

Fully quit Claude Desktop (from the tray/menu bar, not just closing the window)
and reopen it; the `pf-helper` tools should appear.

**Why the direct `.exe` instead of `"command": "uv", "args": ["run", "pf-helper"]`?**
`uv run pf-helper` only resolves the script when it runs *inside* the project
directory, but Claude Desktop does not reliably apply the `cwd` field to the
spawned process — so `uv` fails with
`Failed to spawn: pf-helper: program not found`. The direct venv executable has
no such dependency. If you prefer `uv` (e.g. to auto-sync dependencies), make it
cwd-independent by passing the global `--directory` option before the `run`
subcommand:
```json
{
  "mcpServers": {
    "pf-helper": {
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\PF_Helper", "run", "pf-helper", "serve"]
    }
  }
}
```

## Register with Claude Code
```bash
pf-helper register --client claude-code
```
Or run it manually: `pf-helper register --client claude-code --print` to print
the `claude mcp add` command to run yourself. Verify with `claude mcp list`.

The server is registered at Claude Code's **user** scope
(`claude mcp add --scope user ...`), so it is available in every project, not
only in the folder you ran the command from. Earlier versions registered at
the default local scope. If you used one, that entry is still there and, in
that folder, Claude Code uses it in preference to the user-scope one; remove
it by running `claude mcp remove pf-helper --scope local` in that folder.

If registration fails, the command says why, prints the `claude mcp add`
command to run by hand, and exits with status 1.

## Serve over HTTP (remote clients)

By default the server speaks stdio, and a client on the same machine starts it.
To reach it from another machine, run it in HTTP mode on any host:

```bash
export PF_HELPER_MCP_TOKEN="$(openssl rand -hex 32)"   # keep this secret
pf-helper serve --transport http --host 0.0.0.0 --port 8000
```

The MCP endpoint is `http://<host>:<port>/mcp` (streamable HTTP, stateless,
JSON responses). Clients talk to it with `POST` only: the server has nothing to
push, so it offers no event stream and answers `GET` on the endpoint with
`405 Method Not Allowed` (`Allow: POST`), as the MCP specification permits. That
keeps a client from holding a request open on a host that bills for open
requests. Bare `pf-helper` and `pf-helper serve` still serve stdio.

| Setting | Meaning |
|---|---|
| `--transport {stdio,http}` | `stdio` is the default. |
| `--host` | Address to bind. Default `127.0.0.1`, which only this machine can reach; use `0.0.0.0` to accept connections from elsewhere (in a container, for example). |
| `--port` | Port to bind. Default: the `PORT` environment variable if set, otherwise `8000`. |
| `PF_HELPER_MCP_TOKEN` | The shared secret for `Authorization: Bearer <token>`. Read from the environment only, never from `config.toml`. Still required when OAuth is enabled. |
| `PF_HELPER_OAUTH_*` | Optional. [Set up OAuth for ChatGPT](docs/chatgpt-oauth.md) with an external identity provider. Existing clients can keep using the shared token. |
| `--no-auth` | Serve with no access token. Without this flag HTTP mode refuses to start when `PF_HELPER_MCP_TOKEN` is unset or blank, so a forgotten variable cannot leave the server open. Giving both the flag and a token is refused as ambiguous. |
| `PF_HELPER_MCP_ALLOWED_HOSTS` | Optional, comma-separated `Host` header values to accept, for example `rules.example.com,rules.example.com:*` (the second form allows any port). For MCP requests that pass authentication, other hosts get `421` and the same restrictions apply to `Origin`. Public OAuth discovery uses the configured resource URL regardless of the request host. |

Things to know:

- **Use HTTPS in front of it.** The server speaks plain HTTP, and a bearer token
  sent over plain HTTP can be read in transit. Put it behind a reverse proxy or
  a hosting platform that terminates TLS.
- **The token is one shared secret**, not per-user access. Use a long random
  value without spaces; whitespace around it (such as a trailing newline from a
  secrets file) is ignored. To rotate it, set a new value, restart the server
  and update each client.
- **Host checking.** When `PF_HELPER_MCP_ALLOWED_HOSTS` is unset, the MCP SDK
  checks the `Host` header only if the server is bound to a loopback address
  (it then accepts `127.0.0.1`, `localhost` and `[::1]` on any port). Bound to
  `0.0.0.0` with no allow-list, any `Host` is accepted and the token is the
  only gate. Behind a tunnel or proxy that forwards a public host name to a
  loopback binding, set the allow-list or every request is answered `421`.
- **The index must exist on the host** (`pf-helper ingest`); the server exits at
  start if it does not. If the index becomes unusable while the server runs,
  the tools answer with a tool error that says what is wrong, on both
  transports.

Connect Claude Code to it:

```bash
claude mcp add --transport http pf-helper https://<your-host>/mcp \
  --header "Authorization: Bearer <token>"
```

Other clients that support custom headers can use that URL and send the
token as an `Authorization: Bearer` header. Do not register both the local
stdio server and the remote one in the same client; the tools would appear
twice.

## Verify
Ask Claude: "Using pf-helper, what does the frightened condition do?" Claude
should call `search`/`get_entry` and answer from the indexed text.

## The tools
- `search(query, ...)` finds entries by text, best match first. A misspelt
  word (`firebal`, `how does grappel work`) is searched as the word it most
  likely means, and the result's `corrected_query` says what was searched.
- `list_entries(...)` lists entries by what they are, with no search text:
  every condition, the level 3-5 fire spells, the dwarf feats of one book.
  Each row has the entry's name, category, level, traits, book and link, and
  a feat's row has its `prerequisites`. A class is a trait of its feats and a
  tradition is a trait of its spells, so "the Champion feats up to level 6,
  with prerequisites" and "the rank-3 primal spells" are one call each.
- `get_entry(id | name)` returns one entry in full.

`search` and `list_entries` take the same optional filters, and an entry has to
meet all of those given:

| Argument | Meaning |
|---|---|
| `category` | One category, e.g. `spell`, `feat`, `condition`. |
| `min_level`, `max_level` | Level or spell rank, inclusive. Entries with no level are left out. |
| `traits` | Traits the entry must have, every one, e.g. `["fire", "dwarf"]`. |
| `source` | The book, e.g. `Player Core` (a leading "Pathfinder" is optional). |
| `limit`, `offset` | At most 50 entries a call. The answer's `total` says how many there are; ask for the next page with `offset`. |

Listings are quickest on an index built by this version or later (`pf-helper
ingest`): it adds a database index for them. An older index works, more slowly.
Rarity (uncommon, rare), a spell's traditions and a feat's prerequisites are
recorded when the index is built: an index built by an earlier version lists
as it did, without them, until `pf-helper ingest` is run again.

### GM reference tools
Five more tools answer from tables printed in GM Core and Player Core, and
roll dice. They do no searching and need no index; each result has
`citations`, the rule and book the numbers come from.

| Tool | Answers |
|---|---|
| `dc_by_level(level \| spell_rank \| proficiency, adjustment)` | The level-based DC (levels 0-25), the DC by spell rank (1-10) or the simple DC of a proficiency rank. `adjustment` is a difficulty (`incredibly easy` to `incredibly hard`) or a rarity (`uncommon`, `rare`, `unique`). |
| `encounter_budget(party_size, party_level, creature_levels, ...)` | The XP budget of each threat level for the party. Given the level of each creature (and of simple and complex hazards), also the XP of each, the total and the threat it amounts to. A creature more than 4 levels from the party is reported as having no XP in the rules, not estimated. |
| `treasure_by_level(level, party_size)` | The level's row of Party Treasure by Level (levels 1-20): total value, permanent items, consumables, currency, and the currency for a party that is not four. |
| `earn_income(task_level)` | The task's DC and a day's income on a failure, a success and a critical success, by proficiency rank (task levels 0-20). |
| `roll(expression, fortune)` | A dice roll: `1d20+7`, `2d6 + 1d4 - 1`, `4d6kh3` (keep the highest 3), `2d20kl1`. `fortune` (`fortune` or `misfortune`) rolls the one d20 twice and keeps the higher or lower. The result lists every die rolled and which were kept. |

The same functions are importable from `pf_helper.gm`.

## The prompts
The server also offers three prompts: ready-made requests you pick in your
client (where and whether they appear depends on the client) and fill in. Each
tells the model which tools to call and in what order, and to take every number
and rules fact from a tool result, never from memory.

| Prompt | You give | It walks the model through |
|---|---|---|
| `encounter_prep` | `party_level`; optionally `party_size` (4), `threat` (moderate), `theme` | The XP budget, creatures and hazards of suitable level, the total checked against the budget, the full entries of those chosen. |
| `session_prep` | `party_level`, `description`; optionally `party_size` (4) | Budgeted encounters, treasure for the level, skill-challenge DCs, the conditions and rules to keep at hand. |
| `build_plan` | `class_name`, `level`, `concept`; optionally `ancestry` | Listing the class's features, the legal class, ancestry, general and skill feats with their prerequisites, and the spells by tradition and rank; then a plan level by level. |

Levels are 1 to 20, a party is 1 to 12 characters, and `threat` is one of
trivial, low, moderate, severe, extreme; anything else is refused with a
message saying what to change. The budget, treasure and DC steps use the GM
reference tools above (`encounter_budget`, `treasure_by_level`, `dc_by_level`).

## Updating content
Re-run `pf-helper ingest --refresh` to pull the latest Foundry data and rebuild.

## Troubleshooting
- **"No rules index" / "cannot be used" tool errors:** run `pf-helper setup` (or `pf-helper ingest`).
- **`pf-helper ingest` (or setup, or the bot at its first start) stops with one
  line instead of building the index:** the line names the cause. git missing:
  install it and open a new terminal. A download failed: check the network and
  run it again; what was already downloaded is kept. "Could not replace the
  index": on Windows, quit Claude Desktop fully and stop the bot, because they
  hold the index open.
- **`pf-helper bot` says the Discord bot's packages are not installed:** the
  install did not include the `bot` extra. See
  [Discord bot → Install](#install).
- **HTTP mode answers `401`:** check the `Authorization: Bearer <token>` header.
  For [OAuth](docs/chatgpt-oauth.md), check the issuer, audience, subject, scope
  and expiry. For shared access, check `PF_HELPER_MCP_TOKEN`. If you copied the
  token off a terminal, suspect the copy first: a value printed with no line
  break can be partly overwritten by the next prompt. Pipe it to the clipboard
  instead (`| clip` on Windows, `| pbcopy` on macOS). When OAuth is disabled,
  paths under `/.well-known/` answer `404` with or without the token. **`421`:** the
  `Host` header is not allowed; see "Host checking" above.
- **`Failed to spawn: pf-helper: program not found` in the MCP log:** the server
  was launched via `uv run` without the project as its working directory. Use
  the direct `.venv\Scripts\pf-helper.exe` command shown above, or
  `uv --directory <repo> run pf-helper`.
- **Store/MSIX Claude Desktop ignores your config edits:** you likely edited
  `%APPDATA%\Claude\...`, but the Store build reads the redirected
  `%LOCALAPPDATA%\Packages\<PackageFamilyName>\LocalCache\Roaming\Claude\...`
  path (see "Where is the config file?" above).
- **Client doesn't list the server:** confirm the `command` path exists and runs
  in a terminal (it will block waiting on stdio — that means it launched; Ctrl-C
  to exit). The MCP log lives next to the config, under `...\Claude\logs\`.
- **Wrong Python:** `uv run python --version` should be 3.12+.

## Development
- Install dev tooling: `uv sync` (includes `ruff` and `pytest`).
- Run tests: `uv run pytest`
- Lint + format: `uv run ruff check .` and `uv run ruff format .`
- CI: pull requests run ruff, pytest and an automated Claude review; setup and
  troubleshooting are in [`docs/ci-setup.md`](docs/ci-setup.md).
- Architecture: an offline ingestion pipeline (`pf_helper/ingest/`) cleans the
  Foundry compendium into a SQLite + FTS5 index (`pf_helper/store/`); a
  `Retriever` interface (`pf_helper/retrieval/`) serves it; `pf_helper/server.py`
  exposes `search`, `list_entries` and `get_entry` as MCP tools (`get_entry`
  takes the `id` of a search hit, or a name; a name that several entries share returns the likeliest
  one and lists the rest in `other_matches`). `pf_helper/gm/` holds the GM
  reference tables and the dice roller as pure functions, which the server
  wraps as five more tools; they read neither the index nor the network. The
  server also registers the planning prompts, whose text is built in
  `pf_helper/mcp_prompts.py`. See
  `docs/superpowers/specs/` for the full design.

## Discord bot (optional)

A Discord front-end with `/lookup`, `/search`, `/browse` (instant, local, no LLM;
`/search` and `/browse` filter by level range, traits and book), the table
tools `/roll` (dice, with fortune and misfortune), `/dc` (level-based,
spell-rank and simple DCs), `/condition` and `/encounter` (XP budget and
threat; creatures by level or by name), which are local too and cite the rule
behind each number, and
`/ask` (natural-language, powered by the Claude Agent SDK on your Claude
subscription — no API key). `/ask` answers are grounded in the index and cite
Archives of Nethys links; frequently-asked questions are cached. `/about`
shows what the bot is, Paizo's Community Use Policy notice, a contact link and
a link to the licences and credits.

### Install
The bot's packages are the optional `bot` extra. From the repository folder:
```bash
uv tool install ".[bot]"        # or: pipx install ".[bot]"  (add --force if pf-helper is already installed)
```
A plain `uv tool install .` leaves them out, and `pf-helper bot` then stops
with a line telling you to run the command above.

Working from a checkout instead of an installed tool? `uv sync --extra bot`
puts the packages in the project's own environment, which only `uv run` uses:
run the bot as `uv run pf-helper bot`. A bare `pf-helper` is the installed
tool, with whatever extras that was installed with.

### Choosing the /ask LLM provider

`/ask` defaults to your Claude subscription via the Claude Agent SDK. To use a
different provider, run `pf-helper setup` or edit `config.toml`, and install
the `openai` extra next to `bot`: `uv tool install ".[bot,openai]"` (from a
checkout: `uv sync --extra bot --extra openai`). Name both extras every time:
each of these commands replaces the set that is installed.

```toml
[ask]
provider = "gemini"
model = "gemini-3.8-flash"   # the model's name as the provider lists it
```

| `provider` | API key is read from | Notes |
|---|---|---|
| `claude-sdk` | (Claude sign-in) | The default. |
| `openai` | `OPENAI_API_KEY` | |
| `gemini` | `GEMINI_API_KEY` | |
| `openrouter` | `OPENROUTER_API_KEY` | |
| `ollama` | no key | A local model at `http://localhost:11434/v1`. |
| `openai-compatible` | the variable you name in `api_key_env`, if any | Any other server that accepts OpenAI's chat request, such as LM Studio. Needs `base_url`. |

`base_url` and `api_key_env` can be set under `[ask]` for any provider, for
example to reach Ollama on another machine. PF_Helper never stores API keys.
`PF_HELPER_ASK_PROVIDER`, `PF_HELPER_ASK_MODEL`, `PF_HELPER_ASK_BASE_URL` and
`PF_HELPER_ASK_API_KEY_ENV` override the file.

[docs/ask-providers.md](docs/ask-providers.md) compares the options: Claude,
ChatGPT and Gemini subscriptions, API keys, and local models.

### Prerequisites
- Build the index: `pf-helper ingest` (or let `pf-helper setup` do it).
- For `/ask`, authenticate Claude (uses your subscription, not an API key):
  `claude login` on a dev machine, or for a host run `claude setup-token` and
  export the resulting `CLAUDE_CODE_OAUTH_TOKEN`.
- A Discord bot token: Discord Developer Portal → your application → Bot → Reset
  Token. Invite the bot with OAuth2 scopes `bot` + `applications.commands`.

### Configure
Run `pf-helper setup` to store your Discord bot token interactively — it saves
it to the config file so you don't need to set it every session. Alternatively,
set the `DISCORD_BOT_TOKEN` environment variable directly.

| Var | Required | Purpose |
|---|---|---|
| `DISCORD_BOT_TOKEN` | yes (or use `pf-helper setup`) | Discord bot auth |
| `PF_HELPER_DISCORD_GUILD_ID` | no | register slash commands to one guild instantly (else global, ~1h to appear) |
| `PF_HELPER_DATA_DIR` | no | index location (default: repo `data/`) |
| `PF_HELPER_STATE_DIR` | no | where the bot writes while it runs: the `/ask` answer cache (`ask_cache.db`) and query log (`ask_queries.jsonl`). Default: the data directory. Created if missing. File: `state_dir` (top level, like `data_dir`) |
| `CLAUDE_CODE_OAUTH_TOKEN` | host only | subscription auth without interactive login |
| `PF_HELPER_ASK_ENGINE` | no | `auto` (default; agentic, falls back to single-shot) / `a` / `b` |
| `PF_HELPER_ASK_CACHE` | no | `1`/`0` — enable the /ask answer cache (default on) |
| `PF_HELPER_ASK_PER_MINUTE` | no | `/ask` uses each Discord user may make per minute (default `3`; `0` = no limit). File: `[discord] ask_per_minute` |
| `PF_HELPER_ASK_PER_HOUR` | no | `/ask` uses each Discord user may make per hour (default `20`; `0` = no limit). File: `[discord] ask_per_hour` |
| `PF_HELPER_ASK_CONCURRENCY` | no | how many `/ask` questions are with the LLM at once (cached answers never wait): a positive whole number, or `auto` (default) to size it from memory — the smaller of the container limit and the available memory. File: `[ask] concurrency` |

`/ask` spends your LLM quota, so the bot limits it; `/lookup` and `/search` are
never limited. See "Limits on `/ask`" in
[docs/discord-bot-setup.md](docs/discord-bot-setup.md) for what each limit does
and how `auto` picks a number.

### Run
```bash
pf-helper bot        # from a checkout: uv run pf-helper bot
```
Then in your server: `/lookup Frightened`, `/search status penalty`,
`/ask How does flanking work?`. `/lookup` and `/search` never use your Claude
quota; `/ask` does (and degrades to suggesting `/lookup`·`/search` if Claude is
rate-limited). `/about` replies only to the person who runs it, and works with
no index and no Claude.

### Notes
- Runs the same on your PC or an always-on host — only the environment differs.
- `/ask` needs Claude signed in; without it, `/ask` tells the user it is
  unavailable and the bot's log says what to do (run `claude setup-token`, set
  `CLAUDE_CODE_OAUTH_TOKEN`), while `/lookup`·`/search` keep working. Setup
  instructions are never posted in the channel.
- A setting the bot cannot use (a non-numeric `PF_HELPER_DISCORD_GUILD_ID`, for
  example) stops it at start with one line naming the setting.
- With `PF_HELPER_STATE_DIR` set, the running bot only reads the data
  directory, so the index can sit on a read-only disk or inside a container
  image while the cache and query log go to a writable volume. `pf-helper
  ingest` still writes to the data directory.
- Once the bot has read `DISCORD_BOT_TOKEN` it removes the variable from its
  own environment, so the programs it starts (the Claude program behind
  `/ask`, `git` for an index build) are not handed the token.

## Run in a container (optional)

The `Dockerfile` builds two images with the rules index baked in: `mcp` (the
MCP server over HTTP, behind a bearer token) and `bot` (the Discord bot).

```bash
docker build --target mcp -t pf-helper-mcp .
docker build --target bot -t pf-helper-bot .
```

They take their settings and secrets as plain environment variables and run on
any host that runs containers. [docs/docker.md](docs/docker.md) covers running
them, the bot's state volume, and how to refresh the index.

## Content, licences and attribution

**The code is MIT; the game content is not.** PF_Helper's source code is
licensed under the MIT License ([`LICENSE`](LICENSE)). The Pathfinder rules
content it ingests and serves is not covered by that licence. It stays under
its publishers' own terms (the ORC License, the Open Game License 1.0a and
Paizo's Community Use Policy), described in [`NOTICE.md`](NOTICE.md).

PF_Helper uses trademarks and/or copyrights owned by Paizo Inc., used under
Paizo's Community Use Policy (paizo.com/licenses/communityuse). We are
expressly prohibited from charging you to use or access this content.
PF_Helper is not published, endorsed, or specifically approved by Paizo. For
more information about Paizo Inc. and Paizo products, visit
[paizo.com](https://paizo.com).

The rules text PF_Helper indexes and serves is not its own. It is Paizo's
Pathfinder Second Edition rules content, published under the ORC License
(remastered books) or the Open Game License 1.0a (legacy books), and it reaches
PF_Helper through two community projects:

- the [FoundryVTT pf2e system](https://github.com/foundryvtt/pf2e), maintained
  by the PF2E for Foundry VTT volunteer development team, whose compendium is
  the main source;
- [Archives of Nethys](https://2e.aonprd.com), which supplies the categories
  the compendium lacks and the page each entry links to.

[`NOTICE.md`](NOTICE.md) has the ORC Notice, the Open Game License copy, the
per-book credits and the questions that are still open. The Discord bot's
`/about` command and the MCP server's instructions carry the Paizo notice above
in full, with a contact link and a link to `NOTICE.md`; each bot reply that
shows rules text carries a one-line pointer to it.

If you host the bot or the MCP server for other people, you are distributing
that content: read `NOTICE.md` first, keep the attribution line in place, and
do not charge for access.
