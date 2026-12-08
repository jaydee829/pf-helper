"""Build the SQLite + FTS5 index from one or more content sources.

`build_index` is pure (takes an explicit sources list) for testability.
`main` handles cloning/pulling the Foundry repo and wiring config.
"""

from __future__ import annotations

import http.client
import json
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Iterable, Iterator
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
from pf_helper.models import Entry, RemasteredIn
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


class _Pointers:
    """Settles the `remastered_in` pointers of a build without holding its entries.

    A pointer is kept only if it names exactly one indexed entry: the source
    that set it knows what AON links to, not what the build ends up holding,
    and a pointer to an entry nobody can look up would mislead. Whether that is
    so is known only once every source has been read, by which time the entry
    that carries the pointer has long been written. So entries pass through
    `watch` on their way to the index, which remembers an id per name rather
    than the entry, and `settle` says afterwards which pointers to write.
    """

    def __init__(self) -> None:
        # (category, name slug) -> (entries of that name, id of the first)
        self._named: dict[tuple[str, str], tuple[int, str]] = {}
        self._pending: dict[str, RemasteredIn] = {}

    def watch(self, entries: Iterable[Entry]) -> Iterator[Entry]:
        """Pass entries through, each without its pointer, noting what `settle` needs."""
        for entry in entries:
            key = (entry.category, _slug(entry.name))
            count, first = self._named.get(key, (0, entry.id))
            self._named[key] = (count + 1, first)
            if entry.remastered_in is None:
                # A later entry with the same id replaces the earlier one whole.
                self._pending.pop(entry.id, None)
                yield entry
            else:
                self._pending[entry.id] = entry.remastered_in
                yield replace(entry, remastered_in=None)

    def settle(self, conn: sqlite3.Connection, report: PointerReport) -> dict[str, RemasteredIn]:
        """The pointers to keep, by the id of the entry that carries each.

        Args:
            conn: The index being built, with every entry and late update written.
            report: Filled in with what was kept and what was dropped.
        """
        kept: dict[str, RemasteredIn] = {}
        for entry_id, pointer in self._pending.items():
            count, target_id = self._named.get((pointer.category, _slug(pointer.name)), (0, ""))
            target = db.get_by_id(conn, target_id) if count == 1 else None
            if target is None:
                reason = "target name is not unique" if count > 1 else "target is not in the index"
                report.dropped[reason] += 1
                continue
            # The target's own name and link as the index has them, so that the
            # pointer matches what a lookup of that entry returns.
            kept[entry_id] = pointer.model_copy(
                update={
                    "name": target["name"],
                    "source_url": target["source_url"] or pointer.source_url,
                }
            )
            report.attached[target["name"]] += 1
        return kept


def _counted(entries: Iterable[Entry], counts: Counter[str]) -> Iterator[Entry]:
    for entry in entries:
        counts[entry.category] += 1
        yield entry


def build_index(
    cfg: Config, sources: Iterable[Source], pointers: PointerReport | None = None
) -> dict[str, int]:
    """Build a fresh DB, then replace the live index.

    Entries go from each source to the database a chunk at a time, in one
    transaction, so the build's memory does not grow with the corpus; the
    search table is built once, at the end.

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
            tracker = _Pointers()
            for source in sources:
                db.add_entries(conn, tracker.watch(_counted(source.stream_entries(), counts)))
                db.update_entries(conn, source.late_updates())
            db.set_remastered_in(conn, tracker.settle(conn, pointers or PointerReport()))
            db.finish_entries(conn)
        finally:
            conn.close()

        staged_db.replace(target)

    return dict(counts)


# The directories of the Foundry repository the ingest reads: the compendium
# (FoundrySource, and whatever else comes to read documents from packs/) and
# the translation files (foundry_lang). The third thing it reads, the manifest
# system.pf2e.json, is a top-level file, and a sparse checkout in cone mode
# always includes those.
_FOUNDRY_PATHS = ("packs", "static/lang")

# `git clone --sparse` and `git sparse-checkout` arrived in git 2.25.
_NARROW_CLONE_GIT = (2, 25)

_GIT_VERSION = re.compile(r"git version (\d+)\.(\d+)")

_NO_GIT = (
    "git was not found. Install git (https://git-scm.com/downloads), open a new "
    "terminal so that it is on PATH, and run this again."
)


def _git_version() -> tuple[int, int] | None:
    """The installed git's (major, minor), or None if it does not say.

    Raises:
        IngestError: git is not installed.
    """
    try:
        out = subprocess.check_output(["git", "--version"], text=True)
    except FileNotFoundError as exc:
        raise IngestError(_NO_GIT) from exc
    except (OSError, subprocess.CalledProcessError):
        return None
    match = _GIT_VERSION.search(out)
    return (int(match.group(1)), int(match.group(2))) if match else None


def _is_sparse(checkout: Path) -> bool:
    """Whether a checkout is already limited to part of the repository."""
    argv = ["git", "-C", str(checkout), "config", "--get", "core.sparseCheckout"]
    try:
        return subprocess.check_output(argv, text=True).strip() == "true"
    except (OSError, subprocess.CalledProcessError):
        # git exits 1 when the setting is absent, which is the usual "no".
        return False


def _narrowing_commands(checkout: Path) -> list[list[str]]:
    """The git commands that limit a clone to `_FOUNDRY_PATHS`.

    Safe to repeat. On a clone that is already narrow they change nothing, or
    fetch the files of one whose first download was cut off.
    """
    git = ["git", "-C", str(checkout)]
    return [
        # What `clone --filter` records. Set here too so that a full clone made
        # by an earlier version stops downloading files it does not check out.
        [*git, "config", "remote.origin.promisor", "true"],
        [*git, "config", "remote.origin.partialclonefilter", "blob:none"],
        # Before git 2.37 `sparse-checkout set` reads its arguments as
        # directories only when this is on.
        [*git, "config", "core.sparseCheckoutCone", "true"],
        [*git, "sparse-checkout", "set", *_FOUNDRY_PATHS],
    ]


def _ensure_foundry_repo(cfg: Config) -> None:
    """Clone the Foundry PF2e repository, or bring an existing checkout up to date.

    A new clone downloads and checks out only `_FOUNDRY_PATHS` and the
    top-level files, at the latest commit: about half the download and three
    quarters of the disk of a shallow clone of everything (README, "Disk and
    download"). A full clone made by an
    earlier version is narrowed where it stands, which deletes the checked-out
    files nothing reads and downloads nothing. With a git older than 2.25 the
    whole repository is cloned as before.

    Raises:
        IngestError: git is not installed, or a git command failed.
    """
    version = _git_version()
    narrow = version is not None and version >= _NARROW_CLONE_GIT
    checkout = cfg.foundry_dir
    damaged = (
        f" If the checkout at {checkout} is damaged, delete that folder and "
        "run this again to clone it afresh."
    )
    if (checkout / ".git").exists():
        if narrow:
            # Asked before the commands below turn it on.
            was_sparse = _is_sparse(checkout)
            try:
                for argv in _narrowing_commands(checkout):
                    _git(argv, "sparse-checkout", damaged)
            except IngestError:
                if was_sparse:
                    # Its packs/ may never have arrived; a build from it would
                    # hold nothing from Foundry.
                    raise
                print(
                    f"Could not limit the checkout at {checkout} to the parts the "
                    "ingest reads; it is left as a full checkout, which works as before."
                )
        # --no-stat: the summary of changed files needs the old and new contents
        # of every one of them, and git would download those for the files a
        # narrow clone exists to leave out.
        _git(["git", "-C", str(checkout), "pull", "--ff-only", "--no-stat"], "pull", damaged)
        return
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    if not narrow:
        found = "is older than 2.25" if version else "did not report its version"
        print(
            f"The installed git {found}, so the whole repository is cloned "
            "rather than only the parts the ingest reads."
        )
        _git(["git", "clone", "--depth", "1", cfg.foundry_repo_url, str(checkout)], "clone", "")
        return
    _git(
        [
            "git",
            "clone",
            "--depth",
            "1",
            # No file contents with the history, and only the top-level files
            # checked out; the commands that follow fetch the rest of what is read.
            "--filter=blob:none",
            "--sparse",
            cfg.foundry_repo_url,
            str(checkout),
        ],
        "clone",
        "",
    )
    for argv in _narrowing_commands(checkout):
        # A rerun finds the clone and picks up from here.
        _git(argv, "sparse-checkout", "")


def _git(argv: list[str], action: str, advice: str) -> None:
    """Run one git command, turning its failure into a message for the user."""
    try:
        subprocess.run(argv, check=True)
    except FileNotFoundError as exc:
        raise IngestError(_NO_GIT) from exc
    except subprocess.CalledProcessError as exc:
        raise IngestError(
            f"`git {action}` of the Foundry PF2e data failed with exit status "
            f"{exc.returncode}; git's own message is above. Check the network connection "
            f"and run this again.{advice}"
        ) from exc


# Documents per request. Elasticsearch refuses more than 10,000 in one answer,
# so a category is read a page at a time. Half the limit keeps each answer a
# moderate download, and means the largest category (feat, past 9,000) is paged
# on every real fetch rather than for the first time on the day it outgrows a page.
_AON_PAGE_SIZE = 5000

# What a version that asked once for 10,000 documents and never looked at the
# total would have cached of a larger category.
_OLD_FETCH_CAP = 10000

_RUN_AGAIN = "run this again; what has already been downloaded is kept"


def _fetch_aon(
    cfg: Config,
    category: str,
    fields: list[str] | None = None,
    page_size: int = _AON_PAGE_SIZE,
) -> list[dict]:
    """Fetch every AON Elasticsearch document of one category.

    Reads the category a page at a time with `search_after`, which has no
    limit on how many documents it can walk through, and checks what arrived
    against the total AON reports.

    Args:
        cfg: Where the AON search endpoint is.
        category: The AON category to fetch.
        fields: Fetch only these fields of each document, or all of them if None.
        page_size: Documents to ask for per request; at most 10,000.

    Returns:
        The documents, in the order of their AON id.

    Raises:
        IngestError: AON could not be reached, answered with something that
            is not a set of search results, or handed over a different number
            of documents than it says the category holds.
    """
    query: dict = {
        "size": page_size,
        "query": {"match": {"category": category}},
        # search_after needs a sort that gives every document one fixed place.
        # This endpoint refuses to sort on `_id`; the keyword form of AON's own
        # id is accepted, and is unique.
        "sort": [{"id.keyword": "asc"}],
        # Elasticsearch otherwise stops counting at 10,000.
        "track_total_hits": True,
    }
    if fields is not None:
        query["_source"] = fields
    docs: list[dict] = []
    indexes: set[object] = set()
    while True:
        hits, total = _aon_page(cfg, category, query)
        try:
            indexes.update(hit.get("_index") for hit in hits)
            docs += [hit["_source"] for hit in hits]
            if hits:
                query["search_after"] = hits[-1]["sort"]
        except (LookupError, TypeError, AttributeError) as exc:
            raise _unexpected_answer(category) from exc
        if len(indexes) > 1:
            # AON publishes each rebuilt index under the same name. Pages from
            # two builds do not add up to either of them.
            raise IngestError(
                f"Archives of Nethys changed while the {category} entries were being "
                f"downloaded (it published a new index). Wait a minute, then {_RUN_AGAIN}."
            )
        if len(hits) < page_size or len(docs) >= total:
            break
    if len(docs) != total:
        raise IngestError(
            f"Archives of Nethys handed over {len(docs)} of the {total} {category} entries "
            "it says it has. Nothing from that answer was saved: an index built from it "
            f"would be missing entries without saying so. Wait a minute, then {_RUN_AGAIN}."
        )
    return docs


def _unexpected_answer(category: str) -> IngestError:
    return IngestError(
        f"Archives of Nethys gave an unexpected answer for the {category} entries "
        f"(not search results). It may be down for a while: wait, then {_RUN_AGAIN}."
    )


def _aon_page(cfg: Config, category: str, query: dict) -> tuple[list[dict], int]:
    """Send one search request. Returns (hits, total documents in the category)."""
    req = urllib.request.Request(
        cfg.aon_es_url,
        data=json.dumps(query).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
            data = json.load(resp)
        hits = data["hits"]["hits"]
        total = data["hits"]["total"]["value"]
        if not isinstance(hits, list) or not isinstance(total, int):
            raise TypeError("hits is not a list, or the total is not a number")
        return hits, total
    except urllib.error.HTTPError as exc:
        raise IngestError(
            f"Archives of Nethys answered HTTP {exc.code} ({exc.reason}) for the "
            f"{category} entries. It may be down for a while: wait, then {_RUN_AGAIN}."
        ) from exc
    # HTTPException too: a connection that drops mid-answer is not an OSError.
    except (OSError, http.client.HTTPException) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        raise IngestError(
            f"Could not download the {category} entries from Archives of Nethys "
            f"({cfg.aon_es_url}): {str(reason) or type(exc).__name__}. "
            f"Check the network connection, then {_RUN_AGAIN}."
        ) from exc
    except (ValueError, LookupError, TypeError) as exc:
        raise _unexpected_answer(category) from exc


def _cache_problem(path: Path) -> str | None:
    """Why a cache file cannot be trusted, or None if it can.

    The readers pass over a file that is cut short or is not a list of
    documents, so without this check the index would lack a whole category
    without a word.
    """
    try:
        with path.open(encoding="utf-8") as f:
            docs = json.load(f)
    except ValueError:  # JSON and unicode decode errors
        return "it is not valid JSON (a download that was cut short?)"
    if not isinstance(docs, list):
        return "it is not a list of entries"
    if len(docs) == _OLD_FETCH_CAP:
        return (
            f"it holds exactly {_OLD_FETCH_CAP} entries, which is where an earlier "
            "version stopped reading a larger category"
        )
    return None


def _write_cache(path: Path, docs: list[dict]) -> None:
    """Write a cache file so that it is either whole or not there at all."""
    # In the same directory, so the rename stays within one filesystem and is
    # atomic. One fixed name per cache file: what a killed run leaves behind is
    # overwritten by the next run instead of piling up.
    partial = path.with_name(path.name + ".part")
    try:
        with partial.open("w", encoding="utf-8") as f:
            json.dump(docs, f)
        partial.replace(path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _ensure_cache(
    cfg: Config,
    directory: Path,
    categories: tuple[str, ...],
    fields: list[str] | None,
    done: str,
    refresh: bool,
) -> None:
    """Bring one directory of per-category cache files up to date."""
    directory.mkdir(parents=True, exist_ok=True)
    for category in categories:
        path = directory / f"{category}.json"
        if path.exists() and not refresh:
            problem = _cache_problem(path)
            if problem is None:
                continue
            print(f"  cannot use the cached {path.name}: {problem}; downloading it again")
        docs = _fetch_aon(cfg, category, fields)
        _write_cache(path, docs)
        print(f"  {done} {category:18} {len(docs)}")


def _ensure_aon_cache(cfg: Config, refresh: bool = False) -> None:
    """Fetch each AON category from Elasticsearch into data/aon/<category>.json.

    Skips categories already cached unless refresh=True. A cache file that is
    damaged is reported and fetched again.

    A category that cannot be fetched whole stops the build; it is not left
    out with a warning. These categories exist nowhere else in the index
    (traits, rules text, class features ...), so an index without one answers
    "no such trait" as confidently as a complete index would, and nothing
    downstream can tell the two apart. Stopping costs little: the index that
    was already there stays in place, the categories fetched so far stay
    cached, and the next run asks only for the rest.

    Raises:
        IngestError: See `_fetch_aon`.
    """
    _ensure_cache(cfg, cfg.aon_dir, AON_CATEGORIES, None, "fetched", refresh)


def _ensure_aon_link_cache(cfg: Config, refresh: bool = False) -> None:
    """Fetch a light id/name/url/remaster_id projection per link-category for the
    Foundry->AON exact-link index, into data/aon_links/<category>.json.

    As strict as `_ensure_aon_cache`. Without a link category its entries are
    all still indexed, but with a search link in place of their AON page and
    without the pre-remaster names they answer to, and the entry counts per
    category would look the same as ever.

    Raises:
        IngestError: See `_fetch_aon`.
    """
    fields = ["id", "name", "url", "remaster_id"]
    _ensure_cache(cfg, cfg.aon_links_dir, AON_LINK_CATEGORIES, fields, "link-cached", refresh)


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
    shared = sum(source.shared_ids.values())
    if shared:
        by_category = ", ".join(f"{cat} {n}" for cat, n in sorted(source.shared_ids.items()))
        lines.append(
            f"Gave {shared} Foundry entries an id of their own, because another pack has an "
            f"entry of the same name and Foundry id ({by_category})"
        )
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
