import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import pf_helper.cli as cli


def test_bare_invocation_serves(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "_cmd_serve", lambda args: called.append("serve"))
    cli.main([])
    assert called == ["serve"]


def test_ingest_passes_refresh(monkeypatch):
    seen = {}
    import pf_helper.ingest.build as build

    monkeypatch.setattr(
        build, "run_ingest", lambda cfg, refresh=False: seen.update(refresh=refresh)
    )
    import pf_helper.config as cfgmod

    monkeypatch.setattr(cfgmod.Config, "from_env", classmethod(lambda cls: cls()))
    cli.main(["ingest", "--refresh"])
    assert seen == {"refresh": True}


def test_register_desktop_routes(monkeypatch):
    from pf_helper.install import desktop, server_cmd

    monkeypatch.setattr(server_cmd, "server_command", lambda: ["pf", "serve"])
    seen = {}
    monkeypatch.setattr(
        desktop,
        "register_desktop",
        lambda cmd: seen.setdefault("cmd", cmd) or __import__("pathlib").Path("/x"),
    )
    cli.main(["register", "--client", "desktop"])
    assert seen["cmd"] == ["pf", "serve"]


def test_print_config_outputs_json(monkeypatch, capsys):
    from pf_helper.install import server_cmd

    monkeypatch.setattr(server_cmd, "server_command", lambda: ["pf", "serve"])
    cli.main(["print-config"])
    out = capsys.readouterr().out
    assert "pf-helper" in out and "serve" in out


def _capture_serve(monkeypatch) -> list[tuple[tuple, dict]]:
    import pf_helper.server as server

    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(server, "main", lambda *a, **kw: calls.append((a, kw)))
    return calls


_STDIO = (("stdio",), {"host": None, "port": None, "no_auth": False})


def test_bare_invocation_and_plain_serve_stay_on_stdio(monkeypatch):
    # Claude Desktop is registered with one of these two command lines.
    calls = _capture_serve(monkeypatch)
    cli.main([])
    cli.main(["serve"])
    assert calls == [_STDIO, _STDIO]


def test_serve_http_passes_its_options(monkeypatch):
    calls = _capture_serve(monkeypatch)
    cli.main(["serve", "--transport", "http", "--host", "0.0.0.0", "--port", "9000", "--no-auth"])
    assert calls == [(("http",), {"host": "0.0.0.0", "port": 9000, "no_auth": True})]


def test_serve_http_requires_auth_unless_asked(monkeypatch):
    calls = _capture_serve(monkeypatch)
    cli.main(["serve", "--transport", "http"])
    assert calls == [(("http",), {"host": None, "port": None, "no_auth": False})]


def test_serve_rejects_an_unknown_transport(capsys):
    with pytest.raises(SystemExit):
        cli.main(["serve", "--transport", "sse"])
    assert "invalid choice" in capsys.readouterr().err


# --- failures a first run meets end in one message and a non-zero exit (#38, #39, #40) ---


def _fails_with(capsys, argv) -> str:
    """Run the CLI expecting it to stop with exit status 1; return what it wrote to stderr."""
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    return captured.err


@pytest.mark.parametrize("entry", [lambda: cli.main(["bot"]), cli.run_bot], ids=["cli", "script"])
def test_bot_without_its_extra_says_how_to_install_it(monkeypatch, capsys, entry):
    # What a plain `uv tool install .` leaves: no discord package.
    monkeypatch.setitem(sys.modules, "discord", None)
    monkeypatch.delitem(sys.modules, "pf_helper.bot.main", raising=False)
    with pytest.raises(SystemExit) as stopped:
        entry()
    err = capsys.readouterr().err
    assert stopped.value.code == 1
    assert err.startswith("pf-helper bot: ") and len(err.strip().splitlines()) == 1
    assert 'uv tool install ".[bot]"' in err and "uv sync --extra bot" in err


def test_bot_does_not_hide_an_unrelated_missing_module(monkeypatch):
    # A missing module that is not the extra's is a bug, and must stay loud.
    monkeypatch.setitem(sys.modules, "pf_helper.bot.embeds", None)
    monkeypatch.delitem(sys.modules, "pf_helper.bot.main", raising=False)
    with pytest.raises(ModuleNotFoundError):
        cli.main(["bot"])


def test_the_bot_script_goes_through_the_same_check():
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts["pf-helper-bot"] == "pf_helper.cli:run_bot"


def test_ingest_failure_is_one_line_on_stderr(monkeypatch, capsys):
    import pf_helper.config as cfgmod
    import pf_helper.ingest.build as build

    def no_git(cfg, refresh=False):
        raise build.IngestError("git was not found. Install git and run this again.")

    monkeypatch.setattr(build, "run_ingest", no_git)
    monkeypatch.setattr(cfgmod.Config, "from_env", classmethod(lambda cls: cls()))
    err = _fails_with(capsys, ["ingest"])
    assert err == "pf-helper ingest: git was not found. Install git and run this again.\n"


def _register(monkeypatch, client, **patches):
    from pf_helper.install import claude_code, desktop, server_cmd

    monkeypatch.setattr(server_cmd, "server_command", lambda: ["pf", "serve"])
    for name, replacement in patches.items():
        module = desktop if name == "register_desktop" else claude_code
        monkeypatch.setattr(module, name, replacement)
    return ["register", "--client", client]


def _raises(error):
    def fail(*args, **kwargs):
        raise error

    return fail


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("Claude Desktop isn't available on this OS — use `--client claude-code`."),
        RuntimeError("config.json is not valid JSON; refusing to overwrite."),
        PermissionError(13, "Permission denied"),
    ],
)
def test_register_desktop_failure_is_a_message(monkeypatch, capsys, error):
    argv = _register(monkeypatch, "desktop", register_desktop=_raises(error))
    err = _fails_with(capsys, argv)
    assert err.startswith("pf-helper register: ") and str(error) in err


def test_register_claude_code_succeeds_quietly(monkeypatch, capsys):
    seen = []
    argv = _register(
        monkeypatch, "claude-code", register_claude_code=lambda cmd: seen.append(cmd) or True
    )
    cli.main(argv)
    assert seen == [["pf", "serve"]]
    assert "Registered with Claude Code" in capsys.readouterr().out


@pytest.mark.parametrize(
    "behaviour",
    [
        lambda cmd: False,  # no `claude` on PATH
        _raises(subprocess.CalledProcessError(1, ["claude"])),
        _raises(FileNotFoundError(2, "The system cannot find the file specified")),
    ],
    ids=["not-installed", "refused", "cannot-start"],
)
def test_register_claude_code_failure_gives_the_command_to_run(monkeypatch, capsys, behaviour):
    argv = _register(
        monkeypatch,
        "claude-code",
        register_claude_code=behaviour,
        manual_command=lambda cmd: "MANUAL COMMAND",
    )
    err = _fails_with(capsys, argv)
    assert err.startswith("pf-helper register: ") and "MANUAL COMMAND" in err


def test_register_claude_code_print_shows_the_command_that_would_run(monkeypatch, capsys):
    from pf_helper.install import claude_code

    argv = _register(
        monkeypatch,
        "claude-code",
        register_claude_code=_raises(AssertionError("--print must not register")),
    )
    cli.main([*argv, "--print"])
    assert capsys.readouterr().out.strip() == claude_code.manual_command(["pf", "serve"])


def test_setup_exit_status_follows_what_setup_reports(monkeypatch):
    import pf_helper.setup_flow as setup_flow

    monkeypatch.setattr(setup_flow, "run_setup", lambda yes=False: False)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["setup", "--yes"])
    assert stopped.value.code == 1

    monkeypatch.setattr(setup_flow, "run_setup", lambda yes=False: True)
    cli.main(["setup", "--yes"])  # no exit: status 0


# --- a config.toml that cannot be used ends the command with one message ---

_BROKEN_CONFIG = '[discord]\ntoken = "SECRET-TOKEN\n'


def _break_config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(_BROKEN_CONFIG, encoding="utf-8")
    monkeypatch.setenv("PF_HELPER_CONFIG", str(path))
    return path


def test_ingest_with_a_broken_config_stops_before_building(tmp_path, monkeypatch):
    # Carrying on with the defaults would build the index somewhere the user did not choose.
    import pf_helper.ingest.build as build

    path = _break_config(tmp_path, monkeypatch)
    ran = []
    monkeypatch.setattr(build, "run_ingest", lambda cfg, refresh=False: ran.append(cfg))

    with pytest.raises(SystemExit) as stopped:
        cli.main(["ingest"])

    message = str(stopped.value.code)  # a message, so a non-zero exit, not a traceback
    assert message.startswith("pf-helper: ")
    assert str(path) in message and "line 2" in message
    assert "SECRET" not in message
    assert ran == []
    assert path.read_text(encoding="utf-8") == _BROKEN_CONFIG


def test_setup_with_a_broken_config_stops_before_asking_anything(tmp_path, monkeypatch):
    path = _break_config(tmp_path, monkeypatch)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("asked a question"))

    with pytest.raises(SystemExit) as stopped:
        cli.main(["setup"])

    assert str(path) in str(stopped.value.code)
    assert path.read_text(encoding="utf-8") == _BROKEN_CONFIG


@pytest.mark.parametrize("argv", [[], ["serve"], ["bot"]])
def test_a_config_error_from_any_command_is_one_message(tmp_path, monkeypatch, argv):
    from pf_helper.userconfig import ConfigUnreadableError

    def refuse(args):
        raise ConfigUnreadableError(tmp_path / "config.toml", "cannot read it")

    monkeypatch.setattr(cli, "_cmd_serve", refuse)
    monkeypatch.setattr(cli, "_cmd_bot", refuse)
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == "pf-helper: cannot read it"


def test_commands_that_do_not_read_config_ignore_a_broken_one(tmp_path, monkeypatch, capsys):
    from pf_helper.install import server_cmd

    _break_config(tmp_path, monkeypatch)
    monkeypatch.setattr(server_cmd, "server_command", lambda: ["pf", "serve"])
    cli.main(["print-config"])
    assert "pf-helper" in capsys.readouterr().out
