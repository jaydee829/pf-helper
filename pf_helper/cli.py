"""Unified `pf-helper` CLI. Bare invocation runs the MCP server (back-compat)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import NoReturn

# The packages of the `bot` extra, by import name.
_BOT_MODULES = frozenset({"discord", "claude_agent_sdk"})


def _fail(command: str, message: str) -> NoReturn:
    """Stop with a message for the user on stderr and a non-zero exit, not a traceback."""
    print(f"pf-helper {command}: {message}", file=sys.stderr)
    raise SystemExit(1)


def _cmd_serve(args: argparse.Namespace) -> None:
    from pf_helper.server import main as serve_main

    # getattr: bare `pf-helper` reaches here with no serve options parsed.
    serve_main(
        getattr(args, "transport", "stdio"),
        host=getattr(args, "host", None),
        port=getattr(args, "port", None),
        no_auth=getattr(args, "no_auth", False),
    )


def run_bot() -> None:
    """Run the Discord bot, or say how to install it if its packages are missing.

    Raises:
        SystemExit: The `bot` extra is not installed.
    """
    try:
        from pf_helper.bot.main import main as bot_main
    except ModuleNotFoundError as exc:
        # Only the extra's own packages: any other missing module is a bug to see in full.
        if (exc.name or "").partition(".")[0] not in _BOT_MODULES:
            raise
        from pf_helper.extras import install_hint

        _fail(
            "bot",
            f"the Discord bot's packages are not installed (no module named {exc.name!r}). "
            f"Install pf-helper with the bot extra: {install_hint('bot')}.",
        )
    bot_main()


def _cmd_bot(args: argparse.Namespace) -> None:
    run_bot()


def _cmd_ingest(args: argparse.Namespace) -> None:
    from pf_helper.config import Config
    from pf_helper.ingest.build import IngestError, run_ingest

    try:
        run_ingest(Config.from_env(), refresh=args.refresh)
    except IngestError as exc:
        _fail("ingest", str(exc))


def _cmd_register(args: argparse.Namespace) -> None:
    from pf_helper.install import claude_code, desktop, register, server_cmd

    cmd = server_cmd.server_command()
    if args.client == "desktop":
        if args.print_only:
            print(json.dumps(desktop.merge_server_entry({}, cmd), indent=2))
            return
        outcome = register.desktop_outcome(cmd)
    else:  # claude-code
        if args.print_only:
            print(claude_code.manual_command(cmd))
            return
        outcome = register.claude_code_outcome(cmd)
    if not outcome.ok:
        _fail("register", outcome.message)
    print(outcome.message)


def _cmd_print_config(args: argparse.Namespace) -> None:
    from pf_helper.install import desktop, server_cmd

    print(json.dumps(desktop.merge_server_entry({}, server_cmd.server_command()), indent=2))


def _cmd_setup(args: argparse.Namespace) -> None:
    from pf_helper.setup_flow import run_setup

    if not run_setup(yes=args.yes):
        raise SystemExit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pf-helper", description="Pathfinder 2e rules assistant")
    sub = parser.add_subparsers(dest="command")
    srv = sub.add_parser(
        "serve",
        help="Run the MCP server",
        description=(
            "Run the MCP server. Over stdio (the default) a client on this machine starts it. "
            "Over HTTP it listens at /mcp and every request must carry "
            "`Authorization: Bearer <token>`, with the token read from PF_HELPER_MCP_TOKEN."
        ),
    )
    srv.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    srv.add_argument("--host", default=None, help="HTTP only: address to bind (default 127.0.0.1)")
    srv.add_argument(
        "--port", type=int, default=None, help="HTTP only: port to bind (default $PORT, else 8000)"
    )
    srv.add_argument(
        "--no-auth",
        action="store_true",
        help="HTTP only: serve without an access token. Without this flag, HTTP mode "
        "refuses to start when PF_HELPER_MCP_TOKEN is not set",
    )
    srv.set_defaults(func=_cmd_serve)
    sub.add_parser("bot", help="Run the Discord bot").set_defaults(func=_cmd_bot)
    ing = sub.add_parser("ingest", help="Build/refresh the rules index")
    ing.add_argument("--refresh", action="store_true")
    ing.set_defaults(func=_cmd_ingest)
    reg = sub.add_parser("register", help="Register the MCP server with a client")
    reg.add_argument("--client", choices=["desktop", "claude-code"], required=True)
    reg.add_argument(
        "--print", dest="print_only", action="store_true", help="Print config instead of writing"
    )
    reg.set_defaults(func=_cmd_register)
    sub.add_parser("print-config", help="Print MCP config to paste manually").set_defaults(
        func=_cmd_print_config
    )
    st = sub.add_parser("setup", help="Interactive first-time setup")
    st.add_argument("--yes", action="store_true", help="Non-interactive: build index, skip prompts")
    st.set_defaults(func=_cmd_setup)
    return parser


def main(argv: list[str] | None = None) -> None:
    from pf_helper.userconfig import ConfigFileError

    try:
        _dispatch(argv)
    except ConfigFileError as exc:
        # config.toml is broken or unreadable. The message says which file and what to
        # do; a traceback would bury that, and carrying on would ignore the user's settings.
        raise SystemExit(f"pf-helper: {exc}") from exc


def _dispatch(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if getattr(args, "func", None) is None:
        _cmd_serve(args)  # bare `pf-helper` -> serve (preserves existing Desktop wiring)
        return
    args.func(args)
