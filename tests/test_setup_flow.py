from pathlib import Path

import pytest

import pf_helper.setup_flow as sf
from pf_helper.config import Config
from pf_helper.ingest.build import IngestError
from pf_helper.install import claude_code, desktop


def _fake_inputs(answers):
    it = iter(answers)
    return lambda prompt="": next(it)


def test_setup_builds_index_saves_token_registers(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)  # no db -> build path
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))
    built, written, registered = [], [], []
    monkeypatch.setattr(sf, "ensure_index", lambda c: built.append(c))
    monkeypatch.setattr(
        sf.userconfig,
        "write_file_config",
        lambda updates: written.append(updates) or Path("x"),
    )
    monkeypatch.setattr(sf, "server_command", lambda: ["pf", "serve"])
    monkeypatch.setattr(
        desktop,
        "register_desktop",
        lambda cmd: registered.append(("desktop", cmd)) or Path("d"),
    )
    monkeypatch.setattr(
        claude_code,
        "register_claude_code",
        lambda cmd: registered.append(("cc", cmd)) or True,
    )

    # answers: build index? y | configure bot? y | guild id ""
    # provider? n | register desktop? y | claude-code? y
    sf.run_setup(
        input_fn=_fake_inputs(["y", "y", "", "n", "y", "y"]),
        getpass_fn=lambda prompt="": "secrettok",
    )
    assert built == [cfg]
    assert written == [{"discord": {"token": "secrettok"}}]
    assert ("desktop", ["pf", "serve"]) in registered and ("cc", ["pf", "serve"]) in registered


def test_setup_yes_builds_only(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))
    built, written = [], []
    monkeypatch.setattr(sf, "ensure_index", lambda c: built.append(c))
    monkeypatch.setattr(sf.userconfig, "write_file_config", lambda updates: written.append(updates))
    sf.run_setup(yes=True)
    assert built == [cfg] and written == []


def test_setup_reprompts_on_invalid_guild_id(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    cfg.db_path.write_text("db")  # index present -> skip build prompt
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))
    written = []
    monkeypatch.setattr(sf.userconfig, "write_file_config", lambda updates: written.append(updates))
    monkeypatch.setattr(sf, "server_command", lambda: ["pf", "serve"])
    # configure bot? y | guild "abc" (invalid) | guild "42" | provider? n | desktop? n | cc? n
    sf.run_setup(
        input_fn=_fake_inputs(["y", "abc", "42", "n", "n", "n"]),
        getpass_fn=lambda prompt="": "tok",
    )
    assert written == [{"discord": {"token": "tok", "guild_id": 42}}]


def test_setup_claude_code_failure_is_graceful(tmp_path, monkeypatch, capsys):
    import subprocess

    cfg = Config(data_dir=tmp_path)
    cfg.db_path.write_text("db")
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(sf, "server_command", lambda: ["pf", "serve"])

    def boom(cmd):
        raise subprocess.CalledProcessError(1, "claude")

    monkeypatch.setattr(claude_code, "register_claude_code", boom)
    # configure bot? n | provider? n | desktop? n | claude-code? y  (should NOT raise)
    done = sf.run_setup(input_fn=_fake_inputs(["n", "n", "n", "y"]))
    out = capsys.readouterr().out
    assert "Failed to register with Claude Code" in out and "mcp add --scope user" in out
    assert done is False and "Claude Code registration" in out.splitlines()[-1]


def test_setup_carries_on_after_the_index_build_fails(tmp_path, monkeypatch, capsys):
    cfg = Config(data_dir=tmp_path)  # no index: setup offers to build it
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))

    def no_git(c):
        raise IngestError("git was not found. Install git and run this again.")

    monkeypatch.setattr(sf, "ensure_index", no_git)
    written, registered = [], []
    monkeypatch.setattr(sf.userconfig, "write_file_config", lambda updates: written.append(updates))
    monkeypatch.setattr(sf, "server_command", lambda: ["pf", "serve"])
    monkeypatch.setattr(
        desktop, "register_desktop", lambda cmd: registered.append(cmd) or Path("d")
    )

    # build? y | configure bot? y | guild "" | provider? n | desktop? y | claude-code? n
    done = sf.run_setup(
        input_fn=_fake_inputs(["y", "y", "", "n", "y", "n"]), getpass_fn=lambda prompt="": "tok"
    )

    out = capsys.readouterr().out
    assert "Install git" in out and "pf-helper ingest" in out and "Traceback" not in out
    # The steps after the index still ran.
    assert written == [{"discord": {"token": "tok"}}] and registered == [["pf", "serve"]]
    # ... and setup still says, last thing, that it did not do everything.
    assert done is False and "the rules index" in out.splitlines()[-1]


def test_setup_yes_reports_an_index_build_that_failed(tmp_path, monkeypatch, capsys):
    cfg = Config(data_dir=tmp_path)
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))

    def offline(c):
        raise IngestError("Could not download. Check the network connection.")

    monkeypatch.setattr(sf, "ensure_index", offline)
    assert sf.run_setup(yes=True) is False
    out = capsys.readouterr().out
    assert "Check the network connection" in out and "Setup complete" not in out


def test_setup_saves_no_token_when_none_is_entered(tmp_path, monkeypatch, capsys):
    cfg = Config(data_dir=tmp_path)
    cfg.db_path.write_text("db")
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))
    written = []
    monkeypatch.setattr(sf.userconfig, "write_file_config", lambda updates: written.append(updates))
    monkeypatch.setattr(sf, "server_command", lambda: ["pf", "serve"])
    # configure bot? y | (token: Enter) | provider? n | desktop? n | claude-code? n
    # No guild answer is supplied: with no token there is nothing to ask it for.
    done = sf.run_setup(
        input_fn=_fake_inputs(["y", "n", "n", "n"]), getpass_fn=lambda prompt="": "  "
    )
    assert written == []
    assert "No token entered" in capsys.readouterr().out
    assert done is True  # declining a step is not a failure


def test_setup_desktop_failure_is_reported_and_claude_code_still_offered(
    tmp_path, monkeypatch, capsys
):
    cfg = Config(data_dir=tmp_path)
    cfg.db_path.write_text("db")
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(sf, "server_command", lambda: ["pf", "serve"])

    def no_desktop(cmd):
        raise RuntimeError("Claude Desktop isn't available on this OS")

    registered = []
    monkeypatch.setattr(desktop, "register_desktop", no_desktop)
    monkeypatch.setattr(
        claude_code, "register_claude_code", lambda cmd: registered.append(cmd) or True
    )
    # configure bot? n | provider? n | desktop? y | claude-code? y
    done = sf.run_setup(input_fn=_fake_inputs(["n", "n", "y", "y"]))
    out = capsys.readouterr().out
    assert "isn't available on this OS" in out and registered == [["pf", "serve"]]
    assert done is False


def _run_provider_setup(tmp_path, monkeypatch, answers):
    """Run setup answering no to everything but the /ask provider; return what was saved."""
    cfg = Config(data_dir=tmp_path)
    cfg.db_path.write_text("db")  # skip build prompt
    monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls: cfg))
    written = []
    monkeypatch.setattr(sf.userconfig, "write_file_config", lambda updates: written.append(updates))
    monkeypatch.setattr(sf, "server_command", lambda: ["pf", "serve"])
    # bot? n | provider? y | <answers> | desktop? n | cc? n
    sf.run_setup(input_fn=_fake_inputs(["n", "y", *answers, "n", "n"]))
    (saved,) = written
    return saved["ask"]


def test_setup_configures_named_provider(tmp_path, monkeypatch, capsys):
    ask = _run_provider_setup(tmp_path, monkeypatch, ["Gemini", "some-model"])
    assert ask == {
        "provider": "gemini",
        "model": "some-model",
        "base_url": None,
        "api_key_env": None,
    }
    out = capsys.readouterr().out
    assert "--extra bot --extra openai" in out and "GEMINI_API_KEY" in out
    assert 'uv tool install ".[bot,openai]"' in out  # the README's way of installing


def test_setup_configures_openai_compatible_server(tmp_path, monkeypatch):
    # provider | model | base URL | key variable
    ask = _run_provider_setup(
        tmp_path, monkeypatch, ["openai-compatible", "m", "http://localhost:1234/v1", "MY_KEY"]
    )
    assert ask == {
        "provider": "openai-compatible",
        "model": "m",
        "base_url": "http://localhost:1234/v1",
        "api_key_env": "MY_KEY",
    }


def test_setup_provider_default_clears_earlier_settings(tmp_path, monkeypatch):
    # Enter picks claude-sdk. The other keys are written as None so that a model or
    # base URL saved for an earlier provider is dropped from the file.
    ask = _run_provider_setup(tmp_path, monkeypatch, [""])
    assert ask == {"provider": "claude-sdk", "model": None, "base_url": None, "api_key_env": None}


def test_setup_reprompts_on_unknown_provider_and_empty_model(tmp_path, monkeypatch):
    # "litellm" is no longer a provider; the empty model answer is asked again too.
    ask = _run_provider_setup(tmp_path, monkeypatch, ["litellm", "ollama", "", "llama3.1"])
    assert (ask["provider"], ask["model"]) == ("ollama", "llama3.1")


def test_setup_shows_the_state_dir_only_when_one_is_set(tmp_path, monkeypatch, capsys):
    (tmp_path / "pf2e.db").write_bytes(b"x")  # an index exists: no build prompt
    monkeypatch.setattr(sf.userconfig, "write_file_config", lambda updates: Path("x"))

    for cfg in (Config(data_dir=tmp_path), Config(data_dir=tmp_path, state_dir=tmp_path / "st")):
        monkeypatch.setattr(sf.Config, "from_env", classmethod(lambda cls, cfg=cfg: cfg))
        sf.run_setup(yes=True)

    plain, split = capsys.readouterr().out.split("Data dir:")[1:]
    assert "State dir:" not in plain
    assert f"State dir:   {tmp_path / 'st'}" in split


def test_setup_does_not_take_a_token_it_could_not_save(tmp_path, monkeypatch):
    # The file is checked before the first prompt, so nobody pastes a token only to be
    # told afterwards that it was not saved.
    path = tmp_path / "config.toml"
    broken = "[ask\nprovider = 'gemini'\n"
    path.write_text(broken, encoding="utf-8")
    monkeypatch.setenv("PF_HELPER_CONFIG", str(path))
    asked = []

    with pytest.raises(sf.userconfig.ConfigParseError):
        sf.run_setup(
            input_fn=lambda prompt="": asked.append(prompt) or "y",
            getpass_fn=lambda prompt="": asked.append(prompt) or "tok",
        )

    assert asked == []
    assert path.read_text(encoding="utf-8") == broken
