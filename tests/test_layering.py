"""The core package stays host-neutral: nothing under `pf_helper/` names a cloud host.

Hosting on a particular cloud (fetching secrets, boot config, deploy scripts) belongs in
`deploy/<host>/`, which may depend on the package but never the other way round. The check
is on text, not imports, so a URL in a string or a comment counts too.
"""

import re
import shutil
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "pf_helper"

# Hosting and infrastructure only. An LLM provider's API address is not hosting:
# `generativelanguage.googleapis.com` (the Gemini preset for /ask) must stay allowed, so
# there is no blanket "google" or "googleapis" marker here.
_HOSTING_MARKERS: dict[str, str] = {
    "metadata.google.internal": r"metadata\.google\.internal",
    "the cloud metadata address 169.254.169.254": r"169\.254\.169\.254",
    "secretmanager": r"secret[\s_-]?manager",
    "run.app": r"\brun\.app\b",
    "Cloud Run": r"cloud[\s_-]?run\b",
    "Compute Engine": r"compute[\s_-]engine",
    "googleapis.com/compute": r"googleapis\.com/compute|compute\.googleapis\.com",
    "Artifact Registry": r"artifact[\s_-]?registry|\bpkg\.dev\b",
    "gcloud": r"gcloud",
    "GCP": r"(?<![a-z0-9])gcp(?![a-z0-9])",
    "google.cloud / google.auth": r"google\.(cloud|auth)\b|google[\s_-]cloud",
    "appspot / cloudfunctions": r"appspot\.com|cloudfunctions",
    "amazonaws": r"amazonaws",
    "AWS": r"(?<![a-z0-9])aws(?![a-z0-9])|\bboto3\b",
    "azure": r"azure",
}
_PATTERNS = {name: re.compile(rx, re.IGNORECASE) for name, rx in _HOSTING_MARKERS.items()}


def hosting_mentions(root: Path) -> list[str]:
    """Every place a file under `root` names a hosting service, as `file:line: marker`."""
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        # errors="ignore": a binary file shipped in the package must not stop the scan.
        text = path.read_text(encoding="utf-8", errors="ignore")
        for number, line in enumerate(text.splitlines(), start=1):
            for name, pattern in _PATTERNS.items():
                if pattern.search(line):
                    rel = path.relative_to(root.parent).as_posix()
                    found.append(f"{rel}:{number}: names {name!r}: {line.strip()[:120]}")
    return found


def test_the_core_package_names_no_cloud_hosting_service():
    assert any(PACKAGE.rglob("*.py")), f"nothing to scan at {PACKAGE}"
    found = hosting_mentions(PACKAGE)
    assert not found, (
        "pf_helper/ must stay host-neutral; hosting-specific code and names belong in "
        "deploy/<host>/. Found:\n  " + "\n  ".join(found)
    )


@pytest.mark.parametrize(
    "line",
    [
        'URL = "http://metadata.google.internal/computeMetadata/v1/"',
        "from google.cloud import secretmanager",
        "# fetched from Secret Manager at boot",
        'HOST = "pf-helper-abc123-uc.a.run.app"',
        'subprocess.run(["gcloud", "secrets", "versions", "access"])',
        'API = "https://www.googleapis.com/compute/v1/projects"',
        'os.environ.get("PF_HELPER_GCP_SECRETS")',
        'BUCKET = "https://bucket.s3.amazonaws.com"',
        "import boto3",
        'VAULT = "https://kv.vault.azure.net"',
    ],
)
def test_the_scan_catches_a_hosting_name(tmp_path, line):
    pkg = tmp_path / "pkg"
    (pkg / "sub").mkdir(parents=True)
    (pkg / "sub" / "mod.py").write_text(f"x = 1\n{line}\n", encoding="utf-8")
    found = hosting_mentions(pkg)
    assert len(found) >= 1
    assert all(entry.startswith("pkg/sub/mod.py:2: names ") for entry in found)


@pytest.mark.parametrize(
    "line",
    [
        # The /ask provider presets: LLM endpoints, not hosting.
        '"https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"',
        '"https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"',
        # Ordinary code and rules text that only looks similar.
        "bot.run(bot_cfg.token)",
        "self.run.apply(args)",
        "paws = draws + laws",
        "clone the foundryvtt/pf2e repo from github.com",
    ],
)
def test_the_scan_leaves_llm_endpoints_and_ordinary_code_alone(tmp_path, line):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "mod.py").write_text(f"{line}\n", encoding="utf-8")
    assert hosting_mentions(pkg) == []


# The generic image is the middle layer: it may know Docker, and nothing about a host.
_GENERIC_CONTAINER_FILES = ("Dockerfile", ".dockerignore", "docs/docker.md")


def test_the_generic_container_files_name_no_cloud_hosting_service(tmp_path):
    repo = PACKAGE.parent
    staged = tmp_path / "container"
    staged.mkdir()
    for name in _GENERIC_CONTAINER_FILES:
        source = repo / name
        assert source.is_file(), f"{name} is missing; update _GENERIC_CONTAINER_FILES"
        shutil.copyfile(source, staged / source.name)
    found = hosting_mentions(staged)
    assert not found, (
        "The generic image and its documentation must work on any host; host-specific "
        "files build on top of it from deploy/<host>/. Found:\n  " + "\n  ".join(found)
    )
