import datetime
import os
import stat
import tomllib
import traceback
from pathlib import Path

import pytest

import pf_helper.userconfig as uc


def test_data_dir_default_prefers_source_checkout(tmp_path, monkeypatch):
    # a fake package dir whose parent HAS pyproject.toml -> repo/data
    pkg = tmp_path / "repo" / "pf_helper"
    pkg.mkdir(parents=True)
    (tmp_path / "repo" / "pyproject.toml").write_text("x")
    result = uc.data_dir_default(package_file=str(pkg / "userconfig.py"))
    assert result == tmp_path / "repo" / "data"


def test_data_dir_default_falls_back_to_platformdirs(tmp_path, monkeypatch):
    pkg = tmp_path / "site" / "pf_helper"
    pkg.mkdir(parents=True)  # no pyproject.toml at parent
    monkeypatch.setattr(uc.platformdirs, "user_data_dir", lambda app: str(tmp_path / "udd" / app))
    result = uc.data_dir_default(package_file=str(pkg / "userconfig.py"))
    assert result == tmp_path / "udd" / "pf-helper"


def test_config_path_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("PF_HELPER_CONFIG", str(tmp_path / "c.toml"))
    assert uc.config_path() == tmp_path / "c.toml"


def test_load_missing_returns_empty(tmp_path):
    assert uc.load_file_config(tmp_path / "nope.toml") == {}


def test_write_then_load_roundtrip_with_windows_path(tmp_path):
    p = tmp_path / "config.toml"
    uc.write_file_config(
        {"data_dir": r"C:\Users\x\data", "discord": {"token": "abc.def", "guild_id": 123}},
        path=p,
    )
    cfg = uc.load_file_config(p)
    assert cfg["data_dir"] == r"C:\Users\x\data"  # backslashes survive (literal string)
    assert cfg["discord"] == {"token": "abc.def", "guild_id": 123}


def test_write_merges_not_clobbers(tmp_path):
    p = tmp_path / "config.toml"
    uc.write_file_config({"discord": {"token": "t1"}}, path=p)
    uc.write_file_config({"discord": {"guild_id": 9}}, path=p)
    cfg = uc.load_file_config(p)
    assert cfg["discord"] == {"token": "t1", "guild_id": 9}


def test_dumps_skips_none_values(tmp_path):
    p = tmp_path / "config.toml"
    uc.write_file_config({"data_dir": "/d", "discord": {"token": "t", "guild_id": None}}, path=p)
    cfg = uc.load_file_config(p)
    assert cfg["discord"] == {"token": "t"}  # guild_id None omitted, not "None"
    assert "None" not in p.read_text(encoding="utf-8")


def test_nested_tables_round_trip(tmp_path):
    # [outer.inner] is two levels deep; it must come back as a table, not a string.
    p = tmp_path / "config.toml"
    uc.write_file_config({"discord": {"token": "t"}}, path=p)
    uc.write_file_config({"outer": {"a": "x", "inner": {"b": "y", "c": None}}}, path=p)
    cfg = uc.load_file_config(p)
    assert cfg["outer"] == {"a": "x", "inner": {"b": "y"}}
    assert cfg["discord"] == {"token": "t"}
    assert "[outer.inner]" in p.read_text(encoding="utf-8")


def test_table_holding_only_a_subtable_round_trips(tmp_path):
    p = tmp_path / "config.toml"
    uc.write_file_config({"outer": {"inner": {"b": "y"}}}, path=p)
    assert uc.load_file_config(p) == {"outer": {"inner": {"b": "y"}}}


def test_none_removes_a_setting_saved_earlier(tmp_path):
    # `pf-helper setup` relies on this to clear a previous provider's base URL.
    p = tmp_path / "config.toml"
    uc.write_file_config({"ask": {"provider": "ollama", "base_url": "http://nas/v1"}}, path=p)
    uc.write_file_config({"ask": {"provider": "gemini", "base_url": None}}, path=p)
    assert uc.load_file_config(p) == {"ask": {"provider": "gemini"}}


# --- what the writer emits must be TOML that reads back to the same value ---

_AWKWARD = [
    "",
    "plain",
    "it's",
    'say "hi"',
    """both ' and " here""",
    "'''",
    "ends with '",
    r"C:\Users\x\data",
    r"C:\Users\O'Brien\data",
    r"\\server\share\dir" + "\\",
    "trailing backslash\\",
    "pasted\n",
    "two\nlines",
    "crlf\r\n",
    "tab\tseparated",
    "nul\x00bell\x07esc\x1bunit\x1f",
    "backspace\bformfeed\f",
    "del\x7f",
    "c1\x85control",
    "line\u2028sep\u2029para",
    "naïve café 日本語 🎲",
    "quote ' and newline\n and backslash \\ and \"",
    "# not a comment",
    "a = 'b'",
    " leading and trailing ",
]


def _read_back(p: Path) -> dict:
    # tomllib directly: the claim is about the file, not about our own reader.
    return tomllib.loads(p.read_bytes().decode("utf-8"))


@pytest.mark.parametrize("value", _AWKWARD)
def test_any_string_round_trips(tmp_path, value):
    p = tmp_path / "config.toml"
    uc.write_file_config({"top": value, "discord": {"token": value}}, path=p)
    assert _read_back(p) == {"top": value, "discord": {"token": value}}


def test_every_single_character_round_trips(tmp_path):
    # Every ASCII character and the Latin-1 block, each as its own setting.
    p = tmp_path / "config.toml"
    values = {f"c{i}": f"a{chr(i)}b" for i in range(256)}
    uc.write_file_config({"chars": values}, path=p)
    assert _read_back(p) == {"chars": values}


def test_control_characters_are_never_written_raw(tmp_path):
    p = tmp_path / "config.toml"
    uc.write_file_config({"v": "a\nb\tc\x00d\x7fe\x1bf"}, path=p)
    line = p.read_bytes().decode("utf-8").strip()
    assert not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in line)


@pytest.mark.parametrize("path_value", [r"C:\Users\x\data", r"C:\Users\O'Brien\data"])
def test_windows_paths_stay_readable(tmp_path, path_value):
    # Doubled backslashes are valid TOML too, but a person has to edit this file.
    p = tmp_path / "config.toml"
    uc.write_file_config({"data_dir": path_value}, path=p)
    assert path_value in p.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "value",
    [
        True,
        0,
        -7,
        1.5,
        1e300,
        [1, 2, 3],
        ["a\nb", "it's"],
        [],
        [[1, 2], ["x"]],
        [{"name": "a b", "n": 1}, {"name": "c"}],
        datetime.date(2026, 12, 8),
        datetime.time(7, 30, 15),
        datetime.datetime(2026, 12, 8, 7, 30, 15, 250000),
        datetime.datetime(2026, 12, 8, 7, 30, tzinfo=datetime.UTC),
    ],
)
def test_other_toml_values_round_trip(tmp_path, value):
    # A hand-edited file can hold any TOML value, and every write re-emits the whole file.
    p = tmp_path / "config.toml"
    uc.write_file_config({"top": value, "table": {"v": value}}, path=p)
    assert _read_back(p) == {"top": value, "table": {"v": value}}


def test_hand_written_file_survives_an_unrelated_write(tmp_path):
    p = tmp_path / "config.toml"
    original = (
        "# my settings\n"
        'data_dir = "D:\\\\pf"\n'
        "tags = ['a', 'b']\n"
        '"spaced key" = 1\n'
        "\n"
        '[servers."nas.local"]\n'
        'url = "http://nas/v1"\n'
        "\n"
        "[empty]\n"
        "\n"
        "[discord]\n"
        'token = "abc.def"\n'
    )
    p.write_text(original, encoding="utf-8")
    before = tomllib.loads(original)
    uc.write_file_config({"ask": {"provider": "gemini"}}, path=p)
    assert _read_back(p) == {**before, "ask": {"provider": "gemini"}}


@pytest.mark.parametrize("key", ["with space", "a.b", "", 'quo"te', "new\nline", "ключ", "it's"])
def test_keys_that_are_not_bare_round_trip(tmp_path, key):
    p = tmp_path / "config.toml"
    cfg = {key: 1, "t": {key: "v"}, "outer": {key: {"inner": True}}}
    uc.write_file_config(cfg, path=p)
    assert _read_back(p) == cfg


def test_unsupported_value_type_is_refused_not_stringified(tmp_path):
    p = tmp_path / "config.toml"
    uc.write_file_config({"discord": {"token": "keep"}}, path=p)
    before = p.read_bytes()
    with pytest.raises(uc.ConfigWriteError) as err:
        uc.write_file_config({"discord": {"guild_id": object()}}, path=p)
    assert "discord.guild_id" in str(err.value)
    assert p.read_bytes() == before


def test_lone_surrogate_is_refused_without_touching_the_file(tmp_path):
    p = tmp_path / "config.toml"
    uc.write_file_config({"discord": {"token": "keep"}}, path=p)
    before = p.read_bytes()
    with pytest.raises(uc.ConfigWriteError) as err:
        uc.write_file_config({"ask": {"model": "bad\udce9paste"}}, path=p)
    assert "ask.model" in str(err.value)
    assert "paste" not in str(err.value)
    assert p.read_bytes() == before


# --- a file that exists but cannot be used is never treated as an empty one ---

_SECRET = "MTIzNDU2.SECRET-TOKEN"
_BROKEN = f'data_dir = "/d"\n\n[discord]\ntoken = "{_SECRET}\nguild_id = 5\n'


def _broken_file(tmp_path: Path) -> Path:
    p = tmp_path / "config.toml"
    p.write_bytes(_BROKEN.encode("utf-8"))
    return p


def test_load_of_unparseable_file_raises_naming_file_and_line(tmp_path):
    p = _broken_file(tmp_path)
    with pytest.raises(uc.ConfigParseError) as err:
        uc.load_file_config(p)
    message = str(err.value)
    assert str(p) in message
    assert "line 4" in message
    assert err.value.line == 4
    assert err.value.path == p
    assert "has not been changed" in message


@pytest.mark.parametrize("text", ["a = 1\ndata_dir = 'D:\\pf\n", 'a = 1\nb = "x', "tags = [1, 2\n"])
def test_error_only_found_at_the_end_of_the_file_says_so(tmp_path, text):
    # The parser notices an unclosed quote at the end, not on the line that needs fixing,
    # so a line number here would send the user to the wrong place.
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(uc.ConfigParseError) as err:
        uc.load_file_config(p)
    assert err.value.line is None
    assert "left unclosed" in str(err.value) and str(p) in str(err.value)
    assert " line " not in str(err.value).replace("fix that line", "")


def test_parse_error_never_shows_anything_from_the_file(tmp_path):
    p = _broken_file(tmp_path)
    with pytest.raises(uc.ConfigParseError) as err:
        uc.load_file_config(p)
    shown = "".join(traceback.format_exception(err.value))
    assert "SECRET" not in shown
    assert "guild_id" not in shown


def test_write_refuses_to_replace_an_unparseable_file(tmp_path):
    p = _broken_file(tmp_path)
    with pytest.raises(uc.ConfigParseError) as err:
        uc.write_file_config({"ask": {"provider": "gemini"}}, path=p)
    assert p.read_bytes() == _BROKEN.encode("utf-8")
    assert os.listdir(tmp_path) == ["config.toml"]
    message = str(err.value)
    assert message.startswith("Nothing was saved")
    assert str(p) in message and "line 4" in message
    assert _SECRET not in message


def test_file_that_is_not_utf8_is_unparseable_not_empty(tmp_path):
    p = tmp_path / "config.toml"
    raw = "token = 'caf\xe9'\n".encode("latin-1")
    p.write_bytes(raw)
    with pytest.raises(uc.ConfigParseError) as err:
        uc.load_file_config(p)
    assert "UTF-8" in str(err.value) and "caf" not in str(err.value)
    with pytest.raises(uc.ConfigParseError):
        uc.write_file_config({"a": 1}, path=p)
    assert p.read_bytes() == raw


def test_byte_order_mark_is_not_a_syntax_error(tmp_path):
    # Windows PowerShell's `Out-File -Encoding utf8` and some editors add one.
    p = tmp_path / "config.toml"
    p.write_bytes(b"\xef\xbb\xbf[discord]\ntoken = 't'\n")
    assert uc.load_file_config(p) == {"discord": {"token": "t"}}
    uc.write_file_config({"discord": {"guild_id": 9}}, path=p)
    assert _read_back(p) == {"discord": {"token": "t", "guild_id": 9}}


def _deny_reads(monkeypatch, target: Path) -> None:
    real = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def test_unreadable_file_raises_its_own_error(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text("[discord]\ntoken = 't'\n", encoding="utf-8")
    _deny_reads(monkeypatch, p)
    with pytest.raises(uc.ConfigUnreadableError) as err:
        uc.load_file_config(p)
    assert not isinstance(err.value, uc.ConfigParseError)
    assert str(p) in str(err.value)
    assert "Permission denied" in str(err.value)


def test_write_refuses_to_replace_an_unreadable_file(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    original = b"[discord]\ntoken = 't'\n"
    p.write_bytes(original)
    with monkeypatch.context() as denied:
        _deny_reads(denied, p)
        with pytest.raises(uc.ConfigUnreadableError) as err:
            uc.write_file_config({"ask": {"provider": "gemini"}}, path=p)
    assert str(err.value).startswith("Nothing was saved")
    assert p.read_bytes() == original
    assert os.listdir(tmp_path) == ["config.toml"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_file_without_read_permission_is_unreadable_for_real(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read anything")
    p = tmp_path / "config.toml"
    p.write_text("[discord]\ntoken = 't'\n", encoding="utf-8")
    p.chmod(0o200)
    try:
        with pytest.raises(uc.ConfigUnreadableError):
            uc.load_file_config(p)
        with pytest.raises(uc.ConfigUnreadableError):
            uc.write_file_config({"a": 1}, path=p)
    finally:
        p.chmod(0o600)
    assert p.read_text(encoding="utf-8") == "[discord]\ntoken = 't'\n"


# --- a write replaces the file in one step ---


def test_failed_replace_leaves_the_old_file_and_no_temp_file(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    uc.write_file_config({"discord": {"token": "t1"}}, path=p)
    before = p.read_bytes()

    def fail(src: str, dst: str) -> None:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(uc.os, "replace", fail)
    with pytest.raises(uc.ConfigWriteError) as err:
        uc.write_file_config({"discord": {"token": "t2"}}, path=p)
    assert str(p) in str(err.value) and "Access is denied" in str(err.value)
    assert "t2" not in str(err.value)
    assert p.read_bytes() == before
    assert os.listdir(tmp_path) == ["config.toml"]


def test_dying_mid_write_leaves_the_old_file_whole(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    uc.write_file_config({"discord": {"token": "t1"}}, path=p)
    before = p.read_bytes()

    def die(fd: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(uc.os, "fsync", die)
    with pytest.raises(KeyboardInterrupt):
        uc.write_file_config({"discord": {"token": "t2"}}, path=p)
    assert p.read_bytes() == before
    assert os.listdir(tmp_path) == ["config.toml"]


def test_write_leaves_only_the_config_file_behind(tmp_path):
    p = tmp_path / "sub" / "config.toml"
    assert uc.write_file_config({"a": 1}, path=p) == p
    uc.write_file_config({"b": 2}, path=p)
    assert os.listdir(p.parent) == ["config.toml"]
    assert _read_back(p) == {"a": 1, "b": 2}


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_written_file_is_private_even_if_it_was_not_before(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text("a = 1\n", encoding="utf-8")
    p.chmod(0o644)
    modes: list[int] = []
    real_replace = os.replace

    def replace(src: str, dst: str) -> None:
        modes.append(stat.S_IMODE(os.stat(src).st_mode))  # what is about to become the file
        real_replace(src, dst)

    monkeypatch.setattr(uc.os, "replace", replace)
    uc.write_file_config({"discord": {"token": "t"}}, path=p)
    assert modes == [0o600]
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="symlinks need privileges on Windows")
def test_write_through_a_symlink_keeps_the_link(tmp_path):
    real = tmp_path / "dotfiles" / "config.toml"
    real.parent.mkdir()
    real.write_text("a = 1\n", encoding="utf-8")
    link = tmp_path / "config.toml"
    link.symlink_to(real)
    uc.write_file_config({"b": 2}, path=link)
    assert link.is_symlink()
    assert _read_back(real) == {"a": 1, "b": 2}
