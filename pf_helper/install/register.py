"""Register with a client and say how it went, for `pf-helper register` and `pf-helper setup`.

Both commands meet the same failures (no Claude Desktop on this OS, a config file that
is not JSON, a `claude` that is missing or refuses). They are turned into messages
here, once, so neither command shows a traceback for them.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from pf_helper.install import claude_code, desktop


@dataclass(frozen=True)
class Outcome:
    """How one registration went.

    Attributes:
        ok: True when the client is now registered.
        message: What to tell the user. It may run to several lines when it carries
            a command to run by hand.
    """

    ok: bool
    message: str


def desktop_outcome(server_cmd: list[str]) -> Outcome:
    """Register the server with Claude Desktop.

    Args:
        server_cmd: The command that starts the MCP server.

    Returns:
        Whether it worked, with the message to show.
    """
    try:
        path = desktop.register_desktop(server_cmd)
    except (RuntimeError, OSError) as exc:
        return Outcome(False, f"Could not register with Claude Desktop: {exc}")
    return Outcome(True, f"Registered with Claude Desktop at {path}. Restart Desktop to load it.")


def claude_code_outcome(server_cmd: list[str]) -> Outcome:
    """Register the server with Claude Code, for the user's every project.

    Args:
        server_cmd: The command that starts the MCP server.

    Returns:
        Whether it worked, with the message to show. A failure carries the command
        to run by hand.
    """
    by_hand = f"To register by hand, run:\n  {claude_code.manual_command(server_cmd)}"
    try:
        found = claude_code.register_claude_code(server_cmd)
    except subprocess.CalledProcessError as exc:
        return Outcome(
            False,
            f"Failed to register with Claude Code: `claude mcp add` exited with status "
            f"{exc.returncode}; its own message is above. If it says pf-helper already "
            "exists, run `claude mcp remove pf-helper --scope user` and try again.\n" + by_hand,
        )
    except OSError as exc:
        return Outcome(
            False,
            f"Failed to register with Claude Code: could not start `claude` ({exc}).\n" + by_hand,
        )
    if not found:
        return Outcome(
            False,
            "The `claude` command was not found on PATH. Install Claude Code, or open a "
            "terminal where `claude` works.\n" + by_hand,
        )
    return Outcome(True, "Registered with Claude Code for your user account (all projects).")
