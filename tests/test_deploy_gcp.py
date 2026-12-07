"""The Google Cloud scripts in `deploy/gcp/`, run against fake command-line tools.

Nothing here talks to Google Cloud. Each test runs a script under bash with stand-ins
for `gcloud`, `docker` and `curl` placed first on PATH. The stand-ins append their
arguments to a log and print canned answers, so a test can assert on exactly what the
script would have asked the real tools to do. Skipped where no usable bash exists.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GCP_DIR = REPO / "deploy" / "gcp"
BOOTSTRAP = GCP_DIR / "bootstrap.sh"
DEPLOY_MCP = GCP_DIR / "deploy-mcp.sh"

PROJECT = "demo-project"
PROJECT_NUMBER = "123456789012"
REGION = "us-central1"
REPOSITORY_ID = "1254069261"
MCP_SA = f"pf-helper-mcp@{PROJECT}.iam.gserviceaccount.com"
DEPLOY_SA = f"pf-helper-deploy@{PROJECT}.iam.gserviceaccount.com"
DETERMINISTIC_HOST = f"pf-helper-mcp-{PROJECT_NUMBER}.{REGION}.run.app"
HASH_HOST = "pf-helper-mcp-abc123xyz-uc.a.run.app"
IMAGE = f"{REGION}-docker.pkg.dev/{PROJECT}/pf-helper/mcp"
# What the fake Cloud Run service says it is running: an earlier deploy, by digest.
DEPLOYED_IMAGE = f"{IMAGE}@sha256:{'9' * 64}"
STATS_PATH = "/app/data/index-stats.json"


def index_stats(**categories: int) -> str:
    """An `index-stats.json` body, as the Dockerfile writes it."""
    return json.dumps({"entries": sum(categories.values()), "categories": categories})


DEFAULT_STATS = index_stats(spell=600, feat=400)

# Pinned here on purpose: this string is the Google-side gate on who may deploy, so a
# change to it in the script should have to be made twice.
EXPECTED_CONDITION = (
    f"assertion.repository_id == '{REPOSITORY_ID}' && assertion.ref == 'refs/heads/main' && "
    "(assertion.environment == 'production' || "
    "(assertion.environment == 'production-refresh' && assertion.event_name == 'schedule'))"
)

# What the fake Secret Manager would hand back if a script ever asked for the value.
SENTINEL_TOKEN = "SENTINEL-TOKEN-VALUE-0123456789abcdef"

_FAKE_GCLOUD = r"""#!/usr/bin/env bash
# Test stand-in for gcloud: logs its arguments, prints canned answers.
{ printf 'gcloud'; printf '\t%s' "$@"; printf '\n'; } >>"$FAKE_LOG"
all=" $* "
state="${FAKE_STATE:-fresh}"
if [[ -n "${FAKE_FAIL:-}" && "$all" == *"$FAKE_FAIL"* ]]; then
  echo "ERROR: (gcloud) PERMISSION_DENIED: simulated failure" >&2
  exit 1
fi
pool="projects/__PROJECT_NUMBER__/locations/global/workloadIdentityPools/pf-helper-github"
service_up=0
if [[ "${FAKE_SERVICE:-0}" == 1 || -e "$FAKE_LOG.deployed" ]]; then service_up=1; fi
case "$all" in
  *" auth list "*)
    if [[ "${FAKE_LOGGED_IN:-1}" == 1 ]]; then echo "owner@example.com"; fi ;;
  *" billing projects describe "*)
    case "$all" in
      *billingAccountName*) echo "billingAccounts/000000-AAAAAA-111111" ;;
      *) echo "${FAKE_BILLING:-True}" ;;
    esac ;;
  *" projects describe "*)
    if [[ "${FAKE_PROJECT_MISSING:-0}" == 1 ]]; then echo "NOT_FOUND" >&2; exit 1; fi
    case "$all" in
      *parent.type*) echo "${FAKE_PARENT:-}" ;;
      *) echo "__PROJECT_NUMBER__" ;;
    esac ;;
  *" projects get-iam-policy "*) cat "$FAKE_POLICY" ;;
  *" projects set-iam-policy "*)
    for arg in "$@"; do
      if [[ -f "$arg" ]]; then cp "$arg" "$FAKE_LOG.policy"; fi
    done ;;
  *" billing budgets list "*)
    if [[ "$state" == existing ]]; then echo "pf-helper monthly (__PROJECT__)"; fi ;;
  *" artifacts repositories list "*)
    if [[ "$state" == existing ]]; then
      echo "projects/__PROJECT__/locations/us-central1/repositories/pf-helper"
    fi ;;
  *" iam service-accounts list "*)
    if [[ "$state" == existing ]]; then
      echo "pf-helper-mcp@__PROJECT__.iam.gserviceaccount.com"
      echo "pf-helper-deploy@__PROJECT__.iam.gserviceaccount.com"
    fi ;;
  *" secrets versions access "*) echo "__SENTINEL__" ;;
  *" secrets versions list "*)
    for v in ${FAKE_VERSIONS:-}; do echo "$v"; done ;;
  *" secrets list "*)
    if [[ "$state" == existing ]]; then
      echo "projects/__PROJECT_NUMBER__/secrets/mcp-access-token"
    fi ;;
  *" workload-identity-pools providers list "*)
    if [[ "$state" == existing ]]; then
      echo "$pool/providers/github-actions"
    else
      # As the real service answers for a pool created a moment ago.
      echo "ERROR: NOT_FOUND: Requested entity was not found." >&2
      exit 1
    fi ;;
  *" workload-identity-pools providers create-oidc "*)
    # The same lag can hit the create: fail the first FAKE_PROVIDER_LAG attempts.
    tries_file="$FAKE_LOG.provider-tries"
    tries=$(($(cat "$tries_file" 2>/dev/null || echo 0) + 1))
    echo "$tries" >"$tries_file"
    if ((tries <= ${FAKE_PROVIDER_LAG:-0})); then
      echo "ERROR: NOT_FOUND: Requested entity was not found." >&2
      exit 1
    fi ;;
  *" workload-identity-pools providers describe "*) echo "$FAKE_CONDITION" ;;
  *" workload-identity-pools list "*)
    if [[ "$state" == existing ]]; then
      echo "$pool"
    fi ;;
  *" run services list "*)
    # FAKE_LIST_EMPTY: a listing that misses a service which does exist.
    if ((service_up)) && [[ "${FAKE_LIST_EMPTY:-0}" != 1 ]]; then echo "pf-helper-mcp"; fi ;;
  *" run services describe "*)
    if ! ((service_up)); then
      echo "ERROR: (gcloud.run.services.describe) Cannot find service [pf-helper-mcp]" >&2
      exit 1
    fi
    case "$all" in
      *containers*)
        echo "${FAKE_DEPLOYED_IMAGE-__DEPLOYED_IMAGE__}" ;;
      *format=json*)
        printf '{"metadata": {"annotations": {"run.googleapis.com/urls": '
        printf '"[\\"https://__DET__\\",\\"https://__HASH__\\"]"}}, '
        printf '"status": {"url": "https://__DET__"}}\n' ;;
      *) echo "https://__DET__" ;;
    esac ;;
  *" run deploy "*) : >"$FAKE_LOG.deployed" ;;
esac
exit 0
"""

_FAKE_DOCKER = r"""#!/usr/bin/env bash
{ printf 'docker'; printf '\t%s' "$@"; printf '\n'; } >>"$FAKE_LOG"
if [[ "$1 $2" == "image inspect" ]]; then
  ref="${!#}"
  echo "elsewhere.example/mcp@sha256:$(printf '0%.0s' {1..64})"
  echo "${ref%:*}@sha256:$(printf '1%.0s' {1..64})"
fi
if [[ "$1" == "pull" && "${FAKE_PULL_FAIL:-0}" == 1 ]]; then
  echo "Error response from daemon: simulated pull failure" >&2
  exit 1
fi
# `docker run ... --entrypoint cat IMAGE PATH`: the index stats an image carries. An
# image named by digest is the one being served; one named by tag was just built.
if [[ "$1" == "run" ]]; then
  # Held in a variable: JSON written straight into ${VAR-default} would end the
  # expansion at its first closing brace.
  default_stats='__STATS__'
  ref="${@: -2:1}"
  if [[ "$ref" == *@sha256:* ]]; then
    stats="${FAKE_PREVIOUS_STATS-$default_stats}"
  else
    stats="${FAKE_NEW_STATS-$default_stats}"
  fi
  case "$stats" in
    MISSING)
      echo "cat: ${!#}: No such file or directory" >&2
      exit 1 ;;
    BROKEN)
      echo "docker: Error response from daemon: simulated failure" >&2
      exit 125 ;;
    *) printf '%s\n' "$stats" ;;
  esac
fi
exit 0
"""

_FAKE_CURL = r"""#!/usr/bin/env bash
{ printf 'curl'; printf '\t%s' "$@"; printf '\n'; } >>"$FAKE_LOG"
all=" $* "
# As Google's front end did on the first real deploy: a POST with no body has no
# Content-Length, the connection is dropped, and curl reports status 000.
if [[ "$all" == *" POST "* && "$all" != *" --data "* ]]; then
  printf '000'
  exit 0
fi
printf '%s' "${FAKE_HTTP_STATUS:-401}"
"""

_BASE_POLICY = {
    "version": 1,
    "etag": "BwXqwxkr40M=",
    "bindings": [{"role": "roles/owner", "members": ["user:owner@example.com"]}],
}
_AUDITED_POLICY = {
    **_BASE_POLICY,
    "auditConfigs": [
        {
            "service": "secretmanager.googleapis.com",
            "auditLogConfigs": [
                {"logType": "ADMIN_READ"},
                {"logType": "DATA_READ"},
                {"logType": "DATA_WRITE"},
            ],
        }
    ],
}


def _find_bash() -> str | None:
    """Locate a bash that can run the scripts with this machine's own file paths.

    On Windows a bare `bash` often resolves to the WSL launcher, which either has no
    distribution or sees a different filesystem, so Git's bash is looked for first and
    the launcher in System32 is never used.

    Returns:
        The path to a working bash, or None when there is none.
    """
    candidates: list[Path] = []
    if sys.platform == "win32":
        git = shutil.which("git")
        if git:
            for parent in Path(git).resolve().parents:
                candidates.append(parent / "bin" / "bash.exe")
    found = shutil.which("bash")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if not candidate.is_file() or "system32" in str(candidate).lower():
            continue
        try:
            probe = subprocess.run(
                [str(candidate), "-c", "echo ok"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "ok":
            return str(candidate)
    return None


BASH = _find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash (Git Bash on Windows)")


@dataclass
class Result:
    """The outcome of one script run.

    Attributes:
        returncode: The script's exit status.
        stdout: Everything it printed to standard output.
        stderr: Everything it printed to standard error.
        calls: One argv list per fake-tool invocation, tool name first, in order.
    """

    returncode: int
    stdout: str
    stderr: str
    calls: list[list[str]]

    @property
    def output(self) -> str:
        """Standard output and standard error together."""
        return self.stdout + self.stderr

    def tool(self, name: str) -> list[list[str]]:
        """The calls made to one tool, without the tool name."""
        return [call[1:] for call in self.calls if call[0] == name]

    def gcloud(self, *words: str) -> list[list[str]]:
        """The gcloud calls whose arguments start with `words`."""
        return [args for args in self.tool("gcloud") if args[: len(words)] == list(words)]


def _flag(args: list[str], name: str) -> str:
    """The value of `--name=value` in `args`.

    Raises:
        AssertionError: The flag is absent or given more than once.
    """
    values = [arg.split("=", 1)[1] for arg in args if arg.startswith(f"--{name}=")]
    assert len(values) == 1, f"expected exactly one --{name} in {args}"
    return values[0]


class Sandbox:
    """A directory of fake tools plus the log they write."""

    def __init__(self, root: Path) -> None:
        """Write the fake tools under `root`.

        Args:
            root: An empty directory owned by the test.
        """
        self.bin = root / "bin"
        self.bin.mkdir()
        self.log = root / "calls.log"
        self.policy = root / "policy.json"
        self.source = root / "source"
        self.source.mkdir()
        (self.source / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        replacements = {
            "__PROJECT__": PROJECT,
            "__PROJECT_NUMBER__": PROJECT_NUMBER,
            "__SENTINEL__": SENTINEL_TOKEN,
            "__DET__": DETERMINISTIC_HOST,
            "__HASH__": HASH_HOST,
            "__DEPLOYED_IMAGE__": DEPLOYED_IMAGE,
            "__STATS__": DEFAULT_STATS,
        }
        # Settings passed to the script as they are (no FAKE_ prefix), for the few
        # tests that stand in for a GitHub runner.
        self.extra_env: dict[str, str] = {}
        for name, body in (
            ("gcloud", _FAKE_GCLOUD),
            ("docker", _FAKE_DOCKER),
            ("curl", _FAKE_CURL),
        ):
            for marker, value in replacements.items():
                body = body.replace(marker, value)
            path = self.bin / name
            # newline="\n": a CRLF shebang line is exactly the failure .gitattributes prevents.
            path.write_text(body, encoding="utf-8", newline="\n")
            path.chmod(0o755)

    def run(self, script: Path, *args: str, state: str = "fresh", **fake: str) -> Result:
        """Run `script` with the fake tools first on PATH.

        Args:
            script: The script under test.
            *args: Its command-line arguments.
            state: `fresh` (no cloud resource exists) or `existing` (all of them do).
            **fake: Extra `FAKE_*` settings for the fake tools, without the prefix,
                for example `VERSIONS="1 2"` or `FAIL=" secrets list "`.

        Returns:
            The exit status, output and the calls the fake tools recorded.
        """
        self.policy.write_text(
            json.dumps(_AUDITED_POLICY if state == "existing" else _BASE_POLICY),
            encoding="utf-8",
        )
        # GITHUB_*: on a real runner the script would otherwise write these tests'
        # gate reports onto the CI run's own summary page.
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("PF_HELPER_", "GITHUB_"))
        }
        env.update(
            FAKE_LOG=self.log.as_posix(),
            FAKE_POLICY=self.policy.as_posix(),
            FAKE_STATE=state,
            FAKE_CONDITION=EXPECTED_CONDITION,
            PF_HELPER_GCP_SA_SETTLE_SECONDS="0",
            PF_HELPER_GCP_SMOKE_ATTEMPTS="1",
            PF_HELPER_GCP_SMOKE_WAIT_SECONDS="0",
        )
        env.update({f"FAKE_{key}": value for key, value in fake.items()})
        env.update(self.extra_env)
        # PATH is extended inside bash, from the working directory: Git Bash puts its
        # own tool directories ahead of an inherited PATH, and one of them holds a
        # real curl.
        completed = subprocess.run(
            [BASH, "-c", 'PATH="$PWD:$PATH" exec bash "$0" "$@"', script.as_posix(), *args],
            cwd=self.bin,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        calls: list[list[str]] = []
        if self.log.exists():
            for line in self.log.read_text(encoding="utf-8").splitlines():
                calls.append(line.split("\t"))
        return Result(completed.returncode, completed.stdout, completed.stderr, calls)

    def bootstrap(self, *args: str, state: str = "fresh", **fake: str) -> Result:
        """Run bootstrap.sh for the demo project."""
        return self.run(BOOTSTRAP, "--project", PROJECT, *args, state=state, **fake)

    def deploy(self, *args: str, state: str = "existing", **fake: str) -> Result:
        """Run deploy-mcp.sh for the demo project, building from a stub Dockerfile."""
        fake.setdefault("VERSIONS", "1")
        return self.run(
            DEPLOY_MCP,
            "--project",
            PROJECT,
            "--source",
            self.source.as_posix(),
            "--image-tag",
            "0123abc",
            *args,
            state=state,
            **fake,
        )

    def ci_deploy(self, *args: str, **fake: str) -> Result:
        """Run deploy-mcp.sh as the workflow does, against a service that exists."""
        fake.setdefault("SERVICE", "1")
        # No secret version exists as far as the pipeline can tell: it must not ask.
        fake.setdefault("VERSIONS", "")
        return self.deploy("--ci", "--project-number", PROJECT_NUMBER, *args, **fake)

    def written_policy(self) -> dict:
        """The IAM policy the script handed to `set-iam-policy`."""
        return json.loads(Path(f"{self.log}.policy").read_text(encoding="utf-8"))


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def _mutations(result: Result) -> list[list[str]]:
    """The gcloud calls that would change something in the cloud."""
    verbs = {"create", "create-oidc", "update-oidc", "enable", "enable-enforce", "deploy", "update"}
    verbs |= {"add-iam-policy-binding", "set-iam-policy", "add", "delete", "destroy"}
    changing = [args for args in result.tool("gcloud") if verbs & set(args[:5])]
    changing += [a for a in result.tool("gcloud") if a[:2] == ["auth", "configure-docker"]]
    return changing


def _condition_allows(condition: str, claims: dict[str, str]) -> bool:
    """Evaluate the provider's attribute condition against one token's claims.

    The condition uses only `==`, `&&`, `||` and parentheses, which read the same in
    Python once the two operators are renamed. A claim the token does not carry
    raises, and a condition that cannot be evaluated never accepts a token.
    """

    class Assertion:
        def __getattr__(self, name: str) -> str:
            return claims[name]

    expression = condition.replace("&&", " and ").replace("||", " or ")
    try:
        return bool(eval(expression, {"__builtins__": {}}, {"assertion": Assertion()}))  # noqa: S307
    except KeyError:
        return False


# --- the files themselves ----------------------------------------------------------


@pytest.mark.parametrize("script", [BOOTSTRAP, DEPLOY_MCP], ids=lambda p: p.name)
def test_script_parses_and_has_unix_line_endings(script: Path):
    data = script.read_bytes()
    assert data.startswith(b"#!/usr/bin/env bash\n")
    assert b"\r" not in data, "a CRLF shell script fails on Linux; see .gitattributes"
    assert b"set -euo pipefail" in data
    checked = subprocess.run([BASH, "-n", script.as_posix()], capture_output=True, check=False)
    assert checked.returncode == 0, checked.stderr.decode()


def test_gitattributes_forces_lf_for_shell_scripts():
    rules = (REPO / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "*.sh text eol=lf" in rules


# --- bootstrap.sh: interface ---------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--stage", "all"], "--project is required"),
        (["--project", PROJECT], "--stage is required"),
        (["--project", PROJECT, "--stage", "everything"], "unknown stage"),
        (["--project", PROJECT, "--stage", "all", "--frobnicate"], "unknown argument"),
    ],
)
def test_bootstrap_rejects_bad_arguments_with_one_line(sandbox: Sandbox, args, message):
    result = sandbox.run(BOOTSTRAP, *args)
    assert result.returncode != 0
    assert message in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1
    assert result.calls == []


def test_bootstrap_bot_stage_refuses_and_touches_nothing(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "bot")
    assert result.returncode != 0
    assert "not implemented" in result.stderr
    assert "Phase 5" in result.stderr
    assert result.calls == []


def test_bootstrap_dry_run_calls_nothing_and_prints_the_plan(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "all", "--dry-run")
    assert result.returncode == 0, result.output
    assert result.calls == []
    for expected in (
        "gcloud services enable",
        "gcloud artifacts repositories create pf-helper",
        "gcloud billing budgets create",
        "gcloud projects set-iam-policy",
        "gcloud iam service-accounts create pf-helper-mcp",
        "gcloud secrets create mcp-access-token",
        "gcloud iam service-accounts create pf-helper-deploy",
        "gcloud iam workload-identity-pools create pf-helper-github",
        "providers create-oidc github-actions",
    ):
        assert expected in result.stdout


@pytest.mark.parametrize(
    ("fake", "remedy"),
    [
        ({"LOGGED_IN": "0"}, "gcloud auth login"),
        ({"PROJECT_MISSING": "1"}, "gcloud projects list"),
        ({"BILLING": "False"}, "link a billing account"),
    ],
)
def test_bootstrap_preflight_stops_with_a_remedy(sandbox: Sandbox, fake, remedy):
    result = sandbox.bootstrap("--stage", "all", **fake)
    assert result.returncode != 0
    # gcloud's own complaint may come first; the script adds exactly one line of its own.
    (own,) = [line for line in result.stderr.splitlines() if line.startswith("error:")]
    assert remedy in own
    assert _mutations(result) == []


# --- bootstrap.sh: what it creates ---------------------------------------------------


def test_bootstrap_on_an_empty_project_creates_everything(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "all")
    assert result.returncode == 0, result.output

    (enable,) = result.gcloud("services", "enable")
    for api in ("run.googleapis.com", "secretmanager.googleapis.com", "sts.googleapis.com"):
        assert api in enable

    (repo,) = result.gcloud("artifacts", "repositories", "create")
    assert repo[3] == "pf-helper"
    assert _flag(repo, "repository-format") == "docker"
    assert _flag(repo, "location") == REGION

    (budget,) = result.gcloud("billing", "budgets", "create")
    assert _flag(budget, "billing-account") == "000000-AAAAAA-111111"
    assert _flag(budget, "budget-amount") == "10USD"
    # Scoped to this project: the billing account may pay for unrelated projects,
    # and their spending must not count toward this budget.
    assert _flag(budget, "filter-projects") == f"projects/{PROJECT}"
    assert PROJECT in _flag(budget, "display-name")
    assert _flag(budget, "calendar-period") == "month"
    # Default recipients (the billing account's admins and users) stay on, and no
    # address or channel is needed.
    assert "--disable-default-iam-recipients" not in budget
    assert not any("notification" in arg for arg in budget)
    thresholds = [arg for arg in budget if arg.startswith("--threshold-rule=")]
    assert thresholds == [
        "--threshold-rule=percent=0.5",
        "--threshold-rule=percent=0.9",
        "--threshold-rule=percent=1.0",
    ]

    created_accounts = [args[3] for args in result.gcloud("iam", "service-accounts", "create")]
    assert created_accounts == ["pf-helper-mcp", "pf-helper-deploy"]
    assert len(result.gcloud("iam", "workload-identity-pools", "create")) == 1
    assert len(result.gcloud("iam", "workload-identity-pools", "providers", "create-oidc")) == 1
    # Nothing relies on whichever project gcloud happens to have configured.
    assert all(any(PROJECT in arg for arg in args) for args in _mutations(result))


def test_bootstrap_creates_the_secret_empty_and_never_touches_a_value(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "all")
    assert result.returncode == 0, result.output

    (secret,) = result.gcloud("secrets", "create")
    assert secret[2] == "mcp-access-token"
    assert not any(arg.startswith("--data-file") for arg in secret)
    assert result.gcloud("secrets", "versions") == []
    assert SENTINEL_TOKEN not in result.output

    # The owner is told how to enter it, piped from a generator so it is never typed.
    assert "openssl rand -hex 32" in result.stdout
    assert f"gcloud secrets versions add mcp-access-token --data-file=- --project={PROJECT}" in (
        result.stdout
    )


def test_bootstrap_audit_log_edit_keeps_bindings_and_etag(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "base")
    assert result.returncode == 0, result.output

    policy = sandbox.written_policy()
    # Losing either of these on the way through would lock the owner out of the project.
    assert policy["bindings"] == _BASE_POLICY["bindings"]
    assert policy["etag"] == _BASE_POLICY["etag"]
    (config,) = policy["auditConfigs"]
    assert config["service"] == "secretmanager.googleapis.com"
    assert {entry["logType"] for entry in config["auditLogConfigs"]} == {
        "ADMIN_READ",
        "DATA_READ",
        "DATA_WRITE",
    }


def test_bootstrap_refuses_to_write_back_a_policy_without_bindings(sandbox: Sandbox):
    broken = sandbox.policy.parent / "broken.json"
    broken.write_text(json.dumps({"etag": "abc"}), encoding="utf-8")
    result = sandbox.bootstrap("--stage", "base", POLICY=broken.as_posix())
    assert result.returncode != 0
    assert "refusing to write it back" in result.stderr
    assert result.gcloud("projects", "set-iam-policy") == []


def test_bootstrap_second_run_creates_nothing(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "all", state="existing", SERVICE="1")
    assert result.returncode == 0, result.output

    changing = _mutations(result)
    # Enabling an API that is on, and adding a binding that is there, change nothing;
    # everything else must have been skipped.
    assert {" ".join(args[:2]) for args in changing if "add-iam-policy-binding" not in args} == {
        "services enable"
    }
    assert not any("create" in arg for args in result.tool("gcloud") for arg in args[:5])
    assert result.gcloud("projects", "set-iam-policy") == []


def test_bootstrap_stops_on_an_error_that_is_not_already_exists(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "all", FAIL=" artifacts repositories list ")
    assert result.returncode != 0
    assert "could not list" in result.stderr
    # A failed lookup must not be read as "absent" and followed by a create.
    assert result.gcloud("artifacts", "repositories", "create") == []
    assert result.gcloud("iam", "service-accounts", "create") == []


def test_a_new_pool_is_not_asked_for_its_providers(sandbox: Sandbox):
    # Seen on the first real run: listing the providers of a pool created seconds
    # earlier answers NOT_FOUND, which stopped the script half-way through.
    result = sandbox.bootstrap("--stage", "deploy")
    assert result.returncode == 0, result.output
    assert result.gcloud("iam", "workload-identity-pools", "providers", "list") == []
    assert len(result.gcloud("iam", "workload-identity-pools", "providers", "create-oidc")) == 1


def test_provider_create_is_retried_while_the_new_pool_settles(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "deploy", PROVIDER_LAG="2")
    assert result.returncode == 0, result.output
    assert len(result.gcloud("iam", "workload-identity-pools", "providers", "create-oidc")) == 3
    # The pool right is still granted afterwards.
    assert any(
        "roles/iam.workloadIdentityUser" in " ".join(args)
        for args in result.gcloud("iam", "service-accounts", "add-iam-policy-binding")
    )


def test_provider_create_gives_up_when_the_pool_never_appears(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "deploy", PROVIDER_LAG="99")
    assert result.returncode != 0
    assert "re-run" in result.stderr
    assert "Done." not in result.stdout


def test_bootstrap_stops_when_a_create_fails(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "all", FAIL=" secrets create ")
    assert result.returncode != 0
    assert result.gcloud("secrets", "add-iam-policy-binding") == []
    assert "Done." not in result.stdout


def test_bootstrap_skip_flags_leave_budget_and_audit_logs_alone(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "base", "--skip-budget", "--skip-audit-logs")
    assert result.returncode == 0, result.output
    assert result.gcloud("billing", "budgets") == []
    assert result.gcloud("projects", "get-iam-policy") == []
    assert result.gcloud("projects", "set-iam-policy") == []


# --- bootstrap.sh: the service-account key policy ------------------------------------


def test_bootstrap_without_an_organization_notes_it_and_carries_on(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "base", "--enforce-no-sa-keys")
    assert result.returncode == 0, result.output
    assert "not in an organization" in result.stdout
    assert result.gcloud("resource-manager") == []


def test_bootstrap_in_an_organization_enforces_only_when_asked(sandbox: Sandbox):
    untouched = sandbox.bootstrap("--stage", "base", PARENT="organization")
    assert untouched.returncode == 0, untouched.output
    assert untouched.gcloud("resource-manager") == []
    assert "--enforce-no-sa-keys" in untouched.stdout

    sandbox.log.unlink()
    enforced = sandbox.bootstrap("--stage", "base", "--enforce-no-sa-keys", PARENT="folder")
    assert enforced.returncode == 0, enforced.output
    (call,) = enforced.gcloud("resource-manager", "org-policies", "enable-enforce")
    assert "iam.disableServiceAccountKeyCreation" in call
    assert f"--project={PROJECT}" in call


# --- bootstrap.sh: who may do what ---------------------------------------------------


def _bindings(result: Result) -> list[tuple[str, str, str, str]]:
    """Every IAM grant made, as (resource kind, resource, member, role)."""
    grants = []
    for args in result.tool("gcloud"):
        if "add-iam-policy-binding" not in args:
            continue
        position = args.index("add-iam-policy-binding")
        kind = " ".join(args[:position])
        grants.append((kind, args[position + 1], _flag(args, "member"), _flag(args, "role")))
    return grants


@pytest.mark.parametrize("state", ["fresh", "existing"])
def test_deploy_identity_holds_single_resource_roles_and_no_secret_access(
    sandbox: Sandbox, state: str
):
    result = sandbox.bootstrap("--stage", "all", state=state, SERVICE="1")
    assert result.returncode == 0, result.output

    grants = _bindings(result)
    # No grant of any kind is made on the project itself.
    assert all(kind != "projects" for kind, *_ in grants)
    assert result.gcloud("projects", "add-iam-policy-binding") == []

    deploy_grants = {(k, r, role) for k, r, member, role in grants if "pf-helper-deploy" in member}
    assert deploy_grants == {
        ("artifacts repositories", "pf-helper", "roles/artifactregistry.writer"),
        ("iam service-accounts", MCP_SA, "roles/iam.serviceAccountUser"),
        ("run services", "pf-helper-mcp", "roles/run.developer"),
    }
    assert not any("secret" in role.lower() for _, _, role in deploy_grants)

    secret_grants = [(r, member, role) for kind, r, member, role in grants if kind == "secrets"]
    assert secret_grants == [
        ("mcp-access-token", f"serviceAccount:{MCP_SA}", "roles/secretmanager.secretAccessor")
    ]


def test_only_the_deploy_identity_can_be_impersonated_through_the_pool(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "deploy")
    assert result.returncode == 0, result.output

    federated = [grant for grant in _bindings(result) if grant[2].startswith("principal")]
    assert federated == [
        (
            "iam service-accounts",
            DEPLOY_SA,
            f"principalSet://iam.googleapis.com/projects/{PROJECT_NUMBER}/locations/global/"
            f"workloadIdentityPools/pf-helper-github/attribute.repository_id/{REPOSITORY_ID}",
            "roles/iam.workloadIdentityUser",
        )
    ]


def test_service_level_grant_waits_for_the_service_to_exist(sandbox: Sandbox):
    before = sandbox.bootstrap("--stage", "deploy")
    assert before.returncode == 0, before.output
    assert before.gcloud("run", "services", "add-iam-policy-binding") == []
    assert "does not exist yet" in before.stdout
    assert "--stage deploy" in before.stdout

    sandbox.log.unlink()
    after = sandbox.bootstrap("--stage", "deploy", state="existing", SERVICE="1")
    assert after.returncode == 0, after.output
    (grant,) = after.gcloud("run", "services", "add-iam-policy-binding")
    assert grant[3] == "pf-helper-mcp"
    assert _flag(grant, "region") == REGION


# --- bootstrap.sh: the GitHub trust condition ----------------------------------------


def test_github_provider_is_created_with_the_pinned_condition(sandbox: Sandbox):
    result = sandbox.bootstrap("--stage", "deploy")
    assert result.returncode == 0, result.output

    (provider,) = result.gcloud("iam", "workload-identity-pools", "providers", "create-oidc")
    assert provider[4] == "github-actions"
    assert _flag(provider, "issuer-uri") == "https://token.actions.githubusercontent.com"
    assert _flag(provider, "workload-identity-pool") == "pf-helper-github"

    condition = _flag(provider, "attribute-condition")
    assert condition == EXPECTED_CONDITION
    assert f"'{REPOSITORY_ID}'" in condition
    assert "'refs/heads/main'" in condition
    assert "'production'" in condition
    assert (
        "assertion.environment == 'production-refresh' && assertion.event_name == 'schedule'"
        in (condition)
    )

    mapping = dict(pair.split("=", 1) for pair in _flag(provider, "attribute-mapping").split(","))
    assert mapping["google.subject"] == "assertion.sub"
    # The impersonation grant is on this attribute, so it has to be mapped.
    assert mapping["attribute.repository_id"] == "assertion.repository_id"
    for claim in ("ref", "environment", "event_name"):
        assert mapping[f"attribute.{claim}"] == f"assertion.{claim}"


_GOOD = {
    "repository_id": REPOSITORY_ID,
    "ref": "refs/heads/main",
    "environment": "production",
    "event_name": "push",
}


@pytest.mark.parametrize(
    ("change", "allowed"),
    [
        ({}, True),
        ({"event_name": "workflow_dispatch"}, True),
        ({"environment": "production-refresh", "event_name": "schedule"}, True),
        # The unattended environment must not accept a code deploy.
        ({"environment": "production-refresh", "event_name": "push"}, False),
        ({"environment": "production-refresh", "event_name": "workflow_dispatch"}, False),
        ({"repository_id": "999"}, False),
        ({"ref": "refs/heads/feature"}, False),
        ({"ref": "refs/pull/7/merge"}, False),
        ({"environment": "staging"}, False),
        ({"environment": None}, False),
    ],
)
def test_github_condition_accepts_only_approved_deploys(change: dict, allowed: bool):
    claims = {key: value for key, value in {**_GOOD, **change}.items() if value is not None}
    assert _condition_allows(EXPECTED_CONDITION, claims) is allowed


def test_a_provider_with_a_changed_condition_is_put_back(sandbox: Sandbox):
    result = sandbox.bootstrap(
        "--stage",
        "deploy",
        state="existing",
        CONDITION="assertion.repository_owner == 'someone'",
    )
    assert result.returncode == 0, result.output
    (update,) = result.gcloud("iam", "workload-identity-pools", "providers", "update-oidc")
    assert _flag(update, "attribute-condition") == EXPECTED_CONDITION
    assert result.gcloud("iam", "workload-identity-pools", "providers", "create-oidc") == []


# --- deploy-mcp.sh -------------------------------------------------------------------


def test_deploy_requires_a_project(sandbox: Sandbox):
    result = sandbox.run(DEPLOY_MCP)
    assert result.returncode != 0
    assert "--project is required" in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1
    assert result.calls == []


def test_deploy_dry_run_calls_nothing(sandbox: Sandbox):
    result = sandbox.deploy("--dry-run")
    assert result.returncode == 0, result.output
    assert result.calls == []
    assert "docker build" in result.stdout
    assert "gcloud run deploy pf-helper-mcp" in result.stdout


def test_first_deploy_is_pinned_locked_down_and_host_checked(sandbox: Sandbox):
    # Versions arrive unordered and in both of gcloud's spellings.
    versions = f"1 projects/{PROJECT_NUMBER}/secrets/mcp-access-token/versions/3 2"
    result = sandbox.deploy(VERSIONS=versions)
    assert result.returncode == 0, result.output

    image = f"{REGION}-docker.pkg.dev/{PROJECT}/pf-helper/mcp"
    (build,) = [args for args in result.tool("docker") if args[0] == "build"]
    assert build[build.index("--target") + 1] == "mcp"
    assert build[build.index("-t") + 1] == f"{image}:0123abc"
    # A new value each time, or Docker ships the cached index from the last build.
    cache_bust = build[build.index("--build-arg") + 1]
    assert cache_bust.startswith("INDEX_CACHE_BUST=")
    assert cache_bust.removeprefix("INDEX_CACHE_BUST=").isdigit()
    assert ["push", f"{image}:0123abc"] in result.tool("docker")

    (deploy,) = result.gcloud("run", "deploy")
    assert deploy[2] == "pf-helper-mcp"
    # By digest, and the digest of this repository rather than the first one listed.
    assert _flag(deploy, "image") == f"{image}@sha256:{'1' * 64}"
    assert _flag(deploy, "region") == REGION
    assert _flag(deploy, "service-account") == MCP_SA
    assert _flag(deploy, "max-instances") == "1"
    assert _flag(deploy, "min-instances") == "0"
    assert _flag(deploy, "cpu") == "1"
    assert _flag(deploy, "memory") == "512Mi"
    assert "--cpu-throttling" in deploy
    assert "--allow-unauthenticated" in deploy
    assert _flag(deploy, "update-secrets") == "PF_HELPER_MCP_TOKEN=mcp-access-token:3"
    assert "latest" not in " ".join(deploy)
    # The image's own command binds 0.0.0.0 on $PORT; overriding it here would let
    # the two drift apart.
    assert not any(arg.startswith(("--command", "--args", "--port")) for arg in deploy)

    # Step one: the hostname that is known before the service exists.
    assert _flag(deploy, "update-env-vars") == (
        f"^@^PF_HELPER_MCP_ALLOWED_HOSTS={DETERMINISTIC_HOST}"
    )
    # Step two: every hostname the service reports once it does.
    (update,) = result.gcloud("run", "services", "update")
    hosts = _flag(update, "update-env-vars").removeprefix("^@^PF_HELPER_MCP_ALLOWED_HOSTS=")
    assert set(hosts.split(",")) == {DETERMINISTIC_HOST, HASH_HOST}

    methods = [args[args.index("--request") + 1] for args in result.tool("curl")]
    assert methods == ["POST", "GET"]
    assert all(args[-1] == f"https://{DETERMINISTIC_HOST}/mcp" for args in result.tool("curl"))
    assert not any("Authorization" in arg for args in result.tool("curl") for arg in args)
    # The POST carries a body: without one the request never reaches the container.
    (post,) = [args for args in result.tool("curl") if "POST" in args]
    assert post[post.index("--data") + 1] == "{}"

    assert (
        f"claude mcp add --transport http pf-helper https://{DETERMINISTIC_HOST}/mcp "
        '--header "Authorization: Bearer <token>"'
    ) in result.stdout


def test_redeploy_sets_every_hostname_in_one_revision(sandbox: Sandbox):
    result = sandbox.deploy(SERVICE="1")
    assert result.returncode == 0, result.output
    (deploy,) = result.gcloud("run", "deploy")
    hosts = _flag(deploy, "update-env-vars").removeprefix("^@^PF_HELPER_MCP_ALLOWED_HOSTS=")
    assert set(hosts.split(",")) == {DETERMINISTIC_HOST, HASH_HOST}
    assert result.gcloud("run", "services", "update") == []


def test_deploy_never_reads_or_prints_the_token(sandbox: Sandbox):
    result = sandbox.deploy()
    assert result.returncode == 0, result.output
    assert result.gcloud("secrets", "versions", "access") == []
    assert SENTINEL_TOKEN not in result.output
    assert not any(SENTINEL_TOKEN in arg for call in result.calls for arg in call)
    # The only secret-related calls name the secret and ask which versions exist.
    assert [args[:3] for args in result.gcloud("secrets")] == [["secrets", "versions", "list"]]


def test_deploy_stops_before_building_when_no_token_was_entered(sandbox: Sandbox):
    result = sandbox.deploy(VERSIONS="")
    assert result.returncode != 0
    assert "no enabled version" in result.stderr
    assert not any(args[0] in {"build", "push"} for args in result.tool("docker"))
    assert result.gcloud("run", "deploy") == []


def test_deploy_fails_when_an_unauthenticated_request_is_let_in(sandbox: Sandbox):
    result = sandbox.deploy(HTTP_STATUS="200")
    assert result.returncode != 0
    assert "expected 401" in result.stderr
    assert "claude mcp add" not in result.stdout


def test_deploy_needs_a_dockerfile(sandbox: Sandbox):
    (sandbox.source / "Dockerfile").unlink()
    result = sandbox.deploy()
    assert result.returncode != 0
    assert "no Dockerfile" in result.stderr
    assert _mutations(result) == []


def test_deploy_can_use_the_recommended_public_access_form(sandbox: Sandbox):
    result = sandbox.deploy("--public-access", "no-invoker-check")
    assert result.returncode == 0, result.output
    (deploy,) = result.gcloud("run", "deploy")
    assert "--no-invoker-iam-check" in deploy
    assert "--allow-unauthenticated" not in deploy
