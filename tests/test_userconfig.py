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
