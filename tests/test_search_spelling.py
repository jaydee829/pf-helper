"""A misspelt word in a search: the entry meant is found, and the result says so."""

import difflib
from collections.abc import Iterator
from pathlib import Path

import pytest

from pf_helper.models import Filters
from pf_helper.retrieval.fts5 import Fts5Retriever
from pf_helper.retrieval.spelling import Speller
from pf_helper.store import db
from tests.test_search_questions import _e, _index
from tests.test_search_ranking import _LONG, _old_index

_ENTRIES = (
    _e("spell:fireball", "Fireball", f"A burst of flame. {_LONG}", level=3),
    _e("equipment:fireball-rune", "Fireball Rune", "A rune that casts fireball.", level=5),
    _e("action:grapple", "Grapple", f"You seize a creature. {_LONG}"),
    _e("condition:grabbed", "Grabbed", "You were seized by a grapple; you are held hasted."),
    _e("condition:frightened", "Frightened", f"You are gripped by fear. {_LONG}"),
    _e("feat:sudden-charge", "Sudden Charge", f"Stride twice, then Strike. {_LONG}"),
    _e("feat:charge-1", "Leaping Charge", "Charge! A charge, charge, charge, and a charge."),
    _e("feat:charge-2", "Charge of the Herd", "Charge! Charge, charge and charge once more."),
    _e("feat:battle-medicine", "Battle Medicine", f"You patch up an ally in a fight. {_LONG}"),
    _e("skill:medicine", "Medicine", "Medicine, medicine; the medicine skill is medicine."),
    _e("spell:haste", "Haste", f"Magic empowers the target to act faster. {_LONG}"),
    _e("condition:dying", "Dying", f"You are bleeding out. {_LONG}"),
    _e(
        "action:reactive-strike",
        "Reactive Strike",
        f"You lash out at a foe that leaves an opening. {_LONG}",
        former_names=("Attack of Opportunity",),
    ),
    _e("feat:attack", "Attack", "An attack of sorts: attack, attack and attack."),
)


@pytest.fixture(scope="module")
def index_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _index(tmp_path_factory.mktemp("spelling") / "pf2e.db", _ENTRIES)


@pytest.fixture
def retriever(index_path: Path) -> Iterator[Fts5Retriever]:
    r = Fts5Retriever(index_path)
    yield r
    r.close()


@pytest.mark.parametrize(
    ("query", "name", "searched"),
    [
        ("firebal", "Fireball", "fireball"),  # a letter dropped
        ("fireballl", "Fireball", "fireball"),  # a letter doubled
        ("grappel", "Grapple", "grapple"),  # two letters swapped
        ("frightend", "Frightened", "frightened"),
        ("fraghtened", "Frightened", "frightened"),  # a wrong vowel
        ("FireBal!", "Fireball", "fireball!"),
    ],
)
def test_misspelt_word_finds_the_entry_meant_and_says_what_was_searched(
    retriever, query, name, searched
):
    found = retriever.search_page(query, None, 5)
    assert found.result[0].name == name
    assert found.corrected_query == searched
    assert found.total >= 1


def test_misspelt_word_of_a_longer_name_puts_that_entry_first(retriever):
    # Uncorrected, these are searches for "charge" and for "medicine" alone, and
    # the entries that repeat the word outrank the one meant.
    found = retriever.search_page("suddden charge", None, 5)
    assert (found.result[0].name, found.corrected_query) == ("Sudden Charge", "sudden charge")
    found = retriever.search_page("batle medicine", None, 5)
    assert (found.result[0].name, found.corrected_query) == ("Battle Medicine", "battle medicine")


def test_misspelt_word_inside_a_question_is_corrected_where_it_stands(retriever):
    found = retriever.search_page("How does grappel work?", None, 5)
    assert found.result[0].name == "Grapple"
    assert found.corrected_query == "How does grapple work?"
    found = retriever.search_page("what happens when I am dyign", None, 5)
    assert found.result[0].name == "Dying"


def test_misspelt_word_of_a_former_name_is_corrected(retriever):
    found = retriever.search_page("attack of oportunity", None, 5)
    assert found.result[0].name == "Reactive Strike"
    assert found.corrected_query == "attack of opportunity"


def test_correctly_spelt_search_is_left_alone(retriever):
    for query in ("fireball", "sudden charge", "how does grapple work", "seized"):
        assert retriever.search_page(query, None, 5).corrected_query is None
    assert [h.name for h in retriever.search("fireball", None, 5)] == ["Fireball", "Fireball Rune"]


def test_word_some_entry_holds_is_not_corrected_towards_a_name(retriever):
    # "hasted" is one letter from the name "Haste", but an entry's text has it:
    # the search for it finds something, so it is not second-guessed.
    found = retriever.search_page("hasted", None, 5)
    assert [h.name for h in found.result] == ["Grabbed"]
    assert found.corrected_query is None


@pytest.mark.parametrize("query", ["xyzzy", "kubernetes", "abc", "fir", "2d6x"])
def test_word_close_to_no_name_is_not_corrected(retriever, query):
    found = retriever.search_page(query, None, 5)
    assert (found.result, found.total, found.corrected_query) == ([], 0, None)


def test_correction_that_finds_nothing_is_not_reported(retriever):
    # No condition is called anything like "firebal": the correction would find
    # nothing either, so the result is the plain miss it was.
    found = retriever.search_page("firebal", "condition", 5)
    assert (found.result, found.corrected_query) == ([], None)
    found = retriever.search_page("firebal", None, 5, filters=Filters(min_level=9))
    assert (found.result, found.corrected_query) == ([], None)


def test_correction_keeps_category_and_filters(retriever):
    found = retriever.search_page("firebal", None, 5, filters=Filters(min_level=4))
    assert [h.name for h in found.result] == ["Fireball Rune"]
    assert found.corrected_query == "fireball"
    assert [h.name for h in retriever.search_page("firebal", "spell", 5).result] == ["Fireball"]


def test_every_page_of_a_corrected_search_is_of_the_same_search(retriever):
    first = retriever.search_page("firebal", None, 1)
    second = retriever.search_page("firebal", None, 1, offset=1)
    assert [h.name for p in (first, second) for h in p.result] == ["Fireball", "Fireball Rune"]
    assert (first.total, second.total) == (2, 2)
    assert first.corrected_query == second.corrected_query == "fireball"


def test_search_without_paging_is_corrected_too(retriever):
    # /lookup's "did you mean" and the answer engines' tool read this one.
    assert [h.name for h in retriever.search("firebal", None, 5)] == ["Fireball", "Fireball Rune"]


def _name_reads(statements: list[str]) -> int:
    reads = ("SELECT name FROM entries", "SELECT former_names FROM entries")
    return sum(s.startswith(reads) for s in statements)


def test_names_are_read_from_the_index_once_not_for_every_misspelt_search(retriever):
    # Reading 30,000 names takes a noticeable part of a second on a small host.
    statements: list[str] = []
    retriever._conn.set_trace_callback(statements.append)
    try:
        assert retriever.search("firebal", None, 5)[0].name == "Fireball"
        assert _name_reads(statements) == 2
        assert retriever.search("grappel", None, 5)[0].name == "Grapple"
        assert retriever.search_page("frightend", None, 5).corrected_query == "frightened"
        assert _name_reads(statements) == 2
    finally:
        retriever._conn.set_trace_callback(None)


def test_correctly_spelt_search_never_reads_the_names(retriever):
    statements: list[str] = []
    retriever._conn.set_trace_callback(statements.append)
    try:
        retriever.search("how does grapple work", None, 5)
        retriever.search_page("sudden charge", None, 5)
    finally:
        retriever._conn.set_trace_callback(None)
    assert statements and _name_reads(statements) == 0


def test_index_built_by_an_earlier_release_is_corrected_too(tmp_path):
    r = Fts5Retriever(_old_index(tmp_path / "old.db"))
    try:
        found = r.search_page("frightend", None, 5)
        assert found.result[0].name == "Frightened"
        assert found.corrected_query == "frightened"
    finally:
        r.close()


def test_speller_picks_the_closest_word():
    speller = Speller({"fireball": 4, "firewall": 1, "grapple": 9, "haste": 2, "fear": 30})
    assert speller.closest("firebal") == "fireball"
    assert speller.closest("grappel") == "grapple"
    assert speller.closest("hsate") == "haste"
    assert speller.closest("gandalf") is None
    # Too short to tell what was meant: "feer" is as near "feed" and "fee" as "fear".
    assert speller.closest("fer") is None


def test_speller_prefers_the_word_more_entries_have_when_two_are_as_close():
    words = {"shield": 40, "shiela": 1, "sheila": 1}
    assert Speller(words).closest("shielx") == "shield"
    assert Speller(dict(reversed(words.items()))).closest("shielx") == "shield"


def test_speller_ignores_words_too_short_or_numeric_to_correct_towards():
    assert Speller({"arc": 5, "2024": 3}).closest("arcc") is None
    assert Speller({}).closest("firebal") is None


def test_speller_finds_what_comparing_against_every_word_would():
    # The speller only compares words that share two adjacent letters. That must
    # not lose a word that is close enough: every one-slip misspelling of every
    # word is checked against `difflib` run over the whole vocabulary.
    vocabulary = ["haste", "heat", "goblin", "shield", "sword", "grapple", "dying", "arcane"]
    speller = Speller(dict.fromkeys(vocabulary, 1))
    slips: set[str] = set()
    for word in vocabulary:
        for i in range(len(word)):
            slips.add(word[:i] + word[i + 1 :])
            slips.add(word[:i] + word[i] + word[i:])
            slips.add(word[:i] + "x" + word[i + 1 :])
            slips.add(word[:i] + word[i + 1 : i + 2] + word[i] + word[i + 2 :])
    slips = {slip for slip in slips if len(slip) >= 4} - set(vocabulary)
    corrected = 0
    for slip in sorted(slips):
        ratios = {w: difflib.SequenceMatcher(None, w, slip).ratio() for w in vocabulary}
        best = max(ratios.values())
        found = speller.closest(slip)
        if best < 0.8:
            assert found is None, slip
        else:
            assert found is not None and ratios[found] == best, slip
            corrected += 1
    assert corrected > len(slips) * 3 // 4


def test_absent_words_are_those_no_entry_holds_anywhere(index_path):
    conn = db.open_index(index_path)
    try:
        # "seize" is only in a text, "charge" in names; "how" is not looked at.
        assert db.absent_words(conn, "How does Grappel seize a charge?") == ["grappel"]
        assert db.absent_words(conn, "firebal firebal FIREBAL xyzzy") == ["firebal", "xyzzy"]
        assert db.absent_words(conn, "?! --") == []
    finally:
        conn.close()


def test_name_words_count_the_entries_that_have_each_word(index_path):
    conn = db.open_index(index_path)
    try:
        words = db.name_words(conn)
    finally:
        conn.close()
    assert (words["fireball"], words["charge"], words["grapple"]) == (2, 3, 1)
    # "opportunity" is from a former name; "attack" is in a name and in a former name.
    assert (words["opportunity"], words["attack"]) == (1, 2)
    assert "seize" not in words


def test_respell_replaces_the_word_and_nothing_else():
    assert db.respell("Can I Grappel? (grappel!)", {"grappel": "grapple"}) == (
        "Can I grapple? (grapple!)"
    )
    assert db.respell("fírebal", {"firebal": "fireball"}) == "fireball"
    assert db.respell("fireball", {"firebal": "fireball"}) == "fireball"
