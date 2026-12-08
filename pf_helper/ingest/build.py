"""Build the SQLite + FTS5 index from one or more content sources.

`build_index` is pure (takes an explicit sources list) for testability.
`main` handles cloning/pulling the Foundry repo and wiring config.
"""

from __future__ import annotations

import http.client
import json
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from pf_helper.config import Config
from pf_helper.ingest.aon_links import AON_LINK_CATEGORIES, build_link_index
from pf_helper.ingest.errors import IngestError
from pf_helper.ingest.foundry_docs import load_documents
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
from pf_helper.userconfig import ConfigFileError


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
    """Clone the Foundry PF2e repository, or bring an existing checkout up to date.

    Raises:
        IngestError: git is not installed, or the clone or pull failed.
    """
    # The ingest reads three parts of the clone: packs/, static/lang/ and
    # system.pf2e.json (see foundry_lang). A narrower clone must keep all three.
    if (cfg.foundry_dir / ".git").exists():
        action = "pull"
        argv = ["git", "-C", str(cfg.foundry_dir), "pull", "--ff-only"]
        advice = (
            f" If the checkout at {cfg.foundry_dir} is damaged, delete that folder and "
            "run this again to clone it afresh."
        )
    else:
        action = "clone"
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        argv = ["git", "clone", "--depth", "1", cfg.foundry_repo_url, str(cfg.foundry_dir)]
        advice = ""
    try:
        subprocess.run(argv, check=True)
    except FileNotFoundError as exc:
        raise IngestError(
            "git was not found. Install git (https://git-scm.com/downloads), open a new "
            "terminal so that it is on PATH, and run this again."
        ) from exc
    except subprocess.CalledProcessError as exc:
        raise IngestError(
            f"`git {action}` of the Foundry PF2e data failed with exit status "
            f"{exc.returncode}; git's own message is above. Check the network connection "
            f"and run this again.{advice}"
        ) from exc


def _fetch_aon(cfg: Config, category: str, fields: list[str] | None = None) -> list[dict]:
    """Fetch every AON Elasticsearch document of one category.

    One bulk query per category (size 10000); all target categories are well
    under that.

    Args:
        cfg: Where the AON search endpoint is.
        category: The AON category to fetch.
        fields: Fetch only these fields of each document, or all of them if None.

    Returns:
        The documents.

    Raises:
        IngestError: AON could not be reached, or answered with something that
            is not a set of search results.
    """
    query: dict = {"size": 10000, "query": {"match": {"category": category}}}
    if fields is not None:
        query["_source"] = fields
    req = urllib.request.Request(
        cfg.aon_es_url,
        data=json.dumps(query).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    again = "run this again; what has already been downloaded is kept"
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
            data = json.load(resp)
        return [hit["_source"] for hit in data["hits"]["hits"]]
    except urllib.error.HTTPError as exc:
        raise IngestError(
            f"Archives of Nethys answered HTTP {exc.code} ({exc.reason}) for the "
            f"{category} entries. It may be down for a while: wait, then {again}."
        ) from exc
    # HTTPException too: a connection that drops mid-answer is not an OSError.
    except (OSError, http.client.HTTPException) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        raise IngestError(
            f"Could not download the {category} entries from Archives of Nethys "
            f"({cfg.aon_es_url}): {str(reason) or type(exc).__name__}. "
            f"Check the network connection, then {again}."
        ) from exc
    except (ValueError, LookupError, TypeError) as exc:
        raise IngestError(
            f"Archives of Nethys gave an unexpected answer for the {category} entries "
            f"(not search results). It may be down for a while: wait, then {again}."
        ) from exc


def _ensure_aon_cache(cfg: Config, refresh: bool = False) -> None:
    """Fetch each AON category from Elasticsearch into data/aon/<category>.json.

    Skips categories already cached unless refresh=True.

    Raises:
        IngestError: See `_fetch_aon`.
    """
    cfg.aon_dir.mkdir(parents=True, exist_ok=True)
    for category in AON_CATEGORIES:
        path = cfg.aon_dir / f"{category}.json"
        if path.exists() and not refresh:
            continue
        docs = _fetch_aon(cfg, category)
        with path.open("w", encoding="utf-8") as f:
            json.dump(docs, f)
        print(f"  fetched {category:18} {len(docs)}")


def _ensure_aon_link_cache(cfg: Config, refresh: bool = False) -> None:
    """Fetch a light id/name/url/remaster_id projection per link-category for the
    Foundry->AON exact-link index, into data/aon_links/<category>.json.

    Raises:
        IngestError: See `_fetch_aon`.
    """
    cfg.aon_links_dir.mkdir(parents=True, exist_ok=True)
    for category in AON_LINK_CATEGORIES:
        path = cfg.aon_links_dir / f"{category}.json"
        if path.exists() and not refresh:
            continue
        docs = _fetch_aon(cfg, category, fields=["id", "name", "url", "remaster_id"])
        with path.open("w", encoding="utf-8") as f:
            json.dump(docs, f)
        print(f"  link-cached {category:12} {len(docs)}")


def run_ingest(cfg: Config, refresh: bool = False) -> None:
    """Fetch all content sources and build the SQLite index.

    Args:
        cfg: Where the sources are cached and where the index goes.
        refresh: Download the AON categories again even if they are cached.

    Raises:
        IngestError: The build could not finish. The message says why and what
            to do; an index that already existed is left as it was.
    """
    try:
        _run_ingest(cfg, refresh)
    except OSError as exc:
        raise IngestError(f"Could not read or write under {cfg.data_dir}: {exc}") from exc
    except sqlite3.Error as exc:
        raise IngestError(f"SQLite could not build the index at {cfg.db_path}: {exc}") from exc


def _run_ingest(cfg: Config, refresh: bool) -> None:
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
    documents = load_documents(cfg.foundry_dir)
    foundry = FoundrySource(cfg.foundry_packs_root, link_index, translations, documents)
    aon = AonSource(cfg.aon_dir, link_index, foundry)
    pointers = PointerReport()
    try:
        counts = build_index(cfg, [foundry, aon], pointers=pointers)
    except PermissionError as exc:
        # Windows refuses to replace a file another process has open, and the MCP
        # server and the bot both keep the index open while they run.
        raise IngestError(
            f"Could not replace the index at {cfg.db_path} ({exc}). If Claude Desktop, "
            "the bot or another pf-helper server is running, it has the index open: "
            "quit Claude Desktop fully (from the tray or menu bar), stop the bot, and "
            "run this again. Otherwise check that you may write to that folder. An "
            "index that was already there is unchanged."
        ) from exc
    total = sum(counts.values())
    print(f"Indexed {total} entries into {cfg.db_path}")
    for cat in sorted(counts):
        print(f"  {cat:18} {counts[cat]}")
    for line in (
        aon_report_lines(aon.report)
        + pointer_report_lines(pointers, aon.report)
        + foundry_report_lines(foundry)
        + selection_report_lines(foundry, aon.report)
    ):
        print(line)


# A clone with no translation files misses every key; the build log needs the
# count and a sample, not the whole list.
_MISSING_TRANSLATIONS_SHOWN = 10
_UNRESOLVED_SHOWN = 10


def foundry_report_lines(source: FoundrySource) -> list[str]:
    """Describe what the build could not resolve or renamed in Foundry entries.

    Args:
        source: The Foundry source, after it has been read.

    Returns:
        Lines to print after a build: translation references with no text,
        references to other documents that could not be resolved, then the
        former names attached. Empty when there is nothing to say.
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
    unresolved = source.unresolved_documents
    if unresolved:
        uses = sum(unresolved.values())
        lines.append(
            f"Could not resolve {uses} reference{'s' if uses != 1 else ''} to other Foundry "
            "documents in descriptions (indexed under the document's name or id):"
        )
        shown = sorted(unresolved)[:_UNRESOLVED_SHOWN]
        lines += [f"  {reference}" for reference in shown]
        if len(unresolved) > len(shown):
            lines.append(f"  ... and {len(unresolved) - len(shown)} more")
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
        Lines to print after a build: the legacy entries left out or kept, then
        the class features left out because Foundry supplies them. Empty when
        there was nothing of either.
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
    shared = sum(report.foundry_duplicates.values())
    if shared:
        lines.append(
            f"Left out {shared} AON class feature{'s' if shared != 1 else ''} that Foundry "
            "supplies for the same class"
        )
    return lines


def selection_report_lines(foundry: FoundrySource, aon: AonReport | None = None) -> list[str]:
    """Describe what the sources indexed from journals and what they left out.

    Args:
        foundry: The Foundry source, after it has been read.
        aon: The AON source's counts, for the cache files it could not use.

    Returns:
        Lines to print after a build, a line per reason and not per document:
        journal pages indexed, documents left out, files that could not be
        parsed, and entries with no description. Empty when there is nothing
        to say.
    """

    def count(n: int, one: str, many: str) -> str:
        return f"{n} {one if n == 1 else many}"

    lines: list[str] = []
    pages = sum(foundry.journal_pages.values())
    if pages:
        lines.append(
            f"Indexed {count(pages, 'Foundry journal page', 'Foundry journal pages')} "
            "as rules entries:"
        )
        lines += [f"  {name:18} {n}" for name, n in sorted(foundry.journal_pages.items())]
    reasons = Counter(foundry.skipped_documents)
    if foundry.skipped_types:
        types = ", ".join(f"{t} {n}" for t, n in foundry.skipped_types.most_common())
        reasons[f"of a type that is not indexed ({types})"] = sum(foundry.skipped_types.values())
    if reasons:
        lines.append(
            f"Left out {sum(reasons.values())} Foundry documents and journal pages that are "
            "not indexed:"
        )
        lines += [f"  {n:5} {reason}" for reason, n in reasons.most_common()]
    unparsed = sum(foundry.skipped_files.values())
    if unparsed:
        which = "which is left out" if unparsed == 1 else "which are left out"
        lines.append(
            f"Could not use {count(unparsed, 'Foundry pack file', 'Foundry pack files')}, {which}:"
        )
        lines += [f"  {n:5} {reason}" for reason, n in foundry.skipped_files.most_common()]
    if aon and aon.skipped_files:
        n = len(aon.skipped_files)
        missing = "its category is" if n == 1 else "their categories are"
        lines.append(
            f"Could not use {count(n, 'AON cache file', 'AON cache files')}; {missing} missing "
            "from the index:"
        )
        lines += [f"  {name:18} {reason}" for name, reason in sorted(aon.skipped_files.items())]
    if aon and aon.malformed:
        n = sum(aon.malformed.values())
        lines.append(f"Ignored {count(n, 'malformed AON document', 'malformed AON documents')}:")
        lines += [f"  {cat:18} {n}" for cat, n in sorted(aon.malformed.items())]
    bare = sum(foundry.no_description.values())
    if bare:
        by_category = ", ".join(f"{cat} {n}" for cat, n in foundry.no_description.most_common())
        lines.append(
            f"Indexed {count(bare, 'Foundry entry that has', 'Foundry entries that have')} "
            f"no description text ({by_category})"
        )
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
    """Build the index if it doesn't exist yet (used by setup and the bot).

    Raises:
        IngestError: The index had to be built and the build could not finish.
    """
    if not cfg.db_path.exists():
        run_ingest(cfg)


def main() -> None:
    """Entry point of the `pf-helper-ingest` script."""
    refresh = "--refresh" in sys.argv[1:]
    try:
        cfg = Config.from_env()
    except ConfigFileError as exc:
        # Not the defaults instead: that would build the index where the user did not ask.
        raise SystemExit(f"pf-helper-ingest: {exc}") from exc
    try:
        run_ingest(cfg, refresh=refresh)
    except IngestError as exc:
        # One line saying what to do, not a traceback, and a non-zero exit.
        raise SystemExit(f"pf-helper-ingest: {exc}") from None


if __name__ == "__main__":
    main()
