import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pf_helper.answer import querylog
from pf_helper.answer.querylog import log_query


def test_log_query_appends_jsonl(tmp_path):
    path = tmp_path / "ask_queries.jsonl"
    log_query(path, {"served_by": "agent", "question": "q1"})
    log_query(path, {"served_by": "cache", "question": "q2"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["served_by"] == "agent"
    assert json.loads(lines[1])["question"] == "q2"


def test_log_query_swallows_errors(tmp_path):
    # a directory where a file is expected -> open() fails; must not raise
    bad = tmp_path / "subdir"
    bad.mkdir()
    log_query(bad, {"served_by": "agent"})  # should not raise


def _records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_log_rotates_at_the_size_limit(tmp_path):
    path = tmp_path / "ask_queries.jsonl"
    for i in range(50):
        log_query(path, {"question": f"question number {i}"}, max_bytes=400)
    backup = tmp_path / "ask_queries.jsonl.1"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "ask_queries.jsonl",
        "ask_queries.jsonl.1",
    ]
    # each file may pass the limit by at most the one record that crossed it
    assert path.stat().st_size < 500 and backup.stat().st_size < 500
    # the newest records are the ones kept, in order, with none dropped between the files
    kept = [r["question"] for r in _records(backup) + _records(path)]
    first = int(kept[0].rsplit(" ", 1)[1])
    assert first > 0
    assert kept == [f"question number {i}" for i in range(first, 50)]


def test_small_log_is_not_rotated(tmp_path):
    path = tmp_path / "ask_queries.jsonl"
    for i in range(5):
        log_query(path, {"question": f"q{i}"})
    assert len(_records(path)) == 5
    assert not (tmp_path / "ask_queries.jsonl.1").exists()


def test_zero_limit_never_rotates(tmp_path):
    path = tmp_path / "ask_queries.jsonl"
    for i in range(5):
        log_query(path, {"question": f"q{i}"}, max_bytes=0)
    assert len(_records(path)) == 5
    assert not (tmp_path / "ask_queries.jsonl.1").exists()


def test_record_is_still_written_when_rotation_fails(tmp_path, monkeypatch, caplog):
    # On Windows a rename fails while anything else (an editor, a tail) holds the file open.
    path = tmp_path / "ask_queries.jsonl"
    log_query(path, {"question": "first"}, max_bytes=1)

    def refuse(src: object, dst: object) -> None:
        raise PermissionError(13, "The process cannot access the file", str(src))

    monkeypatch.setattr(querylog.os, "replace", refuse)
    log_query(path, {"question": "second"}, max_bytes=1)  # should not raise
    assert [r["question"] for r in _records(path)] == ["first", "second"]
    assert "rotation failed" in caplog.text


def test_rotation_with_the_log_held_open_loses_nothing(tmp_path):
    # Not mocked: whatever this platform does with a rename of an open file (Windows refuses,
    # POSIX allows it), every record must end up in one of the two files.
    path = tmp_path / "ask_queries.jsonl"
    log_query(path, {"question": "first"}, max_bytes=1)
    with path.open(encoding="utf-8"):
        log_query(path, {"question": "second"}, max_bytes=1)
    backup = tmp_path / "ask_queries.jsonl.1"
    kept = (_records(backup) if backup.exists() else []) + _records(path)
    assert [r["question"] for r in kept] == ["first", "second"]


def test_concurrent_writers_lose_no_records_across_a_rotation(tmp_path):
    # ask() logs from worker threads; a rotation in one must not race an append in another.
    path = tmp_path / "ask_queries.jsonl"
    # 800 records of ~110 bytes: one rotation, so nothing is aged out of the backup.
    limit = 50_000

    def write(worker: int) -> None:
        for i in range(100):
            log_query(path, {"question": f"{worker}-{i}", "pad": "x" * 80}, max_bytes=limit)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for future in [pool.submit(write, w) for w in range(8)]:
            future.result()
    backup = tmp_path / "ask_queries.jsonl.1"
    assert backup.exists()
    seen = {r["question"] for r in _records(backup) + _records(path)}
    assert seen == {f"{w}-{i}" for w in range(8) for i in range(100)}
