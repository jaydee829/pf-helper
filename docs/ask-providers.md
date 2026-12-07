# Choosing the LLM behind `/ask`

`/ask` is the only part of PF_Helper that needs an LLM. `/lookup`, `/search`
and the MCP server work without one. This page compares the ways to supply
that LLM and records why the code supports the ones it does.

**Checked on 6 December 2026.** Plans, limits and terms change often, so
re-read the linked source before relying on a claim. Claims marked † come from
search-result excerpts of the official page, because the page itself could not
be opened from where this was written; their wording is not confirmed. Everything
else was read directly in the vendor's repository, on PyPI, or measured (see
[How this was checked](#how-this-was-checked)).

## Summary

| Option | Cost beyond what you already pay | In PF_Helper | Can the model be held to the two rules tools? | Verdict |
|---|---|---|---|---|
| 1. Claude subscription, through the Claude Agent SDK | None | Yes, the default | Yes | Works today |
| 2. ChatGPT subscription, through Codex | None | No | No supported way | Not planned |
| 3. Gemini subscription, through Antigravity CLI | None | No | No reliable way | Not planned |
| 4. API key, or a local model | Per token; nothing with Gemini's free tier or a local model | Yes: `openai`, `gemini`, `openrouter`, `ollama`, `openai-compatible` | Yes, there are no other tools | Works today |

## What `/ask` needs from a provider

1. **Tool calling** over two tools, `search` and `get_entry`, so answers are
   grounded in the rules index.
2. **Nothing else within reach.** Questions are untrusted text typed into
   Discord. An agent with file, shell or web tools left on can be asked to read
   the host's files, including the config that holds the bot token.
3. **Sign-in that works unattended** on a host with no browser, and keeps
   working.
4. **A small install.** The planned host is a small VM.

## Two kinds of provider

A **subscription** (Claude, ChatGPT, Gemini) is used through that vendor's own
agent program. Each one is a coding agent with built-in file and
shell tools that must be switched off, each needs its own integration, and each
vendor has terms about who may use the plan.

An **API key** is one plain chat request that carries our two tools. No
built-in tools exist, and one integration covers most vendors, because they
offer the same request format.

So Gemini and ChatGPT each appear twice below: once as a subscription (options
2 and 3) and once as a key (option 4).

## Option 1: Claude subscription (the default)

- **How:** the `bot` extra installs `claude-agent-sdk`, which runs the Claude
  Code CLI. Sign in with `claude login`, or on a host run `claude setup-token`
  and set `CLAUDE_CODE_OAUTH_TOKEN`.
- **Tools:** `_locked_down_options()` in `pf_helper/answer/engines.py` passes
  `tools=[]`, `setting_sources=[]` and `strict_mcp_config=True`. The model sees
  only `search` and `get_entry`.
- **Terms:** the
  [Agent SDK docs](https://code.claude.com/docs/en/agent-sdk/overview) say:
  "Unless previously approved, Anthropic does not allow third party developers
  to offer claude.ai login or rate limits for their products, including agents
  built on the Claude Agent SDK." They do not say whether a personal bot that
  answers its owner and a few friends counts. Whoever runs the bot decides
  whether their use fits.
- **Limits:** questions draw on the same plan limits as the owner's own use.
- **Without a subscription:** the same provider accepts `ANTHROPIC_API_KEY`
  (paid per token) or Claude on Vertex AI. That is a configuration change only.

## Option 2: ChatGPT subscription, through Codex

It can be made to run. The Codex CLI supports "Sign in with ChatGPT" for Plus,
Pro, Business, Edu and Enterprise plans
([README](https://github.com/openai/codex/blob/main/README.md)). The official
Python SDK, `openai-codex` (0.174.0, 4 December 2026), reuses a stored sign-in
and offers `login_chatgpt_device_code()` for hosts with no browser
([SDK README](https://github.com/openai/codex/blob/main/sdk/python/README.md)).
MCP servers are configured under `[mcp_servers.<name>]`.

It is not planned, for four reasons:

1. **No supported way to allow only our tools.** Shell
   (`features.shell_tool = false`), web search and other features can be
   switched off one at a time. From reading the source (not tested), the
   file-editing tool `apply_patch` has no switch. Open requests for an
   MCP-only mode have no maintainer answer
   ([#6049](https://github.com/openai/codex/issues/6049),
   [#60069](https://github.com/openai/codex/issues/60069),
   [#63447](https://github.com/openai/codex/issues/63447)). A list of flags to
   turn off has to be re-checked on every Codex upgrade.
2. **Terms.** OpenAI's
   [Terms of Use](https://openai.com/policies/row-terms-of-use/)† say: "You may
   not share your account credentials or make your account available to anyone
   else". Its
   [guide to automation](https://developers.openai.com/codex/auth/ci-cd-auth)†
   calls an API key "the right way to authenticate automation". A bot that
   answers other people's questions on one plan sits against that wording.
3. **Size.** The Linux binary is a 171 MB download and 410 MB on disk, and the
   [install guide](https://github.com/openai/codex/blob/main/docs/install.md)
   states a 4 GB memory minimum.
4. **Limits.** Use counts against the plan's five-hour and weekly allowance†,
   shared with the owner's own ChatGPT and Codex use.

One thing to watch: OpenAI is previewing
["Sign in with ChatGPT" plan usage](https://developers.openai.com/siwc/token-sharing-open-source)†
for open-source tools that run locally. Its terms† require requests to come
from the plan holder's own machine and bar sharing usage, so it could suit a
single-user local `/ask`, not a shared bot.

## Option 3: Gemini subscription, through Antigravity CLI

- **Gemini CLI no longer takes personal Google accounts.** Free, Google AI Pro
  and Ultra accounts moved to Antigravity CLI (`agy`) on 18 June 2026
  ([README](https://github.com/google-gemini/gemini-cli/blob/main/README.md)).
  Gemini CLI remains for paid API keys and enterprise licences.
- **Its sign-in may not be used from other software.** Doing so "is a violation
  of applicable terms and policies. Such actions may be grounds for suspension
  or termination of your account."
  ([terms](https://github.com/google-gemini/gemini-cli/blob/main/docs/resources/tos-privacy.md))
- **Antigravity CLI runs unattended** (`agy -p --output-format json`), and its
  [FAQ](https://antigravity.google/docs/faq/)† permits that. The same FAQ†
  says: "repurposing the Antigravity harness as a raw model proxy for an
  external agent loop or sharing, pooling, or reselling individual entitlements
  across multiple users is not permitted." A bot that answers other people on
  one plan plausibly falls under that.
- **Built-in tools cannot be reliably removed.** The controls are permission
  rules and a sandbox†. The default mode reads files outside the working folder
  without asking
  ([changelog](https://github.com/Google-Antigravity/antigravity-cli/blob/main/CHANGELOG.md)),
  and an open bug report says built-in tools stay available to an agent
  defined with none
  ([#1015](https://github.com/Google-Antigravity/antigravity-cli/issues/1015)).
- **The Antigravity Python SDK does have a tool allowlist**, but it signs in
  with an API key or Vertex AI, not a Google account
  ([README](https://github.com/Google-Antigravity/antigravity-sdk-python)).
  That makes it option 4.

A Google AI plan does help with an API key. See the next section.

## Option 4: API key, or a local model

- **How:** set `provider` to `openai`, `gemini`, `openrouter`, `ollama` or
  `openai-compatible`, and install the `openai` extra. The engine in
  `pf_helper/answer/openai_engines.py` runs its own short loop (at most six
  turns) and executes `search` and `get_entry` as ordinary Python functions.
  The key is read from the vendor's usual environment variable.
- **Tools:** nothing to lock down. The model can only ask for the two tools the
  request describes.

### Using a key without paying per token

| Route | What you get | What to know |
|---|---|---|
| Gemini API free tier† | Google's smallest current model (Gemini 4 Hydrogen), with tool calling | Google may use unpaid requests to improve its products, and human reviewers may read them†. People in the EEA, Switzerland and the UK must use the paid tier†. Rate limits are shown only in AI Studio. |
| Google AI Pro or Ultra plan† | A monthly Gemini API credit ($10 on Pro), claimed in AI Studio and spent on a paid key | The closest thing to using a Gemini subscription for `/ask`. Only the main subscriber gets it. |
| Local model with Ollama | No key and no charges | Needs a machine that can run a tool-calling model. A small VM cannot. |

Otherwise the key is billed per token. `/ask` sends a handful of rules entries
per question and frequent questions are cached, so a bot for one game group is
a light user.

### Which library

The engine uses the `openai` package with a configurable base URL. It was
first written on LiteLLM and changed in December 2026; this section records
why. The engine needs one function (an async chat request with tools) and a set
of error types. Package counts are for Python 3.14 on Linux, installed alone.

| Library | Latest | Packages | Wheels | Notes |
|---|---|---|---|---|
| [LiteLLM](https://github.com/BerriAI/litellm) | 1.112.2, 4 Dec 2026 | 60 | 96 MB | Used at first. Two malicious releases in 2026 (below). Requires `boto3`, `tokenizers` and `huggingface-hub`. |
| [`openai`](https://github.com/openai/openai-python) with a custom `base_url` | 3.65.0, 5 Dec 2026 | 14 | 6 MB | **Used now.** Same request, reply and error names as LiteLLM. Depends on each vendor's OpenAI-compatible endpoint. |
| [any-llm](https://github.com/mozilla-ai/any-llm) | 1.57.0, 4 Dec 2026 | 26 | 12 MB | Same call shape as LiteLLM. Unified error types are opt-in. First stable release was October 2025. |
| [Pydantic AI](https://github.com/pydantic/pydantic-ai) (slim) | 2.79.0, 4 Dec 2026 | 26 | 13 MB | A framework with its own message types; more than this needs. |
| [aisuite](https://github.com/andrewyng/aisuite) | 0.2.0, 18 Sep 2026 | 13 | 4 MB | One release in twelve months; pins old vendor SDK versions. |

Added to this project's bot install, LiteLLM brought 33 new packages;
`openai` brings 2.

**LiteLLM's 2026 security record** (from the maintainers' own reports):

- **24 March:** versions 1.82.7 and 1.82.8 on PyPI carried a credential
  stealer, after a compromised scanner in the project's CI leaked its
  publishing access
  ([report](https://docs.litellm.ai/blog/security-update-march-2026)).
- **21 October:** version 1.107.0 was live for about two hours with malware
  that "steals credentials and loads remote-code execution tools"
  ([report](https://docs.litellm.ai/blog/security-incident-oct-21-2026)). The
  attacker ran the project's real release workflow against a lookalike
  repository, so the package was validly signed and had valid provenance. The
  safeguards added after March did not stop it.
- All three versions are gone from PyPI. The project has since changed its
  signing and account setup; one planned safeguard, checking published
  packages against the source tag, is still listed as due 31 December 2026
  ([changes](https://docs.litellm.ai/blog/security-changes-after-oct-21-2026)).

Both attacks collected environment variables and cloud credentials. The bot's
process holds the Discord token and the LLM credential, and a cloud identity
when hosted, so this is the exposure that matters here.

**The `openai` package covers the same ground.** LiteLLM's error types are
subclasses of the `openai` package's, and the vendors people are likely to use
accept the same request:

| Vendor | Base URL | Tool calling | Caveat |
|---|---|---|---|
| OpenAI | the default | Yes | |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | Yes | Google calls the endpoint beta†. Each tool call carries a signature that must be sent back unchanged; the engine does. |
| Ollama | `http://localhost:11434/v1/` | Yes | No `tool_choice`; the key is ignored. |
| OpenRouter | `https://openrouter.ai/api/v1` | Yes† | An error can arrive inside a successful reply†. |
| Anthropic | `https://api.anthropic.com/v1/` | Yes | Anthropic calls it "not considered a long-term or production-ready solution". Use option 1 with `ANTHROPIC_API_KEY` instead. |

What the change cost:

- LiteLLM's `vendor/model` names and automatic key lookup are gone. A small
  table in `pf_helper/answer/config.py` gives `openai`, `gemini`, `openrouter`
  and `ollama` their address and key variable; anything else is
  `openai-compatible` with a `base_url`.
- Vendors with no OpenAI-compatible endpoint (Amazon Bedrock, for one) are not
  reachable. Claude on Vertex AI stays reachable through option 1.

## Recommendation

1. **Keep two providers in the code:** `claude-sdk`, and one API-key provider.
   Do not add Codex or Antigravity engines. Neither can be held to the two
   rules tools, and both vendors' terms speak against one plan answering
   several people.
2. **Use the `openai` package with a configurable base URL, not LiteLLM.** It
   does the same job here with 2 added packages instead of 33 and without
   LiteLLM's record. Done in December 2026.
3. **For no per-token bill without a Claude plan,** use a Gemini API
   free-tier key, or Ollama on a capable machine.

## Switching provider

Change `provider` and `model`, and restart the bot. Nothing else moves with it:

- **Cached answers stay.** The cache is keyed by question and index version, not
  by provider, so answers already cached keep being served until they age out or
  the index is rebuilt. This is deliberate: an answer is about the rules, not
  about who wrote it.
- **Answers say which engine replied,** as `agent:<provider>` or `rag:<provider>`
  in the Discord footer and the query log, so a fallback is visible.
- **The index and the MCP server are unaffected.** Neither involves the LLM.

## Verified live

On 6 December 2026, `provider = "gemini"` with `model = "gemini-4-hydrogen"` on a
free-tier key answered real questions through both engines, with tool calls and
AON citations (`tests/test_openai_live.py`, plus two questions through `ask()`).
One request hit the free tier's rate limit and fell back to the single-shot
engine, as intended.

## How this was checked

- **Read directly, 6 December 2026:** clones of `google-gemini/gemini-cli`,
  `Google-Antigravity/antigravity-cli`, `Google-Antigravity/antigravity-sdk-python`,
  `openai/codex` (commit `4a7cc49`) and `BerriAI/litellm-docs` (commit
  `422095c`, the source of the LiteLLM reports); PyPI's package records; the
  Claude Agent SDK docs; current `openai` package docs; Google's pages on its
  OpenAI-compatible endpoint and tool-call signatures (through a docs mirror).
- **Measured:** package counts with `uv pip compile`; the 33 and 2 from this
  project's `uv.lock` and a dry-run install; the error-type relationship by
  importing `litellm` 1.112.2 and `openai` 3.65.0.
- **† Not read directly:** pages on openai.com, developers.openai.com,
  help.openai.com, antigravity.google, ai.google.dev and aistudio.google.com.
- **Not tested:** options 2 and 3 were never run. Option 4 is covered by tests
  that drive the real `openai` package against a local stand-in server, and by
  the live run above. That run used Gemini only: the `openai`, `openrouter`
  and `ollama` presets have not been run against the real service.
