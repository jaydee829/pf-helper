import sqlite3
from pathlib import Path

import pytest

from pf_helper.models import Entry, RemasteredIn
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


@pytest.mark.parametrize(
    "query", ['status "penalty"', "status-penalty", 'status"penalty', "STATUS penalty?", "^status*"]
)
def test_fts_search_reads_a_query_as_words_whatever_its_punctuation(tmp_path, query):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(conn, [_entry(), _entry(id="spell:x", name="Fear", text="Dread.")])
    assert [h["name"] for h in db.fts_search(conn, query)] == ["Frightened"]


@pytest.mark.parametrize("query", ["", '"', " ?! "])
def test_fts_search_with_no_words_finds_nothing(tmp_path, query):
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(conn, [_entry()])
    assert db.fts_search(conn, query) == []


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


@pytest.mark.parametrize(
    ("query", "category", "expected"),
    [
        ("DÉJÀ VU", None, ["spell:deja-vu"]),
        ("DÉJÀ VU", "trait", ["trait:memory"]),
        ("CAFÉ", None, ["trait:memory"]),
        ("Deja Vu", None, []),
        ("Cafe", None, []),
    ],
)
def test_exact_names_ignore_case_but_keep_accents(tmp_path, query, category, expected):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                _entry(id="spell:deja-vu", name="Déjà Vu", category="spell"),
                _entry(
                    id="trait:memory",
                    name="Memory",
                    category="trait",
                    former_names=("Café", "Déjà Vu"),
                ),
            ],
        )
    finally:
        conn.close()

    conn = db.open_index(path)
    try:
        assert [r["id"] for r in db.find_by_name(conn, query, category)] == expected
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


def test_remastered_in_roundtrips(tmp_path):
    from pf_helper.models import RemasteredIn

    pointer = RemasteredIn(
        name="Champion", category="class", source_url="https://2e.aonprd.com/Classes.aspx?ID=56"
    )
    conn = db.connect(tmp_path / "t.db")
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                _entry(
                    id="class-feature:divine-ally",
                    name="Divine Ally",
                    category="class-feature",
                    license="OGL",
                    remastered_in=pointer,
                ),
                _entry(),
            ],
        )
        assert db.row_remastered_in(db.get_by_name(conn, "Divine Ally")) == pointer
        assert db.row_remastered_in(db.get_by_name(conn, "Frightened")) is None
        (hit,) = db.fts_search(conn, "divine", limit=5)
        assert db.row_remastered_in(hit) == pointer
        # The pointer is not a name of the entry: the class must not be found by it,
        # nor the feature by the class's name.
        assert db.get_by_name(conn, "Champion") is None
        assert db.fts_search(conn, "champion", limit=5) == []
    finally:
        conn.close()


def test_row_remastered_in_ignores_a_value_it_cannot_read(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    try:
        db.create_schema(conn)
        db.insert_entries(conn, [_entry()])
        for bad in ("not json", "[]", '{"name": "Champion"}', ""):
            conn.execute("UPDATE entries SET remastered_in = ?", (bad,))
            assert db.row_remastered_in(db.get_by_name(conn, "Frightened")) is None
    finally:
        conn.close()


def _index_without_remastered_in(path: Path) -> Path:
    """An index as built after `license` and `former_names`, before `remastered_in`."""
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE entries (id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,"
        " traits TEXT NOT NULL, level INTEGER, source_book TEXT, text TEXT NOT NULL,"
        " stats_json TEXT NOT NULL DEFAULT '[]', source_url TEXT NOT NULL DEFAULT '',"
        " license TEXT, former_names TEXT NOT NULL DEFAULT '', raw_json TEXT NOT NULL);"
        "CREATE VIRTUAL TABLE entries_fts USING fts5(name, category UNINDEXED, traits, text,"
        " former_names, content='entries', content_rowid='rowid');"
        "INSERT INTO entries VALUES ('class-feature:divine-ally', 'Divine Ally',"
        " 'class-feature', '', 3, 'Core Rulebook', 'Your devotion attracts a spirit.', '[]',"
        " 'https://2e.aonprd.com/Classes.aspx?ID=4', 'OGL', '', '{}');"
        "INSERT INTO entries VALUES ('trait:spellshape', 'Spellshape', 'trait', '', NULL,"
        " 'Player Core', 'Actions that tweak your spells.', '[]', '', 'ORC', 'Metamagic', '{}');"
        "INSERT INTO entries_fts(entries_fts) VALUES('rebuild');"
    )
    old.commit()
    old.close()
    return path


def test_index_built_before_remastered_in_still_opens_and_reads(tmp_path):
    for build in (_index_without_new_columns, _index_without_remastered_in):
        path = tmp_path / f"{build.__name__}.db"
        conn = db.open_index(build(path))
        try:
            rows = conn.execute("SELECT * FROM entries").fetchall()
            hits = db.fts_search(conn, "fear spirit spells", limit=5)
            assert rows and hits
            assert all(db.row_remastered_in(row) is None for row in rows + hits)
        finally:
            conn.close()


def test_index_built_before_remastered_in_keeps_its_licence_and_former_names(tmp_path):
    conn = db.open_index(_index_without_remastered_in(tmp_path / "pf2e.db"))
    try:
        row = db.get_by_name(conn, "Metamagic")
        assert (row["name"], db.row_license(row), db.row_former_names(row)) == (
            "Spellshape",
            "ORC",
            ["Metamagic"],
        )
        assert db.row_license(db.get_by_name(conn, "Divine Ally")) == "OGL"
    finally:
        conn.close()


# --- fetching the exact entry, and the same entry every time (#9) ---


def _namesake_index(tmp_path: Path) -> sqlite3.Connection:
    """Entries that share a name, inserted worst-first so insertion order cannot pass a test."""
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    db.insert_entries(
        conn,
        [
            _entry(id="rules:swim-1", name="Swim", category="rules", license=None),
            _entry(id="feat:swim-old", name="Swim", category="feat", license="OGL"),
            _entry(id="action:swim", name="Swim", category="action", license="ORC"),
            _entry(id="rules:checks-old", name="Checks", category="rules", license=None),
            _entry(id="rules:checks-legacy", name="Checks", category="rules", license="OGL"),
            _entry(id="rules:checks-new", name="checks", category="rules", license="ORC"),
            _entry(id="rules:checks-new-2", name="Checks", category="rules", license="ORC"),
            _entry(
                id="class-feature:ally-legacy",
                name="Ally",
                category="class-feature",
                license="ORC",
                remastered_in=RemasteredIn(name="Champion", category="class"),
            ),
            _entry(id="trait:ally", name="Ally", category="trait", license="ORC"),
            _entry(id="spell:heal", name="Heal", category="spell", license="ORC"),
        ],
    )
    return conn


def test_get_by_id_returns_exactly_that_entry(tmp_path):
    conn = _namesake_index(tmp_path)
    try:
        for entry_id in ("rules:swim-1", "feat:swim-old", "action:swim", "rules:checks-legacy"):
            assert db.get_by_id(conn, entry_id)["id"] == entry_id
        # Padding is a copying slip; anything else is a different id.
        assert db.get_by_id(conn, "  action:swim\n")["id"] == "action:swim"
        assert db.get_by_id(conn, "action:SWIM") is None
        assert db.get_by_id(conn, "Swim") is None
        assert db.get_by_id(conn, "") is None
    finally:
        conn.close()


def test_find_by_name_puts_remaster_content_before_legacy_whatever_the_category(tmp_path):
    conn = _namesake_index(tmp_path)
    try:
        # "feat" is declared before "action", but the feat is legacy text.
        assert [r["id"] for r in db.find_by_name(conn, "swim")] == [
            "action:swim",
            "rules:swim-1",
            "feat:swim-old",
        ]
        assert db.get_by_name(conn, "Swim")["id"] == "action:swim"
    finally:
        conn.close()


def test_find_by_name_orders_namesakes_within_one_category(tmp_path):
    conn = _namesake_index(tmp_path)
    try:
        # Remaster, then unknown, then legacy; entries that tie keep index order.
        assert [r["id"] for r in db.find_by_name(conn, "Checks", category="rules")] == [
            "rules:checks-new",
            "rules:checks-new-2",
            "rules:checks-old",
            "rules:checks-legacy",
        ]
    finally:
        conn.close()


def test_find_by_name_puts_superseded_text_last(tmp_path):
    conn = _namesake_index(tmp_path)
    try:
        # "class-feature" is declared before "trait", but that text was superseded.
        assert [r["id"] for r in db.find_by_name(conn, "Ally")] == [
            "trait:ally",
            "class-feature:ally-legacy",
        ]
    finally:
        conn.close()


def test_find_by_name_is_scoped_by_category_and_empty_on_a_miss(tmp_path):
    conn = _namesake_index(tmp_path)
    try:
        assert [r["id"] for r in db.find_by_name(conn, "Swim", category="feat")] == [
            "feat:swim-old"
        ]
        assert db.find_by_name(conn, "Swim", category="spell") == []
        assert db.find_by_name(conn, "No Such Entry") == []
    finally:
        conn.close()


def test_find_by_name_lists_every_entry_that_used_to_have_the_name(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                _entry(
                    id="rules:b", name="B", category="rules", license="OGL", former_names=("Old",)
                ),
                _entry(
                    id="spell:a", name="A", category="spell", license="ORC", former_names=("Old",)
                ),
            ],
        )
        assert [r["id"] for r in db.find_by_name(conn, "old")] == ["spell:a", "rules:b"]
    finally:
        conn.close()


def test_name_order_does_not_depend_on_the_order_entries_were_indexed_in(tmp_path):
    entries = [
        _entry(id="rules:swim-1", name="Swim", category="rules", license=None),
        _entry(id="feat:swim-old", name="Swim", category="feat", license="OGL"),
        _entry(id="action:swim", name="Swim", category="action", license="ORC"),
        _entry(id="spell:swim", name="Swim", category="spell", license="ORC"),
    ]
    orders = []
    for i, batch in enumerate((entries, entries[::-1])):
        conn = db.connect(tmp_path / f"{i}.db")
        try:
            db.create_schema(conn)
            db.insert_entries(conn, batch)
            orders.append([r["id"] for r in db.find_by_name(conn, "Swim")])
        finally:
            conn.close()
    assert orders[0] == orders[1] == ["spell:swim", "action:swim", "rules:swim-1", "feat:swim-old"]


def test_old_indexes_fetch_by_id_and_list_namesakes(tmp_path):
    path = _index_without_new_columns(tmp_path / "pf2e.db")
    extra = sqlite3.connect(path)
    extra.executescript(
        "INSERT INTO entries VALUES ('trait:frightened', 'Frightened', 'trait', '', NULL,"
        " 'Player Core', 'A trait.', '[]', '', '{}');"
        "INSERT INTO entries_fts(entries_fts) VALUES('rebuild');"
    )
    extra.commit()
    extra.close()
    conn = db.open_index(path)
    try:
        assert db.get_by_id(conn, "trait:frightened")["category"] == "trait"
        # No licence or supersession to go on: category order, as search uses.
        assert [r["id"] for r in db.find_by_name(conn, "Frightened")] == [
            "condition:frightened",
            "trait:frightened",
        ]
    finally:
        conn.close()


@pytest.mark.parametrize("category", [None, "trait"])
def test_a_name_nothing_has_is_looked_up_without_reading_every_entry(tmp_path, category):
    # A misspelt name reaches the former-name lookup. Read from the whole table,
    # that took seconds on a small host and Discord gave up on the bot's reply.
    conn = _renamed_index(tmp_path)
    plans: list[str] = []
    try:
        conn.set_trace_callback(
            lambda sql: (
                plans.extend(
                    row["detail"]
                    for row in conn.execute(
                        "EXPLAIN QUERY PLAN " + sql, ("x", "trait")[: sql.count("?")]
                    )
                )
                if sql.startswith("SELECT") and "former_names" in sql
                else None
            )
        )
        assert db.find_by_name(conn, "Metamagick", category) == []
    finally:
        conn.set_trace_callback(None)
        conn.close()
    assert plans and all("idx_entries_former_names" in plan for plan in plans)


# --- names for /lookup autocomplete (#32) ---


def _names_index(tmp_path: Path, *, previous_release: bool = False) -> sqlite3.Connection:
    conn = db.connect(tmp_path / "t.db")
    db.create_schema(conn)
    names = [
        ("action:grab", "Grab", "action"),
        ("trait:grab", "Grab", "trait"),
        ("action:grapple", "Grapple", "action"),
        ("spell:gravity-well", "Gravity Well", "spell"),
        ("condition:grabbed", "Grabbed", "condition"),
        ("spell:heal", "Heal", "spell"),
        ("equipment:100-percent", "100% Proof", "equipment"),
        ("equipment:100-feet", "100_feet of rope", "equipment"),
    ]
    db.insert_entries(conn, [_entry(id=i, name=n, category=c) for i, n, c in names])
    if previous_release:
        # What an index built before the autocomplete index existed looks like.
        conn.execute("DROP INDEX idx_entries_category_name")
    return conn


def test_names_with_prefix_is_case_insensitive_and_in_name_order(tmp_path):
    conn = _names_index(tmp_path)
    try:
        rows = db.names_with_prefix(conn, "gRA")
        assert [(r["name"], r["category"]) for r in rows] == [
            ("Grab", "action"),
            ("Grab", "trait"),
            ("Grabbed", "condition"),
            ("Grapple", "action"),
            ("Gravity Well", "spell"),
        ]
        assert rows[0]["id"] == "action:grab"
        assert [r["name"] for r in db.names_with_prefix(conn, "gra", limit=2)] == ["Grab", "Grab"]
        assert db.names_with_prefix(conn, "zz") == []
    finally:
        conn.close()


def test_names_with_prefix_takes_wildcard_characters_literally(tmp_path):
    conn = _names_index(tmp_path)
    try:
        assert [r["name"] for r in db.names_with_prefix(conn, "100%")] == ["100% Proof"]
        assert [r["name"] for r in db.names_with_prefix(conn, "100_")] == ["100_feet of rope"]
    finally:
        conn.close()


@pytest.mark.parametrize("previous_release", [False, True])
def test_names_with_prefix_keeps_to_the_category(tmp_path, previous_release):
    conn = _names_index(tmp_path, previous_release=previous_release)
    try:
        rows = db.names_with_prefix(conn, "gra", "action")
        assert [r["id"] for r in rows] == ["action:grab", "action:grapple"]
        assert db.names_with_prefix(conn, "gra", "deity") == []
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("category", "previous_release", "index"),
    [
        (None, False, "idx_entries_name"),
        ("action", False, "idx_entries_category_name"),
        ("action", True, "idx_entries_name"),
    ],
)
def test_names_with_prefix_never_reads_every_entry(tmp_path, category, previous_release, index):
    # It runs on every keystroke, and Discord waits three seconds for the reply:
    # a scan of the table takes longer than that on a small host.
    conn = _names_index(tmp_path, previous_release=previous_release)
    plans: list[str] = []

    def explain(sql: str) -> None:
        # The callback is handed the statement with its values filled in.
        if sql.startswith("SELECT"):
            plans.extend(row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + sql))

    try:
        conn.set_trace_callback(explain)
        db.names_with_prefix(conn, "gra", category)
    finally:
        conn.set_trace_callback(None)
        conn.close()
    on_entries = [plan for plan in plans if "entries" in plan]
    assert on_entries and all(f"SEARCH entries USING INDEX {index}" in p for p in on_entries)
    assert not any("TEMP B-TREE" in plan for plan in plans)
