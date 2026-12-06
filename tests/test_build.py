from pathlib import Path

import pytest

import pf_helper.ingest.build as build_mod
from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import AonSource, FoundrySource, Source
from pf_helper.retrieval.fts5 import Fts5Retriever
from pf_helper.store import db

FIXTURE_PACKS = Path(__file__).parent / "fixtures" / "foundry"


def test_build_index_from_local_packs(tmp_path):
    cfg = Config(data_dir=tmp_path)
    counts = build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    assert counts["feat"] >= 1
    assert counts["condition"] >= 1

    conn = db.connect(cfg.db_path)
    row = db.get_by_name(conn, "Frightened", category="condition")
    assert row is not None


def test_build_index_is_idempotent(tmp_path):
    # Rebuilding over an existing db must replace its contents cleanly.
    cfg = Config(data_dir=tmp_path)
    first = build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    second = build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    assert first == second
    conn = db.connect(cfg.db_path)
    (total,) = conn.execute("SELECT COUNT(*) FROM entries").fetchone()
    assert total == sum(second.values())  # no duplicate rows after rebuild


AON_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "aon"


def test_build_index_combines_foundry_and_aon(tmp_path):
    cfg = Config(data_dir=tmp_path)
    counts = build_index(cfg, [FoundrySource(FIXTURE_PACKS), AonSource(AON_FIXTURE_DIR)])
    assert counts["condition"] >= 1  # from Foundry
    assert counts["trait"] >= 1  # from AON
    assert counts["ritual"] >= 1  # from AON

    conn = db.connect(cfg.db_path)
    row = db.get_by_name(conn, "Aberration", category="trait")
    assert row is not None
    assert row["source_url"] == "https://2e.aonprd.com/Traits.aspx?ID=1"


class FailingSource(Source):
    def iter_entries(self):
        yield next(FoundrySource(FIXTURE_PACKS).iter_entries())
        raise ValueError("source failed mid-ingest")


def test_failed_rebuild_preserves_searchable_index(tmp_path):
    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])

    with pytest.raises(ValueError, match="source failed mid-ingest"):
        build_index(cfg, [FailingSource()])

    retriever = Fts5Retriever(cfg.db_path)
    try:
        hits = retriever.search("frightened", category="condition", limit=10)
        assert any(hit.name == "Frightened" for hit in hits)
    finally:
        retriever.close()
    assert list(tmp_path.iterdir()) == [cfg.db_path]


def test_failed_first_build_leaves_no_index_or_temporary_files(tmp_path):
    cfg = Config(data_dir=tmp_path)

    with pytest.raises(ValueError, match="source failed mid-ingest"):
        build_index(cfg, [FailingSource()])

    assert list(tmp_path.iterdir()) == []


def test_successful_rebuild_replaces_index(tmp_path):
    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])

    counts = build_index(cfg, [AonSource(AON_FIXTURE_DIR)])

    assert counts["trait"] >= 1
    retriever = Fts5Retriever(cfg.db_path)
    try:
        assert retriever.get("Frightened", category="condition") is None
        assert retriever.get("Aberration", category="trait") is not None
    finally:
        retriever.close()
    assert list(tmp_path.iterdir()) == [cfg.db_path]


def test_ensure_index_builds_when_missing(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(build_mod, "run_ingest", lambda cfg, refresh=False: calls.append(cfg))
    cfg = Config(data_dir=tmp_path)  # no pf2e.db present
    build_mod.ensure_index(cfg)
    assert calls == [cfg]


def test_ensure_index_skips_when_present(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(build_mod, "run_ingest", lambda cfg, refresh=False: calls.append(cfg))
    cfg = Config(data_dir=tmp_path)
    cfg.db_path.write_text("db")  # index already there
    build_mod.ensure_index(cfg)
    assert calls == []
