"""Register the MCP server with the Claude Code CLI (`claude mcp add`)."""

from __future__ import annotations

import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable


def claude_code_argv(server_cmd: list[str], claude: str = "claude") -> list[str]:
    """The `claude mcp add` command line that registers the server.

    Args:
        server_cmd: The command that starts the MCP server.
        claude: The Claude Code executable: its resolved path, or the bare name.

    Returns:
        The argument list, executable first.
    """
    # User scope: the default, local, ties the server to the folder the command was
    # run in, and a rules assistant is wanted in every project. Claude's own options
    # must come before the server name; everything after `--` is the server command.
    return [claude, "mcp", "add", "--scope", "user", "pf-helper", "--", *server_cmd]


def manual_command(
    server_cmd: list[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
    platform: str = sys.platform,
) -> str:
    """The registration command as one line to paste into a shell.

    It is the command `register_claude_code` runs, quoted for the platform's shell,
    with plain `claude` standing in when the CLI is not on PATH.

    Args:
        server_cmd: The command that starts the MCP server.
        which: Finds an executable on PATH.
        platform: The `sys.platform` value to quote for.

    Returns:
        The command line.
    """
    argv = claude_code_argv(server_cmd, which("claude") or "claude")
    return subprocess.list2cmdline(argv) if platform == "win32" else shlex.join(argv)


def register_claude_code(
    server_cmd: list[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., object] = subprocess.run,
) -> bool:
    """Run `claude mcp add` if the CLI is on PATH; return False if it's absent.

    Args:
        server_cmd: The command that starts the MCP server.
        which: Finds an executable on PATH.
        run: Runs the command; `subprocess.run` outside tests.

    Returns:
        True once the command has run, False when there is no `claude` to run.

    Raises:
        subprocess.CalledProcessError: `claude mcp add` exited with an error.
        OSError: The executable could not be started.
    """
    claude = which("claude")
    if claude is None:
        return False
    # The resolved path, not the bare name: an npm install on Windows is `claude.cmd`,
    # which `which` finds but Windows will not start from the name alone.
    run(claude_code_argv(server_cmd, claude), check=True)
    return True
