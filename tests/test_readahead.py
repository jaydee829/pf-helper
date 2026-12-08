"""Reading the compendium's files ahead of the parser (#25)."""

from __future__ import annotations

import threading
from pathlib import Path

import pf_helper.ingest.readahead as readahead
from pf_helper.ingest.readahead import read_files


def _files(tmp_path: Path, count: int) -> list[Path]:
    paths = [tmp_path / f"{n:04}.json" for n in range(count)]
    for n, path in enumerate(paths):
        path.write_bytes(f"file {n}".encode())
    return paths


def test_files_come_back_in_the_order_asked_for_with_their_contents(tmp_path):
    paths = _files(tmp_path, 300)
    # Out of name order on purpose: the order is the caller's, not the disk's.
    wanted = paths[::-1]
    assert list(read_files(wanted)) == [
        (path, f"file {int(path.stem)}".encode()) for path in wanted
    ]


def test_a_file_that_cannot_be_read_is_handed_over_as_its_error(tmp_path):
    paths = _files(tmp_path, 3)
    paths[1].unlink()
    (first, a), (second, missing), (third, c) = read_files(paths)
    assert (a, c) == (b"file 0", b"file 2")
    assert second == paths[1] and isinstance(missing, FileNotFoundError)


def test_reading_stays_a_bounded_number_of_files_ahead(tmp_path, monkeypatch):
    paths = _files(tmp_path, 400)
    lock = threading.Lock()
    started = 0
    real_read = readahead._read

    def counting(path: Path) -> bytes | OSError:
        nonlocal started
        with lock:
            started += 1
        return real_read(path)

    monkeypatch.setattr(readahead, "_read", counting)
    furthest_ahead = 0
    for handed_over, _ in enumerate(read_files(iter(paths)), start=1):
        with lock:
            furthest_ahead = max(furthest_ahead, started - handed_over)
    assert started == 400
    assert furthest_ahead < readahead._AHEAD


def test_a_caller_that_stops_early_does_not_read_everything(tmp_path, monkeypatch):
    paths = _files(tmp_path, 2000)
    lock = threading.Lock()
    started = 0
    real_read = readahead._read

    def counting(path: Path) -> bytes | OSError:
        nonlocal started
        with lock:
            started += 1
        return real_read(path)

    monkeypatch.setattr(readahead, "_read", counting)
    reading = read_files(paths)
    next(reading)
    reading.close()
    assert started <= readahead._AHEAD


def test_no_files_is_no_results():
    assert list(read_files([])) == []
