"""Best-effort JSONL log of /ask queries, for offline cache tuning.

Never raises into the request path: a logging failure is swallowed (warned).

The log holds users' questions, so it is not kept forever: when the file reaches a
size limit it becomes `<name>.1`, replacing the previous `<name>.1`, and a new file
is started. At most two files exist, so the log takes about twice the limit on disk.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

_log = logging.getLogger(__name__)

# A record is a few hundred bytes, so one file holds on the order of 15,000 questions.
DEFAULT_MAX_BYTES = 5 * 1024 * 1024

# ask() logs from worker threads. Windows refuses to rename a file another thread has
# open, and a rename between another thread's size check and its append would let the
# file pass the limit, so the check, the rename and the append run as one step.
_lock = threading.Lock()


def _rotate_if_full(p: Path, max_bytes: int) -> None:
    """Move a log that has reached `max_bytes` aside, replacing the previous backup."""
    try:
        if p.stat().st_size < max_bytes:
            return
        os.replace(p, p.with_name(p.name + ".1"))
    except FileNotFoundError:
        return
    except OSError as exc:
        # Windows refuses while another program (an editor, a tail) has either file
        # open. The caller appends to the full file and the next write tries again.
        _log.warning("query log rotation failed: %s", exc)


def log_query(path: str | Path, record: dict, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
    """Append one JSON record as a line. Failures are logged, never raised.

    Args:
        path: The log file. Its folder is created if missing.
        record: A JSON-serializable record.
        max_bytes: Size at which the file is rotated to `<path>.1` before the write.
            The file can pass it by one record. Zero or less: never rotate.
    """
    try:
        line = json.dumps(record) + "\n"
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            if max_bytes > 0:
                _rotate_if_full(p, max_bytes)
            with p.open("a", encoding="utf-8") as f:
                f.write(line)
    except OSError as exc:
        _log.warning("query log write failed: %s", exc)
    except (TypeError, ValueError) as exc:  # non-serializable record
        _log.warning("query log serialize failed: %s", exc)
