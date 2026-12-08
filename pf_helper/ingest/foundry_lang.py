"""Read the English translation table of a foundryvtt/pf2e checkout.

Some compendium descriptions hold no text of their own, only a reference such
as `@Localize[PF2E.NPC.Abilities.Glossary.Aura]`; the text is in the system's
translation files. The ingest therefore needs two parts of the checkout besides
`packs/`: `system.pf2e.json` (which names the files) and `static/lang/`.
"""

from __future__ import annotations

import json
from pathlib import Path

# The system manifest, whose `languages` list says which files make up English
# for Pathfinder. The checkout also carries overrides for other game systems
# that redefine the same keys, so "every file in the directory" would be wrong.
_MANIFEST = "system.pf2e.json"
# Manifest paths are relative to the built system, which is `static/` in source.
_STATIC = "static"
_DEFAULT_FILES = ("lang/en.json",)


def lang_dir(foundry_dir: Path) -> Path:
    """Where a foundryvtt/pf2e checkout keeps its translation files.

    Args:
        foundry_dir: The root of the checkout.

    Returns:
        The directory, whether or not it exists.
    """
    return Path(foundry_dir) / _STATIC / "lang"


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _english_files(foundry_dir: Path) -> list[Path]:
    manifest = _read_json(foundry_dir / _MANIFEST)
    languages = manifest.get("languages") if isinstance(manifest, dict) else None
    listed = [
        entry["path"]
        for entry in (languages if isinstance(languages, list) else [])
        if isinstance(entry, dict)
        and entry.get("lang") == "en"
        and isinstance(entry.get("path"), str)
    ]
    static = (foundry_dir / _STATIC).resolve()
    files = [(static / rel).resolve() for rel in (listed or _DEFAULT_FILES)]
    # The manifest is downloaded content; it does not get to name files elsewhere.
    return [f for f in files if f.is_relative_to(static)]


def _flatten(node: object, prefix: str, out: dict[str, str]) -> None:
    if isinstance(node, str):
        out[prefix] = node
    elif isinstance(node, dict):
        for key, value in node.items():
            _flatten(value, f"{prefix}.{key}" if prefix else str(key), out)


def load_translations(foundry_dir: str | Path) -> dict[str, str]:
    """Load the English strings of a foundryvtt/pf2e checkout, by dotted key.

    Args:
        foundry_dir: The root of the checkout (the directory holding `packs/`).

    Returns:
        `{"PF2E.NPC.Abilities.Glossary.Aura": "<p>...</p>", ...}`. Files are
        applied in the order the system manifest lists them, so a later file
        overrides an earlier one. Empty when the checkout has no readable
        translation files; a missing or broken file is never an error.
    """
    table: dict[str, str] = {}
    for path in _english_files(Path(foundry_dir)):
        _flatten(_read_json(path), "", table)
    return table
