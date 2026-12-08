"""How to install the optional extras, worded once for every message that says it.

The Discord bot's packages are the `bot` extra, and an /ask provider other than
`claude-sdk` needs the `openai` extra as well. A plain install has neither.
"""

from __future__ import annotations


def install_hint(*extras: str) -> str:
    """Commands that install pf-helper with the given extras.

    There is one for each way pf-helper gets installed, because the reader of an error
    message may have used either: as a tool (the README's route) or as a checkout
    run with `uv run`.

    Args:
        extras: The extras wanted, all of them. Each command replaces the set that is
            installed, so naming `openai` alone would take the bot's packages away.

    Returns:
        One sentence fragment naming both commands.
    """
    spec = ",".join(extras)
    flags = " ".join(f"--extra {extra}" for extra in extras)
    return (
        f'`uv tool install ".[{spec}]"` in the PF_Helper folder '
        f"(or `uv sync {flags}` if you run it from a checkout with `uv run`)"
    )
