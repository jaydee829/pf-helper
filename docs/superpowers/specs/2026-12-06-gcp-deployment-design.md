# PF_Helper — Google Cloud Deployment (Design Spec)

**Date:** 2026-12-06
**Status:** Draft for review. The hosting, credential and client choices under
"Decisions" were agreed in conversation; items marked *(proposed)* were not
discussed and are open to change. Nothing here is built yet.
**Builds on:** the MCP server and Discord bot on `main`. **Requires PR #49**
(the `/ask` lockdown) to be merged before the bot runs on any machine that
holds cloud credentials.

## Goal

Run two things on Google Cloud without changing how PF_Helper works locally:

1. **The Discord bot, always on**, so it no longer depends on a PC being awake.
2. **The rules MCP server, reachable remotely**, so Claude Code and Claude
   Desktop / claude.ai (and the mobile apps) can use `search` and `get_entry`
   from anywhere.

Secrets must never live in the repo, a container image or `config.toml` on the
host. Target running cost is about $4 per month.

## Decisions

| Question | Decision | Why |
|---|---|---|
| Bot host | One always-on **e2-micro VM** | About $4/month against about $28 for a Cloud Run worker pool (see "Cost") |
| Start/stop on demand | **No.** The VM stays on | Stopping saves at most the $3.65 IP charge and needs a second Discord app to start it again |
| Claude credential for `/ask` | **Subscription token** from `claude setup-token` | Owner's decision: a personal server used by the owner and a few friends (see "Subscription token") |
| MCP host | **Cloud Run service**, scale to zero | Free at this scale; gives a public HTTPS URL with no certificate to manage |
| MCP clients | **Claude Code and Claude Desktop / claude.ai**, one URL, one shared bearer token | Custom connectors accept an API key sent as `Authorization: Bearer`, so OAuth is not needed |
| Images | One Dockerfile, two targets: `bot` and `mcp` *(proposed)* | The public-facing MCP image should not carry the Claude CLI or Discord code |
| Secret delivery on the VM | Fetched inside the container at start *(proposed)* | Keeps values off the disk, out of instance metadata and out of `docker inspect` |
| Infrastructure tooling | One idempotent `gcloud` script *(proposed)* | Two resources do not justify Terraform and a state bucket |
| Concurrent `/ask` calls | Capped at 1 *(proposed)* | The VM has 1 GiB of RAM (see "Memory") |

## Non-goals

- No rewrite of the bot to Discord's HTTP interactions mode (see "Alternatives").
- No start/stop commands, schedules or auto-shutdown.
- No OAuth and no per-user access control on the MCP server.
- No change to local use: bare `pf-helper` still serves stdio, and `setup`,
  `register`, `ingest` and a locally run bot behave as they do today.
- No LiteLLM provider work (PR #8). "Secrets" notes only how its keys would fit.
- No high availability, autoscaling or multi-region.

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
  a non-root user, `CMD pf-helper serve --transport http`.
- **`bot` target:** adds the `bot` extra (discord.py and the Agent SDK with its
  CLI), same index, non-root user, `CMD pf-helper bot`.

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
3. runs it with `/mnt/stateful_partition/pf-helper` mounted at `/state`
   (that path survives reboots) and `Restart=always`.

Container output goes to Cloud Logging through the OS logging agent; confirm
the metadata key that enables it during Phase 2.

### Identity

Service account `pf-helper-bot`, with only:

- `secretmanager.secretAccessor` on `discord-bot-token` and
  `claude-oauth-token` (granted per secret, not project-wide);
- `artifactregistry.reader` on the image repository;
- `logging.logWriter`.

### Memory

One agent `/ask` peaked at 350 MiB, and each further concurrent ask adds a CLI
process of about 250 MiB, on a machine that also runs the OS and Docker. The
bot therefore wraps `ask()` in an `asyncio.Semaphore`
(`PF_HELPER_ASK_CONCURRENCY`, default 1). A queued user sees Discord's
"thinking" state; the follow-up window is 15 minutes. If 1 GiB proves too
tight, the fallback is an e2-small (2 GiB), which has no free tier.

### Operating rules

- **One bot process per token.** Once the VM is live, do not start the bot on a
  PC with the same token; both would receive every command. Local development
  uses a second Discord application.
- **Shutdown is abrupt.** `docker stop` sends SIGTERM and the bot has no
  handler. That is acceptable: the answer cache is transactional SQLite.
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
  This is an inference, not a tested fact.

The SDK rejects requests whose `Host` header is not allow-listed when it is
bound to localhost. On Cloud Run the app binds `0.0.0.0`; an optional
`PF_HELPER_MCP_ALLOWED_HOSTS` sets the allow-list explicitly. Confirm the
behaviour against the real `run.app` hostname in Phase 3.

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

New module `pf_helper/gcp_secrets.py`, standard library only. When
`PF_HELPER_GCP_SECRETS` is set (for example
`DISCORD_BOT_TOKEN=discord-bot-token,CLAUDE_CODE_OAUTH_TOKEN=claude-oauth-token`),
`pf-helper bot` does this before loading its config, for each variable not
already set:

1. gets an access token for the VM's service account from the metadata server;
2. reads the latest version of the named secret from the Secret Manager API;
3. places the value in `os.environ`.

After `BotConfig` has read it, the bot removes `DISCORD_BOT_TOKEN` from
`os.environ`, so the Claude CLI child process does not inherit it. With the
variable unset the module does nothing, so local runs are unaffected. Confirm
both endpoints against current Google docs when implementing.

### Identities

| Identity | Purpose | Can do |
|---|---|---|
| `pf-helper-bot` | VM runtime | Read two secrets, pull images, write logs |
| `pf-helper-mcp` | Cloud Run runtime | Read one secret |
| `pf-helper-deploy` | GitHub Actions, via Workload Identity Federation limited to this repo's `main` | Push images, deploy the Cloud Run service, stop and start the VM |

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

If PR #8 lands, a LiteLLM provider key is one more secret delivered the same
way.

---

## Component 5 — Build, deploy and index refresh

### One-time bootstrap

`deploy/bootstrap.sh`, run once by the owner under their own `gcloud` login.
Idempotent. It enables the APIs, creates the Artifact Registry repository, the
three identities and their bindings, the three empty secrets, the Workload
Identity Federation pool, the firewall posture and the VM with its cloud-init.
It prints the commands for entering the secret values and does not read them.

### Deploy workflow

`.github/workflows/deploy.yml`, triggered by a push to `main` after CI passes,
by a weekly schedule, and manually.

1. Authenticate through Workload Identity Federation.
2. Build the `mcp` and `bot` targets. The ingest runs here, so every deploy
   carries a fresh index.
3. Push both images, tagged with the commit SHA and `live`.
4. Deploy the Cloud Run service to the new image.
5. Stop and start the VM so it pulls `bot:live` (about a minute of downtime).
6. Smoke test: an unauthenticated request to `/mcp` must return `401`.

If AON or GitHub is down the build fails and the previous images keep running.
An Artifact Registry cleanup policy keeps the last three images.

Project ID, region and identity names are GitHub **variables**, not secrets.

---

## Code changes

| File | Change |
|---|---|
| `pf_helper/server.py`, `pf_helper/cli.py` | `serve --transport/--host/--port/--no-auth`; HTTP app with bearer middleware |
| `pf_helper/config.py`, `pf_helper/answer/config.py`, `pf_helper/answer/service.py` | `PF_HELPER_STATE_DIR` for the cache and query log |
| `pf_helper/gcp_secrets.py` (new) | Secret fetch described above |
| `pf_helper/bot/main.py` | Call the secret fetch; drop the Discord token from the environment; `/ask` concurrency cap |
| `Dockerfile`, `.dockerignore` (new) | Two-target image |
| `deploy/bootstrap.sh`, `deploy/cloud-init.yaml` (new) | Google Cloud setup and VM boot config |
| `.github/workflows/deploy.yml` (new) | Build, push, deploy, weekly refresh |
| `docs/gcp-deployment.md` (new), `README.md` | Owner runbook: bootstrap, entering secrets, adding the connector, rotation |

Each change ships with unit tests: the bearer middleware (missing, wrong and
correct token; refusal to start without one), the state-directory default, the
secret fetch against a faked metadata server and API, and the concurrency cap.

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
| 0 | Merge PR #49 | `/ask` cannot read host files on `main` |
| 1 | Image, state directory, secret fetch, concurrency cap | The `bot` container runs locally against a test Discord app with secrets passed as plain environment variables |
| 2 | Bootstrap script, VM, secrets entered | The bot is online from the VM; `/lookup`, `/search`, `/ask` work; the PC bot is retired; memory headroom checked under two back-to-back asks |
| 3 | HTTP mode, Cloud Run service | `tools/list` and a `search` call succeed from Claude Code and from a Claude Desktop connector; a request without the token gets `401` |
| 4 | Deploy workflow, weekly refresh, runbook | A push to `main` redeploys both; a scheduled run refreshes the index |

Phases 2 and 3 are independent after Phase 1 and can go in either order.

---

## Risks and open questions

- **Memory on the e2-micro.** The 350 MiB peak excludes the OS and Docker. Phase
  2 measures it for real. Fallback: e2-small at $12.23/month plus the IP.
- **Connector details are untested.** The docs do not say which transport
  custom connectors use, and the form labels come from documentation, not the
  live UI. Phase 3 proves it.
- **Cold start.** The first MCP call after idle starts a container. The delay
  is unmeasured and could surface as a slow first tool call.
- **The CLI needs a writable config directory.** Its behaviour on a read-only
  root filesystem is undocumented; `/state/claude` should cover it.
- **Free-tier terms and prices can change.** The figures above are dated.
- **Build depends on AON and GitHub being up.** A failed build keeps the old
  images; it does not take anything down.
- **ORC attribution** for hosted rules text is tracked on the roadmap and
  matters more once the MCP server is public-facing.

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
