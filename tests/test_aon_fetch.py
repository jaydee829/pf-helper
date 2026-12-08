"""Downloading the AON categories: every document, or an error that says so (#21)."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest

import pf_helper.ingest.build as build_mod
from pf_helper.config import Config
from pf_helper.ingest.aon_links import AON_LINK_CATEGORIES
from pf_helper.ingest.sources import AON_CATEGORIES


class FakeAon:
    """Answers search requests the way AON's Elasticsearch does, from memory.

    Attributes:
        requests: The body of every request received, in order.
    """

    def __init__(self, docs: list[dict[str, Any]], index: str = "aon-1") -> None:
        self.docs = docs
        self.index = index
        self.requests: list[dict[str, Any]] = []

    def total(self, category: str, matching: int) -> int:
        """The total the server claims for a category; honest unless overridden."""
        return matching

    def index_for(self, request_number: int) -> str:
        return self.index

    def __call__(self, req: Any, timeout: float) -> io.BytesIO:
        query = json.loads(req.data)
        self.requests.append(query)
        category = query["query"]["match"]["category"]
        matching = sorted(
            (d for d in self.docs if d["category"] == category), key=lambda d: d["id"]
        )
        # Elasticsearch refuses search_after without a sort, and pages past
        # 10,000 hits only with it.
        assert query["sort"] == [{"id.keyword": "asc"}]
        assert query["size"] <= 10000
        after = query.get("search_after")
        page = [d for d in matching if after is None or d["id"] > after[0]][: query["size"]]
        fields = query.get("_source")
        hits = [
            {
                "_index": self.index_for(len(self.requests)),
                "_id": d["id"],
                "_source": {k: v for k, v in d.items() if fields is None or k in fields},
                "sort": [d["id"]],
            }
            for d in page
        ]
        total = {"value": self.total(category, len(matching)), "relation": "eq"}
        return io.BytesIO(json.dumps({"hits": {"total": total, "hits": hits}}).encode())


def _docs(category: str, count: int) -> list[dict[str, Any]]:
    return [
        {
            "id": f"{category}-{n:05}",
            "name": f"{category} {n}",
            "category": category,
            "url": f"/X.aspx?ID={n}",
            "markdown": "Text.",
        }
        for n in range(count)
    ]


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(data_dir=tmp_path)


def _serve(monkeypatch, fake: FakeAon) -> FakeAon:
    monkeypatch.setattr(build_mod.urllib.request, "urlopen", fake)
    return fake


def test_a_category_larger_than_one_page_is_fetched_whole(cfg, monkeypatch):
    fake = _serve(monkeypatch, FakeAon(_docs("feat", 7) + _docs("spell", 2)))
    docs = build_mod._fetch_aon(cfg, "feat", page_size=3)
    assert [d["id"] for d in docs] == [f"feat-{n:05}" for n in range(7)]
    assert [r.get("search_after") for r in fake.requests] == [
        None,
        ["feat-00002"],
        ["feat-00005"],
    ]
    # Without this Elasticsearch stops counting at 10,000 and a shortfall
    # could not be told from a complete answer.
    assert all(r["track_total_hits"] is True for r in fake.requests)


def test_a_category_past_the_old_10000_cap_is_fetched_whole(cfg, monkeypatch):
    _serve(monkeypatch, FakeAon(_docs("feat", 12_345)))
    docs = build_mod._fetch_aon(cfg, "feat", fields=["id", "name", "url", "remaster_id"])
    assert len(docs) == 12_345
    assert len({d["id"] for d in docs}) == 12_345
    assert set(docs[0]) == {"id", "name", "url"}


def test_a_category_that_fits_one_page_takes_one_request(cfg, monkeypatch):
    fake = _serve(monkeypatch, FakeAon(_docs("skill", 3)))
    assert len(build_mod._fetch_aon(cfg, "skill", page_size=3)) == 3
    assert len(fake.requests) == 1


def test_an_empty_category_is_an_empty_list(cfg, monkeypatch):
    _serve(monkeypatch, FakeAon([]))
    assert build_mod._fetch_aon(cfg, "skill") == []


class ShortAon(FakeAon):
    """Reports more documents than it hands over."""

    def total(self, category: str, matching: int) -> int:
        return matching + 4


def test_fewer_documents_than_the_reported_total_is_an_error(cfg, monkeypatch):
    _serve(monkeypatch, ShortAon(_docs("feat", 6)))
    with pytest.raises(build_mod.IngestError, match=r"6 of the 10 feat") as stopped:
        build_mod._fetch_aon(cfg, "feat", page_size=4)
    assert "run this again" in str(stopped.value)


def test_a_shortfall_is_not_cached(cfg, monkeypatch):
    _serve(monkeypatch, ShortAon(_docs(AON_CATEGORIES[0], 6)))
    with pytest.raises(build_mod.IngestError):
        build_mod._ensure_aon_cache(cfg)
    assert list(cfg.aon_dir.iterdir()) == []


class ReindexedAon(FakeAon):
    """AON swaps in a rebuilt index between the first page and the second."""

    def index_for(self, request_number: int) -> str:
        return "aon-1" if request_number == 1 else "aon-2"


def test_an_index_replaced_between_pages_is_an_error(cfg, monkeypatch):
    _serve(monkeypatch, ReindexedAon(_docs("feat", 6)))
    with pytest.raises(build_mod.IngestError, match="changed while"):
        build_mod._fetch_aon(cfg, "feat", page_size=4)


def test_a_page_without_sort_values_is_an_unexpected_answer(cfg, monkeypatch):
    def urlopen(req, timeout):
        hits = [{"_index": "aon-1", "_source": {"id": "feat-1"}}]
        body = {"hits": {"total": {"value": 5, "relation": "eq"}, "hits": hits}}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(build_mod.urllib.request, "urlopen", urlopen)
    with pytest.raises(build_mod.IngestError, match="unexpected answer"):
        build_mod._fetch_aon(cfg, "feat", page_size=1)


# --- the cache files ---


def _all_docs() -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for category in dict.fromkeys(AON_CATEGORIES + AON_LINK_CATEGORIES):
        docs += _docs(category, 2)
    return docs


def _fetched(fake: FakeAon) -> list[str]:
    return [r["query"]["match"]["category"] for r in fake.requests]


def test_a_cache_write_that_is_interrupted_leaves_no_half_file(cfg, monkeypatch):
    _serve(monkeypatch, FakeAon(_all_docs()))
    real_dump = json.dump

    def dies_halfway(obj, f, **kwargs):
        f.write(json.dumps(obj)[:40])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(build_mod.json, "dump", dies_halfway)
    with pytest.raises(OSError, match="No space left"):
        build_mod._ensure_aon_cache(cfg)
    # No file under the name a reader looks for, and no leftovers.
    assert list(cfg.aon_dir.iterdir()) == []

    monkeypatch.setattr(build_mod.json, "dump", real_dump)
    build_mod._ensure_aon_cache(cfg)
    first = cfg.aon_dir / f"{AON_CATEGORIES[0]}.json"
    assert len(json.loads(first.read_text(encoding="utf-8"))) == 2


def test_an_interrupted_refresh_keeps_the_cache_it_was_replacing(cfg, monkeypatch):
    _serve(monkeypatch, FakeAon(_all_docs()))
    build_mod._ensure_aon_cache(cfg)
    first = cfg.aon_dir / f"{AON_CATEGORIES[0]}.json"
    before = first.read_bytes()

    def dies_halfway(obj, f, **kwargs):
        f.write("[{")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(build_mod.json, "dump", dies_halfway)
    with pytest.raises(OSError):
        build_mod._ensure_aon_cache(cfg, refresh=True)
    assert first.read_bytes() == before


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b'[{"id": "trait-1", "name": "Aberr', "not valid JSON"),
        (b"", "not valid JSON"),
        (b"\xff\xfe\x00[", "not valid JSON"),
        (b'{"error": "nope"}', "not a list"),
    ],
)
def test_a_damaged_cache_file_is_reported_and_fetched_again(
    cfg, monkeypatch, capsys, content, reason
):
    fake = _serve(monkeypatch, FakeAon(_all_docs()))
    build_mod._ensure_aon_cache(cfg)
    build_mod._ensure_aon_link_cache(cfg)
    fake.requests.clear()
    capsys.readouterr()
    (cfg.aon_dir / "trait.json").write_bytes(content)
    (cfg.aon_links_dir / "feat.json").write_bytes(content)

    build_mod._ensure_aon_cache(cfg)
    build_mod._ensure_aon_link_cache(cfg)

    # Only the damaged files, not the sound ones beside them.
    assert _fetched(fake) == ["trait", "feat"]
    assert len(json.loads((cfg.aon_dir / "trait.json").read_text(encoding="utf-8"))) == 2
    assert len(json.loads((cfg.aon_links_dir / "feat.json").read_text(encoding="utf-8"))) == 2
    out = capsys.readouterr().out
    assert out.count(reason) == 2
    assert "trait.json" in out and "feat.json" in out
    assert out.count("downloading it again") == 2


def test_sound_caches_are_not_fetched_again(cfg, monkeypatch, capsys):
    fake = _serve(monkeypatch, FakeAon(_all_docs()))
    build_mod._ensure_aon_cache(cfg)
    build_mod._ensure_aon_link_cache(cfg)
    fake.requests.clear()
    capsys.readouterr()
    build_mod._ensure_aon_cache(cfg)
    build_mod._ensure_aon_link_cache(cfg)
    assert fake.requests == []
    assert capsys.readouterr().out == ""


def test_a_cache_cut_off_at_the_old_cap_is_fetched_again(cfg, monkeypatch, capsys):
    # A version that asked for one page of 10,000 and never checked the total
    # may have left exactly that many documents of a larger category.
    fake = _serve(monkeypatch, FakeAon(_docs("feat", 10_001)))
    cfg.aon_links_dir.mkdir(parents=True)
    for category in AON_LINK_CATEGORIES:
        count = 10_000 if category == "feat" else 1
        (cfg.aon_links_dir / f"{category}.json").write_text(
            json.dumps(_docs(category, count)), encoding="utf-8"
        )
    build_mod._ensure_aon_link_cache(cfg)
    assert set(_fetched(fake)) == {"feat"}
    cached = json.loads((cfg.aon_links_dir / "feat.json").read_text(encoding="utf-8"))
    assert len(cached) == 10_001
    assert "10000" in capsys.readouterr().out


def test_a_failed_category_stops_the_build_and_a_rerun_fetches_only_what_is_missing(
    cfg, monkeypatch
):
    class OneBadCategory(FakeAon):
        def total(self, category: str, matching: int) -> int:
            return matching + (1 if category == AON_CATEGORIES[2] else 0)

    fake = _serve(monkeypatch, OneBadCategory(_all_docs()))
    with pytest.raises(build_mod.IngestError, match=AON_CATEGORIES[2]):
        build_mod._ensure_aon_cache(cfg)
    # The categories before it are kept; nothing after it was asked for.
    assert sorted(p.name for p in cfg.aon_dir.iterdir()) == sorted(
        f"{c}.json" for c in AON_CATEGORIES[:2]
    )

    fake = _serve(monkeypatch, FakeAon(_all_docs()))
    build_mod._ensure_aon_cache(cfg)
    assert _fetched(fake) == list(AON_CATEGORIES[2:])
    assert len(list(cfg.aon_dir.iterdir())) == len(AON_CATEGORIES)
