"""Interactive first-time setup: build index, capture config, register clients."""

from __future__ import annotations

import getpass
import subprocess
from collections.abc import Callable

from pf_helper import userconfig
from pf_helper.answer.config import ENDPOINTS, PROVIDERS
from pf_helper.config import Config
from pf_helper.ingest.build import ensure_index
from pf_helper.install import claude_code, desktop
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
        print("  Install the extra: uv sync --extra bot --extra openai")
        if key_env:
            print(f"  Put the provider's API key in the {key_env} environment variable.")
    userconfig.write_file_config({"ask": ask})
    print("Saved /ask provider config.")


def run_setup(
    *,
    yes: bool = False,
    input_fn: Callable[[str], str] = input,
    getpass_fn: Callable[[str], str] = getpass.getpass,
) -> None:
    cfg = Config.from_env()
    print(f"Data dir:    {cfg.data_dir}")
    if cfg.state_dir is not None:
        print(f"State dir:   {cfg.state_dir}")
    print(f"Config file: {userconfig.config_path()}")

    if not cfg.db_path.exists() and (
        yes or _yn(input_fn, "Build the rules index now? (~a few minutes)", default=True)
    ):
        ensure_index(cfg)

    if yes:
        print("Setup complete (non-interactive: index only).")
        return

    if _yn(input_fn, "Configure the Discord bot?", default=False):
        token = getpass_fn("Discord bot token: ").strip()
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

    if _yn(input_fn, "Configure the /ask LLM provider?", default=False):
        _configure_ask_provider(input_fn)

    cmd = server_command()
    if _yn(input_fn, "Register the MCP server with Claude Desktop?", default=True):
        try:
            path = desktop.register_desktop(cmd)
            print(f"  Registered with Claude Desktop at {path}. Restart Desktop.")
        except (RuntimeError, OSError) as exc:
            print(f"  Skipped Desktop: {exc}")
    if _yn(input_fn, "Register the MCP server with Claude Code?", default=False):
        manual_cmd = " ".join(claude_code.claude_code_argv(cmd))
        try:
            if claude_code.register_claude_code(cmd):
                print("  Registered with Claude Code.")
            else:
                print(f"  `claude` not found — run:\n    {manual_cmd}")
        except (subprocess.CalledProcessError, OSError) as exc:
            print(f"  Failed to register with Claude Code: {exc}")
            print(f"  You can run this manually:\n    {manual_cmd}")

    print("Setup complete.")
