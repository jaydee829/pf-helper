"""Search beyond a bare name: questions, phrases, excerpts, and names several entries share.

Built straight from entries, so nothing here depends on how a source is read.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest

from pf_helper.models import LICENSE_OGL, LICENSE_ORC, Entry, RemasteredIn
from pf_helper.retrieval.fts5 import Fts5Retriever
from pf_helper.store import db
from tests.test_search_ranking import _LONG, _names, _old_index

_CHATTER = "How does it work? What is it, and how do you do it when you can? " * 3
_TAIL = "Deep in the entry, the counteract check uses your spell attack modifier."


def _e(entry_id: str, name: str, text: str, **kw: object) -> Entry:
    fields: dict = dict(
        id=entry_id,
        name=name,
        category=entry_id.split(":")[0],
        traits=(),
        level=None,
        source_book="Player Core",
        text=text,
        raw_json="{}",
        license=LICENSE_ORC,
    )
    fields.update(kw)
    return Entry(**fields)


_ENTRIES: tuple[Entry, ...] = (
    _e("rules:flanking", "Flanking", f"Two allies on opposite sides of a foe. {_LONG}"),
    _e("rules:3d-flanking", "3D Flanking", "Flanking in three dimensions; flanking, flanking."),
    _e("feat:how-it-works", "I Know How It Works", _CHATTER),
    _e("rules:map", "Multiple Attack Penalty", f"Each attack after the first is harder. {_LONG}"),
    _e("feat:jealous", "Jealous Grip", "What is the penalty? The multiple attack penalty is."),
    _e("action:raise-a-shield", "Raise a Shield", f"You position your shield. {_LONG}"),
    _e(
        "feat:raise-symbol", "Raise Symbol", "Raise a symbol, as you raise a shield: raise, shield."
    ),
    _e("action:take-cover", "Take Cover", f"You press yourself against a wall. {_LONG}"),
    _e("rules:cover", "Cover", f"When behind an obstacle you gain a bonus to AC. {_LONG}"),
    _e("condition:prone", "Prone", f"You're lying on the ground. {_LONG}"),
    _e("spell:cover-fire", "Extradimensional Cover", "You take cover; cover, cover, prone cover."),
    _e(
        "action:reactive-strike",
        "Reactive Strike",
        f"You lash out at a foe that leaves an opening. {_LONG}",
        former_names=("Attack of Opportunity",),
    ),
    _e("feat:opportunist", "Opportunist", "An attack, of sorts: opportunity, attack, opportunity."),
    # No name holds these words, so the entries below are ranked on their text.
    _e("spell:ember", "Ember Trail", "Deals persistent fire damage to each creature in the line."),
    _e("feat:fire-fan", "Pyromaniac", "Fire, fire, fire. You love fire, and fire loves you; fire."),
    _e("hazard:acid", "Acid Pit", "The pit deals acid damage, then persistent acid damage."),
    _e("feat:apart", "Vindicator", "Charge the line. Sudden noises do not stop a charge; charge!"),
    _e("feat:together", "Stormer", f"You can use a sudden charge as you leap. {_LONG}"),
    _e("rules:counteracting", "Dispelling", f"{_LONG} {_TAIL}"),
    _e("spell:heal", "Heal", "You channel vital energy to mend the living."),
)


def _index(path: Path, entries: tuple[Entry, ...] | list[Entry]) -> Path:
    conn = db.connect(path)
    try:
        db.create_schema(conn)
        db.insert_entries(conn, entries)
    finally:
        conn.close()
    return path


@pytest.fixture(scope="module")
def index_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _index(tmp_path_factory.mktemp("questions") / "pf2e.db", _ENTRIES)


@pytest.fixture
def retriever(index_path: Path) -> Iterator[Fts5Retriever]:
    r = Fts5Retriever(index_path)
    yield r
    r.close()


def test_question_ranks_the_entry_it_names_above_entries_full_of_its_filler_words(retriever):
    # Left in the query, "how", "does" and "work" outvote the one word that matters.
    names = _names(retriever, "how does flanking work")
    assert names == ["Flanking", "3D Flanking"]


def test_question_finds_a_several_word_name_inside_it(retriever):
    assert _names(retriever, "what is the multiple attack penalty?")[0] == "Multiple Attack Penalty"
    # The name itself holds a word that is dropped from the rest of the question.
    assert _names(retriever, "how do I raise a shield")[0] == "Raise a Shield"


def test_longer_name_in_a_question_comes_before_a_shorter_one(retriever):
    names = _names(retriever, "can you take cover while prone")
    assert names[:2] == ["Take Cover", "Prone"]
    # "Cover" is in the question only as part of "Take Cover": it is found, but
    # for its text, not as something the question names.
    assert names.index("Cover") > 2


def test_lookup_by_name_is_not_followed_by_the_names_of_its_separate_words(retriever):
    names = _names(retriever, "take cover")
    assert names[0] == "Take Cover"
    assert names.index("Extradimensional Cover") < names.index("Cover")


def test_question_finds_an_entry_by_a_former_name_inside_it(retriever):
    hits = retriever.search("how does attack of opportunity work", None, 5)
    assert hits[0].name == "Reactive Strike"


def test_entry_holding_every_word_comes_before_one_that_repeats_a_single_word(retriever):
    names = _names(retriever, "persistent fire damage")
    assert names[0] == "Ember Trail"
    # Entries holding only some of the words are still found, after it.
    assert {"Pyromaniac", "Acid Pit"} <= set(names[1:])


def test_entry_holding_the_words_together_comes_before_one_holding_them_apart(retriever):
    names = _names(retriever, "sudden charge")
    assert names.index("Stormer") < names.index("Vindicator")


def test_words_that_never_meet_in_one_entry_still_find_each_of_them(retriever):
    assert set(_names(retriever, "pit symbol")) == {"Acid Pit", "Raise Symbol"}


def test_query_made_only_of_filler_words_is_still_searched(retriever):
    assert "I Know How It Works" in _names(retriever, "how does it work")
    assert _names(retriever, "what is it")


def test_excerpt_shows_where_the_query_matched_in_a_long_entry(retriever):
    (hit,) = [h for h in retriever.search("counteract check", None, 5) if h.name == "Dispelling"]
    assert "counteract check" in hit.excerpt
    assert hit.excerpt.startswith("...")
    assert len(hit.excerpt) < 500


def test_excerpt_is_the_start_of_the_text_when_only_the_name_matched(retriever):
    (hit,) = retriever.search("heal", None, 5)
    assert hit.excerpt == "You channel vital energy to mend the living."
    # Found by a former name: the text does not hold the words asked for.
    hit = retriever.search("attack of opportunity", None, 1)[0]
    assert hit.excerpt.startswith("You lash out at a foe that leaves an opening.")
    assert hit.excerpt.endswith("...")


def _same_names(tmp_path: Path) -> Path:
    def entry(entry_id: str, name: str, **kw: object) -> Entry:
        return _e(entry_id, name, f"Text of {entry_id}; {name}.", **kw)

    pointer = RemasteredIn(name="Rogue", category="class")
    entries = [
        # Legacy text indexed first, in an earlier category: what a search led with.
        entry("action:sneak-attack", "Sneak Attack", license=LICENSE_OGL),
        entry("class-feature:sneak-attack", "Sneak Attack"),
        entry("feat:sneak-attack-kept", "Sneak Attack", license=LICENSE_OGL, remastered_in=pointer),
        entry("rules:sneak-attack-unknown", "Sneak Attack", license=None),
        entry("rules:sneak-attack", "Sneak Attack"),
        entry("ancestry:swim", "Swim", license=LICENSE_OGL),
        entry("action:swim", "Swim"),
        entry("feat:shadow-sneak-attack", "Shadow Sneak Attack"),
    ]
    return _index(tmp_path / "pf2e.db", entries)


@pytest.mark.parametrize("name", ["sneak attack", "Swim"])
def test_entries_sharing_the_name_searched_for_come_in_the_order_get_entry_picks(tmp_path, name):
    # `get_entry` by name returns the first of these and lists the rest; a
    # search that led with a different one would contradict it.
    conn = db.open_index(_same_names(tmp_path))
    try:
        picked = [row["id"] for row in db.find_by_name(conn, name)]
        found = [row["id"] for row in db.fts_search(conn, name, limit=20)]
        assert len(picked) > 1
        assert found[: len(picked)] == picked
    finally:
        conn.close()


def test_current_remaster_text_leads_a_search_for_a_shared_name(tmp_path):
    r = Fts5Retriever(_same_names(tmp_path))
    try:
        shared = [
            "rules:sneak-attack",
            "rules:sneak-attack-unknown",
            "class-feature:sneak-attack",
            "action:sneak-attack",
            "feat:sneak-attack-kept",
        ]
        found = [h.id for h in r.search("sneak attack", None, 10)]
        assert found == [*shared, "feat:shadow-sneak-attack"]
        # The same holds when the name is only part of what was asked.
        assert [h.id for h in r.search("how does sneak attack work", None, 10)][:5] == shared
    finally:
        r.close()


def test_index_built_before_former_names_answers_questions_with_excerpts(tmp_path):
    r = Fts5Retriever(_old_index(tmp_path / "old.db"))
    try:
        hits = r.search("what does the frightened condition do", None, 5)
        assert hits[0].name == "Frightened"
        assert hits[0].excerpt.startswith("Gripped by fear.")
        mask = next(h for h in hits if h.name == "Mask of Fear")
        assert mask.excerpt == "Frightened creatures stay frightened."
    finally:
        r.close()
