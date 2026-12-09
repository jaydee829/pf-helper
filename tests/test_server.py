import logging
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

import pf_helper.server as server
from pf_helper import server as srv
from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import FoundrySource
from pf_helper.models import NO_FILTERS, Category, EntryList, SearchResults
from pf_helper.retrieval.base import Retriever

FIXTURE_PACKS = Path(__file__).parent / "fixtures" / "foundry"


def _setup(tmp_path):
    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    srv.configure(cfg)


def test_search_tool_returns_hits(tmp_path):
    _setup(tmp_path)
    hits = srv.search("status penalty", category="condition", limit=5).result
    assert any(h.name == "Frightened" for h in hits)


def test_search_missing_db_is_a_tool_error_with_hint(tmp_path):
    srv.configure(Config(data_dir=tmp_path))  # no build -> no db file
    with pytest.raises(ToolError, match="pf-helper setup"):
        srv.search("anything", category=None, limit=5)


def test_get_entry_tool_returns_detail(tmp_path):
    _setup(tmp_path)
    detail = srv.get_entry("Frightened", category="condition")
    assert detail is not None
    assert "status penalty" in detail.text


def test_get_entry_unknown_returns_none(tmp_path):
    _setup(tmp_path)
    assert srv.get_entry("Does Not Exist", category=None) is None


def test_get_entry_missing_db_is_a_tool_error_not_a_miss(tmp_path):
    # None means "no such entry"; a missing index must not look the same.
    srv.configure(Config(data_dir=tmp_path))  # no build -> no db file
    with pytest.raises(ToolError, match="pf-helper setup"):
        srv.get_entry("Frightened", category=None)


def test_search_accepts_category_enum(tmp_path):
    # Exercises the str(category) translation through an actual Category member,
    # not just the plain-string shortcut.
    _setup(tmp_path)
    hits = srv.search("status penalty", category=Category.CONDITION, limit=5).result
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
        for call in (
            lambda: srv.search("frightened", category=None, limit=5),
            lambda: srv.get_entry("Frightened", category=None),
        ):
            with pytest.raises(ToolError) as ei:
                call()
            assert "pf-helper ingest" in str(ei.value)
            assert str(cfg.db_path) in str(ei.value)
    assert "pf-helper ingest" in caplog.text


async def test_unusable_index_is_an_anticipated_tool_error_to_the_sdk(tmp_path):
    # Through the SDK's own dispatch, shared by both transports. A plain
    # ToolError keeps its message for the model; an UnexpectedToolError would
    # mean the SDK saw a crash and withheld the text. The wire shape is checked
    # in test_server_http.
    srv.configure(Config(data_dir=tmp_path))
    for name, arguments in (("search", {"query": "x"}), ("get_entry", {"name": "x"})):
        with pytest.raises(ToolError, match="pf-helper setup") as ei:
            await srv.mcp.call_tool(name, arguments)
        assert not isinstance(ei.value, UnexpectedToolError)


async def test_unknown_entry_is_a_normal_empty_result_not_an_error(tmp_path):
    _setup(tmp_path)
    result = await srv.mcp.call_tool("get_entry", {"name": "Does Not Exist"})
    assert result.is_error is False
    assert result.structured_content == {"result": None}


def test_tools_pick_up_an_index_built_after_startup(tmp_path):
    cfg = Config(data_dir=tmp_path)
    srv.configure(cfg)
    with pytest.raises(ToolError):
        srv.search("status penalty", category=None, limit=5)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    assert srv.search("status penalty", category=None, limit=5).result


class _FakeRetriever(Retriever):
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def search(self, query, category, limit):
        return []

    def search_page(self, query, category, limit, *, offset=0, filters=NO_FILTERS):
        return SearchResults(result=[], total=0)

    def list_entries(self, category, limit, *, offset=0, filters=NO_FILTERS):
        return EntryList(result=[], total=0)

    def get(self, name, category):
        return None

    def get_by_id(self, entry_id):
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


# --- get_entry by id, and name lookups that say when a name is shared (#9) ---


def _setup_namesakes(tmp_path) -> None:
    from pf_helper.models import Entry
    from pf_helper.store import db

    def entry(entry_id: str, category: str, license: str | None) -> Entry:
        return Entry(
            id=entry_id,
            name="Swim",
            category=category,
            traits=(),
            level=None,
            source_book=None,
            text=f"Text of {entry_id}.",
            raw_json="{}",
            license=license,
        )

    cfg = Config(data_dir=tmp_path)
    conn = db.connect(cfg.db_path)
    try:
        db.create_schema(conn)
        db.insert_entries(
            conn,
            [
                entry("feat:swim-old", "feat", "OGL"),
                entry("rules:swim-a", "rules", None),
                entry("rules:swim-b", "rules", "ORC"),
                entry("action:swim", "action", "ORC"),
            ],
        )
    finally:
        conn.close()
    srv.configure(cfg)


def test_get_entry_by_id_fetches_each_hit_search_returned(tmp_path):
    _setup_namesakes(tmp_path)
    hits = srv.search("swim", category=None, limit=10).result
    assert len(hits) == 4
    for hit in hits:
        detail = srv.get_entry(id=hit.id)
        assert detail.id == hit.id and detail.text == f"Text of {hit.id}."
        assert detail.other_matches == []


def test_get_entry_id_wins_over_a_name_and_category_sent_with_it(tmp_path):
    # A model holding a hit tends to send everything the hit has.
    _setup_namesakes(tmp_path)
    detail = srv.get_entry("Swim", category=Category.ACTION, id="rules:swim-a")
    assert detail.id == "rules:swim-a"


def test_get_entry_unknown_id_is_a_miss_not_a_guess_by_name(tmp_path):
    _setup_namesakes(tmp_path)
    assert srv.get_entry("Swim", id="rules:no-such-entry") is None


def test_get_entry_by_name_alone_still_works_and_reports_namesakes(tmp_path):
    _setup_namesakes(tmp_path)
    detail = srv.get_entry("Swim")
    assert detail.id == "action:swim"
    assert [(m.id, m.category) for m in detail.other_matches] == [
        ("rules:swim-b", "rules"),
        ("rules:swim-a", "rules"),
        ("feat:swim-old", "feat"),
    ]
    assert srv.get_entry("Swim", category=Category.FEAT).other_matches == []


def test_get_entry_treats_a_blank_id_as_no_id(tmp_path):
    # Some clients fill every optional argument with an empty string.
    _setup_namesakes(tmp_path)
    assert srv.get_entry("Swim", id="").id == "action:swim"
    assert srv.get_entry("Swim", id="  ").id == "action:swim"


def test_get_entry_with_neither_id_nor_name_is_a_tool_error(tmp_path):
    _setup_namesakes(tmp_path)
    with pytest.raises(ToolError, match="`id`.*`name`"):
        srv.get_entry()
    with pytest.raises(ToolError, match="`id`.*`name`"):
        srv.get_entry(category=Category.FEAT, id=" ")


async def test_get_entry_schema_only_adds_an_optional_id():
    tools = {t.name: t for t in await srv.mcp.list_tools()}
    schema = tools["get_entry"].input_schema
    assert set(schema["properties"]) == {"name", "category", "id"}
    # Nothing is required: a caller sends `id`, or `name` as before.
    assert schema.get("required", []) == []
    assert "`id`" in tools["get_entry"].description
    assert "`other_matches`" in tools["get_entry"].description
    assert "`id`" in tools["search"].description


async def test_get_entry_over_the_sdk_by_name_only_and_by_id(tmp_path):
    _setup_namesakes(tmp_path)
    by_name = await srv.mcp.call_tool("get_entry", {"name": "Swim"})
    picked = by_name.structured_content["result"]
    assert picked["id"] == "action:swim"
    assert [m["id"] for m in picked["other_matches"]] == [
        "rules:swim-b",
        "rules:swim-a",
        "feat:swim-old",
    ]
    assert picked["other_match_count"] == 3
    by_id = await srv.mcp.call_tool("get_entry", {"id": "feat:swim-old"})
    fetched = by_id.structured_content["result"]
    assert fetched["id"] == "feat:swim-old" and fetched["other_matches"] == []
    with pytest.raises(ToolError, match="`id`.*`name`"):
        await srv.mcp.call_tool("get_entry", {})


def test_server_instructions_steer_to_fetching_by_id():
    instructions = srv.mcp.instructions
    assert "`id`" in instructions and "`other_matches`" in instructions
