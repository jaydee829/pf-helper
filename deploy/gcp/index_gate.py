"""Index sanity gate: refuse to ship a rules index that has quietly lost content.

The weekly refresh rebuilds the index from two upstream sites with nobody watching. An
upstream layout change or a partial download can produce an index that builds without
error and is missing whole categories. `deploy-mcp.sh` runs this between building an
image and pushing it, comparing the `index-stats.json` the new image carries with the
one in the image the service is running.

The gate fails when:

- the new index holds fewer entries than the previous one by more than the allowed
  percentage (5 by default; a drop of exactly that much passes);
- a category that had entries before has none now, or any category is listed as empty;
- either stats file cannot be read. Stats that exist but cannot be understood are a
  failure, never "nothing to compare with".

With no previous stats (the first deploy, or a running image from before the stats file
existed) the new index only has to be well formed and non-empty.

Standard library only, so it runs on a CI runner or the owner's machine as it is.

Usage:
    python index_gate.py --new NEW.json [--previous OLD.json] [--max-drop-percent 5]

Exit status: 0 when the gate passes, 1 when it fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

DEFAULT_MAX_DROP_PERCENT = "5"


class StatsError(ValueError):
    """An `index-stats.json` that is not in the shape the Dockerfile writes."""


@dataclass(frozen=True)
class IndexStats:
    """Entry counts for one built index.

    Attributes:
        entries: Total number of entries.
        categories: Number of entries per category name.
    """

    entries: int
    categories: dict[str, int]


@dataclass(frozen=True)
class Verdict:
    """The outcome of comparing a new index with the previous one.

    Attributes:
        problems: One line per reason the gate fails; empty when it passes.
        notes: Changes worth showing that are not failures.
    """

    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Whether the new index may be deployed."""
        return not self.problems


def _count(value: object, what: str) -> int:
    # bool is a subclass of int, and `true` is not a count.
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StatsError(f"{what} is not a non-negative whole number: {value!r}")
    return value


def parse_stats(text: str) -> IndexStats:
    """Read the contents of an `index-stats.json`.

    Args:
        text: The file's contents.

    Returns:
        The counts it holds.

    Raises:
        StatsError: The text is not JSON, is not in the expected shape, describes an
            empty index, or has a total that disagrees with its own categories.
    """
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise StatsError(f"not valid JSON ({exc})") from exc
    if not isinstance(raw, dict):
        raise StatsError("the top level is not an object")
    if "entries" not in raw or "categories" not in raw:
        raise StatsError('expected the keys "entries" and "categories"')
    entries = _count(raw["entries"], '"entries"')
    if not isinstance(raw["categories"], dict):
        raise StatsError('"categories" is not an object')
    categories: dict[str, int] = {}
    for name, value in raw["categories"].items():
        if not isinstance(name, str) or not name.strip():
            raise StatsError(f"a category has no name: {name!r}")
        categories[name] = _count(value, f"the count for category {name!r}")
    if not categories or entries == 0:
        raise StatsError("the index is empty")
    if sum(categories.values()) != entries:
        raise StatsError(
            f'"entries" is {entries} but the categories add up to {sum(categories.values())}'
        )
    return IndexStats(entries=entries, categories=categories)


def compare(
    new: IndexStats,
    previous: IndexStats | None,
    max_drop_percent: Fraction | int | str = DEFAULT_MAX_DROP_PERCENT,
) -> Verdict:
    """Decide whether `new` may replace `previous`.

    Args:
        new: Stats of the index that was just built.
        previous: Stats of the index being served, or None when there is none.
        max_drop_percent: Largest loss of total entries, as a percentage of the
            previous total, that still passes.

    Returns:
        The problems found, which are empty when the gate passes, and notes on
        changes that are allowed.
    """
    limit = Fraction(max_drop_percent)
    verdict = Verdict()

    for name in sorted(name for name, count in new.categories.items() if count == 0):
        if previous is None or not previous.categories.get(name):
            verdict.problems.append(f"category '{name}' is empty in the new index")

    if previous is None:
        verdict.notes.append(
            "no previous index stats: nothing to compare with, so only the new index's "
            "own shape was checked"
        )
        return verdict

    for name in sorted(previous.categories):
        before = previous.categories[name]
        if before > 0 and new.categories.get(name, 0) == 0:
            verdict.problems.append(
                f"category '{name}' had {before} entries and has none in the new index"
            )
    for name in sorted(set(new.categories) - set(previous.categories)):
        verdict.notes.append(f"new category '{name}' with {new.categories[name]} entries")

    lost = previous.entries - new.entries
    # Exact arithmetic: with floats, whether a drop of exactly the limit passes would
    # depend on rounding.
    if lost > 0 and Fraction(lost * 100, previous.entries) > limit:
        verdict.problems.append(
            f"total entries fell from {previous.entries} to {new.entries}, a drop of "
            f"{lost * 100 / previous.entries:.1f}%; the limit is {float(limit):g}%"
        )
    return verdict


def _read(path: Path, which: str) -> IndexStats:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StatsError(f"the {which} index stats could not be read: {exc}") from exc
    try:
        return parse_stats(text)
    except StatsError as exc:
        raise StatsError(f"the {which} index stats are malformed: {exc}") from exc


def _table(new: IndexStats, previous: IndexStats | None) -> list[str]:
    """Per-category counts as aligned text lines, total first."""
    rows: list[tuple[str, int | None, int]] = [
        ("TOTAL", previous.entries if previous else None, new.entries)
    ]
    names = set(new.categories) | set(previous.categories if previous else ())
    for name in sorted(names):
        before = previous.categories.get(name, 0) if previous else None
        rows.append((name, before, new.categories.get(name, 0)))
    width = max(len(name) for name, _, _ in rows)
    lines = [f"  {'category':<{width}}  {'previous':>8}  {'new':>8}  {'change':>7}"]
    for name, before, after in rows:
        if before is None:
            lines.append(f"  {name:<{width}}  {'-':>8}  {after:>8}  {'':>7}")
        else:
            lines.append(f"  {name:<{width}}  {before:>8}  {after:>8}  {after - before:>+7}")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    """Run the gate from the command line.

    Args:
        argv: Arguments without the program name; `sys.argv[1:]` when None.

    Returns:
        0 when the gate passes, 1 when it fails.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--new", required=True, type=Path, help="stats of the index just built")
    parser.add_argument(
        "--previous",
        type=Path,
        help="stats of the index being served; leave out when there is none",
    )
    parser.add_argument(
        "--max-drop-percent",
        default=DEFAULT_MAX_DROP_PERCENT,
        type=Fraction,
        help="largest allowed loss of total entries, in percent (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    try:
        new = _read(args.new, "new")
        previous = _read(args.previous, "previous") if args.previous else None
    except StatsError as exc:
        print("Index sanity gate: FAILED")
        print(f"  - {exc}")
        return 1

    verdict = compare(new, previous, args.max_drop_percent)
    print(f"Index sanity gate: {'PASSED' if verdict.ok else 'FAILED'}")
    for problem in verdict.problems:
        print(f"  - {problem}")
    for note in verdict.notes:
        print(f"  note: {note}")
    print()
    print("\n".join(_table(new, previous)))
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    sys.exit(main())
