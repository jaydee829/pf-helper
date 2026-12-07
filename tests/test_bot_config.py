import pytest

import pf_helper.bot.config as botcfg
from pf_helper.bot.config import BotConfig


def test_token_from_env_wins(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "envtok")
    monkeypatch.setattr(
        botcfg.userconfig, "load_file_config", lambda: {"discord": {"token": "filetok"}}
    )
    assert BotConfig.from_env().token == "envtok"


def test_token_from_config_file(monkeypatch):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    monkeypatch.setattr(
        botcfg.userconfig,
        "load_file_config",
        lambda: {"discord": {"token": "filetok", "guild_id": 7}},
    )
    cfg = BotConfig.from_env()
    assert cfg.token == "filetok" and cfg.guild_id == 7


def test_missing_token_raises(monkeypatch):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    monkeypatch.setattr(botcfg.userconfig, "load_file_config", dict)
    with pytest.raises(ValueError, match="DISCORD_BOT_TOKEN"):
        BotConfig.from_env()


def _file(monkeypatch, discord):
    monkeypatch.setattr(botcfg.userconfig, "load_file_config", lambda: {"discord": discord})


def test_ask_rate_limits_have_defaults(monkeypatch):
    _file(monkeypatch, {"token": "t"})
    cfg = BotConfig.from_env()
    assert (cfg.ask_per_minute, cfg.ask_per_hour) == (3, 20)


def test_ask_rate_limits_env_wins_over_file(monkeypatch):
    _file(monkeypatch, {"token": "t", "ask_per_minute": 5, "ask_per_hour": 50})
    cfg = BotConfig.from_env()
    assert (cfg.ask_per_minute, cfg.ask_per_hour) == (5, 50)
    monkeypatch.setenv("PF_HELPER_ASK_PER_MINUTE", "1")
    monkeypatch.setenv("PF_HELPER_ASK_PER_HOUR", "0")  # 0 switches that limit off
    cfg = BotConfig.from_env()
    assert (cfg.ask_per_minute, cfg.ask_per_hour) == (1, 0)


@pytest.mark.parametrize("value", ["many", "-1", "1.5"])
def test_bad_ask_rate_limit_names_the_setting(monkeypatch, value):
    _file(monkeypatch, {"token": "t"})
    monkeypatch.setenv("PF_HELPER_ASK_PER_HOUR", value)
    with pytest.raises(ValueError, match="PF_HELPER_ASK_PER_HOUR"):
        BotConfig.from_env()
