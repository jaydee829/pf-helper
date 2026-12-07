from pathlib import Path

from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import FoundrySource
from pf_helper.retrieval.fts5 import Fts5Retriever, _excerpt

FIXTURE_PACKS = Path(__file__).parent / "fixtures" / "foundry"


def _retriever(tmp_path) -> Fts5Retriever:
    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    return Fts5Retriever(cfg.db_path)


def test_search_returns_hits(tmp_path):
    r = _retriever(tmp_path)
    hits = r.search("status penalty", category=None, limit=10)
    assert any(h.name == "Frightened" for h in hits)
    assert all(hasattr(h, "excerpt") for h in hits)


def test_search_category_filter(tmp_path):
    r = _retriever(tmp_path)
    hits = r.search("sickened", category="feat", limit=10)
    assert hits  # the filter must not vacuously pass on an empty result
    assert all(h.category == "feat" for h in hits)


def test_search_clamps_limit(tmp_path):
    r = _retriever(tmp_path)
    hits = r.search("fear", category=None, limit=999)
    assert len(hits) <= 50


def test_get_returns_detail(tmp_path):
    r = _retriever(tmp_path)
    detail = r.get("Frightened", category="condition")
    assert detail is not None
    assert detail.name == "Frightened"
    assert "status penalty" in detail.text


def test_get_missing_returns_none(tmp_path):
    r = _retriever(tmp_path)
    assert r.get("Nonexistent Thing", category=None) is None


def test_get_includes_category_aware_stats(tmp_path):
    r = _retriever(tmp_path)
    detail = r.get("Test Beast", category="creature")
    assert detail is not None
    assert detail.stats["AC"] == "24"
    assert detail.stats["Saves"] == "Fort +16, Ref +14, Will +11"


def test_excerpt_truncates_long_text():
    out = _excerpt("word " * 200)
    assert len(out) <= _EXCERPT_LEN_PLUS
    assert out.endswith("...")
    assert _excerpt("") == ""  # empty text stays empty (no spurious "...")


_EXCERPT_LEN_PLUS = 243  # 240 chars + "..."


def test_factory_builds_fts5_retriever(tmp_path):
    from pf_helper.config import Config
    from pf_helper.retrieval.factory import build_retriever
    from pf_helper.retrieval.fts5 import Fts5Retriever

    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    r = build_retriever(cfg)
    assert isinstance(r, Fts5Retriever)


def test_factory_rejects_unknown_retriever(tmp_path):
    from dataclasses import replace

    import pytest

    from pf_helper.config import Config
    from pf_helper.retrieval.factory import build_retriever

    cfg = replace(Config(data_dir=tmp_path), retriever="bogus")
    with pytest.raises(ValueError, match="Unknown retriever"):
        build_retriever(cfg)


def test_get_includes_source_url(tmp_path):
    r = _retriever(tmp_path)
    detail = r.get("Frightened", category="condition")
    assert detail is not None
    assert detail.source_url == "https://2e.aonprd.com/Search.aspx?q=Frightened"


def test_search_hits_include_source_url(tmp_path):
    r = _retriever(tmp_path)
    hits = r.search("status penalty", category="condition", limit=5)
    hit = next(h for h in hits if h.name == "Frightened")
    assert hit.source_url == "https://2e.aonprd.com/Search.aspx?q=Frightened"


def test_retriever_on_missing_index_raises_and_creates_no_file(tmp_path):
    import pytest

    from pf_helper.store.db import IndexUnavailableError

    path = tmp_path / "pf2e.db"
    with pytest.raises(IndexUnavailableError):
        Fts5Retriever(path)
    assert not path.exists()  # used to leave an empty database behind


def test_retriever_on_unusable_index_raises_the_rebuild_hint(tmp_path):
    import pytest

    from pf_helper.store.db import IndexUnavailableError

    path = tmp_path / "pf2e.db"
    path.write_text("db")
    with pytest.raises(IndexUnavailableError, match="pf-helper ingest"):
        Fts5Retriever(path)


def test_retriever_close_releases_the_index_file(tmp_path):
    r = _retriever(tmp_path)
    r.close()
    (tmp_path / "pf2e.db").unlink()  # on Windows this fails while a connection is open


def test_retriever_serves_an_index_built_before_license_and_former_names(tmp_path):
    # The owner's live index predates both columns; upgrading the code must not
    # take the server down. The values simply appear after the next ingest.
    from tests.test_db import _index_without_new_columns

    r = Fts5Retriever(_index_without_new_columns(tmp_path / "pf2e.db"))
    try:
        detail = r.get("Frightened", category=None)
        assert detail is not None
        assert detail.license is None
        assert detail.former_names == []
        assert r.get("No Such Entry", category=None) is None
        (hit,) = r.search("fear", category=None, limit=5)
        assert hit.license is None
        assert hit.former_names == []
    finally:
        r.close()


def test_retriever_reports_license_and_former_names(tmp_path):
    from pf_helper.models import Entry
    from pf_helper.store import db

    path = tmp_path / "pf2e.db"
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                Entry(
                    id="trait:spellshape",
                    name="Spellshape",
                    category="trait",
                    traits=(),
                    level=None,
                    source_book="Player Core",
                    text="Actions that tweak your spells.",
                    raw_json="{}",
                    license="ORC",
                    former_names=("Metamagic",),
                )
            ],
        )
    finally:
        conn.close()
    r = Fts5Retriever(path)
    try:
        detail = r.get("Metamagic", category=None)
        assert detail is not None
        assert (detail.name, detail.license, detail.former_names) == (
            "Spellshape",
            "ORC",
            ["Metamagic"],
        )
        (hit,) = r.search("metamagic", category=None, limit=5)
        assert (hit.name, hit.license, hit.former_names) == ("Spellshape", "ORC", ["Metamagic"])
    finally:
        r.close()


def test_retriever_serves_an_index_built_before_remastered_in(tmp_path):
    # Upgrading the code must not take the server down: an index from either
    # earlier schema is served as before, with no pointer until the next ingest.
    from tests.test_db import _index_without_new_columns, _index_without_remastered_in

    r = Fts5Retriever(_index_without_new_columns(tmp_path / "older.db"))
    try:
        assert r.get("Frightened", category=None).remastered_in is None
        (hit,) = r.search("fear", category=None, limit=5)
        assert hit.remastered_in is None
    finally:
        r.close()

    r = Fts5Retriever(_index_without_remastered_in(tmp_path / "old.db"))
    try:
        detail = r.get("Divine Ally", category=None)
        assert (detail.license, detail.remastered_in) == ("OGL", None)
        assert r.get("Metamagic", category=None).name == "Spellshape"
        (hit,) = r.search("spirit", category=None, limit=5)
        assert (hit.name, hit.license, hit.remastered_in) == ("Divine Ally", "OGL", None)
    finally:
        r.close()
