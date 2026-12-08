import json
import shlex
import subprocess
import sys

import pytest

from pf_helper.install import claude_code, desktop, register
from pf_helper.install.server_cmd import server_command


def test_server_command_prefers_installed_script():
    assert server_command(which=lambda n: "/usr/bin/pf-helper") == ["/usr/bin/pf-helper", "serve"]


def test_server_command_finds_script_next_to_python(tmp_path):
    # which() misses, but the console script sits beside the interpreter
    suffix = ".exe" if sys.platform == "win32" else ""
    exe = tmp_path / "python"
    exe.write_text("")
    script = tmp_path / f"pf-helper{suffix}"
    script.write_text("")
    assert server_command(which=lambda n: None, executable=str(exe)) == [str(script), "serve"]


def test_server_command_falls_back_to_module(tmp_path):
    # which() misses AND no script beside the interpreter -> python -m fallback
    fake_exe = tmp_path / "python"
    fake_exe.write_text("")
    assert server_command(which=lambda n: None, executable=str(fake_exe)) == [
        str(fake_exe),
        "-m",
        "pf_helper",
        "serve",
    ]


def test_desktop_path_macos(tmp_path):
    p = desktop.desktop_config_path(platform="darwin", env={"HOME": str(tmp_path)})
    expected = (
        tmp_path / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    )
    assert p == expected


def test_desktop_path_windows_msix_glob(tmp_path):
    local = tmp_path / "Local"
    msix = local / "Packages" / "Claude_abc123" / "LocalCache" / "Roaming" / "Claude"
    msix.mkdir(parents=True)
    (msix / "claude_desktop_config.json").write_text("{}")
    p = desktop.desktop_config_path(
        platform="win32", env={"LOCALAPPDATA": str(local), "APPDATA": str(tmp_path / "Roaming")}
    )
    assert p == msix / "claude_desktop_config.json"


def test_desktop_path_windows_appdata_fallback(tmp_path):
    p = desktop.desktop_config_path(
        platform="win32",
        env={"LOCALAPPDATA": str(tmp_path / "none"), "APPDATA": str(tmp_path / "Roaming")},
    )
    assert p == tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"


def test_desktop_path_linux_is_none():
    assert desktop.desktop_config_path(platform="linux", env={"HOME": "/home/x"}) is None


def test_merge_preserves_other_servers():
    existing = {"mcpServers": {"other": {"command": "x"}}}
    out = desktop.merge_server_entry(existing, ["pf", "serve"])
    assert out["mcpServers"]["other"] == {"command": "x"}
    assert out["mcpServers"]["pf-helper"] == {"command": "pf", "args": ["serve"]}


def test_register_desktop_backs_up_and_merges(tmp_path):
    cfg = tmp_path / "claude_desktop_config.json"
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    desktop.register_desktop(["pf", "serve"], path=cfg)
    data = json.loads(cfg.read_text())
    assert "other" in data["mcpServers"] and "pf-helper" in data["mcpServers"]
    assert (tmp_path / "claude_desktop_config.json.bak").exists()


def test_register_desktop_aborts_on_malformed(tmp_path):
    cfg = tmp_path / "claude_desktop_config.json"
    cfg.write_text("{not json")
    with pytest.raises(RuntimeError, match="not valid JSON"):
        desktop.register_desktop(["pf", "serve"], path=cfg)


def test_register_desktop_creates_when_absent(tmp_path):
    cfg = tmp_path / "sub" / "claude_desktop_config.json"
    desktop.register_desktop(["pf", "serve"], path=cfg)
    assert json.loads(cfg.read_text())["mcpServers"]["pf-helper"]["command"] == "pf"


_ADD = ["mcp", "add", "--scope", "user", "pf-helper", "--", "pf", "serve"]


def test_claude_code_argv_registers_for_the_user_not_one_project():
    # `claude mcp add` defaults to local scope, which ties the server to the folder
    # the command was run in. Options go before the server name.
    assert claude_code.claude_code_argv(["pf", "serve"]) == ["claude", *_ADD]


def test_register_claude_code_runs_the_resolved_executable():
    # An npm install on Windows is `claude.cmd`, which only starts by its full path.
    shim = r"C:\npm\claude.CMD"
    calls = []
    ok = claude_code.register_claude_code(
        ["pf", "serve"],
        which=lambda n: shim,
        run=lambda argv, check: calls.append((argv, check)),
    )
    assert ok is True and calls == [([shim, *_ADD], True)]


def test_register_claude_code_skips_when_absent():
    ok = claude_code.register_claude_code(
        ["pf", "serve"],
        which=lambda n: None,
        run=lambda *a, **k: (_ for _ in ()).throw(AssertionError),
    )
    assert ok is False


@pytest.mark.skipif(sys.platform != "win32", reason="a .cmd shim is a Windows thing")
def test_register_claude_code_starts_a_windows_cmd_shim(tmp_path, monkeypatch):
    # The real thing, with spaces in both paths: Windows starts `claude.cmd` only when
    # it is given the file's path, and quoting must survive the trip through cmd.exe.
    bin_dir = tmp_path / "npm global"
    bin_dir.mkdir()
    seen = tmp_path / "seen.txt"
    (bin_dir / "claude.cmd").write_text(f'@echo off\necho %*> "{seen}"\n')
    # Only the shim is reachable, so nothing here can start an installed Claude Code.
    monkeypatch.setenv("PATH", str(bin_dir))
    server = str(tmp_path / "tool dir" / "pf-helper.exe")

    assert claude_code.register_claude_code([server, "serve"]) is True

    assert seen.read_text().strip() == f'mcp add --scope user pf-helper -- "{server}" serve'


def test_manual_command_is_what_register_would_run():
    shim = "/opt/claude code/claude"
    ran = []
    claude_code.register_claude_code(
        ["/x y/pf-helper", "serve"], which=lambda n: shim, run=lambda argv, check: ran.append(argv)
    )
    printed = claude_code.manual_command(
        ["/x y/pf-helper", "serve"], which=lambda n: shim, platform="linux"
    )
    assert shlex.split(printed) == ran[0]


def test_manual_command_quotes_for_windows():
    printed = claude_code.manual_command(
        [r"C:\Program Files\pf\pf-helper.exe", "serve"],
        which=lambda n: r"C:\npm\claude.CMD",
        platform="win32",
    )
    assert printed == (
        r"C:\npm\claude.CMD mcp add --scope user pf-helper -- "
        r'"C:\Program Files\pf\pf-helper.exe" serve'
    )


def test_manual_command_names_plain_claude_when_it_is_not_installed():
    printed = claude_code.manual_command(["pf", "serve"], which=lambda n: None, platform="linux")
    assert printed == "claude mcp add --scope user pf-helper -- pf serve"


# --- the outcomes `pf-helper register` and `pf-helper setup` both report ---


def test_desktop_outcome_reports_where_it_registered(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "register_desktop", lambda cmd: tmp_path / "cfg.json")
    out = register.desktop_outcome(["pf", "serve"])
    assert out.ok and str(tmp_path / "cfg.json") in out.message


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("Claude Desktop isn't available on this OS"),
        RuntimeError("cfg.json is not valid JSON; refusing to overwrite."),
        PermissionError(13, "Permission denied"),
    ],
)
def test_desktop_outcome_turns_a_failure_into_a_message(monkeypatch, error):
    def boom(cmd):
        raise error

    monkeypatch.setattr(desktop, "register_desktop", boom)
    out = register.desktop_outcome(["pf", "serve"])
    assert not out.ok and str(error) in out.message


def _claude_code_outcome(monkeypatch, behaviour):
    monkeypatch.setattr(claude_code, "register_claude_code", behaviour)
    monkeypatch.setattr(claude_code, "manual_command", lambda cmd: "MANUAL COMMAND")
    return register.claude_code_outcome(["pf", "serve"])


def test_claude_code_outcome_success(monkeypatch):
    out = _claude_code_outcome(monkeypatch, lambda cmd: True)
    assert out.ok and "Registered with Claude Code" in out.message


def test_claude_code_outcome_when_the_cli_is_missing_gives_the_command(monkeypatch):
    out = _claude_code_outcome(monkeypatch, lambda cmd: False)
    assert not out.ok and "not found" in out.message and "MANUAL COMMAND" in out.message


def test_claude_code_outcome_when_the_cli_refuses(monkeypatch):
    def refused(cmd):
        raise subprocess.CalledProcessError(1, ["claude", "mcp", "add"])

    out = _claude_code_outcome(monkeypatch, refused)
    assert not out.ok and "MANUAL COMMAND" in out.message
    # The usual reason is an earlier registration; say how to replace it.
    assert "claude mcp remove pf-helper" in out.message


def test_claude_code_outcome_when_the_cli_cannot_be_started(monkeypatch):
    def unstartable(cmd):
        raise FileNotFoundError(2, "The system cannot find the file specified")

    out = _claude_code_outcome(monkeypatch, unstartable)
    assert not out.ok and "cannot find the file" in out.message and "MANUAL COMMAND" in out.message
