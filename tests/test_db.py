import sqlite3
from pathlib import Path

import pytest

from pf_helper.models import Entry
from pf_helper.store import db


def _entry(**kw) -> Entry:
    base = dict(
        id="condition:frightened",
        name="Frightened",
        category="condition",
        traits=("emotion",),
        level=None,
        source_book="Player Core",
        text="You're gripped by fear and take a status penalty.",
        raw_json="{}",
    )
    base.update(kw)
    return Entry(**base)


def test_insert_and_fetch_by_name(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(conn, [_entry()])
    row = db.get_by_name(conn, "Frightened", category="condition")
    assert row is not None
    assert row["name"] == "Frightened"
    assert row["category"] == "condition"


def test_fts_search_matches_body(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(conn, [_entry()])
    hits = db.fts_search(conn, "status penalty", category=None, limit=10)
    assert any(h["name"] == "Frightened" for h in hits)


def test_fts_search_respects_category_filter(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(conn, [_entry(), _entry(id="spell:x", name="Fear", category="spell")])
    hits = db.fts_search(conn, "fear", category="spell", limit=10)
    assert all(h["category"] == "spell" for h in hits)


def test_get_by_name_returns_none_for_missing(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    assert db.get_by_name(conn, "NotAReal Entry") is None


def test_get_by_name_is_case_insensitive(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(conn, [_entry()])
    assert db.get_by_name(conn, "frightened") is not None  # COLLATE NOCASE


def test_to_match_query_edge_cases():
    assert db._to_match_query("") == '""'
    assert db._to_match_query('"') == '""'  # quote-only stripped to empty
    assert db._to_match_query("fire damage") == '"fire" OR "damage"'
    assert db._to_match_query('fire"damage') == '"fire" OR "damage"'  # embedded quote split


def test_source_url_roundtrips(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(conn, [_entry(source_url="https://2e.aonprd.com/Traits.aspx?ID=1")])
    row = db.get_by_name(conn, "Frightened", category="condition")
    assert row["source_url"] == "https://2e.aonprd.com/Traits.aspx?ID=1"


def _built_index(tmp_path: Path) -> Path:
    path = tmp_path / "pf2e.db"
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        db.insert_entries(conn, [_entry()])
    finally:
        conn.close()
    return path


def test_open_index_returns_a_working_connection(tmp_path):
    conn = db.open_index(_built_index(tmp_path))
    try:
        assert db.get_by_name(conn, "Frightened") is not None
        assert db.fts_search(conn, "fear", limit=5)
    finally:
        conn.close()


def test_open_index_is_read_only(tmp_path):
    # The serving path must never be able to damage the index it reads.
    conn = db.open_index(_built_index(tmp_path))
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM entries")
    finally:
        conn.close()


def test_open_index_missing_file_says_to_build_and_creates_nothing(tmp_path):
    path = tmp_path / "nested" / "pf2e.db"
    with pytest.raises(db.IndexUnavailableError, match="pf-helper ingest") as ei:
        db.open_index(path)
    assert ei.value.path == path
    assert not path.exists()
    assert not path.parent.exists()  # a read must not leave directories behind


def test_open_index_rejects_directory(tmp_path):
    with pytest.raises(db.IndexUnavailableError, match="pf-helper ingest"):
        db.open_index(tmp_path)


def test_open_index_rejects_zero_byte_file(tmp_path):
    path = tmp_path / "pf2e.db"
    path.touch()
    with pytest.raises(db.IndexUnavailableError, match="pf-helper ingest"):
        db.open_index(path)
    assert path.stat().st_size == 0


def test_open_index_rejects_non_sqlite_file(tmp_path):
    path = tmp_path / "pf2e.db"
    path.write_text("this is not a database, it only has the right name " * 40)
    with pytest.raises(db.IndexUnavailableError, match="pf-helper ingest"):
        db.open_index(path)
    path.unlink()  # on Windows this fails if the rejected file was left open


def test_open_index_rejects_sqlite_file_without_our_tables(tmp_path):
    path = tmp_path / "pf2e.db"
    other = sqlite3.connect(path)
    other.execute("CREATE TABLE something_else (x)")
    other.commit()
    other.close()
    with pytest.raises(db.IndexUnavailableError, match="pf-helper ingest"):
        db.open_index(path)
    path.unlink()


def test_open_index_rejects_index_built_before_a_column_was_added(tmp_path):
    # An index from an older release: same table names, but no source_url yet.
    path = tmp_path / "pf2e.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE entries (id TEXT PRIMARY KEY, name TEXT, category TEXT, traits TEXT,"
        " level INTEGER, source_book TEXT, text TEXT, raw_json TEXT);"
        "CREATE VIRTUAL TABLE entries_fts USING fts5(name, category UNINDEXED, traits, text,"
        " content='entries', content_rowid='rowid');"
        "INSERT INTO entries VALUES ('a:b', 'B', 'a', '', NULL, NULL, 'text', '{}');"
        "INSERT INTO entries_fts(entries_fts) VALUES('rebuild');"
    )
    old.commit()
    old.close()
    with pytest.raises(db.IndexUnavailableError, match="source_url"):
        db.open_index(path)


def test_open_index_rejects_missing_fts_table(tmp_path):
    path = _built_index(tmp_path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE entries_fts")
    conn.commit()
    conn.close()
    with pytest.raises(db.IndexUnavailableError, match="pf-helper ingest"):
        db.open_index(path)


def test_open_index_rejects_index_with_no_entries(tmp_path):
    path = tmp_path / "pf2e.db"
    conn = db.connect(path)
    db.create_schema(conn)
    conn.close()
    with pytest.raises(db.IndexUnavailableError, match="no entries"):
        db.open_index(path)


def test_validate_index_leaves_the_file_unlocked(tmp_path):
    path = _built_index(tmp_path)
    db.validate_index(path)
    path.unlink()  # on Windows this fails if validation left a connection open


def test_open_index_handles_awkward_path_characters(tmp_path):
    # The path is passed to SQLite as a URI, where these characters are special.
    folder = tmp_path / "rules index #1 100%"
    folder.mkdir()
    db.validate_index(_built_index(folder))


def test_license_and_former_names_roundtrip(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                _entry(
                    id="trait:spellshape",
                    name="Spellshape",
                    category="trait",
                    license="ORC",
                    former_names=("Metamagic", "Meta, Magic"),
                )
            ],
        )
        row = db.get_by_name(conn, "Spellshape")
        assert db.row_license(row) == "ORC"
        # A comma inside a name must survive storage.
        assert db.row_former_names(row) == ["Metamagic", "Meta, Magic"]
    finally:
        conn.close()


def _renamed_index(tmp_path: Path) -> sqlite3.Connection:
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(
        conn,
        [
            _entry(
                id="trait:spellshape",
                name="Spellshape",
                category="trait",
                text="Actions that tweak your spells.",
                former_names=("Metamagic",),
            ),
            _entry(
                id="trait:void",
                name="Void",
                category="trait",
                text="Drains life.",
                former_names=("Negative",),
            ),
            # A live entry in another category whose former name collides with
            # the live trait above.
            _entry(
                id="domain:nothingness",
                name="Nothingness",
                category="domain",
                text="Emptiness.",
                former_names=("Void",),
            ),
        ],
    )
    return conn


def test_get_by_name_falls_back_to_a_former_name(tmp_path):
    conn = _renamed_index(tmp_path)
    try:
        assert db.get_by_name(conn, "metamagic")["name"] == "Spellshape"
        assert db.get_by_name(conn, "Metamagic", category="trait")["name"] == "Spellshape"
        assert db.get_by_name(conn, "Metamagic", category="spell") is None
    finally:
        conn.close()


def test_get_by_name_prefers_a_current_name_over_a_former_one(tmp_path):
    conn = _renamed_index(tmp_path)
    try:
        # "Void" is a live trait and also what a domain used to be called.
        assert db.get_by_name(conn, "Void")["id"] == "trait:void"
        assert db.get_by_name(conn, "Void", category="domain")["name"] == "Nothingness"
    finally:
        conn.close()


def test_former_name_lookup_matches_whole_names_only(tmp_path):
    conn = _renamed_index(tmp_path)
    try:
        assert db.get_by_name(conn, "Meta") is None
        assert db.get_by_name(conn, "%") is None
        assert db.get_by_name(conn, "") is None
    finally:
        conn.close()


def test_fts_search_finds_an_entry_by_its_former_name(tmp_path):
    conn = _renamed_index(tmp_path)
    try:
        hits = db.fts_search(conn, "metamagic", limit=5)
        assert [h["name"] for h in hits] == ["Spellshape"]
    finally:
        conn.close()


def _index_without_new_columns(path: Path) -> Path:
    """An index as built before `license` and `former_names` existed."""
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE entries (id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,"
        " traits TEXT NOT NULL, level INTEGER, source_book TEXT, text TEXT NOT NULL,"
        " stats_json TEXT NOT NULL DEFAULT '[]', source_url TEXT NOT NULL DEFAULT '',"
        " raw_json TEXT NOT NULL);"
        "CREATE VIRTUAL TABLE entries_fts USING fts5(name, category UNINDEXED, traits, text,"
        " content='entries', content_rowid='rowid');"
        "INSERT INTO entries VALUES ('condition:frightened', 'Frightened', 'condition',"
        " 'emotion,fear', NULL, 'Player Core', 'You are gripped by fear.', '[]',"
        " 'https://2e.aonprd.com/Conditions.aspx?ID=76', '{}');"
        "INSERT INTO entries_fts(entries_fts) VALUES('rebuild');"
    )
    old.commit()
    old.close()
    return path


def test_index_built_before_the_new_columns_still_opens_and_reads(tmp_path):
    conn = db.open_index(_index_without_new_columns(tmp_path / "pf2e.db"))
    try:
        row = db.get_by_name(conn, "Frightened")
        assert db.row_license(row) is None
        assert db.row_former_names(row) == []
        # A miss must reach the former-name fallback without tripping on the
        # column that is not there.
        assert db.get_by_name(conn, "Nonexistent") is None
        assert db.get_by_name(conn, "Nonexistent", category="condition") is None
        (hit,) = db.fts_search(conn, "fear", limit=5)
        assert db.row_license(hit) is None
        assert db.row_former_names(hit) == []
    finally:
        conn.close()
