import http.client
import io
import json
import sqlite3
import subprocess
import urllib.error
from pathlib import Path

import pytest

import pf_helper.ingest.build as build_mod
from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import AonSource, FoundrySource, Source
from pf_helper.models import Entry, RemasteredIn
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


def _write_aon(aon_dir, category, docs):
    aon_dir.mkdir(parents=True, exist_ok=True)
    for doc in docs:
        doc.setdefault("category", category)
        doc.setdefault("markdown", f"Text of {doc['name']}.")
    (aon_dir / f"{category}.json").write_text(json.dumps(docs), encoding="utf-8")


def test_superseded_aon_entry_is_reachable_by_its_old_name_after_a_build(tmp_path):
    aon_dir = tmp_path / "aon-cache"
    _write_aon(
        aon_dir,
        "trait",
        [
            {"id": "trait-10", "name": "Metamagic", "remaster_id": ["trait-600"]},
            {"id": "trait-600", "name": "Spellshape", "legacy_id": ["trait-10"]},
            {"id": "trait-1", "name": "Aberration", "remaster_id": ["trait-500"]},
            {"id": "trait-500", "name": "Aberration", "legacy_id": ["trait-1"]},
        ],
    )
    cfg = Config(data_dir=tmp_path / "data")
    source = AonSource(aon_dir)
    counts = build_index(cfg, [source])
    assert counts == {"trait": 2}

    retriever = Fts5Retriever(cfg.db_path)
    try:
        detail = retriever.get("Metamagic", category=None)
        assert detail is not None
        assert (detail.name, detail.former_names, detail.license) == (
            "Spellshape",
            ["Metamagic"],
            "ORC",
        )
        assert [h.name for h in retriever.search("metamagic", None, 5)] == ["Spellshape"]
    finally:
        retriever.close()

    lines = build_mod.aon_report_lines(source.report)
    assert lines[0].startswith("Left out 2 legacy AON entries")
    assert any("trait" in line and "2 (1 same name, 1 renamed)" in line for line in lines)
    assert any(line.startswith("Kept 1 of their old names") for line in lines)


def test_aon_report_lines_cover_kept_legacy_and_stay_quiet_when_empty(tmp_path):
    aon_dir = tmp_path / "aon-cache"
    _write_aon(aon_dir, "ritual", [{"id": "ritual-1", "name": "Rite", "remaster_id": ["spell-7"]}])
    source = AonSource(aon_dir)
    list(source.iter_entries())
    lines = build_mod.aon_report_lines(source.report)
    assert lines[0].startswith("Kept 1 legacy AON entries whose replacement is not in the index")
    assert "ritual" in lines[1]

    assert build_mod.aon_report_lines(AonSource(tmp_path / "nothing-here").report) == []


def test_foundry_entry_is_reachable_by_the_name_aon_says_it_used_to_have(tmp_path):
    packs = tmp_path / "packs"
    spells = packs / "pf2e" / "spells"
    spells.mkdir(parents=True)
    for doc_id, name in (("a1", "Force Barrage"), ("a2", "Acid Grip"), ("a3", "Acid Arrow")):
        doc = {
            "_id": doc_id,
            "name": name,
            "type": "spell",
            "system": {
                "description": {"value": f"<p>{name} text.</p>"},
                "publication": {"license": "ORC", "title": "Player Core"},
            },
        }
        (spells / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")
    links = tmp_path / "links"
    links.mkdir()
    (links / "spell.json").write_text(
        json.dumps(
            [
                {"name": "Magic Missile", "url": "/Spells.aspx?ID=180", "remaster_id": ["spell-2"]},
                {"name": "Force Barrage", "url": "/Spells.aspx?ID=2"},
                {"name": "Acid Arrow", "url": "/Spells.aspx?ID=3", "remaster_id": ["spell-4"]},
                {"name": "Acid Grip", "url": "/Spells.aspx?ID=4"},
            ]
        ),
        encoding="utf-8",
    )
    cfg = Config(data_dir=tmp_path / "data")
    source = FoundrySource(packs, build_mod.build_link_index(links))
    build_index(cfg, [source])

    retriever = Fts5Retriever(cfg.db_path)
    try:
        detail = retriever.get("magic missile", category="spell")
        assert detail is not None
        assert (detail.name, detail.former_names) == ("Force Barrage", ["Magic Missile"])
        # Foundry still has the legacy Acid Arrow, so the name stays its own.
        assert retriever.get("Acid Arrow", category=None).name == "Acid Arrow"
        assert retriever.get("Acid Grip", category=None).former_names == []
    finally:
        retriever.close()

    lines = build_mod.foundry_report_lines(source)
    assert lines[0] == "Attached 1 former names to Foundry entries:"
    assert any("old name is still an entry" in line for line in lines)
    assert build_mod.foundry_report_lines(FoundrySource(packs)) == []


def _class_pack(packs, classes):
    folder = packs / "pf2e" / "classes"
    folder.mkdir(parents=True)
    for doc_id, name in classes:
        doc = {
            "_id": doc_id,
            "name": name,
            "type": "class",
            "system": {
                "description": {"value": f"<p>{name} class text.</p>"},
                "publication": {"license": "ORC", "title": "Player Core 2"},
            },
        }
        (folder / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")


def _legacy_feature_build(tmp_path, classes, link_docs):
    """Build an index holding one kept legacy Champion feature. Returns (cfg, report)."""
    packs = tmp_path / "packs"
    _class_pack(packs, classes)
    links = tmp_path / "links"
    links.mkdir()
    (links / "class.json").write_text(json.dumps(link_docs), encoding="utf-8")
    aon_dir = tmp_path / "aon-cache"
    _write_aon(
        aon_dir,
        "class-feature",
        [
            {
                "id": "class-feature-1",
                "name": "Divine Ally",
                "class": "Champion",
                "url": "/Classes.aspx?ID=4&Feature=1",
                "remaster_id": ["class-56"],
            }
        ],
    )
    link_index = build_mod.build_link_index(links)
    cfg = Config(data_dir=tmp_path / "data")
    report = build_mod.PointerReport()
    build_index(
        cfg, [FoundrySource(packs, link_index), AonSource(aon_dir, link_index)], pointers=report
    )
    return cfg, report


_CHAMPION_LINK = {"id": "class-56", "name": "Champion", "url": "/Classes.aspx?ID=56"}


def test_kept_legacy_feature_points_at_the_remastered_class_after_a_build(tmp_path):
    cfg, report = _legacy_feature_build(tmp_path, [("c1", "Champion")], [_CHAMPION_LINK])
    retriever = Fts5Retriever(cfg.db_path)
    try:
        detail = retriever.get("Divine Ally", category=None)
        # Still the legacy entry itself, not the class under an old name.
        assert (detail.name, detail.category, detail.license) == (
            "Divine Ally",
            "class-feature",
            "OGL",
        )
        assert "Text of Divine Ally" in detail.text
        assert detail.remastered_in.model_dump() == {
            "name": "Champion",
            "category": "class",
            "source_url": "https://2e.aonprd.com/Classes.aspx?ID=56",
        }
        (hit,) = retriever.search("divine ally", "class-feature", 5)
        assert hit.remastered_in == detail.remastered_in
        champion = retriever.get("Champion", category="class")
        assert champion.remastered_in is None and champion.former_names == []
    finally:
        retriever.close()
    assert report.attached == {"Champion": 1}
    assert not report.dropped
    lines = build_mod.pointer_report_lines(report)
    assert lines[0].startswith("Pointed 1 kept legacy AON entries at the remastered entry")
    assert "Champion" in lines[1]


def test_pointer_is_dropped_when_its_target_is_not_in_the_index(tmp_path):
    cfg, report = _legacy_feature_build(tmp_path, [("c1", "Cleric")], [_CHAMPION_LINK])
    retriever = Fts5Retriever(cfg.db_path)
    try:
        assert retriever.get("Divine Ally", category=None).remastered_in is None
    finally:
        retriever.close()
    assert not report.attached
    assert sum(report.dropped.values()) == 1
    assert any("1" in line for line in build_mod.pointer_report_lines(report))


def test_pointer_is_dropped_when_its_target_name_is_not_unique_in_the_index(tmp_path):
    cfg, report = _legacy_feature_build(
        tmp_path, [("c1", "Champion"), ("c2", "Champion")], [_CHAMPION_LINK]
    )
    retriever = Fts5Retriever(cfg.db_path)
    try:
        assert retriever.get("Divine Ally", category=None).remastered_in is None
    finally:
        retriever.close()
    assert not report.attached
    assert sum(report.dropped.values()) == 1


def test_build_without_a_pointer_report_still_resolves_pointers(tmp_path):
    packs = tmp_path / "packs"
    _class_pack(packs, [("c1", "Champion")])
    pointer = RemasteredIn(name="champion", category="class")

    class OneLegacyEntry(Source):
        def iter_entries(self):
            yield Entry(
                id="class-feature:divine-ally",
                name="Divine Ally",
                category="class-feature",
                traits=(),
                level=3,
                source_book="Core Rulebook",
                text="Legacy text.",
                raw_json="{}",
                remastered_in=pointer,
            )

    cfg = Config(data_dir=tmp_path / "data")
    # Listed before its target: the order of the sources must not matter.
    build_index(cfg, [OneLegacyEntry(), FoundrySource(packs)])
    retriever = Fts5Retriever(cfg.db_path)
    try:
        resolved = retriever.get("Divine Ally", category=None).remastered_in
        # The name is the indexed entry's, so it is one a lookup will find; the
        # link is the one that entry is served with.
        assert resolved.name == "Champion"
        assert resolved.source_url == retriever.get("Champion", category="class").source_url
    finally:
        retriever.close()


def test_pointer_report_lines_stay_quiet_when_there_is_nothing_to_say():
    assert build_mod.pointer_report_lines(build_mod.PointerReport()) == []


def _foundry_checkout(cfg: Config, *, with_lang: bool) -> None:
    """A minimal clone: one glossary action whose description is a translation key."""
    pack = cfg.foundry_packs_root / "pf2e" / "bestiary-ability-glossary-srd"
    pack.mkdir(parents=True)
    doc = {
        "_id": "9qV49KjZujZnSp6w",
        "name": "All-Around Vision",
        "type": "action",
        "system": {
            "description": {
                "value": "<p>@Localize[PF2E.NPC.Abilities.Glossary.AllAroundVision]</p>"
            }
        },
    }
    (pack / "all-around-vision.json").write_text(json.dumps(doc), encoding="utf-8")
    if not with_lang:
        return
    manifest = {"languages": [{"lang": "en", "path": "lang/en.json"}]}
    (cfg.foundry_dir / "system.pf2e.json").write_text(json.dumps(manifest), encoding="utf-8")
    lang = cfg.foundry_dir / "static" / "lang"
    lang.mkdir(parents=True)
    glossary = {"AllAroundVision": "<p>This monster can't be flanked.</p>"}
    table = {"PF2E": {"NPC": {"Abilities": {"Glossary": glossary}}}}
    (lang / "en.json").write_text(json.dumps(table), encoding="utf-8")


def _run_ingest_offline(cfg: Config, monkeypatch) -> None:
    for fetch in ("_ensure_foundry_repo", "_ensure_aon_cache", "_ensure_aon_link_cache"):
        monkeypatch.setattr(build_mod, fetch, lambda *args, **kwargs: None)
    build_mod.run_ingest(cfg)


def _indexed_text(cfg: Config, name: str) -> str:
    conn = db.connect(cfg.db_path)
    try:
        return db.get_by_name(conn, name, category="action")["text"]
    finally:
        conn.close()


def test_ingest_fills_translation_references_from_the_clone(tmp_path, monkeypatch, capsys):
    cfg = Config(data_dir=tmp_path)
    _foundry_checkout(cfg, with_lang=True)
    _run_ingest_offline(cfg, monkeypatch)
    assert _indexed_text(cfg, "All-Around Vision") == "This monster can't be flanked."
    out = capsys.readouterr().out
    assert "No Foundry translation files" not in out
    assert "translation reference" not in out


def test_ingest_of_a_clone_without_translation_files_falls_back_and_says_so(
    tmp_path, monkeypatch, capsys
):
    cfg = Config(data_dir=tmp_path)
    _foundry_checkout(cfg, with_lang=False)
    _run_ingest_offline(cfg, monkeypatch)
    assert _indexed_text(cfg, "All-Around Vision") == "All Around Vision"
    out = capsys.readouterr().out
    assert "No Foundry translation files" in out
    assert "1 translation reference" in out


def test_missing_translations_report_counts_all_and_lists_a_sample(tmp_path):
    source = FoundrySource(tmp_path)
    source.missing_translations.update({f"PF2E.Key{n:02}": 2 for n in range(12)})
    lines = build_mod.foundry_report_lines(source)
    assert lines[0].startswith("Found no text for 24 translation references")
    assert lines[1:] == [f"  PF2E.Key{n:02}" for n in range(10)] + ["  ... and 2 more"]


def test_unresolved_documents_report_counts_all_and_lists_a_sample(tmp_path):
    source = FoundrySource(tmp_path)
    source.unresolved_documents.update(
        {f"Compendium.pf2e.x.Item.Doc{n:02} (no pack named x)": 2 for n in range(12)}
    )
    lines = build_mod.foundry_report_lines(source)
    assert lines[0].startswith("Could not resolve 24 references to other Foundry documents")
    assert lines[1] == "  Compendium.pf2e.x.Item.Doc00 (no pack named x)"
    assert lines[-1] == "  ... and 2 more"
    assert len(lines) == 12


def test_ingest_fills_embeds_from_the_clone(tmp_path, monkeypatch, capsys):
    cfg = Config(data_dir=tmp_path)
    _foundry_checkout(cfg, with_lang=True)
    # The manifest's name for the pack is not its directory, as in the real clone.
    manifest_path = cfg.foundry_dir / "system.pf2e.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["packs"] = [{"name": "actionspf2e", "path": "packs/actions"}]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    packs = cfg.foundry_packs_root / "pf2e"
    (packs / "actions").mkdir(parents=True)
    target = {
        "_id": "ZL5o9c4jV5fRwTGR",
        "name": "Break Free",
        "type": "action",
        "system": {"description": {"value": "<p>You attempt to Escape.</p>"}},
    }
    (packs / "actions" / "break-free.json").write_text(json.dumps(target), encoding="utf-8")
    for name, uuid in (
        ("Bands", "Compendium.pf2e.actionspf2e.Item.ZL5o9c4jV5fRwTGR"),
        ("Broken", "Compendium.pf2e.actionspf2e.Item.gonegonegonegone"),
    ):
        holder = {
            "_id": f"id{name}",
            "name": name,
            "type": "action",
            "system": {"description": {"value": f"<p>@Embed[{uuid} inline]</p>"}},
        }
        (packs / "actions" / f"{name.lower()}.json").write_text(
            json.dumps(holder), encoding="utf-8"
        )
    _run_ingest_offline(cfg, monkeypatch)
    assert _indexed_text(cfg, "Bands") == "You attempt to Escape."
    assert _indexed_text(cfg, "Broken") == "gonegonegonegone"
    out = capsys.readouterr().out
    assert "Could not resolve 1 reference to other Foundry documents" in out
    assert (
        "  Compendium.pf2e.actionspf2e.Item.gonegonegonegone (no such document in pack actionspf2e)"
    ) in out


# --- a build that cannot finish says why in one message (#39) ---


def _no_git(argv, **kwargs):
    raise FileNotFoundError(2, "No such file or directory", "git")


def _git_fails(argv, **kwargs):
    raise subprocess.CalledProcessError(128, argv)


def test_missing_git_is_reported_as_missing_git(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod.subprocess, "run", _no_git)
    with pytest.raises(build_mod.IngestError, match="[Ii]nstall git"):
        build_mod.run_ingest(Config(data_dir=tmp_path))


def test_a_failed_clone_points_at_the_network(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod.subprocess, "run", _git_fails)
    with pytest.raises(build_mod.IngestError, match="git clone.*128.*network"):
        build_mod.run_ingest(Config(data_dir=tmp_path))


def test_a_failed_pull_names_the_checkout(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    (cfg.foundry_dir / ".git").mkdir(parents=True)
    monkeypatch.setattr(build_mod.subprocess, "run", _git_fails)
    with pytest.raises(build_mod.IngestError, match="git pull") as stopped:
        build_mod.run_ingest(cfg)
    assert str(cfg.foundry_dir) in str(stopped.value)


def _git_works(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 0, stdout="git version 2.44.0")


def _ingest_with_aon_answering(tmp_path, monkeypatch, urlopen):
    """Run a build whose git step works and whose AON requests go to `urlopen`."""
    monkeypatch.setattr(build_mod.subprocess, "run", _git_works)
    monkeypatch.setattr(build_mod.urllib.request, "urlopen", urlopen)
    build_mod.run_ingest(Config(data_dir=tmp_path))


def _raising(error):
    def urlopen(req, timeout):
        raise error

    return urlopen


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("getaddrinfo failed"),
        TimeoutError("timed out"),
        http.client.IncompleteRead(b"half"),
        ConnectionResetError(104, "Connection reset by peer"),
    ],
)
def test_an_unreachable_aon_points_at_the_network(tmp_path, monkeypatch, error):
    with pytest.raises(build_mod.IngestError, match="network"):
        _ingest_with_aon_answering(tmp_path, monkeypatch, _raising(error))


def test_an_http_error_from_aon_gives_the_status(tmp_path, monkeypatch):
    error = urllib.error.HTTPError("https://aon.example", 503, "Service Unavailable", {}, None)
    with pytest.raises(build_mod.IngestError, match="503"):
        _ingest_with_aon_answering(tmp_path, monkeypatch, _raising(error))


@pytest.mark.parametrize("body", [b"<html>maintenance</html>", b'{"error": "nope"}'])
def test_an_answer_from_aon_that_is_not_search_results_is_reported(tmp_path, monkeypatch, body):
    with pytest.raises(build_mod.IngestError, match="unexpected answer"):
        _ingest_with_aon_answering(tmp_path, monkeypatch, lambda req, timeout: io.BytesIO(body))
    # Nothing is cached from it, so the next run asks again.
    assert not list(Config(data_dir=tmp_path).aon_dir.glob("*.json"))


def _ingest_with_everything_fetched(tmp_path, monkeypatch):
    for step in ("_ensure_foundry_repo", "_ensure_aon_cache", "_ensure_aon_link_cache"):
        monkeypatch.setattr(build_mod, step, lambda cfg, refresh=False: None)
    build_mod.run_ingest(Config(data_dir=tmp_path))


def test_an_index_held_open_says_what_to_close(tmp_path, monkeypatch):
    # What Windows does when Claude Desktop or the bot has the database open.
    def held_open(cfg, sources, pointers=None):
        raise PermissionError(13, "The process cannot access the file", str(cfg.db_path))

    monkeypatch.setattr(build_mod, "build_index", held_open)
    with pytest.raises(build_mod.IngestError, match="Claude Desktop") as stopped:
        _ingest_with_everything_fetched(tmp_path, monkeypatch)
    assert "the bot" in str(stopped.value)


@pytest.mark.parametrize(
    "error", [OSError(28, "No space left on device"), sqlite3.OperationalError("disk I/O error")]
)
def test_a_build_that_cannot_write_gives_the_reason(tmp_path, monkeypatch, error):
    def fails(cfg, sources, pointers=None):
        raise error

    monkeypatch.setattr(build_mod, "build_index", fails)
    with pytest.raises(build_mod.IngestError, match=str(error.args[-1])):
        _ingest_with_everything_fetched(tmp_path, monkeypatch)


def test_the_ingest_script_stops_with_one_line(tmp_path, monkeypatch):
    def fails(cfg, refresh=False):
        raise build_mod.IngestError("git was not found")

    monkeypatch.setattr(build_mod, "run_ingest", fails)
    monkeypatch.setattr(build_mod.sys, "argv", ["pf-helper-ingest"])
    with pytest.raises(SystemExit) as stopped:
        build_mod.main()
    assert "git was not found" in str(stopped.value.code)


def test_main_with_a_broken_config_stops_with_one_message(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text("data_dir = D:\\pf\n", encoding="utf-8")  # the quotes were forgotten
    monkeypatch.setenv("PF_HELPER_CONFIG", str(path))
    ran = []
    monkeypatch.setattr(build_mod, "run_ingest", lambda cfg, refresh=False: ran.append(cfg))

    with pytest.raises(SystemExit) as stopped:
        build_mod.main()

    assert str(path) in str(stopped.value.code) and "line 1" in str(stopped.value.code)
    assert ran == []  # not built in the default place instead
