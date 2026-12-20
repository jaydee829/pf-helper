"""Test-wide isolation from whatever the machine running the tests happens to have.

Without this, a developer who has run `pf-helper setup` has a real config.toml holding a
Discord token and an /ask provider, and any test that calls a `from_env()` reads it. The
suite then passes on CI and fails on their machine (or the other way round).
"""

import pytest

_USER_ENV = (
    "PF_HELPER_CONFIG",
    "PF_HELPER_GOOGLE_OAUTH",
    "PF_HELPER_DATA_DIR",
    "PF_HELPER_STATE_DIR",
    "DISCORD_BOT_TOKEN",
    "PF_HELPER_DISCORD_GUILD_ID",
    "PF_HELPER_ASK_PROVIDER",
    "PF_HELPER_ASK_MODEL",
    "PF_HELPER_ASK_BASE_URL",
    "PF_HELPER_ASK_API_KEY_ENV",
    "PF_HELPER_ASK_ENGINE",
    "PF_HELPER_ASK_CONCURRENCY",
    "PF_HELPER_ASK_PER_MINUTE",
    "PF_HELPER_ASK_PER_HOUR",
)


@pytest.fixture(autouse=True)
def _isolate_user_config(tmp_path_factory, monkeypatch):
    """Point the config file at somewhere empty and drop the settings it layers under."""
    for var in _USER_ENV:
        monkeypatch.delenv(var, raising=False)
    absent = tmp_path_factory.mktemp("no-config") / "config.toml"
    monkeypatch.setenv("PF_HELPER_CONFIG", str(absent))
