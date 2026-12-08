"""Read many small files faster than one at a time, without changing their order.

The compendium is tens of thousands of files of a few kilobytes. Reading them
is cheap once the operating system has them cached, but the first read of each
after a clone or a pull waits on the disk, and on Windows on a virus scan of
the file as well: measured at about 10 ms a file one at a time, against 1.5 ms
with eight reads in flight.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

# Reads in flight. They wait on the disk, not on Python, so threads overlap.
_WORKERS = 8
# Files read but not yet handed over. Bounds the memory held to this many
# files, however far the reader gets ahead of the caller.
_AHEAD = 64


def _read(path: Path) -> bytes | OSError:
    try:
        return path.read_bytes()
    except OSError as exc:
        return exc


def read_files(paths: Iterable[Path]) -> Iterator[tuple[Path, bytes | OSError]]:
    """Read files in the background, a bounded number ahead of the caller.

    Args:
        paths: The files to read.

    Yields:
        Each path, in the order given, with the file's contents, or with the
        error that reading it raised.
    """
    with ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="read-ahead") as pool:
        pending: deque[tuple[Path, Future[bytes | OSError]]] = deque()
        try:
            for path in paths:
                pending.append((path, pool.submit(_read, path)))
                if len(pending) >= _AHEAD:
                    first, read = pending.popleft()
                    yield first, read.result()
            while pending:
                first, read = pending.popleft()
                yield first, read.result()
        finally:
            # The caller stopped early, or failed: do not read the rest.
            for _, read in pending:
                read.cancel()
