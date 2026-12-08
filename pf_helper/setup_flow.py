"""Interactive first-time setup: build index, capture config, register clients."""

from __future__ import annotations

import getpass
import textwrap
from collections.abc import Callable

from pf_helper import userconfig
from pf_helper.answer.config import ENDPOINTS, PROVIDERS
from pf_helper.config import Config
from pf_helper.extras import install_hint
from pf_helper.ingest.build import IngestError, ensure_index
from pf_helper.install import register
from pf_helper.install.server_cmd import server_command


def _yn(input_fn: Callable[[str], str], prompt: str, *, default: bool) -> bool:
    suffix = " [Y/n] " if default else " [y/N] "
    ans = input_fn(prompt + suffix).strip().lower()
    if not ans:
        return default
    return ans.startswith("y")


def _ask_until_given(input_fn: Callable[[str], str], prompt: str, what: str) -> str:
    while True:
        value = input_fn(prompt).strip()
        if value:
            return value
        print(f"  {what} cannot be empty.")


def _configure_ask_provider(input_fn: Callable[[str], str]) -> None:
    while True:
        choice = input_fn(f"Provider [{'/'.join(PROVIDERS)}] (default claude-sdk): ")
        provider = choice.strip().lower() or "claude-sdk"
        if provider in PROVIDERS:
            break
        print("  Not one of the listed providers.")

    # Every key is written, None included, so a setting left over from an earlier
    # provider (a base URL, say) does not override the new one.
    ask: dict = {"provider": provider, "model": None, "base_url": None, "api_key_env": None}
    if provider != "claude-sdk":
        key_env = ENDPOINTS[provider].api_key_env
        ask["model"] = _ask_until_given(input_fn, "Model name, as the provider lists it: ", "Model")
        if provider == "openai-compatible":
            ask["base_url"] = _ask_until_given(
                input_fn, "Base URL (e.g. http://localhost:1234/v1): ", "Base URL"
            )
            key_env = input_fn("Environment variable holding the API key (Enter if none): ").strip()
            ask["api_key_env"] = key_env or None
        print(f"  This provider needs the openai extra: {install_hint('bot', 'openai')}.")
        if key_env:
            print(f"  Put the provider's API key in the {key_env} environment variable.")
    userconfig.write_file_config({"ask": ask})
    print("Saved /ask provider config.")


def _configure_discord(input_fn: Callable[[str], str], getpass_fn: Callable[[str], str]) -> None:
    token = getpass_fn("Discord bot token: ").strip()
    if not token:
        # An empty token on file would replace a good one, and the bot would then
        # fail at Discord's login with an error that does not point back here.
        print("  No token entered; skipping the Discord config. Nothing was saved.")
        return
    disc: dict = {"token": token}
    while True:
        gid = input_fn("Guild ID (optional, Enter to skip): ").strip()
        if not gid:
            break
        try:
            disc["guild_id"] = int(gid)
            break
        except ValueError:
            print("  Invalid Guild ID — enter a number, or press Enter to skip.")
    userconfig.write_file_config({"discord": disc})
    print("Saved Discord config.")


def _report(outcome: register.Outcome) -> bool:
    print(textwrap.indent(outcome.message, "  "))
    return outcome.ok


def run_setup(
    *,
    yes: bool = False,
    input_fn: Callable[[str], str] = input,
    getpass_fn: Callable[[str], str] = getpass.getpass,
) -> bool:
    """Walk through first-time setup: the index, the bot's settings, the clients.

    A step that fails is reported and the later steps still run, so one problem
    (no network for the index, say) does not cost the user the rest of setup.

    Args:
        yes: Build the index and ask nothing.
        input_fn: Asks a question and returns the answer.
        getpass_fn: Asks for a secret without echoing it.

    Returns:
        True if every step the user asked for was done, False if one failed.
    """
    cfg = Config.from_env()
    print(f"Data dir:    {cfg.data_dir}")
    if cfg.state_dir is not None:
        print(f"State dir:   {cfg.state_dir}")
    print(f"Config file: {userconfig.config_path()}")

    not_done: list[str] = []
    if not cfg.db_path.exists() and (
        yes or _yn(input_fn, "Build the rules index now? (~a few minutes)", default=True)
    ):
        try:
            ensure_index(cfg)
        except IngestError as exc:
            print(f"  The rules index was not built: {exc}")
            print("  Once that is fixed, build it with `pf-helper ingest`.")
            not_done.append("the rules index")

    if yes:
        if not_done:
            print("Setup did not finish: the rules index was not built.")
            return False
        print("Setup complete (non-interactive: index only).")
        return True

    if _yn(input_fn, "Configure the Discord bot?", default=False):
        _configure_discord(input_fn, getpass_fn)

    if _yn(input_fn, "Configure the /ask LLM provider?", default=False):
        _configure_ask_provider(input_fn)

    cmd = server_command()
    if _yn(input_fn, "Register the MCP server with Claude Desktop?", default=True):
        if not _report(register.desktop_outcome(cmd)):
            not_done.append("Claude Desktop registration")
    if _yn(input_fn, "Register the MCP server with Claude Code?", default=False):
        if not _report(register.claude_code_outcome(cmd)):
            not_done.append("Claude Code registration")

    if not_done:
        print(f"Setup finished, but not everything was done: {', '.join(not_done)}. See above.")
        return False
    print("Setup complete.")
    return True
