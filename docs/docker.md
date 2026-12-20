# Running PF_Helper in a container

One `Dockerfile` at the repository root builds two images. Both carry a rules
index that was built while the image was built, so a container starts without
cloning or downloading anything.

| Target | Runs | Contains | Does not have |
|---|---|---|---|
| `mcp` | `pf-helper serve --transport http` | Core package, rules index | discord.py, the Claude Agent SDK, any LLM client |
| `bot` | `pf-helper bot` | Core package, rules index, the `/ask` provider's packages | A listening port; it only dials out |

The images are generic. They read every setting and credential from plain
environment variables, and nothing in them is specific to a hosting provider.
Anything a particular host needs (a way to fetch secrets, a boot script) is
built on top of these images, outside this file.

You need Docker 23 or later, or any builder that uses BuildKit; the Dockerfile
uses cache and bind mounts.

## Build

```bash
docker build --target mcp -t pf-helper-mcp .
docker build --target bot -t pf-helper-bot .
```

The two builds share the dependency layers and the index, so the second one is
quick.

The build needs network access: PyPI for the packages, and for the index
`github.com` (a shallow, sparse clone of the FoundryVTT pf2e compendium: about
50 MB to download and about 470 MB once checked out, deleted again inside the
build) and `elasticsearch.aonprd.com` (Archives of
Nethys). If either site is down the build fails; nothing half-built is tagged.

### Build arguments

| Argument | Default | Meaning |
|---|---|---|
| `INDEX_CACHE_BUST` | empty | Any new value forces the index to be rebuilt. See "Refreshing the index". |
| `BOT_EXTRAS` | `bot` | Comma-separated extras from `pyproject.toml` to install in the `bot` image. |
| `BOT_EXCLUDE_PACKAGES` | empty | Comma-separated packages to leave out of the `bot` image. |
| `APP_UID`, `APP_GID` | `10001` | The user and group the container runs as. |
| `PYTHON_IMAGE` | `python:3.14-slim-trixie` | Base image for every stage. |
| `UV_IMAGE` | `ghcr.io/astral-sh/uv:0.13.13` | Where the `uv` binary is copied from. It is used during the build only. |

### Choosing the `/ask` provider's packages

The `/ask` provider decides what the `bot` image must contain
([ask-providers.md](ask-providers.md) compares the providers).

- **Claude, the default.** `BOT_EXTRAS=bot` installs discord.py and the Claude
  Agent SDK. The SDK bundles the Claude CLI, which is most of the image's size.
- **A provider with an API key** (`openai`, `gemini`, `openrouter`,
  `openai-compatible`), or Ollama. These need discord.py and the `openai`
  package but not the Agent SDK. discord.py only comes with the `bot` extra, so
  install both extras and leave the SDK out:

  ```bash
  docker build --target bot -t pf-helper-bot \
    --build-arg BOT_EXTRAS=bot,openai \
    --build-arg BOT_EXCLUDE_PACKAGES=claude-agent-sdk .
  ```

  Then set `PF_HELPER_ASK_PROVIDER`, `PF_HELPER_ASK_MODEL` and the provider's
  key when you run it. An image built this way cannot use the Claude provider.

`BOT_EXTRAS=bot,openai` on its own builds an image that can use any provider.

## Run the MCP server

```bash
docker run -d --name pf-helper-mcp \
  -p 8000:8000 \
  -e PF_HELPER_MCP_TOKEN="$(openssl rand -hex 32)" \
  pf-helper-mcp
```

The server listens on `0.0.0.0:$PORT` (8000 unless you set `PORT`) and serves
MCP over streamable HTTP at `/mcp`. Every request must carry
`Authorization: Bearer <token>`; anything else gets `401`. The server refuses
to start (exit status 2) without a token. Clients use `POST` only; a `GET` on
the endpoint gets `405`. "Serve over HTTP" in the
[README](../README.md#serve-over-http-remote-clients) describes the server
itself.

Keep the token you generated: clients need it. For example, with Claude Code:

```bash
claude mcp add --transport http pf-helper http://localhost:8000/mcp \
  --header "Authorization: Bearer <token>"
```

The container needs no volume and writes nothing. It makes no outbound
connections and no LLM calls. To put it on the internet, run it behind
something that terminates TLS; the server itself speaks plain HTTP.

| Variable | Required | Meaning |
|---|---|---|
| `PF_HELPER_MCP_TOKEN` | yes | The shared bearer token. |
| `PF_HELPER_GOOGLE_OAUTH` | no | [Google sign-in settings](google-oauth.md) for the MCP image only. Inject the secret at runtime. |
| `PORT` | no | Port to listen on. Default `8000`. |
| `PF_HELPER_MCP_ALLOWED_HOSTS` | no | Comma-separated `Host` header values to accept, for example `rules.example.com,rules.example.com:*`. Other hosts get `421`. |

The container binds `0.0.0.0`, so unless you set
`PF_HELPER_MCP_ALLOWED_HOSTS` the `Host` header is not checked and the token is
the only gate. Set it once you know the public hostname.

## Run the Discord bot

```bash
docker volume create pf-helper-state

docker run -d --name pf-helper-bot \
  --init --restart unless-stopped \
  -v pf-helper-state:/state \
  -e DISCORD_BOT_TOKEN \
  -e CLAUDE_CODE_OAUTH_TOKEN \
  -e PF_HELPER_DISCORD_GUILD_ID=123456789012345678 \
  pf-helper-bot
```

`-e NAME` with no value passes the variable through from the shell that runs
`docker run`, which keeps the value out of your shell history and out of the
process list. `--env-file` works too.

The bot only dials out (to Discord, and to the `/ask` provider), so it needs no
published port.

| Variable | Required | Meaning |
|---|---|---|
| `DISCORD_BOT_TOKEN` | yes | The bot's token. |
| `CLAUDE_CODE_OAUTH_TOKEN` | for `/ask` on the Claude provider | From `claude setup-token`. Do not also set `ANTHROPIC_API_KEY`: it takes precedence without a warning. |
| `GEMINI_API_KEY`, `OPENAI_API_KEY`, ... | for `/ask` on another provider | See "Choosing the `/ask` provider's packages". |
| `PF_HELPER_DISCORD_GUILD_ID` | no | Register the commands to one server, where they appear at once. |

Every other bot setting in the [README](../README.md#configure) and in
[discord-bot-setup.md](discord-bot-setup.md) works the same way. Do not run
`pf-helper setup` in a container: it writes the token to a file.

`--init` is recommended. `/ask` on the Claude provider starts one CLI process
per question, and `--init` gives the container a small PID 1 that cleans up
after them.

`docker stop` sends the bot `SIGINT` (the image sets `STOPSIGNAL`), which shuts
it down cleanly within a second or so.

With a wrong token the bot exits with status 1 straight after Discord rejects
the login, and a restart policy will start it again each time. Check
`docker logs` after the first start.

### One bot process per token

**Run only one bot per Discord token.** If a container and a PC both run the
bot with the same token, both receive every command and both answer. Once a
hosted bot is live, use a second Discord application (and so a second token)
for local development.

### The state volume

The bot keeps what it writes in `/state`:

| Path | What |
|---|---|
| `/state/ask_cache.db` | Cached `/ask` answers |
| `/state/ask_queries.jsonl` | The `/ask` query log. At 5 MB it is renamed to `ask_queries.jsonl.1` (replacing the previous one) and started again, so it stays under about 10 MB. |
| `/state/claude/` | The Claude CLI's own configuration and transcripts |

Without a volume the bot still runs, but the cache is lost with the container.

The container runs as user and group `10001`, not root, and nothing in it runs
as root at any point, so it cannot fix the ownership of a volume itself. What
you have to do depends on the kind of mount:

- **A named volume** (`-v pf-helper-state:/state`, as above): nothing. Docker
  fills a new, empty named volume from the image, where `/state` already
  belongs to user `10001`.
- **A bind mount** (`-v /srv/pf-helper:/state`): the host directory keeps its
  own owner, so give it to the container's user first:

  ```bash
  sudo mkdir -p /srv/pf-helper
  sudo chown 10001:10001 /srv/pf-helper
  ```

  Or build the image for a user that already owns the directory:
  `--build-arg APP_UID="$(id -u)" --build-arg APP_GID="$(id -g)"`.

If `/state` is not writable, the bot stops at start with
`sqlite3.OperationalError: unable to open database file`. The same happens if
you override the user with `docker run --user` and mount nothing writable at
`/state`.

Because the cache is keyed to the index, a new image (and so a new index)
starts with a clean slate for cached answers. That is intended: the rules may
have changed.

## Secrets

- No secret is needed to build either image, and none is written into one.
  `.dockerignore` is an allowlist, so `.env`, `config.toml` and the local
  `data/` directory never reach the build.
- Pass secrets when the container starts, as environment variables. Do not
  bake them in with `ENV` or `--build-arg`; both are visible to anyone who can
  pull the image (`docker history`).
- Environment variables are visible to anyone who can run `docker inspect` on
  the host. If that matters, have your host's secret store inject them, or put
  a small entrypoint of your own in front of `pf-helper bot` that reads them
  from wherever you keep them and then starts the bot.
- The bot removes `DISCORD_BOT_TOKEN` from its own environment once it has read
  it, so the Claude CLI it starts for `/ask` never sees it.

## Refreshing the index

The index is read-only inside the image. **To refresh the rules, rebuild the
image and replace the container.** There is no in-place refresh, and
`pf-helper ingest` inside a running container cannot write to `/app/data`.

Each image records what its index holds in `/app/data/index-stats.json`: the
total number of entries and the number per category. Compare two images with
it before replacing one with the other:

```bash
docker run --rm pf-helper-bot cat /app/data/index-stats.json
```

Docker caches the step that builds the index. As long as the Dockerfile, the
dependencies and the source are unchanged, a plain `docker build` reuses that
step, and with it the rules as they were when it first ran, without saying so.
To get a fresh index, do one of these:

```bash
# Rebuild the index and everything after it; keep the dependency layers.
docker build --target bot -t pf-helper-bot \
  --build-arg INDEX_CACHE_BUST="$(date +%s)" .

# The same, without a build argument (docker buildx).
docker buildx build --target bot -t pf-helper-bot --no-cache-filter index --load .
```

When you build both images, give both builds the same `INDEX_CACHE_BUST` value.
The second build then reuses the index the first one made, and the two images
carry identical rules.

A scheduled or deploy build should always pass a new value (a timestamp, or a
run ID). A builder that starts with an empty cache rebuilds the index anyway;
passing the argument makes that independent of how the builder is set up.

What reuses the cache, and what does not:

| Change | Dependency layers | Index |
|---|---|---|
| Nothing | reused | reused |
| A new `INDEX_CACHE_BUST` | reused | rebuilt |
| Any file under `pf_helper/`, `README.md` or `LICENSE` | reused | rebuilt |
| `uv.lock` or `pyproject.toml` | rebuilt | rebuilt |

A source edit rebuilds the index because the ingest code is part of the
source.

## Pinning

- Python packages are installed from `uv.lock` with `uv sync --locked`, so they
  are pinned exactly, with hashes.
- The base images are pinned by tag (`python:3.14-slim-trixie`,
  `ghcr.io/astral-sh/uv:0.13.13`), not by digest. A tag lets a rebuild pick up
  the base image's operating-system security patches, which suits an image
  that is rebuilt regularly for its index anyway. The cost is that two builds
  of the same commit can differ. For reproducible builds, pass digests:
  `--build-arg PYTHON_IMAGE=python@sha256:...`.
- `git` in the index stage comes from Debian and is not pinned. It is not in
  either final image.

## Image sizes

Measured on linux/amd64 on 2026-12-07, with an index of 35,069 entries
(`pf2e.db`, 246 MB). "Compressed" is what a registry stores and a host pulls;
"unpacked" is the space the image's files take once it is pulled.

| Image | Compressed | Unpacked | Largest parts, unpacked |
|---|---|---|---|
| `mcp` | 108 MB | about 430 MB | index 246 MB, Python environment 65 MB, base image the rest |
| `bot`, Claude provider (default) | 313 MB | about 860 MB | Python environment 520 MB (the bundled Claude CLI is 428 MB of it), index 246 MB |
| `bot`, API-key provider (`bot,openai` without the Agent SDK) | 119 MB | about 480 MB | index 246 MB, Python environment 118 MB |

A build from an empty cache took 5 to 8 minutes on a home connection. Nearly
all of it is the index step (3 to 6 minutes: the clone, a few dozen requests to
Archives of Nethys, and the indexing itself). A rebuild that reuses the index
takes well under a minute.

## How the Dockerfile is put together

It follows the pattern in uv's
[Docker guide](https://docs.astral.sh/uv/guides/integration/docker/): the `uv`
binary is copied from the official image, dependencies are installed with
`uv sync --locked --no-dev --no-install-project` in a layer that only sees
`uv.lock` and `pyproject.toml`, bytecode is compiled, and the final images
receive the finished environment without `uv`, a compiler or the source tree.

One departure: the guide installs the project with a second `uv sync
--no-editable` and copies the whole environment. Here the project is built as
a wheel and installed on top of the dependency layer in the final image. The
result is the same environment, but a source edit then changes a layer of
about 2 MB instead of the whole environment, which for the default `bot`
image is about 520 MB to push and pull again.

Stages: `deps-core` and `deps-bot` (dependencies), `wheel` (the project),
`index` (the rules index; has `git`), then the two targets, `mcp` and `bot`.
