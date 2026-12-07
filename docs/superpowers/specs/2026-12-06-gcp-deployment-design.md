# PF_Helper — Google Cloud Deployment (Design Spec)

**Date:** 2026-12-06
**Status:** Draft for review, revised 2026-12-06 for layering and ordering and
2026-12-07 for the owner's decisions after PR #8 merged. Every choice under
"Decisions" was agreed in conversation; the memory figures behind the `/ask`
concurrency cap are provisional until measured on the VM. As of 2026-12-07
Phases 0 to 4 are built and the MCP server is live on Cloud Run; Phase 5 was
run for real on 2026-12-07 and the bot works from the VM, with some items
still unverified (see "Phase 5 as built"); Phase 6 is built for the MCP server,
set up, and was run for real once by hand on 2026-12-07, which worked; the
unattended weekly refresh has not yet fired. See "Rollout".
**Builds on:** the MCP server and Discord bot on `main`, including the `/ask`
lockdown (PR #49) and the pluggable `/ask` provider (PR #8), both merged. See
"Rollout".

## Goal

Run two things on Google Cloud without changing how PF_Helper works locally:

1. **The Discord bot, always on**, so it no longer depends on a PC being awake.
2. **The rules MCP server, reachable remotely**, so Claude Code and Claude
   Desktop / claude.ai (and the mobile apps) can use `search` and `get_entry`
   from anywhere.

Secrets must never live in the repo, a container image or `config.toml` on the
host. Target running cost is about $4 per month.

Google Cloud is how the owner hosts PF_Helper, not a requirement of it. Anyone
must still be able to run it locally, or host it somewhere else, without
touching anything Google-specific. "Layering" says how that is kept true.

## Decisions

| Question | Decision | Why |
|---|---|---|
| Repository | **One repo.** Google-specific files are confined to `deploy/gcp/` | A second repo would have to be kept version-matched by a solo maintainer; a self-contained folder can be moved out later |
| Order of work | **PR #8 before the bot's deployment** (merged 2026-12-07) | The `/ask` provider decides the bot image's contents, its secret and its memory needs |
| Bot host | One always-on **e2-micro VM** | About $4/month against about $28 for a Cloud Run worker pool (see "Cost") |
| Start/stop on demand | **No.** The VM stays on | Stopping saves at most the $3.65 IP charge and needs a second Discord app to start it again |
| `/ask` provider on the cloud bot | **Claude, on the subscription token** from `claude setup-token`; the bot image keeps the bundled CLI | Owner's decision, confirmed after PR #8: a personal server used by the owner and a few friends (see "Subscription token") |
| MCP host | **Cloud Run service**, scale to zero | Free at this scale; gives a public HTTPS URL with no certificate to manage |
| MCP clients | **Claude Code and Claude Desktop / claude.ai**, one URL, one shared bearer token | Custom connectors accept an API key sent as `Authorization: Bearer`, so OAuth is not needed |
| Images | One generic Dockerfile, two targets: `bot` and `mcp`; the VM runs `bot` plus a startup script from `deploy/gcp/` | The public-facing MCP image should not carry the Claude CLI or Discord code, and neither generic image should carry Google code |
| Secret delivery on the VM | Fetched from Secret Manager inside the container at start, by a startup script in `deploy/gcp/` | Keeps values off the disk, out of instance metadata and out of `docker inspect`, and keeps Google code out of the package |
| Infrastructure tooling | One idempotent `gcloud` script for first-time setup | Two resources do not justify Terraform and a state bucket |
| Deploy workflow | **In this repository**, behind the protections under "Deployment protections" | A second private repository would bring back the version-matching problem; the risks of a public repo can be closed in place |
| Concurrent `/ask` calls | Capped, with the cap sized from the host's memory at start unless set explicitly | 1 GiB on the VM must not be exhausted, and a larger host should scale up without a code change (see "Memory") |

## Non-goals

- No rewrite of the bot to Discord's HTTP interactions mode (see "Alternatives").
- No start/stop commands, schedules or auto-shutdown.
- No OAuth and no per-user access control on the MCP server.
- No change to local use: bare `pf-helper` still serves stdio, and `setup`,
  `register`, `ingest` and a locally run bot behave as they do today.
- No `/ask` provider work. PR #8 did that; this spec relies only on its
  contract: the provider is chosen by configuration and its
  credential is read from an environment variable.
- No high availability, autoscaling or multi-region.

---

## Layering

Three layers. Each may depend on the one above it, never the other way round.

| Layer | Where | Knows about | Who needs it |
|---|---|---|---|
| Core package | `pf_helper/` | No cloud at all. Reads settings and credentials from environment variables and `config.toml` | Everyone |
| Generic container | `Dockerfile`, `.dockerignore` | Docker only | Anyone hosting it in a container, on any host |
| Google Cloud deployment | `deploy/gcp/` | Google Cloud | The owner; a worked example for others |

Rules:

- Nothing under `pf_helper/`, and nothing in the generic image, imports, calls
  or names a Google service.
- A feature the cloud deployment needs but any host could use goes in the core
  package under a neutral name: HTTP transport with a bearer token, a separate
  state directory, the `/ask` concurrency cap, and dropping the Discord token
  from the environment once it has been read.
- Everything else Google-specific lives in `deploy/gcp/` and is documented
  there: project setup, VM boot config, the secret fetch and the image the VM
  runs.
- `deploy/gcp/` is self-contained, so it can move to its own repository later
  without touching the package.

---

## Architecture

```
Friends in Discord <-> Discord <-> VM (e2-micro, Container-Optimized OS)
                                   container: pf-helper bot
                                     /lookup, /search -> rules index (in image)
                                     /ask -> starts bundled Claude CLI
                                             -> HTTPS -> Anthropic
                                             <- in-process MCP tools (search, get_entry)
                                   outbound only; no inbound firewall rules

Claude Code ----------------------+
Claude Desktop / claude.ai / mobile (via Anthropic's cloud)
                                  +-> HTTPS + bearer token
                                      Cloud Run service: pf-helper serve (HTTP)
                                        rules index (in image), read-only, no LLM

Secret Manager: discord-bot-token, claude-oauth-token, mcp-access-token
Artifact Registry: pf-helper/bot, pf-helper/mcp
GitHub Actions -> (Workload Identity Federation) -> build, push, deploy
```

Facts that shape this, all checked during the investigation:

- **The bot only dials out.** discord.py holds one outbound connection to
  Discord; slash commands arrive down it. Nothing connects in to the VM.
- **The bot never calls the Cloud Run service.** `/ask` builds a small MCP
  server inside the bot process and hands it to the Claude CLI over a local
  pipe. `/lookup`, `/search` and the fallback engine use no MCP at all.
- **The Claude CLI is not installed separately.** `claude-agent-sdk` bundles the
  binary (about 430 MB) and needs no Node.js. The model runs at Anthropic.
- **Connector traffic comes from Anthropic's cloud**, not the user's machine, so
  the MCP URL must be reachable from the public internet on port 443.
- **A VM needs an external IP or Cloud NAT to reach the internet.** Cloud NAT's
  address is billed at the same rate, so the VM gets an ephemeral external IP.

Measurements taken in the dev sandbox (Linux x86_64, mcp 2.3.0,
claude-agent-sdk 0.2.190):

| What | Result |
|---|---|
| Foundry-only index build | 26,676 entries, 182 MB `pf2e.db`, 9 s, 280 MB peak RSS |
| Shallow clone of `foundryvtt/pf2e` | 626 MB on disk |
| One retrieval query | about 1 ms, 32 MiB process RSS |
| One agent `/ask` (engine A) | 19 s; peak 350 MiB (bot about 100 + CLI about 250) |
| Installed environment (bot extra plus dev tools) | 512 MB, of which the CLI binary is 428 MB |

The AON supplement could not be fetched from the sandbox, so the full index is
somewhat larger than 182 MB.

---

## Component 1 — Container image

One `Dockerfile` with a shared build stage and two final targets.

- **`index` stage:** Python 3.14 slim plus `git`; installs the core package from
  `uv.lock`; runs `pf-helper ingest`; keeps only the resulting `pf2e.db`. This
  is the one step that needs network access to `github.com` and
  `elasticsearch.aonprd.com`, and it runs in CI, not on the VM.
- **`mcp` target:** core dependencies only, the index at `/app/data/pf2e.db`,
  a non-root user, `CMD pf-helper serve --transport http --host 0.0.0.0`
  (HTTP mode binds loopback unless told otherwise, which nothing outside a
  container can reach).
- **`bot` target:** adds the `bot` extra (discord.py and the Agent SDK with its
  CLI), same index, non-root user, `CMD pf-helper bot`. The extras are a build
  argument, because the `/ask` provider decides them: the Claude provider needs
  the Agent SDK and its 430 MB CLI, while an API-key provider from PR #8 does
  not. The owner's image is built with the Claude provider.

Neither target contains anything Google-specific. The image the VM runs is
built from `deploy/gcp/Dockerfile`: the generic `bot` image plus one startup
script (see "Fetching secrets on the VM").

Environment contract inside both images:

| Variable | Value | Meaning |
|---|---|---|
| `PF_HELPER_DATA_DIR` | `/app/data` | Read-only rules index baked into the image |
| `PF_HELPER_STATE_DIR` *(new)* | `/state` (bot only) | Writable: `ask_cache.db`, `ask_queries.jsonl` |
| `CLAUDE_CONFIG_DIR` | `/state/claude` (bot only) | The CLI's writable config and transcript directory |

`PF_HELPER_STATE_DIR` defaults to the data directory when unset, so local
installs keep today's layout. Because `index_version` is derived from the
index file's mtime and size, a new image invalidates cached `/ask` answers,
which is the intended behaviour after a re-ingest.

Building the index at image build time was chosen over building it at boot
(`ensure_index` does that today) because a boot-time build would put a 626 MB
clone and a 280 MB process on a 1 GiB VM and make every start depend on two
external sites.

The exact Dockerfile follows uv's documented Docker pattern; check the current
docs when writing it.

---

## Component 2 — Bot on a Compute Engine VM

### Machine

- **e2-micro** (2 shared vCPUs, 1 GiB RAM), region `us-central1`. The free tier
  covers one e2-micro instance-month across `us-west1`, `us-central1` and
  `us-east1`, plus 30 GB-months of standard persistent disk.
- **Container-Optimized OS** boot image, 30 GB standard disk.
- **Ephemeral external IPv4** for outbound access.
- **No inbound firewall rules.** Admin access, when needed, goes through IAP;
  there is no public SSH.

### Starting the container

The older "create a VM with a container" agent is deprecated, so the container
is started by **cloud-init** (`user-data` metadata). On each boot it writes a
systemd unit and starts it, because `/etc` on Container-Optimized OS does not
persist. The unit:

1. runs `docker-credential-gcr configure-docker` for the Artifact Registry host;
2. pulls `pf-helper/bot:live`;
3. makes `/mnt/stateful_partition/pf-helper` owned by UID and GID 10001, the
   user the image runs as (a bind mount keeps the host's ownership), and runs
   the container with it mounted at `/state`
   (that path survives reboots) and `Restart=always`.

Container output goes to Cloud Logging through the OS logging agent; confirm
the metadata key that enables it during Phase 5. (Confirmed on 2026-12-07:
`google-logging-enabled=true`.)

### Identity

Service account `pf-helper-bot`, with only:

- `secretmanager.secretAccessor` on `discord-bot-token` and the `/ask`
  provider's secret, today `claude-oauth-token` (granted per secret, not
  project-wide);
- `artifactregistry.reader` on the image repository;
- `logging.logWriter`.

### Memory

One agent `/ask` peaked at 350 MiB, and each further concurrent ask adds a CLI
process of about 250 MiB, on a machine that also runs the OS and Docker. The
bot therefore caps how many questions are with the model at once, using an
`asyncio.Semaphore` held only around the engine calls. A question answered
from the cache never waits for a slot. A queued user sees Discord's "thinking"
state; the follow-up window is 15 minutes. Built in PR #57.

The cap comes from `PF_HELPER_ASK_CONCURRENCY`, which takes a number or `auto`
(the default). A number is used as given. `auto` sizes the cap once, when the
bot starts:

1. Read the memory available to the process: the container's limit
   (`memory.max` in cgroup v2) and `MemAvailable` from `/proc/meminfo`. When
   both can be read the smaller is used, because a limit says what the process
   may use, not what the host has free.
2. Subtract a reserve for the bot process itself, then divide by the cost of
   one ask. Starting figures are a 150 MiB reserve and 300 MiB per ask with
   the Claude provider; an API-key provider starts no CLI process and is
   estimated at 25 MiB per ask.
3. Clamp the result to between 1 and 8. The upper bound exists because the
   provider's rate limit, not memory, is the constraint on a large host.

Where available memory cannot be read (Windows, macOS), `auto` falls back to 2.
The bot logs the cap and how it was reached at start.

On the e2-micro this gives 1 or 2 depending on what the OS and Docker leave
free; Phase 5 measures which, and the reserve and per-ask figures are tuned
then. (On the first real run, 2026-12-07, it was 1: 528 MiB available, less the
150 MiB reserve, at 300 MiB per ask. The figures have not been tuned yet.) A
host with more memory gets a higher cap with no configuration. The cap
is not re-measured per request: an admission check before every ask would
react to other processes' memory use, but adds a failure mode for little gain
on a host that runs only the bot.

If 1 GiB proves too tight even at a cap of 1, the fallback is an e2-small
(2 GiB), which has no free tier.

### Phase 5 as built

Built on 2026-12-07 and run against a real project by the owner the same day.
"First real run" below says what that showed; `deploy/gcp/README.md` has the
full lists of what is proven and what is still unverified. Where this spec was
silent, or the build differs from it, these are the choices made:

- **A network of its own.** The spec said "no inbound firewall rules" without
  saying how. A project's `default` network comes with rules that allow SSH, RDP
  and ICMP in, so the VM is placed on a new network, `pf-helper-bot`, which has
  none. No rule for IAP is kept standing either; the runbook shows how to add one
  for a session and remove it.
- **The VM is created only after both secrets hold a value.** A bot without them
  exits and is restarted in a loop, so the `bot` stage is run twice, with the
  secrets entered and the image pushed in between. The stage checks only whether
  a version exists, never its value.
- **The `bot` stage enables the Compute Engine and Cloud Logging APIs itself**, so
  it works on a project where `base` ran before the bot existed. `--stage all`
  now includes `bot`.
- **The image to run is instance metadata** (`pf-helper-image`, by default
  `bot:live`), read by the boot script. `cloud-init.yaml` is therefore a fixed
  file with no project ID in it. It names the two secrets but holds no value.
- **`deploy-bot.sh`** is the manual deploy until the workflow has a bot job: both image builds, the
  push, then stop and start of the VM.
- **Rollback** is moving the `live` tag back to an earlier commit tag and
  restarting the VM.
- **Container settings the spec did not name:** `--init`, all capabilities
  dropped, `no-new-privileges`, a cap on Docker's own log files, a 60-second
  pause between restarts, and a start from the image already on disk when the
  registry cannot be reached.
- **The entrypoint uses only the standard library** (`urllib`), so no dependency
  was added. Beyond the three steps under "Fetching secrets on the VM" it trims
  whitespace around a value (a pasted value often ends in a line break), refuses
  redirects and ignores proxy settings (either could carry the access token
  elsewhere), prints only the status word of an API error, and does not retry:
  systemd restarts the container. It runs whatever command it is given, which the
  image sets to `pf-helper bot`.
- **`logging.logWriter` is granted on the project**, because it cannot be granted
  on anything smaller. It is the only project-level grant any of the three
  identities holds.
- **The custom stop-and-start role** for `pf-helper-deploy` is created and
  granted by the `bot` stage, since the grant needs the VM to exist. Whether its
  three permissions are enough is unknown until the workflow's bot job is built.
- **The free-tier shape is enforced**: the stage refuses a region or machine type
  the free tier does not cover unless `--outside-free-tier` is passed, and
  refuses to create a second VM in another zone.
- **Known remainder:** any process in the container can ask the metadata server
  for the same access token the entrypoint used, including the Claude CLI that
  `/ask` starts. The token can do only what `pf-helper-bot` can: read the two
  secrets, pull images and write logs.

#### First real run (2026-12-07)

Working: both passes of the `bot` stage, the two secrets, `deploy-bot.sh`
(twice), the boot configuration on Container-Optimized OS, the entrypoint
reading both secrets from inside the container, log shipping, and the bot
logging in and connecting to the Discord gateway. The concurrency cap sized
itself to 1. `/ask` started the bundled Claude CLI with all capabilities
dropped and `no-new-privileges` set, and no container exit or out-of-memory
event followed. The owner reports using `/about`, `/lookup`, `/search` and
`/ask`, that `/about` showed the licence text, and that `/ask` returned sensible
answers; those are the owner's observations in Discord and are not visible in
the logs. Two `/ask` questions sent back to back were answered in order with
the cap at 1.

One defect was found and fixed (PR #77): `COPY --chmod=0444` in
`deploy/gcp/Dockerfile` also set the mode of the directory it created, the
bot's user could not enter it, and the container exited at once with code 2.
The container's own error did not reach Cloud Logging; Docker's exit code did,
and running the same image on a PC with the VM's `docker run` flags showed the
message.

Still unverified: rollback by moving `live` to an earlier tag; rotating a
secret; IAP SSH with OS Login; how much memory is left during an ask (two
back-to-back asks were answered, but nothing was measured) and under sustained
use on 1 GiB; the fallback to the image on disk when the registry
cannot be reached; how the bot stops on `docker stop`, beyond the VM's stop and
start completing; whether `pf-helper-deploy` can restart the VM with the
three-permission role (the owner's account did the restarts); whether the
serial console shows the unit's output (it did not show the container's
error); the Artifact Registry cleanup policy; the refusal of a second zone and
`--outside-free-tier` on real Google Cloud; and the `gcloud` commands in the
runbook that the run did not need.

Follow-ups from the run:

- **Each bot log line appears twice in Cloud Logging**, because two log
  formatters are active. Cosmetic; not fixed.
- The "done when" items still open in the Rollout table: the PC bot retired,
  and memory headroom measured under two back-to-back asks.

### Operating rules

- **One bot process per token.** Once the VM is live, do not start the bot on a
  PC with the same token; both would receive every command. Local development
  uses a second Discord application.
- **Shutdown.** The bot has no SIGTERM handler, and a process running as PID 1
  ignores signals it has no handler for, so a plain `docker stop` would wait
  out its timeout and kill it. The `bot` image sets `STOPSIGNAL SIGINT`, which
  Python handles; it then stops in about a second. A Phase 5 entrypoint must
  `exec` the bot so that the signal still reaches it.
- **The query log grows without bound.** Rotation is a follow-up, not part of
  this spec.

---

## Component 3 — MCP server on Cloud Run

### HTTP mode

`pf-helper serve` gains `--transport {stdio,http}` (default `stdio`, so Desktop's
existing local wiring is untouched), `--host` and `--port` (default `$PORT`,
which Cloud Run sets). HTTP mode serves the SDK's streamable HTTP app at `/mcp`
with `stateless_http=True` and `json_response=True`; the server only answers
tool calls, so it needs no server-to-client channel.

### Unusable index

Decided 2026-12-07. Today, when the index is missing or cannot be served,
`search` returns an empty list and `get_entry` returns nothing, and the reason
goes to the server log (PR #54). A remote user cannot read that log, and an
empty `get_entry` looks the same as "no such entry". When HTTP mode is built,
both tools instead fail with a tool error that carries the
`IndexUnavailableError` message, so the model can tell the user what is wrong.
The same change applies to stdio, so the two transports keep one contract.
On Cloud Run the index is baked into the image, so this should only ever fire
on a broken build; it matters more for people hosting it themselves.

### Access control

- Every request must carry `Authorization: Bearer <token>`. An ASGI middleware
  compares it to `PF_HELPER_MCP_TOKEN` with `hmac.compare_digest` and returns a
  plain `401` otherwise.
- **Fail closed:** HTTP mode refuses to start without a token unless
  `--no-auth` is passed explicitly.
- The SDK's own `token_verifier` / `AuthSettings` were not used because they
  model an OAuth resource server (issuer, metadata routes). If per-user access
  is ever wanted, connectors do support OAuth and that is the path to take.
- Google's IAM invoker check is left off (`--allow-unauthenticated`), because
  connector traffic arrives from Anthropic's cloud without a Google identity.
  Claude Code and a claude.ai connector both connected this way on 2026-12-07. Google now recommends `--no-invoker-iam-check` over
  `--allow-unauthenticated`; `deploy-mcp.sh` offers both.

The SDK rejects requests whose `Host` header is not allow-listed when it is
bound to localhost. On Cloud Run the app binds `0.0.0.0`; an optional
`PF_HELPER_MCP_ALLOWED_HOSTS` sets the allow-list explicitly. Confirm the
behaviour against the real `run.app` hostname in Phase 4.

### Cloud Run settings

Region `us-central1`; request-based billing; min instances 0; **max instances
1**; 1 vCPU and 512 MiB; the token injected from Secret Manager as an
environment variable pinned to a version; service account `pf-helper-mcp` with
access to that one secret.

The server is read-only and makes no LLM calls, so a leaked token exposes
public rules text and some free-tier compute, nothing more.

### Clients

- **Claude Desktop / claude.ai:** add a custom connector with the URL
  `https://<service>.run.app/mcp`, sign-in type "API key", sent as
  `Authorization: Bearer`. It then appears in the mobile apps, and in Claude
  Code when logged in with the same claude.ai account.
- **Claude Code directly:**
  `claude mcp add --transport http pf-helper https://<service>.run.app/mcp --header "Authorization: Bearer <token>"`
- Do not register both the local stdio server and the remote one in the same
  client; the tools would appear twice.
- A Cloud Run service has two hostnames, a deterministic one (`<service>-<project number>.<region>.run.app`) and a hash-based one. Both are on the
  server's Host allow-list, so either works.
- A connector cannot be edited, only removed and added again, so rotating the
  token means re-adding it.

---

## Component 4 — Secrets and identities

### Inventory

| Secret | Used by | Delivered | Rotation |
|---|---|---|---|
| `discord-bot-token` | Bot VM | Fetched in the container at start | Reset in the Discord portal, add a version, restart the bot |
| `claude-oauth-token` | Bot VM | Fetched in the container at start | Expires after one year; rerun `claude setup-token`, add a version, restart |
| `mcp-access-token` | Cloud Run MCP | Cloud Run secret environment variable | Generate 32 random bytes, add a version, redeploy, update the connector |

Three active versions sit inside Secret Manager's free allowance of six.
Destroy superseded versions after each rotation.

`claude-oauth-token` is the `/ask` provider's credential under today's choice.
With another provider it is replaced by that provider's key (for example a
secret `gemini-api-key` exposed as `GEMINI_API_KEY`); nothing else changes.

### Rules

- Values are entered by the owner, in the console or with
  `gcloud secrets versions add --data-file=-`. No Claude session, CI job or
  script ever sees them.
- Nothing secret goes in the repo, an image, instance metadata, GitHub
  variables or `config.toml`. `pf-helper setup` is not run in the cloud.
- Each runtime identity can read only its own secrets. The deploy identity can
  read none.
- No service-account key files exist anywhere.
- `ANTHROPIC_API_KEY` must stay unset on the VM. It takes precedence over the
  subscription token without any warning.

### Fetching secrets on the VM

The core package only ever reads credentials from environment variables. On the
VM those variables are filled by `deploy/gcp/entrypoint.py`, a standard-library
script that `deploy/gcp/Dockerfile` adds on top of the generic `bot` image as
its entrypoint. It is not part of the `pf_helper` package.

When `PF_HELPER_GCP_SECRETS` is set (for example
`DISCORD_BOT_TOKEN=discord-bot-token,CLAUDE_CODE_OAUTH_TOKEN=claude-oauth-token`),
the script does this for each variable not already set:

1. gets an access token for the VM's service account from the metadata server;
2. reads the latest version of the named secret from the Secret Manager API;
3. places the value in its own environment.

It then replaces itself with `pf-helper bot`, which inherits those variables.
Nothing is written to disk, and the values appear in neither instance metadata
nor `docker inspect`. Confirm both endpoints against current Google docs when
implementing.

Separately, and on every host, the bot removes `DISCORD_BOT_TOKEN` from
`os.environ` once `BotConfig` has read it, so the `/ask` child process does not
inherit it. That change is in the core package because it helps anywhere.

### Identities

| Identity | Purpose | Can do |
|---|---|---|
| `pf-helper-bot` | VM runtime | Read two secrets, pull images, write logs |
| `pf-helper-mcp` | Cloud Run runtime | Read one secret |
| `pf-helper-deploy` | GitHub Actions, via Workload Identity Federation limited to this repo's approved deploy job (see "Deployment protections") | Push images to the one repository, deploy the one Cloud Run service, stop and start the one VM |

### Subscription token

The Agent SDK docs state: "Unless previously approved, Anthropic does not allow
third party developers to offer claude.ai login or rate limits for their
products, including agents built on the Claude Agent SDK." They do not say
whether a personal bot used by its owner and a few friends counts. The owner
has judged this use to be in scope. If that changes, switching is
configuration only: set `ANTHROPIC_API_KEY`, or use Claude through Vertex AI
(`CLAUDE_CODE_USE_VERTEX=1`, `ANTHROPIC_VERTEX_PROJECT_ID`, `CLOUD_ML_REGION`,
role `roles/aiplatform.user`), which needs no Claude secret at all.

Known gap: an expired or revoked token currently surfaces as the generic
"Claude is unavailable right now (possibly rate-limited)" reply, because only
`CLINotFoundError` maps to the sign-in hint. Logging the SDK error and telling
the two apart is a small follow-up.

PR #8 has merged, and the owner has confirmed the cloud bot stays on the
Claude provider with the subscription token. Any other provider's credential
is one secret mapped to one environment variable in `PF_HELPER_GCP_SECRETS`.
The options are compared in `docs/ask-providers.md`.

---

## Component 5 — Build, deploy and index refresh

### One-time bootstrap

`deploy/gcp/bootstrap.sh`, run once by the owner under their own `gcloud` login.
Idempotent. It enables the APIs, creates the Artifact Registry repository, the
three identities and their bindings, the three empty secrets, the Workload
Identity Federation pool and its attribute condition, the firewall posture, the
billing budget, the Secret Manager audit-log setting and the VM with its cloud-init.
It prints the commands for entering the secret values and does not read them.

### Deploy workflow

`.github/workflows/deploy.yml`, in this repository, triggered by a push to
`main` after CI passes, by a weekly schedule, and manually. It never runs on a
pull request. See "Deployment protections" for what guards it.

1. Authenticate through Workload Identity Federation.
2. Build the generic `mcp` and `bot` targets, then `deploy/gcp/Dockerfile` on
   top of `bot`. The ingest runs here, so every deploy carries a fresh index.
3. Index sanity gate: the run stops, before anything is pushed, unless the new
   index has an entry count within 5% of the last deployed one and no category
   that was present before is now empty. The previous counts are read from
   `/app/data/index-stats.json` in the last deployed image (a Dockerfile cannot
   set a label from a value it computes, so the image carries a file instead). Starting thresholds; tune them once real
   week-to-week churn is known.
4. Push both images, tagged with the commit SHA and `live`.
5. Deploy the Cloud Run service to the new image.
6. Stop and start the VM so it pulls `bot:live` (about a minute of downtime).
7. Smoke test: an unauthenticated request to `/mcp` must return `401`.

The workflow never changes who may call the service. `pf-helper-deploy` cannot:
its role on the service does not include setting the service's access policy.
The owner's first manual deploy (`deploy/gcp/deploy-mcp.sh`) makes the service
public once, and the workflow passes neither public-access flag.

If AON or GitHub is down the build fails and the previous images keep running.
An Artifact Registry cleanup policy keeps the last three images.

Project ID, region and identity names are GitHub **variables**, not secrets.

### Deploy workflow as built (Phase 6, 2026-12-07)

Built for the MCP server only. **Set up and run for real once, by hand, on
2026-12-07, and working**; "First real run" below says what that showed and what
is still unverified. The list above is the design; this is what the code does,
and where it differs or the design was silent. The owner's steps are in
`deploy/gcp/README.md`, step 9.

| Point | As built | Why |
|---|---|---|
| Scope | The MCP server. Steps 2 and 6 for the bot are not built; the workflow file marks where that job goes | Phase 5 (the VM) was built separately, and first run for real after this workflow was written; see "Phase 5 as built" |
| Shape | Two jobs sharing one local composite action. `deploy` (push, manual) names `production`; `refresh` (schedule) names `production-refresh`. Each job's `if:` also requires the `main` ref and this repository's numeric ID | An environment written as a literal can be checked by a test against the provider condition; an expression choosing between the two could not |
| On/off switch | Both jobs are skipped unless the repository variable `PF_HELPER_DEPLOY_ENABLED` is `true`; the owner sets it as the last setup step | GitHub creates an environment that a job names and that does not exist, with no protection rules. Without the switch, merging the workflow would create an unprotected `production`. Seen on 2026-12-07: with the switch off, two pushes started the workflow, the `deploy` job was skipped and no environment was created |
| "After CI passes" | Not enforced by the workflow. A push to `main` starts it directly | The only trigger that waits for another workflow is `workflow_run`, which this design rules out. The guards are branch protection (pull request, CI green) and the approval on `production`. `main` had no branch protection until 2026-12-07, when the owner applied it (pull request, the four CI checks, administrators included) |
| Push filter | A push starts a deploy only if it changes the image or how it is deployed (`pf_helper/**`, `Dockerfile`, `.dockerignore`, `pyproject.toml`, `uv.lock`, the deploy script, the gate, the workflow) | A documentation merge should not ask for an approval, and an unanswered approval holds up the weekly refresh |
| Concurrency | One group for the whole workflow, never cancelling a run in progress | Simplest form GitHub documents. A run waiting for approval holds the group, so the owner approves or rejects rather than leaving it |
| Reuse | The workflow calls `deploy/gcp/deploy-mcp.sh --ci`; it contains no `gcloud` of its own | One reviewed, tested path for manual and automated deploys |
| What `--ci` leaves alone | The token version (no `--update-secrets`, no Secret Manager call), public access (neither flag), and whether the service exists (it refuses to create one). It does set the image, the runtime identity, the instance and memory limits and the Host allow-list on every deploy | The deploy identity cannot read secrets or set access policy, and rotation stays a manual act. Limits are re-applied so a change made by hand does not persist unnoticed |
| Gate: where | In `deploy-mcp.sh`, between build and push, so manual deploys are checked too. The comparison is `deploy/gcp/index_gate.py` (standard library, unit-tested) | Step 3 says "before anything is pushed" |
| Gate: previous counts | Read from the image the service's current configuration names, pulled by digest, with `docker run --entrypoint cat` | It is the last image deployed, and its digest is the one thing the service itself vouches for |
| Gate: rule | Fails on a **drop** of more than 5% (exactly 5% passes; growth passes), on a category that had entries and now has none, and on stats that are malformed or cannot be fetched. A new category passes. No service yet, or a running image from before the stats file, passes with nothing to compare | "Within 5%" in step 3 was read as a floor: growth is what a healthy refresh looks like. Anything the gate could not find out is a failure, so that an outage cannot look like a first deploy |
| Gate: override | `--index-gate warn` deploys despite a failure and still prints the report. In the workflow it is an input of the manual run only, so it needs the owner's approval; the weekly refresh always enforces | An expected drop (removing superseded entries, say) needs a way through that is not editing the threshold |
| Gate failure, visibly | The run fails; the report is on the run's summary page and raised as an error annotation; nothing is pushed and the service is untouched | |
| Tags | `<commit>-<run ID>-<attempt>` from the workflow; `live` is moved after the smoke test passes | The weekly refresh rebuilds the same commit, so the commit alone names several images |
| Smoke test | After the deploy, as in step 7. If it fails, the new revision is already serving and the owner rolls back by hand | Testing before traffic moves (`--no-traffic`, a tagged URL, then migrate) is a possible follow-up; it needs the Host allow-list to admit the tagged hostname |
| Variables | Five: `GCP_PROJECT_ID`, `GCP_PROJECT_NUMBER`, `GCP_REGION`, `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_DEPLOY_SERVICE_ACCOUNT`. `bootstrap.sh` prints the `gh variable set` commands | The project number is added to the list above: the deploy identity has no role on the project and cannot look it up, and the Host allow-list needs it |
| Cleanup policy | `deploy/gcp/cleanup-policy.json` (keep the three newest and anything tagged `live`; delete the rest after a week), applied by the owner in dry-run first. Not applied by `bootstrap.sh` | A rule that deletes images was not put into a script that is re-run freely before it had been seen working once |
| New roles for `pf-helper-deploy` | None. The `deploy` stage is unchanged apart from what it prints | Its three existing grants cover every call `--ci` makes, as documented; the first run (2026-12-07) confirmed it |
| Pinning test | `tests/test_deploy_workflow.py` reads the workflow as text, not as parsed YAML | The project has no YAML parser among its dependencies, and adding one is the owner's call |

#### First real run (2026-12-07)

The owner finished the setup (everything in the runbook's 9.2 except the cleanup
policy), switched the workflow on, started one run by hand on `main` and approved
it. The `deploy` job ran in `production`; the `refresh` job in the same run was
skipped. On the real services: Google accepted GitHub's token under the provider
condition as written; `gcloud` and Docker worked under the federated
credentials, including pulling the served image by digest; the deploy identity
described and deployed the service with its role on that one service; the index
gate read stats from both images and passed (32,242 entries in the new index);
the new revision took 100% of traffic; both unauthenticated smoke-test requests
got `401`, which also shows the token and public access were kept; and `live`
moved afterwards. The job took about two minutes. Before the switch was on, two
pushes had started the workflow and both runs were skipped without creating an
environment.

Still unverified: the weekly refresh end to end (the `schedule` event,
`production-refresh`, and Google refusing that environment to any other event),
which first fires the following Monday at 09:17 UTC and should be checked; a
deploy started by a push with the switch on; a rejected approval; a gate failure
on real data and `--index-gate warn`; whether a run awaiting approval holds the
concurrency group; `gh run rerun` on a scheduled run; the rollback commands; the
cleanup policy, which is not applied, and how many versions one push creates;
and a bot deploy by the pipeline identity, which is not built.

Known remainders, beyond those under "Deployment protections":

- Re-running a scheduled run by hand repeats it as a `schedule` event, so it reaches
  `production-refresh` without approval. It rebuilds the commit that run was started
  for; it cannot introduce new code.
- After a manual rollback the service is pinned to a revision, and later deploys
  create revisions that get no traffic until the owner sends traffic to the latest
  again. The runbook says to pause the workflow meanwhile.
- After a rollback from a bad index, the gate's next comparison is against that bad
  index, because it reads the last image deployed, not the one serving.
- The weekly refresh takes in more than rules data. The generic `Dockerfile` names
  its base images by tag and installs `git` with `apt-get`, and the workflow installs
  the current `gcloud`, so a refresh also ships whatever those resolve to that week,
  unapproved. "Deployment protections" below says the only new input is rules data;
  that holds for this repository's code and its locked Python dependencies, not for
  the base image. Pinning the base images by digest would close it, at the cost of
  the security patches a rebuild is meant to pick up (`docs/docker.md`, "Pinning").
- The approval on `production` decides when code on `main` is deployed, not whether.
  The refresh builds the head of `main` unattended, so a rejected deploy, or a merge
  outside the push filter, ships the following Monday. Branch protection on `main`
  is therefore the control that matters for what the unattended path builds.

### Deployment protections

This repository is public, so the workflow's run logs are too, and anything
that reaches `main` would otherwise deploy on its own. The protections come in
pairs: each GitHub-side control has a Google-side control that holds even if
the GitHub one is misconfigured or bypassed. Confirm claim names, role names
and flags against current GitHub and Google docs when implementing.

**GitHub side**

| Control | What it stops |
|---|---|
| Triggers are `push` to `main`, `schedule` and `workflow_dispatch` only; never `pull_request` or `pull_request_target` | Code from a fork or an unmerged branch running with deploy rights |
| A deploy started by a push or by hand runs in a GitHub environment, `production`, limited to the `main` branch and requiring the owner's approval | A merge or a compromised action deploying new code without a person agreeing to it |
| The weekly refresh runs in a second environment, `production-refresh`, limited to the `main` branch, with no reviewer; the job refuses to run there unless the event is `schedule` | A code deploy slipping through the unattended path |
| Branch protection on `main`: changes arrive by pull request with CI passing; no force pushes | Unreviewed code reaching the branch that deploys |
| Every action pinned to a full commit SHA | A retagged or compromised action release |
| Workflow permissions default to none; the deploy job alone gets `contents: read` and `id-token: write` | Any other job requesting a Google token |
| One deploy at a time (`concurrency` group, no cancellation mid-deploy) | Two runs racing to restart the VM |
| Fork pull requests need approval before any workflow runs (repository setting) | Drive-by workflow runs from new contributors |

The weekly index refresh runs unattended (decided 2026-12-07). It builds the
code already reviewed on `main` with locked dependencies; the only new input
is rules data, which is parsed, not executed. Its real risk is a quietly bad
build: an upstream layout change or a partial download can produce an index
with categories missing. The sanity gate in the workflow is the guard against
that, and a run that fails the gate leaves the previous images serving. Each
refresh also restarts the bot (about a minute) and invalidates cached `/ask`
answers, because the index version changes.

**Google side**

| Control | What it stops |
|---|---|
| The Workload Identity provider's attribute condition requires this repository (matched by its numeric ID, which survives a rename and cannot be reused), the `main` ref and one of the two deploy environments, `production` or `production-refresh` | Any other repository, branch or unapproved job exchanging a GitHub token for Google access, whatever the workflow file says |
| Only `pf-helper-deploy` can be impersonated through the pool; the two runtime identities cannot | A deploy job acting as the bot or the MCP server and reading their secrets |
| `pf-helper-deploy` holds roles on single resources, never on the project: writer on the one Artifact Registry repository, deployer on the one Cloud Run service, "act as" on `pf-helper-mcp` only, and a custom role with just get, stop and start on the one VM | A compromised deploy creating new resources, new identities or new bills |
| `pf-helper-deploy` has no Secret Manager role | The pipeline reading a secret, even if the workflow is rewritten |
| No service-account keys exist; where the project sits in an organization, the policy that forbids creating them is switched on | A long-lived credential that outlives the workflow |
| Cloud Run: max instances 1, already set | Unauthenticated traffic to the public URL scaling up cost |
| VM: Shielded VM, OS Login, project-wide SSH keys blocked, no inbound firewall rules | Access to the bot host by a path other than IAP |
| A billing budget on the project with alerts at 50%, 90% and 100% of $10 | A cost surprise going unnoticed. A budget alerts; it does not cap spending |
| Data Access audit logs switched on for Secret Manager | A secret being read without a record of who read it |
| The Cloud Run service is deployed by image digest; `live` is a convenience tag that only `pf-helper-deploy` can move | The service running an image other than the one the approved run built |

What stays visible in public logs: the project ID, the region, the identity
names and the Cloud Run URL. None of them grants access on its own. The URL is
guarded by the bearer token, and the attribute condition means that knowing
the pool's name is not enough to use it.

Known remainder: the VM pulls `bot:live` by tag at boot, so it trusts whatever
the deploy identity last pushed. Pinning the VM to a digest would mean editing
its boot config on every deploy; that is not worth it while one identity, behind
an approval, is the only writer.

---

## Code changes

**Core package** (useful on any host):

| File | Change |
|---|---|
| `pf_helper/server.py`, `pf_helper/cli.py` | `serve --transport/--host/--port/--no-auth`; HTTP app with bearer middleware; tool error instead of an empty result when the index is unusable |
| `pf_helper/config.py`, `pf_helper/answer/config.py`, `pf_helper/answer/service.py` | `PF_HELPER_STATE_DIR` for the cache and query log |
| `pf_helper/bot/main.py`, `pf_helper/bot/config.py` | Drop the Discord token from the environment after reading it; `/ask` concurrency cap, sized from memory when set to `auto` |

**Generic container:**

| File | Change |
|---|---|
| `Dockerfile`, `.dockerignore` (new) | Two-target image; extras as a build argument |
| `docs/docker.md` (new), `README.md` | Running either image on any host with plain environment variables |

**Google Cloud** (`deploy/gcp/`, plus the deploy workflow):

| File | Change |
|---|---|
| `deploy/gcp/entrypoint.py` (new) | Secret fetch described above |
| `deploy/gcp/Dockerfile` (new) | Generic `bot` image plus the entrypoint |
| `deploy/gcp/bootstrap.sh`, `deploy/gcp/cloud-init.yaml` (new) | Google Cloud setup and VM boot config, including the Google-side protections |
| `deploy/gcp/deploy-bot.sh` (new) | Manual build, push and VM restart for the bot, until the workflow has a bot job |
| `deploy/gcp/README.md` (new) | Owner runbook: bootstrap, entering secrets, adding the connector, rotation |
| `.github/workflows/deploy.yml`, `.github/actions/deploy-mcp/action.yml` (new) | Build, push, deploy, weekly refresh, with the GitHub-side protections |
| `deploy/gcp/index_gate.py`, `deploy/gcp/cleanup-policy.json` (new) | The index sanity gate's comparison; the image cleanup policy |

Each change ships with unit tests: the bearer middleware (missing, wrong and
correct token; refusal to start without one), the tool error for an unusable
index, the state-directory default, the
concurrency cap (an explicit number, `auto` under a container limit, `auto`
from `MemAvailable`, and the fallback when neither can be read), and the entrypoint's secret fetch against a faked metadata
server and API. One test asserts that no module under `pf_helper/` mentions a
Google endpoint, so the layering cannot erode unnoticed.

---

## Cost

List prices for `us-central1`, read on 2026-12-05. One month is 730 hours.

| Item | Monthly | Basis |
|---|---|---|
| e2-micro VM | $0 | Free tier; $6.11 without it |
| 30 GB standard disk | $0 | Free tier covers 30 GB-months |
| External IPv4 | $3.65 | $0.005/hour; the free allowance is one hour a month |
| Cloud Run MCP service | $0 | Free tier: 180,000 vCPU-seconds, 360,000 GiB-seconds, 2 million requests |
| Secret Manager | $0 | Six active versions and 10,000 accesses free |
| Artifact Registry | cents | 0.5 GB free; price beyond that not checked |
| Claude usage | $0 extra | Subscription |
| **Total** | **about $4** | |

---

## Rollout

| Phase | Work | Done when |
|---|---|---|
| 0 | Merge PR #49 | Done 2026-12-06: `/ask` cannot read host files on `main` |
| 1 | PR #8: pluggable `/ask` provider, run live against one non-Claude model | Done 2026-12-07: merged, live run against Gemini; the bot's provider is a configuration choice |
| 2 | Core hosting features: HTTP mode with bearer token, state directory, concurrency cap, Discord token dropped from the environment | Done 2026-12-07 (PRs #57, #61, #62). Each works on a PC with no cloud involved |
| 3 | Generic image | Done 2026-12-07 (PR #63). The `mcp` and `bot` containers run locally with secrets passed as plain environment variables |
| 4 | MCP server on Cloud Run | Done 2026-12-07 (PR #64): `tools/list` and a `search` call succeed through the Cloud Run service from Claude Code and from a claude.ai custom connector, and a request without the token gets `401` |
| 5 | `deploy/gcp/`: bootstrap script, entrypoint, VM, secrets entered | **Run for real on 2026-12-07 and working; not fully verified.** The bot is online from the VM, and the owner reports using `/about`, `/lookup`, `/search` and `/ask` (see "First real run" under "Phase 5 as built" for what the logs show and what is still unverified). Done when: the bot is online from the VM; `/lookup`, `/search`, `/ask` work; the PC bot is retired; memory headroom checked under two back-to-back asks. Still open of those: the PC bot retired, and the memory measurement (two back-to-back asks were answered in order, unmeasured) |
| 6 | Deploy workflow, weekly refresh, runbook | A push to `main` redeploys both; a scheduled run refreshes the index. **Built for the MCP server, set up and run for real once by hand on 2026-12-07; working.** That run, approved by the owner, deployed with `deploy-mcp.sh --ci` and passed the index gate and the smoke test. The unattended weekly refresh has not fired yet (first: the following Monday, 09:17 UTC; to be checked), no push has started a deploy with the switch on, and the cleanup policy is not applied. The bot half (a bot job in the workflow) is not built. See "Deploy workflow as built" |

Phase 4 needs only the MCP parts of Phases 2 and 3 and nothing from Phase 1,
because the MCP server makes no LLM calls; it can go first. Phase 5 needs
Phases 1 to 3.

---

## Risks and open questions

- **Memory on the e2-micro.** The 350 MiB peak excludes the OS and Docker. Phase
  5 measures it for real. The first real run (2026-12-07) had 528 MiB available
  at start and answered `/ask` without an out-of-memory event, including two
  questions back to back at a cap of 1; memory during an ask and under
  sustained use is not yet measured. Fallback: e2-small at $12.23/month plus
  the IP.
- **Connector details are untested.** The docs do not say which transport
  custom connectors use, and the form labels come from documentation, not the
  live UI. Phase 4 proves it.
- **Cold start.** The first MCP call after idle starts a container. The delay
  is unmeasured and could surface as a slow first tool call.
- **The CLI needs a writable config directory.** Its behaviour on a read-only
  root filesystem is undocumented; `/state/claude` should cover it.
- **Free-tier terms and prices can change.** The figures above are dated.
- **Build depends on AON and GitHub being up.** A failed build keeps the old
  images; it does not take anything down.
- **Repository settings are not in the repo.** The `production` environment,
  its required reviewer and branch protection on `main` are set by the owner
  in GitHub's settings, and nothing in the code can check them. The runbook
  lists them, and the Google-side attribute condition is the backstop. (Both
  environments and the protection on `main` were set on 2026-12-07.)
- **The build job holds deploy rights while it runs the ingest.** Building the
  image executes project dependencies and parses third-party content in the
  same job that can push images. Splitting build from push would narrow this,
  at the cost of passing a large image between jobs. Revisit if the project
  takes outside contributions.
- **The bot's figures assume the Claude provider.** Image size, memory and the
  concurrency cap were measured with it. Re-measure if the owner changes the
  provider the cloud bot uses.
- **Content licences.** Attribution shipped in PR #56 (`NOTICE.md`,
  `licenses/`, a one-line pointer on every bot reply and in the MCP server's
  instructions). The owner decided on 2026-12-07 to keep legacy (OGL) content
  that has no remastered equivalent, and to accept the open question over
  setting and lore text; `NOTICE.md` lists what remains unsettled. Two
  follow-ups reduce the exposure before the MCP server is public: dropping
  superseded legacy AON entries (#20) and showing each entry's licence (#59).

## Alternatives considered

| Option | Monthly | Why not |
|---|---|---|
| Cloud Run worker pool | about $28 | 1 vCPU minimum; seven times the VM's cost for less upkeep |
| Cloud Run "instance" resource | about $6 | Still in Preview; CPU throttled to a 6.25% baseline between bursts |
| e2-small VM | about $16 | No free tier; kept as the memory fallback |
| Cloud Run service, always on | about $47 | Dearer than a worker pool with no benefit here |
| Discord HTTP interactions on Cloud Run | about $0 | Needs the bot's command layer rewritten; Discord's 3-second reply deadline against an unmeasured cold start; `/ask` runs after the reply, which Cloud Run's default billing does not allow |
| MCP server on the VM | $0 | Needs a domain and TLS certificate managed by hand |
| OAuth on the MCP server | $0 | Unnecessary for one owner and a shared token |
| Terraform | $0 | More setup than two resources warrant |

Google's pricing page shows $11.61 for a one-instance worker pool in its worked
example. That figure matches the three-year committed-use rate, not the list
rate used here.

## Sources

Checked on 2026-12-05 and 2026-12-06: Google Cloud pricing pages for Cloud Run,
Compute Engine, VPC networking, disks and Secret Manager; the Google Cloud Free
Tier page; Cloud Run docs on worker pools, instances, billing settings and
secrets; Container-Optimized OS docs on running containers, cloud-init and the
filesystem; the MCP Python SDK v2 migration and troubleshooting guides; Claude
Code and Agent SDK docs on authentication, hosting, secure deployment, tool
configuration and settings sources; Claude help-centre and Desktop docs on
custom connectors; Discord's interactions documentation.
