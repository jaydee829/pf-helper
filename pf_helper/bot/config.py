"""Discord-bot configuration from env vars, falling back to config.toml."""

from __future__ import annotations

import os
from dataclasses import dataclass

from pf_helper import userconfig

# /ask spends the operator's LLM quota, so each Discord user gets a short-term and a
# long-term allowance. Three a minute covers a follow-up or a rephrasing; twenty an hour
# is more than a rules-heavy session needs and far below what would drain a subscription.
DEFAULT_ASK_PER_MINUTE = 3
DEFAULT_ASK_PER_HOUR = 20


def _count(env_name: str, table: dict, key: str, default: int) -> int:
    """A whole number of zero or more from the environment, then the file, then the default."""
    raw = os.environ.get(env_name)
    if raw is None or not raw.strip():
        raw = table.get(key)
    if raw is None or isinstance(raw, str) and not raw.strip():
        return default
    text = str(raw).strip()
    if isinstance(raw, bool) or not text.isdecimal():
        raise ValueError(
            f"{env_name} (or [discord] {key}) must be a whole number, 0 or more, not {raw!r}."
        )
    return int(text)


@dataclass(frozen=True)
class BotConfig:
    """Settings for the Discord front-end.

    Attributes:
        token: The bot token.
        guild_id: Register the commands to this one guild, or None for global commands.
        ask_per_minute: /ask uses each user may make per minute; 0 for no such limit.
        ask_per_hour: /ask uses each user may make per hour; 0 for no such limit.
    """

    token: str
    guild_id: int | None = None
    ask_per_minute: int = DEFAULT_ASK_PER_MINUTE
    ask_per_hour: int = DEFAULT_ASK_PER_HOUR

    @classmethod
    def from_env(cls) -> BotConfig:
        disc = userconfig.load_file_config().get("discord", {})
        token = os.environ.get("DISCORD_BOT_TOKEN") or disc.get("token")
        if not token:
            raise ValueError("DISCORD_BOT_TOKEN is required to run the bot (env or config.toml)")
        gid_env = os.environ.get("PF_HELPER_DISCORD_GUILD_ID")
        gid = gid_env if gid_env else disc.get("guild_id")
        return cls(
            token=str(token),
            guild_id=int(gid) if gid else None,
            ask_per_minute=_count(
                "PF_HELPER_ASK_PER_MINUTE", disc, "ask_per_minute", DEFAULT_ASK_PER_MINUTE
            ),
            ask_per_hour=_count(
                "PF_HELPER_ASK_PER_HOUR", disc, "ask_per_hour", DEFAULT_ASK_PER_HOUR
            ),
        )
