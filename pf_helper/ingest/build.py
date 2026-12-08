"""Build the SQLite + FTS5 index from one or more content sources.

`build_index` is pure (takes an explicit sources list) for testability.
`main` handles cloning/pulling the Foundry repo and wiring config.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from pf_helper.config import Config
from pf_helper.ingest.aon_links import AON_LINK_CATEGORIES, build_link_index
from pf_helper.ingest.foundry_lang import lang_dir, load_translations
from pf_helper.ingest.sources import (
    AON_CATEGORIES,
    AonReport,
    AonSource,
    FoundrySource,
    Source,
    _slug,
)
from pf_helper.models import Entry
from pf_helper.store import db


@dataclass
class PointerReport:
    """What a build did with the pointers kept legacy entries carry.

    Attributes:
        attached: Pointers written to the index, by the name of their target.
        dropped: Pointers left out because the target is not exactly one entry
            in the index, by reason.
    """

    attached: Counter[str] = field(default_factory=Counter)
    dropped: Counter[str] = field(default_factory=Counter)


def _resolve_pointers(entries: list[Entry], report: PointerReport) -> list[Entry]:
    """Keep each `remastered_in` pointer only if it names exactly one indexed entry.

    The source that set the pointer knows what AON links to, not what the build
    ends up holding; a pointer to an entry nobody can look up would mislead.
    """
    targets: dict[tuple[str, str], list[Entry]] = {}
    for entry in entries:
        targets.setdefault((entry.category, _slug(entry.name)), []).append(entry)
    resolved: list[Entry] = []
    for entry in entries:
        pointer = entry.remastered_in
        if pointer is None:
            resolved.append(entry)
            continue
        found = targets.get((pointer.category, _slug(pointer.name)), [])
        if len(found) != 1:
            reason = "target is not in the index" if not found else "target name is not unique"
            report.dropped[reason] += 1
            resolved.append(replace(entry, remastered_in=None))
            continue
        (target,) = found
        # The target's own name and link, so that the pointer matches what a
        # lookup of that entry returns.
        pointer = pointer.model_copy(
            update={"name": target.name, "source_url": target.source_url or pointer.source_url}
        )
        report.attached[target.name] += 1
        resolved.append(replace(entry, remastered_in=pointer))
    return resolved


def build_index(
    cfg: Config, sources: Iterable[Source], pointers: PointerReport | None = None
) -> dict[str, int]:
    """Build a fresh DB, then replace the live index.

    Args:
        cfg: Where the index lives.
        sources: The content sources, read in order.
        pointers: Filled in with what happened to the `remastered_in` pointers
            of kept legacy entries, for the caller to print.

    Returns:
        Entry counts per category.
    """
    target = cfg.db_path
    target.parent.mkdir(parents=True, exist_ok=True)

    # Keep staging on the same filesystem for an atomic replace, and give
    # each build its own directory for the temporary DB and SQLite sidecars.
    with TemporaryDirectory(dir=target.parent, prefix=f".{target.name}.") as staging:
        staged_db = Path(staging) / target.name
        conn = db.connect(staged_db)
        try:
            db.create_schema(conn)
            counts: Counter[str] = Counter()
            batch = []
            for source in sources:
                for entry in source.iter_entries():
                    batch.append(entry)
                    counts[entry.category] += 1
            db.insert_entries(conn, _resolve_pointers(batch, pointers or PointerReport()))
        finally:
            conn.close()

        staged_db.replace(target)

    return dict(counts)


def _ensure_foundry_repo(cfg: Config) -> None:
    # The ingest reads three parts of the clone: packs/, static/lang/ and
    # system.pf2e.json (see foundry_lang). A narrower clone must keep all three.
    if (cfg.foundry_dir / ".git").exists():
        subprocess.run(["git", "-C", str(cfg.foundry_dir), "pull", "--ff-only"], check=True)
    else:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--depth", "1", cfg.foundry_repo_url, str(cfg.foundry_dir)],
            check=True,
        )


def _ensure_aon_cache(cfg: Config, refresh: bool = False) -> None:
    """Fetch each AON category from Elasticsearch into data/aon/<category>.json.

    Skips categories already cached unless refresh=True. One bulk query per
    category (size 10000); all target categories are well under that.
    """
    cfg.aon_dir.mkdir(parents=True, exist_ok=True)
    for category in AON_CATEGORIES:
        path = cfg.aon_dir / f"{category}.json"
        if path.exists() and not refresh:
            continue
        body = json.dumps({"size": 10000, "query": {"match": {"category": category}}}).encode()
        req = urllib.request.Request(
            cfg.aon_es_url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
            data = json.load(resp)
        docs = [hit["_source"] for hit in data["hits"]["hits"]]
        with path.open("w", encoding="utf-8") as f:
            json.dump(docs, f)
        print(f"  fetched {category:18} {len(docs)}")


def _ensure_aon_link_cache(cfg: Config, refresh: bool = False) -> None:
    """Fetch a light id/name/url/remaster_id projection per link-category for the
    Foundry->AON exact-link index, into data/aon_links/<category>.json."""
    cfg.aon_links_dir.mkdir(parents=True, exist_ok=True)
    for category in AON_LINK_CATEGORIES:
        path = cfg.aon_links_dir / f"{category}.json"
        if path.exists() and not refresh:
            continue
        body = json.dumps(
            {
                "size": 10000,
                "query": {"match": {"category": category}},
                "_source": ["id", "name", "url", "remaster_id"],
            }
        ).encode()
        req = urllib.request.Request(
            cfg.aon_es_url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
            data = json.load(resp)
        docs = [hit["_source"] for hit in data["hits"]["hits"]]
        with path.open("w", encoding="utf-8") as f:
            json.dump(docs, f)
        print(f"  link-cached {category:12} {len(docs)}")


def run_ingest(cfg: Config, refresh: bool = False) -> None:
    """Fetch all content sources and build the SQLite index."""
    print(f"Ensuring Foundry repo at {cfg.foundry_dir} ...")
    _ensure_foundry_repo(cfg)
    print(f"Ensuring AON cache at {cfg.aon_dir} (refresh={refresh}) ...")
    _ensure_aon_cache(cfg, refresh=refresh)
    print(f"Ensuring AON link cache at {cfg.aon_links_dir} (refresh={refresh}) ...")
    _ensure_aon_link_cache(cfg, refresh=refresh)
    link_index = build_link_index(cfg.aon_links_dir)
    print("Building index ...")
    translations = load_translations(cfg.foundry_dir)
    if not translations:
        print(
            f"No Foundry translation files found in {lang_dir(cfg.foundry_dir)}; "
            "descriptions that refer to them will carry the reference's name, not its text."
        )
    foundry = FoundrySource(cfg.foundry_packs_root, link_index, translations)
    aon = AonSource(cfg.aon_dir, link_index)
    pointers = PointerReport()
    counts = build_index(cfg, [foundry, aon], pointers=pointers)
    total = sum(counts.values())
    print(f"Indexed {total} entries into {cfg.db_path}")
    for cat in sorted(counts):
        print(f"  {cat:18} {counts[cat]}")
    for line in (
        aon_report_lines(aon.report)
        + pointer_report_lines(pointers, aon.report)
        + foundry_report_lines(foundry)
    ):
        print(line)


# A clone with no translation files misses every key; the build log needs the
# count and a sample, not the whole list.
_MISSING_TRANSLATIONS_SHOWN = 10


def foundry_report_lines(source: FoundrySource) -> list[str]:
    """Describe what the build could not resolve or renamed in Foundry entries.

    Args:
        source: The Foundry source, after it has been read.

    Returns:
        Lines to print after a build: translation references with no text,
        then the former names attached. Empty when there is nothing to say.
    """
    lines: list[str] = []
    missing = source.missing_translations
    if missing:
        uses = sum(missing.values())
        lines.append(
            f"Found no text for {uses} translation reference{'s' if uses != 1 else ''} "
            "in Foundry descriptions (indexed under the reference's name):"
        )
        shown = sorted(missing)[:_MISSING_TRANSLATIONS_SHOWN]
        lines += [f"  {key}" for key in shown]
        if len(missing) > len(shown):
            lines.append(f"  ... and {len(missing) - len(shown)} more")
    if source.former_names:
        lines.append(
            f"Attached {sum(source.former_names.values())} former names to Foundry entries:"
        )
        lines += [f"  {cat:18} {n}" for cat, n in sorted(source.former_names.items())]
    skipped = source.former_names_skipped
    if skipped:
        lines.append(f"Did not attach {sum(skipped.values())} old names AON lists:")
        lines += [f"  {n:5} {reason}" for reason, n in sorted(skipped.items())]
    return lines


def aon_report_lines(report: AonReport) -> list[str]:
    """Describe what the build did with superseded legacy AON entries.

    Args:
        report: The counts `AonSource` gathered while it was read.

    Returns:
        Lines to print after a build; empty when there was nothing superseded.
    """
    lines: list[str] = []
    skipped = report.skipped
    if skipped:
        lines.append(
            f"Left out {sum(skipped.values())} legacy AON entries that a remastered "
            "entry in the index replaces:"
        )
        for cat in sorted(skipped):
            detail = f"{report.duplicates[cat]} same name, {report.renamed[cat]} renamed"
            lines.append(f"  {cat:18} {skipped[cat]} ({detail})")
    if report.former_names:
        lines.append(
            f"Kept {sum(report.former_names.values())} of their old names as former names:"
        )
        lines += [f"  {cat:18} {n}" for cat, n in sorted(report.former_names.items())]
    if report.kept_legacy:
        lines.append(
            f"Kept {sum(report.kept_legacy.values())} legacy AON entries whose replacement "
            "is not in the index (marked OGL):"
        )
        lines += [f"  {cat:18} {n}" for cat, n in sorted(report.kept_legacy.items())]
    return lines


def pointer_report_lines(report: PointerReport, aon: AonReport | None = None) -> list[str]:
    """Describe the pointers from kept legacy entries to their remastered entries.

    Args:
        report: What the build did with the pointers it was given.
        aon: The AON source's counts, for the kept entries it could not point
            anywhere in the first place.

    Returns:
        Lines to print after a build; empty when no kept entry had a target.
    """
    lines: list[str] = []
    if report.attached:
        lines.append(
            f"Pointed {sum(report.attached.values())} kept legacy AON entries at the "
            "remastered entry their rules are now in:"
        )
        lines += [f"  {name:18} {n}" for name, n in sorted(report.attached.items())]
    unresolved = report.dropped + (aon.pointer_unresolved if aon else Counter())
    if unresolved:
        lines.append(f"Gave {sum(unresolved.values())} kept legacy AON entries no pointer:")
        lines += [f"  {n:5} {reason}" for reason, n in sorted(unresolved.items())]
    return lines


def ensure_index(cfg: Config) -> None:
    """Build the index if it doesn't exist yet (used by setup and the bot)."""
    if not cfg.db_path.exists():
        run_ingest(cfg)


def main() -> None:
    refresh = "--refresh" in sys.argv[1:]
    run_ingest(Config.from_env(), refresh=refresh)


if __name__ == "__main__":
    main()
