import logging
import sqlite3
import threading
import time
from pathlib import Path

import pytest

import pf_helper.server as server
from pf_helper import server as srv
from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import FoundrySource
from pf_helper.models import Category
from pf_helper.retrieval.base import Retriever

FIXTURE_PACKS = Path(__file__).parent / "fixtures" / "foundry"


def _setup(tmp_path):
    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    srv.configure(cfg)


def test_search_tool_returns_hits(tmp_path):
    _setup(tmp_path)
    hits = srv.search("status penalty", category="condition", limit=5)
    assert any(h.name == "Frightened" for h in hits)


def test_search_missing_db_returns_empty_with_hint(tmp_path):
    srv.configure(Config(data_dir=tmp_path))  # no build -> no db file
    hits = srv.search("anything", category=None, limit=5)
    assert hits == []


def test_get_entry_tool_returns_detail(tmp_path):
    _setup(tmp_path)
    detail = srv.get_entry("Frightened", category="condition")
    assert detail is not None
    assert "status penalty" in detail.text


def test_get_entry_unknown_returns_none(tmp_path):
    _setup(tmp_path)
    assert srv.get_entry("Does Not Exist", category=None) is None


def test_get_entry_missing_db_returns_none(tmp_path):
    srv.configure(Config(data_dir=tmp_path))  # no build -> no db file
    assert srv.get_entry("Frightened", category=None) is None


def test_search_accepts_category_enum(tmp_path):
    # Exercises the str(category) translation through an actual Category member,
    # not just the plain-string shortcut.
    _setup(tmp_path)
    hits = srv.search("status penalty", category=Category.CONDITION, limit=5)
    assert any(h.name == "Frightened" for h in hits)


def test_require_index_exits_when_missing(tmp_path, capsys):
    with pytest.raises(SystemExit) as ei:
        server._require_index(Config(data_dir=tmp_path))
    assert ei.value.code == 1
    assert "setup" in capsys.readouterr().err


def test_require_index_passes_when_present(tmp_path):
    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    server._require_index(cfg)  # no raise
    cfg.db_path.unlink()  # on Windows this fails if the check left the file open


def _not_an_index(cfg: Config) -> None:
    cfg.db_path.write_text("db")


def _empty_file(cfg: Config) -> None:
    cfg.db_path.touch()


def _foreign_sqlite(cfg: Config) -> None:
    conn = sqlite3.connect(cfg.db_path)
    conn.execute("CREATE TABLE something_else (x)")
    conn.commit()
    conn.close()


def _no_entries(cfg: Config) -> None:
    build_index(cfg, [])


UNUSABLE = [_not_an_index, _empty_file, _foreign_sqlite, _no_entries]


@pytest.mark.parametrize("damage", UNUSABLE)
def test_require_index_exits_with_rebuild_hint_when_unusable(tmp_path, capsys, damage):
    cfg = Config(data_dir=tmp_path)
    damage(cfg)
    with pytest.raises(SystemExit) as ei:
        server._require_index(cfg)
    assert ei.value.code == 1
    err = capsys.readouterr().err
    assert "pf-helper ingest" in err
    assert str(cfg.db_path) in err
    assert "Traceback" not in err


@pytest.mark.parametrize("damage", UNUSABLE)
def test_tools_treat_unusable_index_like_a_missing_one(tmp_path, caplog, damage):
    cfg = Config(data_dir=tmp_path)
    damage(cfg)
    srv.configure(cfg)
    with caplog.at_level(logging.WARNING, logger="pf_helper.server"):
        assert srv.search("frightened", category=None, limit=5) == []
        assert srv.get_entry("Frightened", category=None) is None
    assert "pf-helper ingest" in caplog.text


def test_tools_pick_up_an_index_built_after_startup(tmp_path):
    cfg = Config(data_dir=tmp_path)
    srv.configure(cfg)
    assert srv.search("status penalty", category=None, limit=5) == []
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    assert srv.search("status penalty", category=None, limit=5)


class _FakeRetriever(Retriever):
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def search(self, query, category, limit):
        return []

    def get(self, name, category):
        return None


def test_configure_closes_the_previous_retriever(tmp_path):
    first = tmp_path / "first"
    _setup(first)
    assert srv.get_entry("Frightened", category=None) is not None
    srv.configure(Config(data_dir=tmp_path / "second"))
    # On Windows an open connection keeps the file locked, so this is the leak check.
    (first / "pf2e.db").unlink()


def test_configure_closes_the_retriever_it_replaces(tmp_path, monkeypatch):
    built: list[_FakeRetriever] = []

    def fake_build(cfg: Config) -> _FakeRetriever:
        built.append(_FakeRetriever(cfg))
        return built[-1]

    monkeypatch.setattr(srv, "build_retriever", fake_build)
    srv.configure(Config(data_dir=tmp_path / "a"))
    srv.search("x")
    srv.configure(Config(data_dir=tmp_path / "b"))
    srv.search("x")
    assert [r.closed for r in built] == [True, False]


def test_concurrent_first_use_builds_one_retriever(tmp_path, monkeypatch):
    built: list[_FakeRetriever] = []

    def slow_build(cfg: Config) -> _FakeRetriever:
        time.sleep(0.05)  # hold the window open so every thread arrives during the build
        built.append(_FakeRetriever(cfg))
        return built[-1]

    monkeypatch.setattr(srv, "build_retriever", slow_build)
    srv.configure(Config(data_dir=tmp_path))
    barrier = threading.Barrier(8)
    seen: list[object] = []

    def use() -> None:
        barrier.wait()
        seen.append(srv._get_retriever())

    threads = [threading.Thread(target=use) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert len(built) == 1
    assert seen == [built[0]] * 8


def test_configure_during_first_use_does_not_leave_the_old_config_cached(tmp_path, monkeypatch):
    old_cfg = Config(data_dir=tmp_path / "old")
    new_cfg = Config(data_dir=tmp_path / "new")
    building = threading.Event()
    release = threading.Event()
    built: list[_FakeRetriever] = []

    def gated_build(cfg: Config) -> _FakeRetriever:
        if cfg is old_cfg:
            building.set()
            assert release.wait(timeout=10)
        built.append(_FakeRetriever(cfg))
        return built[-1]

    monkeypatch.setattr(srv, "build_retriever", gated_build)
    srv.configure(old_cfg)
    first_use = threading.Thread(target=srv._get_retriever)
    first_use.start()
    assert building.wait(timeout=10)
    reconfigure = threading.Thread(target=srv.configure, args=(new_cfg,))
    reconfigure.start()
    # Give an unlocked configure() the chance to slip in before the build finishes.
    reconfigure.join(timeout=0.2)
    release.set()
    first_use.join(timeout=10)
    reconfigure.join(timeout=10)

    current = srv._get_retriever()
    assert isinstance(current, _FakeRetriever)
    assert current.cfg is new_cfg
    assert [r.closed for r in built if r.cfg is old_cfg] == [True]


@pytest.fixture(autouse=True)
def _release_server_index():
    """Close the module-level retriever so no test leaves a temp index locked."""
    yield
    srv.configure(Config.from_env())
