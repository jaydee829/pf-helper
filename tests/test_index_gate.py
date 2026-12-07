"""The index sanity gate in `deploy/gcp/index_gate.py`.

The gate is the only guard on the unattended weekly refresh, so these tests are about
the ways a bad index could slip through: a boundary that is off by one, a category that
went missing while the total held up, and stats the gate cannot read being taken for
"nothing to compare with".
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

GATE_PATH = Path(__file__).resolve().parent.parent / "deploy" / "gcp" / "index_gate.py"


def _load() -> ModuleType:
    """Import the gate from its file: `deploy/` is not a package and must not become one."""
    spec = importlib.util.spec_from_file_location("index_gate", GATE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before execution: dataclasses look their module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gate = _load()


def _stats(**categories: int) -> str:
    return json.dumps({"entries": sum(categories.values()), "categories": categories})


def _compare(new: str, previous: str | None):
    return gate.compare(
        gate.parse_stats(new),
        None if previous is None else gate.parse_stats(previous),
    )


# --- compare -------------------------------------------------------------------------


def test_first_deploy_with_no_previous_stats_passes():
    verdict = _compare(_stats(spell=1500, feat=4000), None)
    assert verdict.ok
    assert verdict.problems == []
    assert any("nothing to compare" in note for note in verdict.notes)


def test_an_unchanged_index_passes():
    stats = _stats(spell=1500, feat=4000)
    assert _compare(stats, stats).ok


def test_growth_passes():
    assert _compare(_stats(spell=3000, feat=8000), _stats(spell=1500, feat=4000)).ok


def test_a_drop_of_exactly_the_threshold_passes():
    # 1000 -> 950 is exactly 5%: "more than 5%" must not include it.
    assert _compare(_stats(spell=950), _stats(spell=1000)).ok


def test_a_drop_one_entry_past_the_threshold_fails():
    verdict = _compare(_stats(spell=949), _stats(spell=1000))
    assert not verdict.ok
    (problem,) = verdict.problems
    assert "1000" in problem and "949" in problem and "5" in problem


def test_the_threshold_is_exact_where_floats_are_not():
    # 5% of 26676 is 1333.8, so 1333 lost is inside the limit and 1334 is outside.
    assert _compare(_stats(spell=26676 - 1333), _stats(spell=26676)).ok
    assert not _compare(_stats(spell=26676 - 1334), _stats(spell=26676)).ok


def test_a_new_category_passes_and_is_reported():
    verdict = _compare(_stats(spell=1500, feat=4000, deity=300), _stats(spell=1500, feat=4000))
    assert verdict.ok
    assert any("deity" in note for note in verdict.notes)


def test_a_vanished_category_fails_even_when_the_total_holds():
    # The total went up; only the per-category check can see that hazards are gone.
    verdict = _compare(_stats(spell=1500, feat=4100), _stats(spell=1500, feat=4000, hazard=50))
    assert not verdict.ok
    (problem,) = verdict.problems
    assert "hazard" in problem


def test_a_category_that_dropped_to_zero_fails():
    new = json.dumps({"entries": 5500, "categories": {"spell": 1500, "feat": 4000, "hazard": 0}})
    verdict = _compare(new, _stats(spell=1500, feat=4000, hazard=50))
    assert not verdict.ok
    assert any("hazard" in problem for problem in verdict.problems)


def test_an_empty_category_fails_with_nothing_to_compare_against():
    new = json.dumps({"entries": 1500, "categories": {"spell": 1500, "hazard": 0}})
    verdict = _compare(new, None)
    assert not verdict.ok
    assert any("hazard" in problem for problem in verdict.problems)


def test_every_problem_is_reported_not_just_the_first():
    verdict = _compare(_stats(spell=100), _stats(spell=1500, feat=4000, hazard=50))
    assert not verdict.ok
    text = "\n".join(verdict.problems)
    assert "feat" in text and "hazard" in text and "5550" in text


def test_a_category_that_was_already_empty_before_is_not_held_against_the_new_index():
    previous = json.dumps({"entries": 1500, "categories": {"spell": 1500, "old": 0}})
    assert _compare(_stats(spell=1500), previous).ok


# --- parse_stats ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        "null",
        "{}",
        '{"entries": 10}',
        '{"categories": {"spell": 10}}',
        '{"entries": "10", "categories": {"spell": 10}}',
        '{"entries": 10.0, "categories": {"spell": 10}}',
        '{"entries": true, "categories": {"spell": 1}}',
        '{"entries": -1, "categories": {"spell": -1}}',
        '{"entries": 10, "categories": [["spell", 10]]}',
        '{"entries": 10, "categories": {"spell": "10"}}',
        '{"entries": 10, "categories": {"spell": null}}',
        '{"entries": 10, "categories": {"": 10}}',
        # A total that disagrees with its own parts was not written by the Dockerfile.
        '{"entries": 10, "categories": {"spell": 4, "feat": 5}}',
        '{"entries": 0, "categories": {}}',
    ],
)
def test_malformed_stats_are_rejected(text: str):
    with pytest.raises(gate.StatsError):
        gate.parse_stats(text)


def test_stats_as_the_dockerfile_writes_them_are_accepted():
    stats = gate.parse_stats(
        json.dumps({"entries": 3, "categories": {"feat": 2, "spell": 1}}, indent=2)
    )
    assert stats.entries == 3
    assert stats.categories == {"feat": 2, "spell": 1}


# --- the command line ----------------------------------------------------------------


def _run(tmp_path: Path, new: str | None, previous: str | None = None, *extra: str):
    args = [sys.executable, str(GATE_PATH)]
    if new is not None:
        (tmp_path / "new.json").write_text(new, encoding="utf-8")
    args += ["--new", str(tmp_path / "new.json")]
    if previous is not None:
        (tmp_path / "previous.json").write_text(previous, encoding="utf-8")
        args += ["--previous", str(tmp_path / "previous.json")]
    return subprocess.run(
        [*args, *extra], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False
    )


def test_cli_passes_and_prints_both_totals(tmp_path: Path):
    result = _run(tmp_path, _stats(spell=990), _stats(spell=1000))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASSED" in result.stdout
    assert "990" in result.stdout and "1000" in result.stdout


def test_cli_fails_with_the_reason_on_a_large_drop(tmp_path: Path):
    result = _run(tmp_path, _stats(spell=500), _stats(spell=1000))
    assert result.returncode == 1
    assert "FAILED" in result.stdout
    assert "50.0%" in result.stdout


def test_cli_first_deploy_passes_without_previous(tmp_path: Path):
    result = _run(tmp_path, _stats(spell=1000))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nothing to compare" in result.stdout


def test_cli_treats_unreadable_previous_stats_as_a_failure_not_a_first_deploy(tmp_path: Path):
    # Fail closed: stats that exist but cannot be read are not "no previous stats".
    result = _run(tmp_path, _stats(spell=1000), "{ truncated")
    assert result.returncode == 1
    assert "FAILED" in result.stdout
    assert "previous" in result.stdout


def test_cli_fails_on_malformed_new_stats(tmp_path: Path):
    result = _run(tmp_path, '{"entries": 0, "categories": {}}', _stats(spell=1000))
    assert result.returncode == 1
    assert "FAILED" in result.stdout
    assert "new" in result.stdout


def test_cli_fails_when_the_new_stats_file_is_missing(tmp_path: Path):
    result = _run(tmp_path, None)
    assert result.returncode == 1
    assert "FAILED" in result.stdout


def test_cli_threshold_can_be_changed(tmp_path: Path):
    result = _run(tmp_path, _stats(spell=900), _stats(spell=1000), "--max-drop-percent", "10")
    assert result.returncode == 0, result.stdout + result.stderr
    result = _run(tmp_path, _stats(spell=899), _stats(spell=1000), "--max-drop-percent", "10")
    assert result.returncode == 1


def test_cli_lists_per_category_changes(tmp_path: Path):
    result = _run(tmp_path, _stats(spell=1010, feat=4000, deity=5), _stats(spell=1000, feat=4000))
    assert result.returncode == 0
    assert "spell" in result.stdout and "+10" in result.stdout
    assert "deity" in result.stdout
