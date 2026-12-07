"""Search ranking: the entry the query names comes before entries that mention it.

The index is built through the real ingest path so the tests cover what a
search sees after `pf-helper ingest`: Foundry packs, AON documents, and former
names attached from the AON link cache.
"""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

import pf_helper.ingest.build as build_mod
from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import AonSource, FoundrySource
from pf_helper.retrieval.fts5 import Fts5Retriever
from pf_helper.store import db

# Long enough that bm25's length normalisation, left alone, puts the entry
# below short entries that repeat the word; that is what the live index does.
_LONG = " ".join(f"filler{i} rules prose about something else entirely." for i in range(60))

# (pack folder, Foundry type, name, description)
_FOUNDRY_DOCS: tuple[tuple[str, str, str, str], ...] = (
    ("conditions", "condition", "Frightened", f"You're gripped by fear. {_LONG}"),
    ("spells", "spell", "Fear Gem Spell", "The target becomes frightened. Frightened, frightened."),
    ("feats", "feat", "Shatter Defenses", "A frightened foe. While frightened it is frightened."),
    ("feats", "feat", "Mask of Fear", "Frightened creatures stay frightened; frightened again."),
    ("spells", "spell", "Force Barrage", f"You fire a shard of solidified magic. {_LONG}"),
    ("equipment", "equipment", "Brooch of Shielding", "Absorbs magic missile and magic missile."),
    ("equipment", "equipment", "Missile Bracers", "A magic item. Magic deflects a missile, magic."),
    ("feats", "feat", "Sudden Charge", f"Stride twice, then Strike. {_LONG}"),
    ("feats", "feat", "Sudden Leap", "Leap and Strike."),
    (
        "feats",
        "feat",
        "Viking Vindicator",
        "You gain Sudden Charge. A sudden charge, sudden charge.",
    ),
    ("feats", "feat", "Charge of the Sudden Storm", "Storm prose."),
    ("spells", "spell", "Fireball", f"A roaring blast of fire. {_LONG}"),
    ("hazards", "hazard", "Fireball Rune", "A rune that casts fireball. Fireball, fireball."),
    ("equipment", "equipment", "Wand of Smoldering Fireballs", "Casts fireball; fireball."),
    ("spells", "spell", "Fear", f"You plant dread in the target. {_LONG}"),
    ("actions", "action", "Grapple", f"You attempt to grab a creature. {_LONG}"),
    ("feats", "feat", "Assassin's Mark", f"You designate a single creature. {_LONG}"),
    (
        "feats",
        "feat",
        "Mark Lore",
        "Like the assassin's mark, an assassin's mark, assassin's mark.",
    ),
    ("actions", "action", "Flank", "Flanking makes a creature off-guard to melee attacks."),
    ("actions", "action", "Reach Lesson", "Weapons with reach let you attack from farther away."),
)

_AON_TRAITS: tuple[dict, ...] = (
    {"id": "trait-598", "name": "Fear", "markdown": "Fear effects evoke the emotion of fear."},
    {
        "id": "trait-619",
        "name": "Grapple",
        "markdown": "Usable to Grapple with the Athletics skill.",
    },
    # A renamed trait whose old name is the current name of a live spell.
    {"id": "trait-10", "name": "Fireball", "remaster_id": ["trait-600"]},
    {"id": "trait-600", "name": "Blastshape", "legacy_id": ["trait-10"]},
)

_LINKS: tuple[dict, ...] = (
    {"name": "Magic Missile", "url": "/Spells.aspx?ID=180", "remaster_id": ["spell-2"]},
    {"name": "Force Barrage", "url": "/Spells.aspx?ID=2"},
)


def _build(tmp_path: Path) -> Path:
    packs = tmp_path / "packs"
    for i, (folder, doc_type, name, text) in enumerate(_FOUNDRY_DOCS):
        pack = packs / "pf2e" / folder
        pack.mkdir(parents=True, exist_ok=True)
        doc = {
            "_id": f"doc{i:02}",
            "name": name,
            "type": doc_type,
            "system": {
                "description": {"value": f"<p>{text}</p>"},
                "publication": {"license": "ORC", "title": "Player Core"},
            },
        }
        (pack / f"doc{i:02}.json").write_text(json.dumps(doc), encoding="utf-8")
    links = tmp_path / "links"
    links.mkdir()
    (links / "spell.json").write_text(json.dumps(list(_LINKS)), encoding="utf-8")
    aon = tmp_path / "aon"
    aon.mkdir()
    traits = [{"category": "trait", "markdown": f"Text of {d['name']}.", **d} for d in _AON_TRAITS]
    (aon / "trait.json").write_text(json.dumps(traits), encoding="utf-8")
    cfg = Config(data_dir=tmp_path / "data")
    build_index(cfg, [FoundrySource(packs, build_mod.build_link_index(links)), AonSource(aon)])
    return cfg.db_path


@pytest.fixture(scope="module")
def index_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("ranking"))


@pytest.fixture
def retriever(index_path: Path) -> Iterator[Fts5Retriever]:
    r = Fts5Retriever(index_path)
    yield r
    r.close()


def _names(r: Fts5Retriever, query: str, category: str | None = None, limit: int = 10) -> list[str]:
    return [h.name for h in r.search(query, category, limit)]


def test_exact_name_beats_entries_that_only_mention_it(retriever):
    names = _names(retriever, "Frightened")
    assert names[0] == "Frightened"
    assert {"Shatter Defenses", "Mask of Fear", "Fear Gem Spell"} <= set(names[1:])


def test_exact_name_is_first_even_when_the_limit_is_one(retriever):
    # The named entry must be found on its own account, not fished out of
    # however many body matches the limit happens to let through.
    assert _names(retriever, "frightened", limit=1) == ["Frightened"]
    assert _names(retriever, "fireball", limit=1) == ["Fireball"]


def test_exact_former_name_ranks_as_an_exact_name(retriever):
    hits = retriever.search("magic missile", None, 10)
    assert hits[0].name == "Force Barrage"
    assert hits[0].former_names == ["Magic Missile"]
    assert {"Brooch of Shielding", "Missile Bracers"} <= {h.name for h in hits[1:]}


@pytest.mark.parametrize(
    "query",
    ["FRIGHTENED", "frightened", " Frightened ", "frightened!", '"Frightened"', "(frightened)"],
)
def test_name_match_ignores_case_and_punctuation(retriever, query):
    assert _names(retriever, query)[0] == "Frightened"


@pytest.mark.parametrize("query", ["assassin's mark", "assassin’s mark", "ASSASSIN'S  MARK."])
def test_name_match_ignores_apostrophes(retriever, query):
    assert _names(retriever, query)[0] == "Assassin's Mark"


@pytest.mark.parametrize("query", ["magic-missile", "Magic  Missile?", "MAGIC MISSILE"])
def test_former_name_match_ignores_case_and_punctuation(retriever, query):
    assert _names(retriever, query)[0] == "Force Barrage"


def test_multi_word_name_beats_entries_that_repeat_its_words(retriever):
    names = _names(retriever, "sudden charge")
    assert names[0] == "Sudden Charge"
    # Both words in the name, in another order, still counts as a name match
    # and so comes before the feat that only talks about Sudden Charge.
    assert names.index("Charge of the Sudden Storm") < names.index("Viking Vindicator")


def test_query_that_starts_several_names_lists_them_before_body_matches(retriever):
    names = _names(retriever, "sudden")
    assert names[:2] == ["Sudden Leap", "Sudden Charge"] or names[:2] == [
        "Sudden Charge",
        "Sudden Leap",
    ]
    assert names.index("Charge of the Sudden Storm") == 2
    assert names.index("Viking Vindicator") > 2


def test_exact_name_then_names_it_starts_then_names_containing_it(retriever):
    names = _names(retriever, "fireball")
    # "Wand of Smoldering Fireballs" does not hold the word "fireball" in its
    # name (no stemming), so it ranks with the body matches.
    assert names[:3] == ["Fireball", "Blastshape", "Fireball Rune"]


def test_current_name_comes_before_another_entry_s_former_name(retriever):
    hits = retriever.search("fireball", None, 10)
    assert (hits[0].name, hits[0].category) == ("Fireball", "spell")
    assert (hits[1].name, hits[1].former_names) == ("Blastshape", ["Fireball"])


def test_same_name_in_several_categories_follows_the_category_order(retriever):
    # Documented in db.fts_search: ties between exact names follow the order
    # the categories are declared in, which lists what players look up by name
    # (spells, feats, actions) before glossary entries (traits, rules).
    hits = retriever.search("fear", None, 10)
    assert [(h.name, h.category) for h in hits[:2]] == [("Fear", "spell"), ("Fear", "trait")]
    hits = retriever.search("Grapple", None, 10)
    assert [(h.name, h.category) for h in hits[:2]] == [("Grapple", "action"), ("Grapple", "trait")]


def test_ranking_is_stable_between_calls(retriever):
    first = [h.id for h in retriever.search("fear", None, 10)]
    assert all([h.id for h in retriever.search("fear", None, 10)] == first for _ in range(3))


def test_category_filter_applies_to_name_matches(retriever):
    hits = retriever.search("fear", "trait", 10)
    assert hits and hits[0].name == "Fear"
    assert all(h.category == "trait" for h in hits)
    assert _names(retriever, "frightened", category="feat")[:1] != ["Frightened"]


def test_no_hit_is_returned_twice(retriever):
    for query in ("fireball", "sudden charge", "fear", "magic missile", "frightened"):
        ids = [h.id for h in retriever.search(query, None, 50)]
        assert len(ids) == len(set(ids)), query


def test_limit_is_respected_when_name_matches_alone_exceed_it(retriever):
    assert len(retriever.search("sudden", None, 2)) == 2


def test_query_with_no_name_match_still_ranks_by_text(retriever):
    names = _names(retriever, "off-guard melee attacks")
    assert names[0] == "Flank"
    names = _names(retriever, "how do weapons with reach work when flanking")
    assert set(names[:2]) == {"Flank", "Reach Lesson"}


def test_word_in_a_name_outweighs_the_same_word_in_text(retriever):
    # No name holds both words, so this is ranked on text relevance alone;
    # there a word found in the name counts for more than one found in prose.
    names = _names(retriever, "frightened condition rules")
    assert names[0] == "Frightened"


@pytest.mark.parametrize(
    "query", ["", "   ", "?!", '"', "^", "*", "a AND", "NEAR(", "name:x", "{}"]
)
def test_odd_queries_do_not_raise(retriever, query):
    retriever.search(query, None, 5)


def _old_index(path: Path) -> Path:
    """An index as built before `license` and `former_names` existed, FTS table included."""
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE entries (id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,"
        " traits TEXT NOT NULL, level INTEGER, source_book TEXT, text TEXT NOT NULL,"
        " stats_json TEXT NOT NULL DEFAULT '[]', source_url TEXT NOT NULL DEFAULT '',"
        " raw_json TEXT NOT NULL);"
        "CREATE VIRTUAL TABLE entries_fts USING fts5(name, category UNINDEXED, traits, text,"
        " content='entries', content_rowid='rowid');"
    )
    rows = [
        ("condition:frightened", "Frightened", "condition", f"Gripped by fear. {_LONG}"),
        ("feat:shatter", "Shatter Defenses", "feat", "Frightened foe; frightened, frightened."),
        ("feat:mask", "Mask of Fear", "feat", "Frightened creatures stay frightened."),
        ("spell:fear", "Fear", "spell", f"You plant dread. {_LONG}"),
        ("trait:fear", "Fear", "trait", "Fear effects evoke fear."),
    ]
    old.executemany(
        "INSERT INTO entries (id, name, category, traits, text, raw_json)"
        " VALUES (?, ?, ?, '', ?, '{}')",
        rows,
    )
    old.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')")
    old.commit()
    old.close()
    return path


def test_index_built_before_former_names_gets_the_name_ranking(tmp_path):
    r = Fts5Retriever(_old_index(tmp_path / "old.db"))
    try:
        hits = r.search("frightened", None, 10)
        assert [h.name for h in hits][0] == "Frightened"
        assert len(hits) == 3
        assert hits[0].former_names == [] and hits[0].license is None
        assert [(h.name, h.category) for h in r.search("fear", None, 2)] == [
            ("Fear", "spell"),
            ("Fear", "trait"),
        ]
        assert r.search("magic missile", None, 5) == []
    finally:
        r.close()


def test_fts_search_does_not_read_raw_json(index_path):
    # raw_json averages several KB and is never shown in a hit.
    conn = db.open_index(index_path)
    try:
        (row,) = db.fts_search(conn, "frightened", limit=1)
        assert "raw_json" not in row.keys()
        assert {"id", "name", "category", "level", "text", "source_url"} <= set(row.keys())
    finally:
        conn.close()
