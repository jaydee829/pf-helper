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
