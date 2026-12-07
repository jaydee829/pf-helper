"""The security-relevant shape of the deploy workflow, pinned.

`.github/workflows/deploy.yml` is what stands between a merge and the live service, and
its protections are easy to loosen by accident: a job moved to the other environment, a
`pull_request` trigger added "to test it", an action bumped to a tag. Each rule below
is checked on the real files, and then on deliberately loosened copies so that a rule
which has stopped checking anything is noticed too.

The project has no YAML parser among its dependencies, so the files are read as text:
by indentation for the few blocks that matter, and by pattern for everything else. The
workflow is written plainly enough for that (block style, one key per line), and
`test_the_reader_understands_the_real_files` fails if that stops being true.

The last test joins the two halves: for each way the workflow can start, the job that
runs and the environment it names are fed to the Workload Identity condition from
`deploy/gcp/bootstrap.sh`, so the GitHub side and the Google side cannot drift apart.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.test_deploy_gcp import EXPECTED_CONDITION, REPOSITORY_ID, _condition_allows

REPO = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO / ".github" / "workflows" / "deploy.yml"
ACTION_PATH = REPO / ".github" / "actions" / "deploy-mcp" / "action.yml"

# job -> (environment, the events it may run on)
EXPECTED_JOBS = {
    "deploy": ("production", {"push", "workflow_dispatch"}),
    "refresh": ("production-refresh", {"schedule"}),
}
EVENTS = ("push", "schedule", "workflow_dispatch", "pull_request", "pull_request_target")
PINNED_USE = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)


def _code(text: str) -> str:
    """The text without comments, so that prose about a rule cannot satisfy or break it."""
    lines = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        lines.append(re.sub(r"\s+#\s.*$", "", line))
    return "\n".join(lines)


def _block(text: str, key: str, indent: int) -> list[str] | None:
    """The lines nested under `key:` at `indent` spaces, or None when the key is absent."""
    lines = _code(text).splitlines()
    prefix = " " * indent + key + ":"
    for start, line in enumerate(lines):
        if line == prefix or line.startswith(prefix + " "):
            body = []
            for following in lines[start + 1 :]:
                if following.strip() and len(following) - len(following.lstrip()) <= indent:
                    break
                body.append(following)
            return body
    return None


def _keys(block: list[str] | None, indent: int) -> set[str]:
    """The mapping keys written at exactly `indent` spaces in `block`."""
    found = set()
    for line in block or []:
        match = re.match(rf"^ {{{indent}}}([\w.-]+):", line)
        if match:
            found.add(match.group(1))
    return found


def _scalar(text: str, key: str, indent: int) -> str | None:
    """The value written on the same line as `key:` at `indent` spaces."""
    for line in _code(text).splitlines():
        match = re.match(rf"^ {{{indent}}}{re.escape(key)}:\s*(.*)$", line)
        if match:
            return match.group(1).strip()
    return None


def _job(text: str, name: str) -> str:
    """One job's block as text, dedented so its keys sit at column 0."""
    block = _block(text, name, 2) or []
    return "\n".join(line[4:] for line in block)


def _job_if(job: str) -> str:
    """A job's `if:` expression on one line (it is written folded, over several)."""
    inline = _scalar(job, "if", 0) or ""
    if inline not in {">-", ">", "|"}:
        return inline
    return " ".join(line.strip() for line in _block(job, "if", 0) or [])


def _if_allows(
    expression: str, event: str, ref: str = "refs/heads/main", enabled: str = "true"
) -> bool:
    """Evaluate a job's `if:` for one event, the way `_condition_allows` reads Google's.

    The expressions use only `==`, `!=`, `&&`, `github.<name>` and `vars.<name>`, which
    read the same in Python once `&&` is renamed. Anything else raises, and the test
    fails. `enabled` is the owner's on/off variable; GitHub reads an unset one as "".
    """

    class Github:
        event_name = event
        repository_id = REPOSITORY_ID

    class Vars:
        PF_HELPER_DEPLOY_ENABLED = enabled

    Github.ref = ref
    python = expression.replace("&&", " and ").replace("||", " or ")
    names = {"github": Github, "vars": Vars}
    return bool(eval(python, {"__builtins__": {}}, names))  # noqa: S307


def _run_scripts(text: str) -> list[str]:
    """The body of every `run:` step."""
    lines = _code(text).splitlines()
    scripts = []
    for start, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run:\s*(.*)$", line)
        if not match:
            continue
        indent = len(line) - len(line.lstrip())
        body = [match.group(2)]
        for following in lines[start + 1 :]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        scripts.append("\n".join(body))
    return scripts


def problems(workflow: str, action: str) -> list[str]:
    """Every way the two files fall short of the deploy protections.

    Args:
        workflow: The text of `.github/workflows/deploy.yml`.
        action: The text of `.github/actions/deploy-mcp/action.yml`.

    Returns:
        One line per broken rule; empty when the files are as they should be.
    """
    found: list[str] = []
    code = _code(workflow)
    both = code + "\n" + _code(action)

    # Triggers: a pull request must never be able to start this workflow, and neither
    # must another workflow.
    triggers = _keys(_block(workflow, "on", 0), 2)
    if triggers != {"push", "schedule", "workflow_dispatch"}:
        found.append(f"triggers are {sorted(triggers)}")
    for banned in ("pull_request", "workflow_run", "workflow_call", "issue_comment"):
        if banned in both:
            found.append(f"mentions {banned}")
    push = "\n".join(_block(workflow, "push", 2) or [])
    if not re.search(r"^\s+branches: \[main\]$", push, re.MULTILINE):
        found.append("push is not limited to the main branch")
    if "branches-ignore" in code or "tags:" in push:
        found.append("push has a branch or tag filter other than `branches: [main]`")

    # Permissions: none by default, and exactly two for a job that deploys.
    if _scalar(workflow, "permissions", 0) != "{}":
        found.append("top-level permissions are not `{}`")
    if "write-all" in both or "read-all" in both:
        found.append("a blanket permission is used")

    if _scalar(workflow, "cancel-in-progress", 2) != "false":
        found.append("a running deploy could be cancelled part-way")
    group = _scalar(workflow, "group", 2) or ""
    if not group or "${{" in group:
        found.append("the concurrency group is missing or varies between runs")

    jobs = _keys(_block(workflow, "jobs", 0), 2)
    if jobs != set(EXPECTED_JOBS):
        found.append(f"jobs are {sorted(jobs)}; update EXPECTED_JOBS and its reasoning")
    for name, (environment, events) in EXPECTED_JOBS.items():
        job = _job(workflow, name)
        if _scalar(job, "environment", 0) != environment:
            found.append(f"job {name}: environment is not the literal `{environment}`")
        permissions = {line.strip() for line in _block(job, "permissions", 0) or [] if line.strip()}
        if permissions != {"contents: read", "id-token: write"}:
            found.append(f"job {name}: permissions are {sorted(permissions)}")
        if "concurrency" in _keys(job.splitlines(), 0):
            found.append(f"job {name}: overrides the workflow's concurrency group")
        if "continue-on-error" in job:
            found.append(f"job {name}: a failing step could be ignored")
        condition = _job_if(job)
        try:
            runs_on = {event for event in EVENTS if _if_allows(condition, event)}
            off_main = any(_if_allows(condition, event, "refs/heads/other") for event in EVENTS)
            unarmed = any(_if_allows(condition, event, enabled="") for event in EVENTS)
        except Exception as exc:  # noqa: BLE001 - any unreadable condition is a finding
            found.append(f"job {name}: `if:` could not be evaluated ({exc!r}): {condition}")
            continue
        if runs_on != events:
            found.append(f"job {name}: runs on {sorted(runs_on)}, expected {sorted(events)}")
        if off_main:
            found.append(f"job {name}: can run from a branch other than main")
        if unarmed:
            found.append(f"job {name}: runs before the owner has switched deploys on")
        if f"github.repository_id == '{REPOSITORY_ID}'" not in condition:
            found.append(f"job {name}: is not limited to this repository's numeric ID")
        if "persist-credentials: false" not in job:
            found.append(f"job {name}: checkout leaves a token in the working tree")
        if "index-gate: enforce" not in job and name == "refresh":
            found.append("job refresh: the unattended run does not enforce the index gate")

    # Supply chain: every action is this repository's own or pinned to a commit.
    for line in both.splitlines():
        if not re.match(r"^\s*(- )?uses:", line):
            continue
        target = line.split("uses:", 1)[1].strip()
        if target.startswith("./"):
            continue
        raw = next(raw for raw in (workflow + "\n" + action).splitlines() if target in raw)
        if not PINNED_USE.match(raw.split("uses:", 1)[1].strip()):
            found.append(f"action not pinned to a full commit SHA with its version: {target}")

    # Nothing secret, and no long-lived credential.
    for banned in ("secrets", "credentials_json", "token_format", "access_token", "GITHUB_TOKEN"):
        if banned in both:
            found.append(f"mentions {banned}")
    for expression in EXPRESSION.findall(both):
        contexts = set(re.findall(r"\b([a-z_]+)\.[\w-]+", re.sub(r"'[^']*'", "", expression)))
        if not contexts <= {"vars", "inputs", "github"}:
            found.append(f"expression reads an unexpected context: {expression.strip()}")

    # Script injection: values reach a script through `env:`, never as script text.
    for script in _run_scripts(workflow) + _run_scripts(action):
        if "${{" in script:
            found.append(f"a run script interpolates an expression: {script.strip()[:60]}")

    # The pipeline deploys through the reviewed script, in pipeline mode, and never
    # touches who may call the service.
    scripts = "\n".join(_run_scripts(action))
    if not re.search(r"deploy/gcp/deploy-mcp\.sh --ci\b", scripts):
        found.append("the action does not run deploy-mcp.sh --ci")
    for banned in ("--public-access", "--allow-unauthenticated", "--no-invoker-iam-check"):
        if banned in both:
            found.append(f"the pipeline passes {banned}")
    if re.search(r"index-gate\s+\"?off", both) or "--allow-dirty" in both:
        found.append("the pipeline can skip the index gate or build a dirty tree")
    if "gcloud" in "\n".join(_run_scripts(workflow)) or re.search(r"^\s*gcloud ", scripts, re.M):
        found.append("a run script calls gcloud itself instead of going through deploy-mcp.sh")
    return found


@pytest.fixture(scope="module")
def workflow() -> str:
    return WORKFLOW_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def action() -> str:
    return ACTION_PATH.read_text(encoding="utf-8")


def test_the_reader_understands_the_real_files(workflow: str, action: str):
    # If these fail, the text reader has lost track of the file's layout and the rules
    # below would be checking nothing.
    assert _keys(_block(workflow, "jobs", 0), 2) == set(EXPECTED_JOBS)
    assert _scalar(_job(workflow, "deploy"), "environment", 0) == "production"
    assert "github.event_name == 'push'" in _job_if(_job(workflow, "deploy"))
    assert len(_run_scripts(action)) == 2
    assert any("deploy-mcp.sh" in script for script in _run_scripts(action))
    uses = [line for line in _code(workflow + "\n" + action).splitlines() if "uses:" in line]
    assert len(uses) == 6


def test_the_deploy_workflow_keeps_its_protections(workflow: str, action: str):
    assert problems(workflow, action) == []


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request:\n", "pull_request"),
        (
            "  workflow_dispatch:\n",
            "  workflow_dispatch:\n  pull_request_target:\n",
            "pull_request",
        ),
        ("    branches: [main]\n", "    branches: [main, staging]\n", "main branch"),
        ("permissions: {}\n", "permissions: write-all\n", "permissions"),
        (
            "      id-token: write\n",
            "      id-token: write\n      packages: write\n",
            "permissions",
        ),
        ("  cancel-in-progress: false", "  cancel-in-progress: true", "cancelled"),
        (
            "    environment: production-refresh\n",
            "    environment: production\n",
            "job refresh: environment",
        ),
        (
            "    environment: production\n",
            "    environment: ${{ inputs.environment }}\n",
            "job deploy: environment",
        ),
        (
            "      github.event_name == 'schedule'\n",
            "      github.event_name != 'pull_request'\n",
            "job refresh: runs on",
        ),
        (
            "      && github.ref == 'refs/heads/main'\n",
            "",
            "can run from a branch other than main",
        ),
        (
            # Harmless today, with no such trigger; one added trigger away from not being.
            "      (github.event_name == 'push' || github.event_name == 'workflow_dispatch')\n",
            "      github.event_name != 'schedule'\n",
            "job deploy: runs on",
        ),
        ("      && github.repository_id == '1254069261'\n", "", "numeric ID"),
        ("      && vars.PF_HELPER_DEPLOY_ENABLED == 'true'\n", "", "switched deploys on"),
        ("@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", "@v7", "not pinned"),
        ("@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", "@3d3c42e # v7.0.1", "not pinned"),
        ("          persist-credentials: false\n", "", "checkout leaves a token"),
        (
            "${{ vars.GCP_DEPLOY_SERVICE_ACCOUNT }}",
            "${{ secrets.GCP_DEPLOY_SERVICE_ACCOUNT }}",
            "secrets",
        ),
        ("          index-gate: enforce\n", "          index-gate: warn\n", "job refresh"),
    ],
)
def test_a_loosened_workflow_is_caught(workflow: str, action: str, old: str, new: str, expected):
    assert old in workflow, "the workflow no longer contains the text this case edits"
    loosened = workflow.replace(old, new)
    assert any(expected in problem for problem in problems(loosened, action)), problems(
        loosened, action
    )


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            "@7c6bc770dae815cd3e89ee6cdf493a5fab2cc093 # v3.0.0",
            "@v3",
            "not pinned",
        ),
        (
            "service_account: ${{ inputs.service-account }}",
            "credentials_json: ${{ inputs.service-account }}",
            "credentials_json",
        ),
        ("deploy-mcp.sh --ci \\", "deploy-mcp.sh \\", "does not run deploy-mcp.sh --ci"),
        ('--index-gate "$INDEX_GATE"', "--index-gate ${{ inputs.index-gate }}", "interpolates"),
        ('--index-gate "$INDEX_GATE"', "--index-gate off", "skip the index gate"),
        (
            '--image-tag "$tag" \\',
            '--image-tag "$tag" --public-access no-invoker-check \\',
            "--public-access",
        ),
    ],
)
def test_a_loosened_action_is_caught(workflow: str, action: str, old: str, new: str, expected):
    assert old in action, "the action no longer contains the text this case edits"
    loosened = action.replace(old, new)
    assert any(expected in problem for problem in problems(workflow, loosened)), problems(
        workflow, loosened
    )


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "schedule"])
def test_github_and_google_agree_on_who_may_deploy(workflow: str, event: str):
    # The job that runs for this event, with the environment it names, must be one
    # Google accepts...
    running = [name for name in EXPECTED_JOBS if _if_allows(_job_if(_job(workflow, name)), event)]
    assert len(running) == 1, f"{event} starts {running}"
    environment = _scalar(_job(workflow, running[0]), "environment", 0)
    claims = {
        "repository_id": REPOSITORY_ID,
        "ref": "refs/heads/main",
        "environment": environment,
        "event_name": event,
    }
    assert _condition_allows(EXPECTED_CONDITION, claims)

    # ...and the unattended environment must be refused for every run a person or a
    # push started, whatever the workflow file says by then.
    unattended = {**claims, "environment": "production-refresh"}
    assert _condition_allows(EXPECTED_CONDITION, unattended) is (event == "schedule")


def test_no_other_workflow_can_reach_the_deploy_credentials():
    # A second workflow naming a deploy environment would be accepted by Google just
    # as this one is; the environment's own protection rules would be all that is left.
    for path in sorted((REPO / ".github" / "workflows").glob("*.y*ml")):
        if path == WORKFLOW_PATH:
            continue
        code = _code(path.read_text(encoding="utf-8"))
        assert "id-token" not in code, f"{path.name} asks for an identity token"
        assert not re.search(r"environment:\s*(name:\s*)?[\"']?production", code), (
            f"{path.name} names a deploy environment"
        )
        assert "google-github-actions" not in code, f"{path.name} authenticates to Google"


def test_bootstrap_prints_exactly_the_variables_the_workflow_reads(workflow: str):
    # The owner sets the variables from what bootstrap.sh prints; a name that differs
    # between the two shows up only as a failed first run.
    read = set(re.findall(r"vars\.([A-Z_]+)", _code(workflow)))
    # The on/off switch is set by hand as the last setup step, not from the bootstrap.
    read.discard("PF_HELPER_DEPLOY_ENABLED")
    bootstrap = (REPO / "deploy" / "gcp" / "bootstrap.sh").read_text(encoding="utf-8")
    printed = set(re.findall(r"gh variable set ([A-Z_]+) --body", bootstrap))
    assert read == printed
    assert len(read) == 5


def test_cleanup_policy_keeps_what_a_rollback_and_the_service_need():
    policy = json.loads((REPO / "deploy" / "gcp" / "cleanup-policy.json").read_text("utf-8"))
    by_name = {rule["name"]: rule for rule in policy}
    assert len(by_name) == len(policy) == 3
    keep = [rule for rule in policy if rule["action"] == {"type": "Keep"}]
    delete = [rule for rule in policy if rule["action"] == {"type": "Delete"}]
    assert len(keep) == 2 and len(delete) == 1
    assert by_name["keep-three-newest"]["mostRecentVersions"] == {"keepCount": 3}
    # No package prefix: with one, only matching packages would be kept at all.
    assert "packageNamePrefixes" not in json.dumps(policy)
    assert by_name["keep-live"]["condition"] == {"tagState": "tagged", "tagPrefixes": ["live"]}
    # A delete rule with no age would remove a just-pushed image that a keep rule
    # failed to match.
    assert delete[0]["condition"]["olderThan"] == "7d"
