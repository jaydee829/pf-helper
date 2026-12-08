"""The build writes entries as it reads them, and the index is the same as before (#25)."""

from __future__ import annotations

import json
import sqlite3
import weakref
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

import pf_helper.ingest.build as build_mod
from pf_helper.config import Config
from pf_helper.ingest.aon_links import build_link_index
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import AonSource, FoundrySource, Source, _slug
from pf_helper.models import Entry, RemasteredIn
from pf_helper.store import db

QUERIES = ("force barrage", "magic missile", "champion", "divine ally", "text", "acid", "zzz")


def _corpus(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Packs, AON caches and link caches that exercise every late decision of a build.

    Former names on Foundry and AON entries, a pointer that resolves, one whose
    target is missing, one whose target is ambiguous, and two packs that share
    a Foundry id.
    """
    packs = tmp_path / "packs"
    docs = [
        ("spells", "a1", "Force Barrage", "spell"),
        ("spells", "a2", "Acid Grip", "spell"),
        ("spells", "a3", "Acid Arrow", "spell"),
        ("classes", "c1", "Champion", "class"),
        ("classes", "c2", "Twin", "class"),
        ("classes", "c3", "Twin", "class"),
        # Two packs with a document of the same name and Foundry id.
        ("feats", "f1", "Shove", "feat"),
        ("feats-copy", "f1", "Shove", "feat"),
    ]
    for pack, doc_id, name, doc_type in docs:
        folder = packs / "pf2e" / pack
        folder.mkdir(parents=True, exist_ok=True)
        doc = {
            "_id": doc_id,
            "name": name,
            "type": doc_type,
            "system": {
                "description": {"value": f"<p>{name} text from {pack}.</p>"},
                "traits": {"value": ["attack", "force"]},
                "level": {"value": 3},
                "publication": {"license": "ORC", "title": "Player Core"},
            },
        }
        (folder / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")

    links = tmp_path / "links"
    links.mkdir()
    spell_links = [
        {"name": "Magic Missile", "url": "/Spells.aspx?ID=180", "remaster_id": ["spell-2"]},
        {"id": "spell-2", "name": "Force Barrage", "url": "/Spells.aspx?ID=2"},
        {"name": "Acid Arrow", "url": "/Spells.aspx?ID=3", "remaster_id": ["spell-4"]},
        {"id": "spell-4", "name": "Acid Grip", "url": "/Spells.aspx?ID=4"},
    ]
    class_links = [
        {"id": "class-56", "name": "Champion", "url": "/Classes.aspx?ID=56"},
        {"id": "class-57", "name": "Twin", "url": "/Classes.aspx?ID=57"},
        {"id": "class-58", "name": "Gone", "url": "/Classes.aspx?ID=58"},
    ]
    (links / "spell.json").write_text(json.dumps(spell_links), encoding="utf-8")
    (links / "class.json").write_text(json.dumps(class_links), encoding="utf-8")

    aon = tmp_path / "aon-cache"
    aon.mkdir()
    features = [
        {"id": f"class-feature-{n}", "name": name, "class": "X", "remaster_id": [target]}
        for n, (name, target) in enumerate(
            [("Divine Ally", "class-56"), ("Two Of Them", "class-57"), ("Nowhere", "class-58")]
        )
    ]
    traits = [
        {"id": "trait-10", "name": "Metamagic", "remaster_id": ["trait-600"]},
        {"id": "trait-600", "name": "Spellshape", "legacy_id": ["trait-10"]},
        {"id": "trait-1", "name": "Aberration", "trait": ["rare"], "level": 2},
    ]
    for category, cached in (("class-feature", features), ("trait", traits)):
        for doc in cached:
            doc.update(category=category, markdown=f"Text of {doc['name']}.", url="/X.aspx?ID=1")
        (aon / f"{category}.json").write_text(json.dumps(cached), encoding="utf-8")
    return packs, aon, links


def _sources(tmp_path: Path) -> list[Source]:
    packs, aon, links = _corpus(tmp_path)
    link_index = build_link_index(links)
    return [FoundrySource(packs, link_index), AonSource(aon, link_index)]


def _build_the_old_way(path: Path, sources: Iterable[Source]) -> None:
    """The build as it was before it streamed: every entry in one list, one insert.

    Kept here as the reference the streaming build must agree with, row for row.
    """
    entries = [entry for source in sources for entry in source.iter_entries()]
    targets: dict[tuple[str, str], list[Entry]] = {}
    for entry in entries:
        targets.setdefault((entry.category, _slug(entry.name)), []).append(entry)
    resolved = []
    for entry in entries:
        pointer = entry.remastered_in
        if pointer is not None:
            found = targets.get((pointer.category, _slug(pointer.name)), [])
            if len(found) != 1:
                pointer = None
            else:
                update = {
                    "name": found[0].name,
                    "source_url": found[0].source_url or pointer.source_url,
                }
                pointer = pointer.model_copy(update=update)
        resolved.append(replace(entry, remastered_in=pointer))
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        conn.executemany(
            "INSERT OR REPLACE INTO entries "
            "(id, name, category, traits, level, source_book, text, stats_json, source_url, "
            "license, former_names, remastered_in, raw_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    e.id,
                    e.name,
                    e.category,
                    ",".join(e.traits),
                    e.level,
                    e.source_book,
                    e.text,
                    json.dumps([list(pair) for pair in e.stats]),
                    e.source_url,
                    e.license,
                    "\n".join(e.former_names),
                    e.remastered_in.model_dump_json() if e.remastered_in else None,
                    e.raw_json,
                )
                for e in resolved
            ],
        )
        conn.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')")
        conn.commit()
    finally:
        conn.close()


def _contents(path: Path) -> dict[str, object]:
    """Everything a reader of the index can observe."""
    conn = db.connect(path)
    try:
        # Raises if the search table disagrees with the entries it was built from.
        conn.execute("INSERT INTO entries_fts(entries_fts) VALUES('integrity-check')")
        rows = [tuple(r) for r in conn.execute("SELECT rowid, * FROM entries ORDER BY rowid")]
        searches = {
            (query, category): [row["id"] for row in db.fts_search(conn, query, category, 50)]
            for query in QUERIES
            for category in (None, "spell", "class-feature")
        }
        return {"rows": rows, "searches": searches}
    finally:
        conn.close()


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 1000])
def test_a_build_in_chunks_gives_the_index_the_one_shot_build_gave(
    tmp_path, monkeypatch, chunk_size
):
    reference = tmp_path / "reference.db"
    _build_the_old_way(reference, _sources(tmp_path / "old"))
    expected = _contents(reference)
    # The corpus really does exercise the late decisions.
    by_name = {row[2]: row for row in expected["rows"]}
    assert by_name["Force Barrage"][11] == "Magic Missile"
    assert by_name["Spellshape"][11] == "Metamagic"
    assert json.loads(by_name["Divine Ally"][12])["name"] == "Champion"
    assert by_name["Two Of Them"][12] is None and by_name["Nowhere"][12] is None
    assert [row[1] for row in expected["rows"] if row[2] == "Shove"] == [
        "feat:shove-f1",
        "feat:shove-f1-feats-copy",
    ]

    monkeypatch.setattr(db, "INSERT_CHUNK_SIZE", chunk_size)
    cfg = Config(data_dir=tmp_path / "data")
    report = build_mod.PointerReport()
    counts = build_index(cfg, _sources(tmp_path / "new"), pointers=report)

    assert _contents(cfg.db_path) == expected
    assert counts == {"spell": 3, "class": 3, "feat": 2, "class-feature": 3, "trait": 2}
    assert report.attached == {"Champion": 1}
    assert report.dropped == {"target is not in the index": 1, "target name is not unique": 1}


class ManyEntries(Source):
    """Makes entries one at a time and watches how many of them are still alive."""

    def __init__(self, count: int) -> None:
        self.count = count
        self.alive: weakref.WeakSet[Entry] = weakref.WeakSet()
        self.most_alive = 0

    def iter_entries(self) -> Iterator[Entry]:
        for n in range(self.count):
            entry = Entry(
                id=f"feat:entry-{n}",
                name=f"Entry {n}",
                category="feat",
                traits=(),
                level=None,
                source_book=None,
                text="Some text.",
                raw_json="{}",
            )
            self.alive.add(entry)
            self.most_alive = max(self.most_alive, len(self.alive))
            yield entry
            del entry


def test_a_build_holds_one_chunk_of_entries_not_the_corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "INSERT_CHUNK_SIZE", 50)
    source = ManyEntries(2000)
    cfg = Config(data_dir=tmp_path)
    counts = build_index(cfg, [source])
    assert counts == {"feat": 2000}
    assert source.most_alive <= 51
    conn = db.connect(cfg.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM entries").fetchone()[0] == 2000
        assert len(db.fts_search(conn, "entry 1999", None, 5)) == 5
    finally:
        conn.close()


def test_the_whole_build_is_one_transaction(tmp_path, monkeypatch):
    # A reader must never find a staged index with some chunks in and no search table.
    monkeypatch.setattr(db, "INSERT_CHUNK_SIZE", 10)
    commits = []
    real_connect = db.connect

    class Counting(sqlite3.Connection):
        def commit(self) -> None:
            commits.append(self.execute("SELECT count(*) FROM entries").fetchone()[0])
            super().commit()

    def connect(path):
        conn = sqlite3.connect(path, factory=Counting)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db, "connect", connect)
    build_index(Config(data_dir=tmp_path), [ManyEntries(95)])
    monkeypatch.setattr(db, "connect", real_connect)
    # One commit for the empty schema, one for everything else.
    assert commits == [0, 95]


def test_foundry_source_streams_and_reports_its_former_names_afterwards(tmp_path):
    packs, _, links = _corpus(tmp_path)
    source = FoundrySource(packs, build_link_index(links))
    streamed = list(source.stream_entries())
    assert all(entry.former_names == () for entry in streamed)
    late = source.late_updates()
    (barrage,) = [e for e in streamed if e.name == "Force Barrage"]
    assert late == {barrage.id: {"former_names": ("Magic Missile",)}}
    assert source.former_names == {"spell": 1}
    # The complete entries, for callers that want them whole.
    whole = list(source.iter_entries())
    assert [e.former_names for e in whole if e.id == barrage.id] == [("Magic Missile",)]
    assert [replace(e, former_names=()) for e in whole] == streamed


def test_a_source_that_only_iterates_still_builds(tmp_path):
    class Plain(Source):
        def iter_entries(self) -> Iterator[Entry]:
            yield Entry(
                id="class-feature:old",
                name="Old",
                category="class-feature",
                traits=(),
                level=None,
                source_book=None,
                text="Legacy.",
                raw_json="{}",
                former_names=("Older",),
                remastered_in=RemasteredIn(name="champion", category="class"),
            )

    packs, _, _ = _corpus(tmp_path)
    cfg = Config(data_dir=tmp_path / "data")
    build_index(cfg, [Plain(), FoundrySource(packs)])
    conn = db.connect(cfg.db_path)
    try:
        row = db.get_by_name(conn, "Older")
        assert row["name"] == "Old"
        assert db.row_remastered_in(row).name == "Champion"
    finally:
        conn.close()


def test_a_later_entry_with_the_id_of_an_earlier_one_replaces_it(tmp_path):
    class SameIdTwice(Source):
        def iter_entries(self) -> Iterator[Entry]:
            for text, pointer in (
                ("first", RemasteredIn(name="Champion", category="class")),
                ("second", None),
            ):
                yield Entry(
                    id="class-feature:x",
                    name="X",
                    category="class-feature",
                    traits=(),
                    level=None,
                    source_book=None,
                    text=text,
                    raw_json="{}",
                    remastered_in=pointer,
                )

    packs, _, _ = _corpus(tmp_path)
    cfg = Config(data_dir=tmp_path / "data")
    counts = build_index(cfg, [FoundrySource(packs), SameIdTwice()])
    # Counted as read twice; the index holds the one that came last, whole.
    assert counts["class-feature"] == 2
    conn = db.connect(cfg.db_path)
    try:
        (row,) = db.find_by_name(conn, "X")
        assert (row["text"], row["remastered_in"]) == ("second", None)
    finally:
        conn.close()


def test_two_packs_sharing_a_foundry_id_are_both_indexed(tmp_path):
    packs, _, _ = _corpus(tmp_path)
    source = FoundrySource(packs)
    cfg = Config(data_dir=tmp_path / "data")
    counts = build_index(cfg, [source])
    conn = db.connect(cfg.db_path)
    try:
        rows = db.find_by_name(conn, "Shove")
        assert sorted(row["text"] for row in rows) == [
            "Shove text from feats-copy.",
            "Shove text from feats.",
        ]
        # What the build reports is what the index holds.
        assert conn.execute("SELECT count(*) FROM entries").fetchone()[0] == sum(counts.values())
    finally:
        conn.close()
    assert source.shared_ids == {"feat": 1}
    assert any("id of their own" in line for line in build_mod.foundry_report_lines(source))


def test_a_class_feature_gets_the_page_of_its_class_and_a_pointer_to_it_uses_that(tmp_path):
    # The page is known only once the class documents have been read, so it is
    # a late update; a pointer at the feature must carry the page, not the
    # search link the feature was first written with.
    packs = tmp_path / "packs"
    for pack, doc in (
        ("classes", {"_id": "c1", "name": "Champion", "type": "class", "system": {}}),
        (
            "classfeatures",
            {
                "_id": "k1",
                "name": "Blessing",
                "type": "feat",
                "system": {"category": "classfeature", "traits": {"value": ["champion"]}},
            },
        ),
    ):
        folder = packs / "pf2e" / pack
        folder.mkdir(parents=True)
        (folder / "doc.json").write_text(json.dumps(doc), encoding="utf-8")
    links = tmp_path / "links"
    links.mkdir()
    (links / "class.json").write_text(
        json.dumps([{"id": "class-56", "name": "Champion", "url": "/Classes.aspx?ID=56"}]),
        encoding="utf-8",
    )

    class Legacy(Source):
        def iter_entries(self) -> Iterator[Entry]:
            yield Entry(
                id="rules:old",
                name="Old",
                category="rules",
                traits=(),
                level=None,
                source_book=None,
                text="Legacy.",
                raw_json="{}",
                remastered_in=RemasteredIn(name="blessing", category="class-feature"),
            )

    cfg = Config(data_dir=tmp_path / "data")
    build_index(cfg, [Legacy(), FoundrySource(packs, build_link_index(links))])
    conn = db.connect(cfg.db_path)
    try:
        page = "https://2e.aonprd.com/Classes.aspx?ID=56"
        assert db.get_by_name(conn, "Blessing")["source_url"] == page
        pointer = db.row_remastered_in(db.get_by_name(conn, "Old"))
        assert (pointer.name, pointer.source_url) == ("Blessing", page)
    finally:
        conn.close()


def test_an_update_of_any_other_field_is_refused(tmp_path):
    conn = db.connect(tmp_path / "x.db")
    try:
        db.create_schema(conn)
        with pytest.raises(ValueError, match="text"):
            db.update_entries(conn, {"feat:x": {"text": "rewritten"}})
    finally:
        conn.close()
