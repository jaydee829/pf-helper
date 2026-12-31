import asyncio
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

from pf_helper.answer.base import Answer
from pf_helper.answer.cache import AnswerCache, _content_tokens, _jaccard, _stem, normalize_question


def test_normalize_collides_phrasings():
    a = normalize_question("How does flanking work?")
    b = normalize_question("  how does Flanking work ?? ")
    c = normalize_question("how does flanking work")
    assert a == b == c == "how does flanking work"


def _cache(tmp_path):
    index = tmp_path / "pf2e.db"
    index.write_text("v1")  # stand-in index file for versioning
    return AnswerCache(tmp_path / "ask_cache.db", index, ttl_days=30, max_rows=3), index


def test_put_then_get_hit(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("How does flanking work?", Answer("Flank text", [("Flanking", "https://x")], "agent"))
    hit = cache.get("how does flanking work")  # different phrasing, same norm
    assert hit is not None
    assert hit.text == "Flank text"
    assert hit.sources == [("Flanking", "https://x")]
    assert hit.engine == "cache"


def test_signed_levels_do_not_share_answers(tmp_path):
    cache, _ = _cache(tmp_path)
    positive = "1 level creature XP for a level 1 party?"
    negative = "-" + positive
    try:
        cache.put(negative, Answer("20 XP", [("Budget", "u")]))
        assert cache.get(positive, fuzzy=False) is None
        assert cache.get(positive) is None
        cache.put(positive, Answer("40 XP", [("Budget", "u")]))
        assert cache.get(positive, fuzzy=False).text == "40 XP"
        assert cache.get(negative, fuzzy=False).text == "20 XP"
        quoted = "  (−1 LEVEL creature XP for a level 1 party?)"
        assert cache.get(quoted, fuzzy=False).text == "20 XP"
    finally:
        cache.close()


def test_fuzzy_checks_numbers_before_scoring(tmp_path):
    cache, _ = _cache(tmp_path)
    try:
        cache.put("XP for a level -1 creature and a level 1 party?", Answer("20", [("XP", "u")]))
        assert cache.get("level 1 creature XP for a level -1 party") is None
        assert cache.get("level -1 creature XP for a level 1 party").text == "20"
    finally:
        cache.close()


def test_miss_returns_none(tmp_path):
    cache, _ = _cache(tmp_path)
    assert cache.get("never asked") is None


def test_index_version_busts(tmp_path):
    cache, index = _cache(tmp_path)
    cache.put("q", Answer("ans", [("n", "u")]))
    index.write_text("v2-changed-bigger")  # mtime + size change -> new version
    assert cache.get("q") is None


def test_ttl_expiry(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("q", Answer("ans", [("n", "u")]))
    cache._conn.execute("UPDATE answers SET created_at = ?", (time.time() - 31 * 86400,))
    cache._conn.commit()
    assert cache.get("q") is None


def test_size_cap_evicts_oldest(tmp_path):
    cache, _ = _cache(tmp_path)  # max_rows=3
    for i in range(5):
        cache.put(f"q{i}", Answer(f"a{i}", [("n", "u")]))
        time.sleep(0.01)
    rows = cache._conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0]
    assert rows == 3
    assert cache.get("q0") is None  # oldest evicted
    assert cache.get("q4") is not None  # newest kept


def test_stem_is_crude_but_consistent():
    assert _stem("flanking") == "flank"
    assert _stem("flanked") == "flank"  # -ed branch
    assert _stem("flank") == "flank"
    assert _stem("creatures") == "creature"  # -s branch
    assert _stem("is") == "is"  # short tokens untouched


def test_content_tokens_drop_stopwords_and_framing():
    assert _content_tokens("How does flanking work?") == {"flank"}
    assert _content_tokens("When am I flanking again?") == {"flank"}
    assert _content_tokens("What is flanking?") == {"flank"}
    assert _content_tokens("What are the rules for flanking?") == {"flank"}


def test_content_tokens_keep_salient_nouns():
    assert _content_tokens("can tiny creatures flank") == {"tiny", "creature", "flank"}


def test_jaccard():
    assert _jaccard({"flank"}, {"flank"}) == 1.0
    assert _jaccard({"flank", "tiny", "creature"}, {"flank"}) == 1 / 3
    assert _jaccard(set(), set()) == 0.0


def test_put_populates_tokens(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("How does flanking work?", Answer("t", [("n", "u")], "agent"))
    row = cache._conn.execute("SELECT tokens FROM answers").fetchone()
    assert row["tokens"] == "flank"


def test_upgrade_drops_ambiguous_keys_only_once(tmp_path):
    cache, index = _cache(tmp_path)
    db = cache.path
    try:
        # The old cache stored "-1 creature" under "1 creature".
        cache.put("1 creature", Answer("ambiguous", [("XP", "u")]))
        cache.put("flanking", Answer("kept", [("Flanking", "u")]))
        cache._conn.execute("PRAGMA user_version = 0")
        cache._conn.commit()
    finally:
        cache.close()

    cache = AnswerCache(db, index)
    try:
        assert cache.get("1 creature") is None
        assert cache.get("flanking").text == "kept"
        cache.put("1 creature", Answer("new", [("XP", "u")]))
    finally:
        cache.close()

    cache = AnswerCache(db, index)
    try:
        assert cache.get("1 creature").text == "new"
    finally:
        cache.close()


def test_migration_recreates_tokenless_table(tmp_path):
    db = tmp_path / "ask_cache.db"
    index = tmp_path / "pf2e.db"
    index.write_text("v1")
    # simulate an old cache DB without the tokens column
    old = sqlite3.connect(db)
    old.execute(
        "CREATE TABLE answers (norm TEXT PRIMARY KEY, text TEXT NOT NULL, "
        "sources_json TEXT NOT NULL, index_version TEXT NOT NULL, created_at REAL NOT NULL)"
    )
    old.execute("INSERT INTO answers VALUES ('old', 't', '[]', 'v', 0)")
    old.commit()
    old.close()
    cache = AnswerCache(db, index)  # should not raise
    cols = {r[1] for r in cache._conn.execute("PRAGMA table_info(answers)").fetchall()}
    assert "tokens" in cols
    assert cache._conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0] == 0  # recreated


def test_fuzzy_hits_paraphrases(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("How does flanking work?", Answer("Flank text", [("Flanking", "u")], "agent"))
    for q in ["When am I flanking again?", "What is flanking?", "What are the rules for flanking?"]:
        hit = cache.get(q)
        assert hit is not None, q
        assert hit.text == "Flank text"
        assert hit.engine == "cache"
        assert hit.match_score is not None and hit.match_score >= 0.5
        assert hit.matched_question == "how does flanking work"


def test_fuzzy_misses_distinct_question(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("What is flanking?", Answer("Flank text", [("Flanking", "u")], "agent"))
    assert cache.get("can tiny creatures flank?") is None  # jaccard 1/3 < 0.5


def test_fuzzy_disabled_per_call(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("How does flanking work?", Answer("Flank text", [("Flanking", "u")], "agent"))
    assert cache.get("what is flanking?", fuzzy=False) is None  # exact-only
    assert cache.get("how does flanking work", fuzzy=False) is not None  # exact still hits


def test_similarity_zero_disables_fuzzy(tmp_path):
    index = tmp_path / "pf2e.db"
    index.write_text("v1")
    cache = AnswerCache(tmp_path / "ask_cache.db", index, similarity=0.0)
    cache.put("How does flanking work?", Answer("t", [("n", "u")], "agent"))
    assert cache.get("what is flanking?") is None


def test_fuzzy_skips_stale_rows(tmp_path):
    cache, index = _cache(tmp_path)
    cache.put("How does flanking work?", Answer("t", [("n", "u")], "agent"))
    index.write_text("v2-bigger-changed")  # bust index_version
    assert cache.get("what is flanking?") is None


def test_fuzzy_skips_empty_token_question(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("How does flanking work?", Answer("t", [("n", "u")], "agent"))
    assert cache.get("what is it?") is None  # all stopwords -> no tokens -> no match


def test_fuzzy_tie_break_prefers_newest(tmp_path):
    cache, _ = _cache(tmp_path)
    # two rows with identical tokens (-> identical Jaccard score) for the query
    cache.put("What is flanking?", Answer("older", [("n", "u")], "agent"))
    time.sleep(0.01)
    cache.put("How does flanking work?", Answer("newer", [("n", "u")], "agent"))
    hit = cache.get("flanking rules")  # tokens {flank}; ties against both rows
    assert hit is not None
    assert hit.text == "newer"  # most recent equal-scoring row wins


async def test_cache_works_from_a_worker_thread(tmp_path):
    # The bot builds the cache on the event-loop thread and calls it via asyncio.to_thread.
    cache, _ = _cache(tmp_path)
    try:
        ans = Answer("Flank text", [("Flanking", "https://x")], "agent")
        await asyncio.to_thread(cache.put, "How does flanking work?", ans)
        hit = await asyncio.to_thread(cache.get, "how does flanking work")
    finally:
        cache.close()
    assert hit is not None and hit.text == "Flank text"


def test_cache_survives_concurrent_threads(tmp_path):
    index = tmp_path / "pf2e.db"
    index.write_text("v1")
    cache = AnswerCache(tmp_path / "ask_cache.db", index, max_rows=20)

    def hammer(worker: int) -> None:
        for i in range(25):
            q = f"question {worker} number {i} about flanking"
            cache.put(q, Answer(f"a{worker}-{i}", [("n", "u")], "agent"))
            assert cache.get(q, fuzzy=True) is not None

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for future in [pool.submit(hammer, w) for w in range(8)]:
                future.result()  # re-raises anything a worker hit
        rows = cache._conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0]
    finally:
        cache.close()
    assert rows == 20  # the size cap held under contention


def test_close_releases_the_file(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("q", Answer("ans", [("n", "u")]))
    cache.close()
    (tmp_path / "ask_cache.db").unlink()  # Windows refuses while a connection is open
    cache.close()  # closing twice is harmless


def _norms(cache: AnswerCache) -> set[str]:
    return {r["norm"] for r in cache._conn.execute("SELECT norm FROM answers")}


def test_put_sweeps_expired_rows(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("how does grapple work", Answer("old", [("n", "u")], "agent"))
    cache._conn.execute("UPDATE answers SET created_at = ?", (time.time() - 31 * 86400,))
    cache._conn.commit()
    cache.put("how does flanking work", Answer("new", [("n", "u")], "agent"))
    # never asked again, so the exact-match delete in get() would never reach it
    assert _norms(cache) == {"how does flanking work"}


def test_put_sweeps_rows_from_an_old_index(tmp_path):
    cache, index = _cache(tmp_path)
    cache.put("how does grapple work", Answer("old", [("n", "u")], "agent"))
    cache.put("what is cover", Answer("old", [("n", "u")], "agent"))
    index.write_text("v2-changed-bigger")  # a re-ingest
    cache.put("how does flanking work", Answer("new", [("n", "u")], "agent"))
    assert _norms(cache) == {"how does flanking work"}


def test_opening_sweeps_dead_rows(tmp_path):
    # A bot restarted after a re-ingest may go a long time before its next put().
    cache, index = _cache(tmp_path)
    cache.put("how does grapple work", Answer("old", [("n", "u")], "agent"))
    cache.close()
    index.write_text("v2-changed-bigger")
    reopened = AnswerCache(tmp_path / "ask_cache.db", index)
    try:
        assert _norms(reopened) == set()
    finally:
        reopened.close()


def test_sweep_keeps_rows_while_the_index_is_unreadable(tmp_path):
    # The index file is replaced during a re-ingest. A stat that fails in that window says
    # nothing about the rows, so it must not empty the cache.
    cache, index = _cache(tmp_path)
    cache.put("how does grapple work", Answer("kept", [("n", "u")], "agent"))
    cache.close()
    content = index.read_bytes()
    stat = index.stat()
    index.unlink()
    reopened = AnswerCache(tmp_path / "ask_cache.db", index)  # sweeps on open
    try:
        assert _norms(reopened) == {"how does grapple work"}
        index.write_bytes(content)
        os.utime(index, (stat.st_atime, stat.st_mtime))
        assert reopened.get("how does grapple work") is not None
    finally:
        reopened.close()


def test_hit_reports_the_engine_that_wrote_the_answer(tmp_path):
    cache, _ = _cache(tmp_path)
    cache.put("How does flanking work?", Answer("Flank text", [("Flanking", "u")], "agent"))
    cache.put("What is cover?", Answer("Cover text", [("Cover", "u")], "rag"))
    exact = cache.get("how does flanking work")
    fuzzy = cache.get("cover rules")
    assert exact is not None and fuzzy is not None
    assert (exact.engine, exact.cached_engine) == ("cache", "agent")
    assert (fuzzy.engine, fuzzy.cached_engine) == ("cache", "rag")


def test_opens_a_cache_written_before_the_engine_column(tmp_path):
    db = tmp_path / "ask_cache.db"
    index = tmp_path / "pf2e.db"
    index.write_text("v1")
    st = index.stat()
    version = f"{int(st.st_mtime)}-{st.st_size}"
    # The table exactly as the previous release created it.
    old = sqlite3.connect(db)
    old.execute(
        "CREATE TABLE IF NOT EXISTS answers ("
        "norm TEXT PRIMARY KEY, text TEXT NOT NULL, sources_json TEXT NOT NULL, "
        "index_version TEXT NOT NULL, created_at REAL NOT NULL, "
        "tokens TEXT NOT NULL DEFAULT '')"
    )
    old.execute(
        "INSERT INTO answers VALUES (?, ?, ?, ?, ?, ?)",
        (
            "how does flanking work",
            "Flank text",
            '[["Flanking", "u"]]',
            version,
            time.time(),
            "flank",
        ),
    )
    old.commit()
    old.close()

    cache = AnswerCache(db, index)
    try:
        hit = cache.get("How does flanking work?")
        assert hit is not None and hit.text == "Flank text"  # the old answers survive
        assert hit.engine == "cache" and hit.cached_engine == ""  # written before it was recorded
        cache.put("What is cover?", Answer("Cover text", [("Cover", "u")], "rag"))
        new = cache.get("what is cover")
        assert new is not None and new.cached_engine == "rag"
    finally:
        cache.close()
    # a second open of the now-migrated file must not try to add the column again
    AnswerCache(db, index).close()
