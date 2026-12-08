"""Cloning only the parts of the Foundry repository the ingest reads (#42)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import pf_helper.ingest.build as build_mod
from pf_helper.config import Config

URL = "https://example.invalid/foundry"


class FakeGit:
    """Stands in for `subprocess.run`, recording each git command.

    Attributes:
        calls: The argument lists, in order.
        failing: A command whose arguments include this word exits non-zero.
    """

    def __init__(self, failing: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.failing = failing

    def __call__(self, argv: list[str], check: bool) -> None:
        self.calls.append(argv)
        if self.failing and self.failing in argv:
            raise subprocess.CalledProcessError(128, argv)


def _fake_git(monkeypatch, version: tuple[int, int] | None, sparse: bool = False, **kwargs):
    fake = FakeGit(**kwargs)
    monkeypatch.setattr(build_mod.subprocess, "run", fake)
    monkeypatch.setattr(build_mod, "_git_version", lambda: version)
    monkeypatch.setattr(build_mod, "_is_sparse", lambda path: sparse)
    return fake


def test_a_new_clone_asks_only_for_what_the_ingest_reads(tmp_path, monkeypatch):
    fake = _fake_git(monkeypatch, (2, 44))
    cfg = Config(data_dir=tmp_path, foundry_repo_url=URL)
    build_mod._ensure_foundry_repo(cfg)
    in_clone = ["git", "-C", str(cfg.foundry_dir)]
    assert fake.calls == [
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--filter=blob:none",
            "--sparse",
            URL,
            str(cfg.foundry_dir),
        ],
        [*in_clone, "config", "remote.origin.promisor", "true"],
        [*in_clone, "config", "remote.origin.partialclonefilter", "blob:none"],
        [*in_clone, "config", "core.sparseCheckoutCone", "true"],
        [*in_clone, "sparse-checkout", "set", "packs", "static/lang"],
    ]


@pytest.mark.parametrize("version", [(2, 24), (1, 9), None])
def test_a_git_too_old_for_a_narrow_clone_makes_the_full_one(
    tmp_path, monkeypatch, capsys, version
):
    fake = _fake_git(monkeypatch, version)
    cfg = Config(data_dir=tmp_path, foundry_repo_url=URL)
    build_mod._ensure_foundry_repo(cfg)
    assert fake.calls == [["git", "clone", "--depth", "1", URL, str(cfg.foundry_dir)]]
    assert "whole repository" in capsys.readouterr().out


def test_an_old_git_only_pulls_an_existing_checkout(tmp_path, monkeypatch):
    fake = _fake_git(monkeypatch, (2, 24))
    cfg = Config(data_dir=tmp_path, foundry_repo_url=URL)
    (cfg.foundry_dir / ".git").mkdir(parents=True)
    build_mod._ensure_foundry_repo(cfg)
    assert fake.calls == [["git", "-C", str(cfg.foundry_dir), "pull", "--ff-only", "--no-stat"]]


def test_an_existing_checkout_is_narrowed_and_then_pulled(tmp_path, monkeypatch):
    fake = _fake_git(monkeypatch, (2, 44))
    cfg = Config(data_dir=tmp_path, foundry_repo_url=URL)
    (cfg.foundry_dir / ".git").mkdir(parents=True)
    build_mod._ensure_foundry_repo(cfg)
    in_clone = ["git", "-C", str(cfg.foundry_dir)]
    # Nothing here downloads the repository again.
    assert not any("clone" in call for call in fake.calls)
    assert fake.calls[-2:] == [
        [*in_clone, "sparse-checkout", "set", "packs", "static/lang"],
        [*in_clone, "pull", "--ff-only", "--no-stat"],
    ]


def test_a_full_checkout_that_cannot_be_narrowed_is_still_pulled(tmp_path, monkeypatch, capsys):
    fake = _fake_git(monkeypatch, (2, 44), sparse=False, failing="sparse-checkout")
    cfg = Config(data_dir=tmp_path, foundry_repo_url=URL)
    (cfg.foundry_dir / ".git").mkdir(parents=True)
    build_mod._ensure_foundry_repo(cfg)
    assert fake.calls[-1] == ["git", "-C", str(cfg.foundry_dir), "pull", "--ff-only", "--no-stat"]
    assert "left as a full checkout" in capsys.readouterr().out


def test_a_narrow_checkout_that_cannot_be_completed_stops_the_build(tmp_path, monkeypatch):
    # A narrow clone whose files never arrived has no packs/ at all; pulling
    # it and building would index nothing from Foundry.
    fake = _fake_git(monkeypatch, (2, 44), sparse=True, failing="sparse-checkout")
    cfg = Config(data_dir=tmp_path, foundry_repo_url=URL)
    (cfg.foundry_dir / ".git").mkdir(parents=True)
    with pytest.raises(build_mod.IngestError, match="sparse-checkout") as stopped:
        build_mod._ensure_foundry_repo(cfg)
    assert str(cfg.foundry_dir) in str(stopped.value)
    assert not any("pull" in call for call in fake.calls)


def test_a_new_clone_whose_files_do_not_arrive_stops_the_build(tmp_path, monkeypatch):
    _fake_git(monkeypatch, (2, 44), failing="sparse-checkout")
    cfg = Config(data_dir=tmp_path, foundry_repo_url=URL)
    with pytest.raises(build_mod.IngestError, match="run this again"):
        build_mod._ensure_foundry_repo(cfg)


@pytest.mark.parametrize(
    ("output", "version"),
    [
        ("git version 2.44.0.windows.1\n", (2, 44)),
        ("git version 2.47.3\n", (2, 47)),
        ("git version 2.39.5 (Apple Git-154)\n", (2, 39)),
        ("git version 1.8.3.1\n", (1, 8)),
        ("something else entirely\n", None),
    ],
)
def test_git_version_is_read_from_what_git_prints(monkeypatch, output, version):
    monkeypatch.setattr(build_mod.subprocess, "check_output", lambda argv, **kwargs: output)
    assert build_mod._git_version() == version


def test_git_version_of_a_missing_git_is_reported_as_missing_git(monkeypatch):
    def no_git(argv, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(build_mod.subprocess, "check_output", no_git)
    with pytest.raises(build_mod.IngestError, match="[Ii]nstall git"):
        build_mod._ensure_foundry_repo(Config(data_dir=Path("unused"), foundry_repo_url=URL))


# --- against real git and a local repository standing in for GitHub ---

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _git(cwd: Path, *args: str) -> str:
    # The user's own git configuration (signing, hooks, default branch) has no
    # business in a throwaway repository.
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    done = subprocess.run(
        ["git", *identity, *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


def _commit(repo: Path, files: dict[str, str], message: str) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def upstream(tmp_path) -> Path:
    """A repository shaped like foundryvtt/pf2e, served the way GitHub serves one."""
    repo = tmp_path / "upstream"
    repo.mkdir()
    _git(repo, "init", "-q")
    # GitHub allows partial clones; a plain local repository has to be told to.
    _git(repo, "config", "uploadpack.allowFilter", "true")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    _commit(
        repo,
        {
            "packs/pf2e/spells/fireball.json": '{"name": "Fireball"}',
            "packs/sf2e/spells/zap.json": '{"name": "Zap"}',
            "static/lang/en.json": '{"PF2E": {}}',
            "static/fonts/big.woff": "not needed " * 500,
            "src/module/actor.ts": "export const unused = 1;",
            "system.pf2e.json": '{"languages": []}',
        },
        "first",
    )
    return repo


def _cfg(tmp_path: Path, upstream: Path) -> Config:
    return Config(data_dir=tmp_path / "data", foundry_repo_url=upstream.as_uri())


def _missing_objects(clone: Path) -> list[str]:
    listed = _git(clone, "rev-list", "--objects", "--missing=print", "HEAD")
    return [line for line in listed.splitlines() if line.startswith("?")]


def _assert_narrow(clone: Path) -> None:
    assert (clone / "packs" / "pf2e" / "spells" / "fireball.json").is_file()
    # Everything under packs/, not only today's pf2e/: what the ingest reads
    # from there may grow.
    assert (clone / "packs" / "sf2e" / "spells" / "zap.json").is_file()
    assert (clone / "static" / "lang" / "en.json").is_file()
    assert (clone / "system.pf2e.json").is_file()
    assert not (clone / "src").exists()
    assert not (clone / "static" / "fonts").exists()


@needs_git
def test_a_real_clone_holds_what_the_ingest_reads_and_not_the_rest(tmp_path, upstream):
    cfg = _cfg(tmp_path, upstream)
    build_mod._ensure_foundry_repo(cfg)
    _assert_narrow(cfg.foundry_dir)
    # The files left out were not downloaded either.
    assert len(_missing_objects(cfg.foundry_dir)) == 2


@needs_git
def test_a_real_narrow_clone_follows_upstream(tmp_path, upstream):
    cfg = _cfg(tmp_path, upstream)
    build_mod._ensure_foundry_repo(cfg)
    _commit(
        upstream,
        {
            "packs/pf2e/spells/fireball.json": '{"name": "Fireball", "rank": 3}',
            "packs/pf2e/journals/gm-screen.json": '{"name": "GM Screen"}',
            "static/lang/en.json": '{"PF2E": {"New": "text"}}',
            "src/module/actor.ts": "export const unused = 2;",
        },
        "second",
    )
    build_mod._ensure_foundry_repo(cfg)
    clone = cfg.foundry_dir
    _assert_narrow(clone)
    assert '"rank": 3' in (clone / "packs/pf2e/spells/fireball.json").read_text(encoding="utf-8")
    assert (clone / "packs" / "pf2e" / "journals" / "gm-screen.json").is_file()
    assert "New" in (clone / "static" / "lang" / "en.json").read_text(encoding="utf-8")
    assert _git(clone, "rev-parse", "HEAD") == _git(upstream, "rev-parse", "HEAD")
    assert _git(clone, "status", "--porcelain") == ""


@needs_git
def test_a_full_clone_from_an_earlier_version_is_narrowed_in_place(tmp_path, upstream):
    cfg = _cfg(tmp_path, upstream)
    clone = cfg.foundry_dir
    cfg.data_dir.mkdir(parents=True)
    # What the earlier version ran.
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", cfg.foundry_repo_url, str(clone)], check=True
    )
    assert (clone / "src" / "module" / "actor.ts").is_file()
    packs_before = sorted(p.name for p in (clone / ".git" / "objects" / "pack").iterdir())
    loose_before = sum(1 for _ in (clone / ".git" / "objects").rglob("*") if _.is_file())

    build_mod._ensure_foundry_repo(cfg)

    _assert_narrow(clone)
    # Narrowing took files away; it fetched nothing.
    assert sorted(p.name for p in (clone / ".git" / "objects" / "pack").iterdir()) == packs_before
    assert sum(1 for _ in (clone / ".git" / "objects").rglob("*") if _.is_file()) == loose_before

    _commit(
        upstream,
        {
            "packs/pf2e/spells/fireball.json": '{"name": "Fireball", "rank": 3}',
            "src/module/actor.ts": "export const unused = 2;",
        },
        "second",
    )
    build_mod._ensure_foundry_repo(cfg)
    _assert_narrow(clone)
    assert '"rank": 3' in (clone / "packs/pf2e/spells/fireball.json").read_text(encoding="utf-8")
    # From here on it downloads like a narrow clone: the new src/ file stayed upstream.
    assert len(_missing_objects(clone)) == 1


@needs_git
def test_a_narrow_clone_cut_off_before_its_files_arrived_is_completed(tmp_path, upstream):
    cfg = _cfg(tmp_path, upstream)
    clone = cfg.foundry_dir
    cfg.data_dir.mkdir(parents=True)
    # The clone step alone: the checkout holds only the top-level files.
    argv = ["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--sparse"]
    subprocess.run([*argv, cfg.foundry_repo_url, str(clone)], check=True)
    assert not (clone / "packs").exists()

    build_mod._ensure_foundry_repo(cfg)

    _assert_narrow(clone)


@needs_git
def test_a_checkout_with_local_edits_keeps_them_when_narrowed(tmp_path, upstream):
    cfg = _cfg(tmp_path, upstream)
    clone = cfg.foundry_dir
    cfg.data_dir.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", cfg.foundry_repo_url, str(clone)], check=True
    )
    edited = clone / "src" / "module" / "actor.ts"
    edited.write_text("export const mine = 1;", encoding="utf-8")

    build_mod._ensure_foundry_repo(cfg)

    assert edited.read_text(encoding="utf-8") == "export const mine = 1;"
    assert (clone / "packs" / "pf2e" / "spells" / "fireball.json").is_file()
