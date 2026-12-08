"""User-scoped paths + config.toml load/write (layer below env vars).

The file can hold the Discord bot token, so two things matter more than convenience:
a file that cannot be read is never treated as an empty one (a write would then replace
it), and nothing from inside the file is ever put in an error message.
"""

from __future__ import annotations

import contextlib
import datetime
import os
import re
import tempfile
import tomllib
import unicodedata
from pathlib import Path

import platformdirs

_APP = "pf-helper"


class ConfigFileError(Exception):
    """config.toml could not be used. `str()` of it is a message ready to show the user.

    The message names the file and what to do, and never quotes the file's contents.

    Attributes:
        path: The config file the problem is with.
    """

    def __init__(self, path: Path, message: str) -> None:
        super().__init__(message)
        self.path = path


class ConfigParseError(ConfigFileError):
    """The file exists but is not valid TOML (or not UTF-8 text).

    Attributes:
        line: 1-based line of the first syntax error, or None when there is no single line.
        column: 1-based column of that error, or None.
    """

    def __init__(
        self, path: Path, message: str, *, line: int | None = None, column: int | None = None
    ) -> None:
        super().__init__(path, message)
        self.line = line
        self.column = column


class ConfigUnreadableError(ConfigFileError):
    """The file exists but the operating system would not let it be read."""


class ConfigWriteError(ConfigFileError):
    """The new settings could not be saved. Any existing file is as it was."""


def config_path() -> Path:
    override = os.environ.get("PF_HELPER_CONFIG")
    if override:
        return Path(override)
    return Path(platformdirs.user_config_dir(_APP)) / "config.toml"


def data_dir_default(package_file: str | None = None) -> Path:
    pkg = Path(package_file or __file__).resolve()
    repo_root = pkg.parent.parent  # <repo>/pf_helper/userconfig.py -> <repo>
    if (repo_root / "pyproject.toml").exists():
        return repo_root / "data"  # source checkout: preserve dev behavior
    return Path(platformdirs.user_data_dir(_APP))


_UNCHANGED = "The file has not been changed."
_KEEP = (
    "or move it somewhere safe and run `pf-helper setup` again. Keep the old file: it may "
    "hold your Discord bot token."
)
_AT_LINE = re.compile(r"\(at line (\d+), column (\d+)\)")


def _error_position(exc: tomllib.TOMLDecodeError) -> tuple[int | None, int | None]:
    """Where the parser stopped. Only numbers are taken from it, never its wording.

    The parser's own message can quote characters and key names from the file.
    """
    text = str(exc)
    found = _AT_LINE.search(text)
    if found:
        return int(found[1]), int(found[2])
    # An unclosed quote is only noticed at the end, far from the line to fix. Python
    # 3.14 gives that a line number and earlier versions do not; report it one way.
    if "end of document" in text:
        return None, None
    # Python 3.14 added these; they cover a later change to the wording.
    line, column = getattr(exc, "lineno", None), getattr(exc, "colno", None)
    if isinstance(line, int) and isinstance(column, int) and line > 0:
        return line, column
    return None, None


def _load(p: Path, *, saving: bool) -> dict:
    lead = "Nothing was saved: " if saving else ""
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise ConfigUnreadableError(
            p,
            f"{lead}{p} exists but could not be read ({reason}), so pf-helper cannot use its "
            f"settings. {_UNCHANGED} Check that your user account is allowed to read it.",
        ) from exc
    try:
        # utf-8-sig: Windows editors and PowerShell can put a byte-order mark first,
        # which is not a mistake the user can see.
        return tomllib.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        # `from None` here and below: the chained error would put text from the file
        # into a traceback.
        raise ConfigParseError(
            p,
            f"{lead}{p} is not UTF-8 text, so pf-helper cannot read its settings. {_UNCHANGED} "
            f"Save it again as UTF-8 in a text editor, {_KEEP}",
        ) from None
    except tomllib.TOMLDecodeError as exc:
        line, column = _error_position(exc)
        if line:
            where, fix = f"line {line}, column {column}", "fix that line"
        else:
            where, fix = "something is left unclosed, such as a quote or a bracket", "close it"
        raise ConfigParseError(
            p,
            f"{lead}{p} is not valid TOML ({where}), so pf-helper cannot read its settings. "
            f"{_UNCHANGED} Open it in a text editor and {fix}, {_KEEP}",
            line=line,
            column=column,
        ) from None


def load_file_config(path: Path | None = None) -> dict:
    """Read config.toml.

    Args:
        path: The file to read; the user's config file when omitted.

    Returns:
        The settings, or an empty dict when there is no such file.

    Raises:
        ConfigParseError: The file exists but is not valid TOML.
        ConfigUnreadableError: The file exists but could not be read.
    """
    return _load(path or config_path(), saving=False)


def _deep_merge(base: dict, updates: dict) -> dict:
    out = dict(base)
    for k, v in updates.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_SHORT_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}
# Cc: control characters, DEL included, which TOML forbids unescaped (tab aside). Zl/Zp:
# the Unicode line and paragraph separators, which TOML allows but editors show as line
# breaks. Cs: a lone surrogate, which is not text at all.
_NOT_VERBATIM = frozenset({"Cc", "Zl", "Zp", "Cs"})


class _UnstorableError(Exception):
    """A value TOML cannot hold. The message says why without quoting the value."""


def _basic_string(s: str) -> str:
    out: list[str] = []
    for ch in s:
        if ch in _SHORT_ESCAPES:
            out.append(_SHORT_ESCAPES[ch])
            continue
        category = unicodedata.category(ch)
        if category == "Cs":
            # Undecodable pasted bytes arrive as these. They cannot be encoded as UTF-8
            # and TOML has no escape for them.
            raise _UnstorableError("contains a character that cannot be stored as text")
        out.append(f"\\u{ord(ch):04X}" if category in _NOT_VERBATIM else ch)
    return '"' + "".join(out) + '"'


def _toml_string(s: str) -> str:
    if any(unicodedata.category(ch) in _NOT_VERBATIM for ch in s):
        return _basic_string(s)
    if "'" not in s:
        return "'" + s + "'"  # literal string: backslashes (Windows paths) survive verbatim
    if "\\" in s and "'''" not in s and not s.endswith("'"):
        return "'''" + s + "'''"  # a Windows path with an apostrophe in it, still verbatim
    return _basic_string(s)


def _toml_key(key: object) -> str:
    # A file written by hand can have quoted keys ("my key", "a.b"); written back bare
    # they would be a syntax error or a different table.
    k = str(key)
    return k if _BARE_KEY.fullmatch(k) else _basic_string(k)


def _toml_value(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        return _toml_string(v)
    if isinstance(v, datetime.datetime | datetime.date | datetime.time):
        return v.isoformat()
    if isinstance(v, list | tuple):
        return "[" + ", ".join(_toml_value(item) for item in v) + "]"
    if isinstance(v, dict):  # only reached inside an array, where a table must be inline
        pairs = (f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items() if x is not None)
        return "{" + ", ".join(pairs) + "}"
    # Written as str(v) this would come back as a string: silently a different setting.
    raise _UnstorableError(f"is of a type config.toml cannot hold ({type(v).__name__})")


def _dumps(cfg: dict) -> str:
    # TOML has no null; omit None values (a "None" literal would load back as a string).
    lines: list[str] = []

    def emit(table: dict, path: tuple[str, ...]) -> None:
        scalars: list[str] = []
        for k, v in table.items():
            if isinstance(v, dict) or v is None:
                continue
            try:
                scalars.append(f"{_toml_key(k)} = {_toml_value(v)}")
            except _UnstorableError as exc:
                # ascii(): the name may itself be what cannot be printed.
                name = ascii(".".join((*path, str(k))))
                raise _UnstorableError(f"the setting {name} {exc}") from None
        subtables = [(str(k), v) for k, v in table.items() if isinstance(v, dict)]
        # A table with nothing in it still needs its header, or it would vanish.
        if path and (scalars or not subtables):
            lines.append(f"\n[{'.'.join(_toml_key(k) for k in path)}]")
        lines.extend(scalars)
        for k, v in subtables:  # nested tables, e.g. [outer.inner]
            emit(v, (*path, k))

    emit(cfg, ())
    return "\n".join(lines).lstrip("\n") + "\n"


def _replace_atomically(target: Path, data: bytes) -> None:
    """Put `data` at `target` so that a crash leaves the old file or the new, never half."""
    # mkstemp creates the file 0600 on POSIX, so the token is never briefly
    # world-readable; the same directory keeps the rename on one filesystem.
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_file_config(updates: dict, path: Path | None = None) -> Path:
    """Merge `updates` into config.toml and save it. A value of None removes that setting.

    The file is replaced in one step, so an interrupted write cannot leave it half-written.
    A file that exists but cannot be read or parsed is left exactly as it is: merging
    into nothing and saving would drop every setting in it, a stored token included.

    Args:
        updates: Settings to add or change, nested by table.
        path: The file to write; the user's config file when omitted.

    Returns:
        The path written.

    Raises:
        ConfigParseError: The existing file is not valid TOML. Nothing was written.
        ConfigUnreadableError: The existing file could not be read. Nothing was written.
        ConfigWriteError: A value cannot be stored, or the file could not be written.
    """
    p = path or config_path()
    merged = _deep_merge(_load(p, saving=True), updates)
    try:
        data = _dumps(merged).encode("utf-8")
    except _UnstorableError as exc:
        raise ConfigWriteError(p, f"Nothing was saved to {p}: {exc}.") from None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        # Through a symlink (a dotfiles setup), so the link is kept and its target replaced.
        _replace_atomically(Path(os.path.realpath(p)), data)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise ConfigWriteError(
            p,
            f"Could not write {p} ({reason}). Nothing was saved, and any existing file has "
            "not been changed.",
        ) from exc
    return p
