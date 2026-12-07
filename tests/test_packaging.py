"""Guards on pyproject.toml that a green test run would otherwise not notice."""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = REPO_ROOT / "pf_helper"


def _normalize(name: str) -> str:
    """Return a distribution name in its PEP 503 normalized form."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(requirement: str) -> str:
    """Return the normalized distribution name of a PEP 508 requirement."""
    match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement.strip())
    assert match, f"unparseable requirement: {requirement!r}"
    return _normalize(match.group())


def _declared_distributions() -> set[str]:
    """Return every distribution an install of the project or an extra asks for."""
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirements = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        requirements.extend(extra)
    return {_requirement_name(requirement) for requirement in requirements}


def _third_party_imports() -> dict[str, set[str]]:
    """Map each third-party top-level module to the package files importing it."""
    found: dict[str, set[str]] = {}
    for path in PACKAGE_DIR.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                if top != "pf_helper" and top not in sys.stdlib_module_names:
                    found.setdefault(top, set()).add(path.relative_to(REPO_ROOT).as_posix())
    return found


def test_every_third_party_import_is_a_declared_dependency():
    # A package that only arrives through another dependency (pydantic via mcp)
    # imports fine here and then breaks a clean install when that dependency
    # drops or loosens it.
    declared = _declared_distributions()
    providers = packages_distributions()

    undeclared = {
        module: sorted(files)
        for module, files in _third_party_imports().items()
        if not declared & {_normalize(dist) for dist in providers.get(module, ())}
    }

    assert not undeclared, f"imported but not declared in pyproject.toml: {undeclared}"
