import pytest

import pf_helper.config as cfgmod
from pf_helper.config import Config


def test_aon_links_dir_under_data_dir(tmp_path):
    cfg = Config(data_dir=tmp_path)
    assert cfg.aon_links_dir == tmp_path / "aon_links"


def test_from_env_prefers_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path / "envdata"))
    file_cfg = {"data_dir": str(tmp_path / "filedata")}
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", lambda: file_cfg)
    assert cfgmod.Config.from_env().data_dir == tmp_path / "envdata"


def test_from_env_uses_config_file_when_no_env(tmp_path, monkeypatch):
    monkeypatch.delenv("PF_HELPER_DATA_DIR", raising=False)
    file_cfg = {"data_dir": str(tmp_path / "filedata")}
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", lambda: file_cfg)
    assert cfgmod.Config.from_env().data_dir == tmp_path / "filedata"


def test_from_env_falls_back_to_default(monkeypatch):
    from pathlib import Path

    monkeypatch.delenv("PF_HELPER_DATA_DIR", raising=False)
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", dict)
    monkeypatch.setattr(cfgmod.userconfig, "data_dir_default", lambda: Path("/tmp/dd"))
    assert cfgmod.Config.from_env().data_dir == Path("/tmp/dd")


def test_state_files_sit_in_the_data_dir_when_no_state_dir_is_set(tmp_path):
    cfg = Config(data_dir=tmp_path)
    assert cfg.state_dir is None
    assert cfg.ask_cache_path == tmp_path / "ask_cache.db"
    assert cfg.ask_query_log_path == tmp_path / "ask_queries.jsonl"


def test_state_dir_moves_the_state_files_and_leaves_the_index(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", state_dir=tmp_path / "state")
    assert cfg.ask_cache_path == tmp_path / "state" / "ask_cache.db"
    assert cfg.ask_query_log_path == tmp_path / "state" / "ask_queries.jsonl"
    assert cfg.db_path == tmp_path / "data" / "pf2e.db"
    assert cfg.aon_dir == tmp_path / "data" / "aon"


def test_from_env_without_a_state_dir_keeps_state_in_the_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", dict)
    cfg = cfgmod.Config.from_env()
    assert cfg.state_dir is None
    assert cfg.ask_cache_path == tmp_path / "data" / "ask_cache.db"
    assert cfg.ask_query_log_path == tmp_path / "data" / "ask_queries.jsonl"


def test_from_env_reads_the_state_dir_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PF_HELPER_STATE_DIR", str(tmp_path / "envstate"))
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", dict)
    cfg = cfgmod.Config.from_env()
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.state_dir == tmp_path / "envstate"


def test_from_env_reads_the_state_dir_from_the_config_file(tmp_path, monkeypatch):
    file_cfg = {"data_dir": str(tmp_path / "data"), "state_dir": str(tmp_path / "filestate")}
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", lambda: file_cfg)
    cfg = cfgmod.Config.from_env()
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.state_dir == tmp_path / "filestate"


def test_from_env_state_dir_env_beats_the_config_file(tmp_path, monkeypatch):
    monkeypatch.setenv("PF_HELPER_STATE_DIR", str(tmp_path / "envstate"))
    file_cfg = {"state_dir": str(tmp_path / "filestate")}
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", lambda: file_cfg)
    assert cfgmod.Config.from_env().state_dir == tmp_path / "envstate"


def test_a_blank_state_dir_means_unset(tmp_path, monkeypatch):
    # A container env file with `PF_HELPER_STATE_DIR=` must not send state to the cwd.
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PF_HELPER_STATE_DIR", "")
    monkeypatch.setattr(cfgmod.userconfig, "load_file_config", dict)
    cfg = cfgmod.Config.from_env()
    assert cfg.state_dir is None
    assert cfg.ask_cache_path == tmp_path / "data" / "ask_cache.db"


def test_from_env_does_not_treat_a_broken_config_as_no_config(tmp_path, monkeypatch):
    # Even with the directory in the environment: the file is broken either way, and a
    # command that half-works hides that until a write is refused.
    path = tmp_path / "config.toml"
    path.write_text("data_dir = \n", encoding="utf-8")
    monkeypatch.setenv("PF_HELPER_CONFIG", str(path))
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path))
    with pytest.raises(cfgmod.userconfig.ConfigParseError):
        cfgmod.Config.from_env()
