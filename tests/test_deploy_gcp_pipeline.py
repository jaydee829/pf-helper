"""`deploy-mcp.sh`'s index sanity gate and its pipeline mode, against fake tools.

Same harness as `test_deploy_gcp.py`: nothing here talks to Google Cloud or to a real
Docker daemon. The gate's arithmetic is tested in `test_index_gate.py`; these tests are
about the script around it: that a failed gate ships nothing, that "could not find out"
is never read as "first deploy", and that `--ci` asks Google only for what the deploy
identity is allowed to have.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_deploy_gcp import (
    BASH,
    DEPLOY_SA,
    DEPLOYED_IMAGE,
    DETERMINISTIC_HOST,
    HASH_HOST,
    IMAGE,
    MCP_SA,
    PROJECT,
    PROJECT_NUMBER,
    SENTINEL_TOKEN,
    STATS_PATH,
    Result,
    Sandbox,
    _flag,
    _mutations,
    index_stats,
)

pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash (Git Bash on Windows)")


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def _docker(result: Result, verb: str) -> list[list[str]]:
    return [args for args in result.tool("docker") if args[0] == verb]


def _shipped(result: Result) -> bool:
    """Whether the run pushed an image or changed the service."""
    changed = result.gcloud("run", "deploy") or result.gcloud("run", "services", "update")
    return bool(_docker(result, "push") or changed)


# --- the index sanity gate -----------------------------------------------------------


def test_gate_reads_both_images_between_the_build_and_the_push(sandbox: Sandbox):
    result = sandbox.deploy(SERVICE="1")
    assert result.returncode == 0, result.output
    # build, stats of the new image, pull and stats of the served one, then the push.
    verbs = [args[0] for args in result.tool("docker")]
    assert verbs[:6] == ["info", "build", "run", "pull", "run", "push"]

    new_run, previous_run = _docker(result, "run")
    assert new_run[-2] == f"{IMAGE}:0123abc"
    assert previous_run[-2] == DEPLOYED_IMAGE
    for run in (new_run, previous_run):
        # The path must reach Docker as written: Git Bash rewrites a bare /app/... into
        # a Windows path unless told not to.
        assert run[-1] == STATS_PATH
        assert run[run.index("--entrypoint") + 1] == "cat"
        assert run[run.index("--network") + 1] == "none"
        assert "--rm" in run
    (pull,) = _docker(result, "pull")
    assert pull[-1] == DEPLOYED_IMAGE
    assert "Index sanity gate: PASSED" in result.stdout


@pytest.mark.parametrize(
    ("new", "reason"),
    [
        (index_stats(spell=549, feat=400), "total entries fell from 1000 to 949"),
        (index_stats(spell=1000), "category 'feat' had 400 entries"),
        ('{"entries": 0, "categories": {}}', "malformed"),
        ("not json", "malformed"),
        ("MISSING", "from the image just built"),
    ],
    ids=["drop", "vanished-category", "empty-index", "garbage", "no-stats-file"],
)
def test_a_failed_gate_ships_nothing(sandbox: Sandbox, new: str, reason: str):
    result = sandbox.deploy(SERVICE="1", NEW_STATS=new)
    assert result.returncode != 0
    assert "Index sanity gate: FAILED" in result.stdout
    assert reason in result.output
    assert "index sanity gate failed" in result.stderr
    assert "Nothing was pushed" in result.stderr
    assert not _shipped(result)
    assert result.tool("curl") == []


def test_a_drop_of_exactly_five_percent_is_deployed(sandbox: Sandbox):
    result = sandbox.deploy(SERVICE="1", NEW_STATS=index_stats(spell=550, feat=400))
    assert result.returncode == 0, result.output
    assert len(result.gcloud("run", "deploy")) == 1


def test_first_deploy_has_nothing_to_compare_with_and_passes(sandbox: Sandbox):
    result = sandbox.deploy()
    assert result.returncode == 0, result.output
    assert _docker(result, "pull") == []
    assert len(_docker(result, "run")) == 1
    assert "nothing to compare" in result.stdout
    assert len(result.gcloud("run", "deploy")) == 1


def test_a_served_image_from_before_the_stats_file_is_not_a_failure(sandbox: Sandbox):
    result = sandbox.deploy(SERVICE="1", PREVIOUS_STATS="MISSING")
    assert result.returncode == 0, result.output
    assert "predates" in result.stdout
    assert "nothing to compare" in result.stdout


@pytest.mark.parametrize(
    "fake",
    [
        {"PREVIOUS_STATS": "BROKEN"},
        {"PREVIOUS_STATS": "{ truncated"},
        {"PULL_FAIL": "1"},
        {"DEPLOYED_IMAGE": ""},
    ],
    ids=["unreadable", "malformed", "pull-refused", "service-reports-no-image"],
)
def test_previous_stats_that_cannot_be_read_stop_the_deploy(sandbox: Sandbox, fake: dict):
    # Fail closed: "could not find out" must never be treated as "first deploy".
    result = sandbox.deploy(SERVICE="1", **fake)
    assert result.returncode != 0
    # The script's own refusal, not a crash that happened to stop it.
    assert "index sanity gate" in result.stderr
    assert not _shipped(result)


def test_a_service_the_listing_missed_is_still_compared_against(sandbox: Sandbox):
    # The listing's field name is unproven; if it ever comes back empty for a service
    # that exists, the gate must not quietly become "first deploy".
    result = sandbox.deploy(SERVICE="1", LIST_EMPTY="1", NEW_STATS=index_stats(spell=100))
    assert result.returncode != 0
    assert "total entries fell from 1000 to 100" in result.output
    assert not _shipped(result)


def test_the_docker_error_behind_an_unreadable_image_is_shown(sandbox: Sandbox):
    result = sandbox.deploy(SERVICE="1", PREVIOUS_STATS="BROKEN")
    assert "simulated failure" in result.stderr


def test_gate_can_be_overridden_for_one_deploy_and_still_reports(sandbox: Sandbox):
    result = sandbox.deploy("--index-gate", "warn", SERVICE="1", NEW_STATS=index_stats(spell=100))
    assert result.returncode == 0, result.output
    assert "Index sanity gate: FAILED" in result.stdout
    assert "deploying anyway" in result.stdout
    assert len(result.gcloud("run", "deploy")) == 1


def test_gate_off_compares_nothing(sandbox: Sandbox):
    result = sandbox.deploy("--index-gate", "off", SERVICE="1", NEW_STATS="MISSING")
    assert result.returncode == 0, result.output
    assert _docker(result, "run") == []
    assert _docker(result, "pull") == []


def test_unknown_gate_mode_is_rejected_before_anything_runs(sandbox: Sandbox):
    result = sandbox.deploy("--index-gate", "maybe")
    assert result.returncode != 0
    assert "unknown --index-gate" in result.stderr
    assert result.calls == []


def test_live_tag_moves_after_the_smoke_test(sandbox: Sandbox):
    result = sandbox.deploy()
    assert result.returncode == 0, result.output
    assert ["tag", f"{IMAGE}:0123abc", f"{IMAGE}:live"] in result.tool("docker")
    assert result.calls[-1] == ["docker", "push", f"{IMAGE}:live"]
    last_curl = max(index for index, call in enumerate(result.calls) if call[0] == "curl")
    assert result.calls.index(["docker", "push", f"{IMAGE}:live"]) > last_curl


def test_live_tag_stays_put_when_the_smoke_test_fails(sandbox: Sandbox):
    result = sandbox.deploy(HTTP_STATUS="200")
    assert result.returncode != 0
    assert ["push", f"{IMAGE}:live"] not in result.tool("docker")


# --- --ci: what the workflow runs ----------------------------------------------------


def test_ci_deploy_changes_the_image_and_nothing_about_access(sandbox: Sandbox):
    result = sandbox.ci_deploy()
    assert result.returncode == 0, result.output

    (deploy,) = result.gcloud("run", "deploy")
    assert _flag(deploy, "image") == f"{IMAGE}@sha256:{'1' * 64}"
    assert _flag(deploy, "service-account") == MCP_SA
    assert _flag(deploy, "max-instances") == "1"
    hosts = _flag(deploy, "update-env-vars").removeprefix("^@^PF_HELPER_MCP_ALLOWED_HOSTS=")
    assert set(hosts.split(",")) == {DETERMINISTIC_HOST, HASH_HOST}
    # The pipeline must not decide who may call the service or which token it uses.
    joined = " ".join(deploy)
    assert "--allow-unauthenticated" not in joined
    assert "--no-invoker-iam-check" not in joined
    assert "secret" not in joined
    assert not any("iam-policy" in arg for call in result.calls for arg in call)

    methods = [args[args.index("--request") + 1] for args in result.tool("curl")]
    assert methods == ["POST", "GET"]


def test_ci_deploy_asks_only_what_the_deploy_identity_may_ask(sandbox: Sandbox):
    result = sandbox.ci_deploy()
    assert result.returncode == 0, result.output
    # No Secret Manager call of any kind, and nothing that needs a role on the project.
    assert result.gcloud("secrets") == []
    assert result.gcloud("projects") == []
    assert result.gcloud("run", "services", "list") == []
    assert result.gcloud("auth", "list") == []
    allowed = {("auth", "configure-docker"), ("run", "services"), ("run", "deploy")}
    assert {tuple(args[:2]) for args in result.tool("gcloud")} <= allowed
    assert all(args[2] == "describe" for args in result.gcloud("run", "services"))
    assert SENTINEL_TOKEN not in result.output
    assert "claude mcp add" not in result.stdout


def test_ci_deploy_needs_the_project_number(sandbox: Sandbox):
    result = sandbox.deploy("--ci", SERVICE="1")
    assert result.returncode != 0
    assert "--ci needs --project-number" in result.stderr
    assert result.calls == []

    result = sandbox.deploy("--ci", "--project-number", "demo-project", SERVICE="1")
    assert result.returncode != 0
    assert "digits only" in result.stderr
    assert result.calls == []


def test_ci_deploy_refuses_to_create_the_service(sandbox: Sandbox):
    result = sandbox.ci_deploy(SERVICE="0")
    assert result.returncode != 0
    assert "do the first deploy by hand" in result.stderr
    assert _mutations(result) == []
    # Only the "is the daemon up" check: nothing was built.
    assert result.tool("docker") == [["info"]]


def test_ci_gate_failure_is_reported_on_the_run_summary(sandbox: Sandbox, tmp_path: Path):
    summary = tmp_path / "summary.md"
    sandbox.extra_env = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": summary.as_posix()}
    result = sandbox.ci_deploy(NEW_STATS=index_stats(spell=100))
    assert result.returncode != 0
    assert not _shipped(result)
    assert "::error title=Index sanity gate failed::" in result.stdout
    written = summary.read_text(encoding="utf-8")
    assert "Index sanity gate: FAILED" in written
    assert "total entries fell from 1000 to 100" in written


def test_ci_gate_pass_is_reported_on_the_run_summary(sandbox: Sandbox, tmp_path: Path):
    summary = tmp_path / "summary.md"
    sandbox.extra_env = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": summary.as_posix()}
    result = sandbox.ci_deploy()
    assert result.returncode == 0, result.output
    assert "::error" not in result.stdout
    assert "Index sanity gate: PASSED" in summary.read_text(encoding="utf-8")


def test_ci_dry_run_shows_no_secret_or_access_flag(sandbox: Sandbox):
    result = sandbox.ci_deploy("--dry-run")
    assert result.returncode == 0, result.output
    assert result.calls == []
    assert "gcloud run deploy pf-helper-mcp" in result.stdout
    assert "--update-secrets" not in result.stdout
    assert "--allow-unauthenticated" not in result.stdout
    assert "index sanity gate (enforce)" in result.stdout


# --- bootstrap.sh: what it hands the workflow ----------------------------------------


def test_bootstrap_prints_the_workflow_variables_with_this_projects_values(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "deploy", state="existing")
    assert result.returncode == 0, result.output
    provider = (
        f"projects/{PROJECT_NUMBER}/locations/global/workloadIdentityPools/"
        "pf-helper-github/providers/github-actions"
    )
    for name, value in {
        "GCP_PROJECT_ID": PROJECT,
        "GCP_PROJECT_NUMBER": PROJECT_NUMBER,
        "GCP_REGION": "us-central1",
        "GCP_WORKLOAD_IDENTITY_PROVIDER": provider,
        "GCP_DEPLOY_SERVICE_ACCOUNT": DEPLOY_SA,
    }.items():
        assert f'gh variable set {name} --body "{value}"' in result.stdout
    # Printed for the owner to run; the script itself never touches GitHub.
    assert not any(call[0] == "gh" for call in result.calls)
