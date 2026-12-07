"""The security-relevant shape of the deploy workflow, pinned.

`.github/workflows/deploy.yml` is what stands between a merge and the live service, and
its protections are easy to loosen by accident: a job moved to the other environment, a
`pull_request` trigger added "to test it", an action bumped to a tag. Each rule below
is checked on the real files, and then on deliberately loosened copies so that a rule
which has stopped checking anything is noticed too.

The files are parsed with PyYAML (a development dependency only) and the rules read
the parsed structure, so they hold however the YAML happens to be laid out. Two things
are still read from the text, because the parser drops them: the version comment after
each pinned action, and the word `secrets`, which must not appear even in a comment.
The loosened copies are made by editing the text and parsing the result, which is what
a real edit to the file would be.

The last test joins the two halves: for each way the workflow can start, the job that
runs and the environment it names are fed to the Workload Identity condition from
`deploy/gcp/bootstrap.sh`, so the GitHub side and the Google side cannot drift apart.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_deploy_gcp import EXPECTED_CONDITION, REPOSITORY_ID, _condition_allows

REPO = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO / ".github" / "workflows" / "deploy.yml"
ACTION_PATH = REPO / ".github" / "actions" / "deploy-mcp" / "action.yml"
LOCAL_ACTION = "./.github/actions/deploy-mcp"

# job -> (environment, the events it may run on)
EXPECTED_JOBS = {
    "deploy": ("production", {"push", "workflow_dispatch"}),
    "refresh": ("production-refresh", {"schedule"}),
}
EVENTS = ("push", "schedule", "workflow_dispatch", "pull_request", "pull_request_target")
PINNED_USE = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
USES_LINE = re.compile(r"^\s*(?:- )?uses:\s*(\S+)(.*)$")
VERSION_COMMENT = re.compile(r"^\s+# v\d+\.\d+\.\d+$")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)


def _load(text: str) -> dict[Any, Any]:
    """A workflow or action file, parsed; an empty mapping if it is not a mapping."""
    document = yaml.safe_load(text)
    return document if isinstance(document, dict) else {}


def _mapping(node: object) -> dict[Any, Any]:
    """`node` if it is a mapping, else an empty one, so a wrong shape reads as absent."""
    return node if isinstance(node, dict) else {}


def _triggers(workflow: dict[Any, Any]) -> object:
    """What the workflow's `on:` key holds.

    PyYAML follows YAML 1.1, where an unquoted `on` is a boolean, so the key arrives
    as `True` and not as the string "on". GitHub reads it as the string. A quoted
    `"on":` does arrive as a string, so both are looked up.
    """
    return workflow.get(True, workflow.get("on"))


def _trigger_names(triggers: object) -> set[str]:
    """The events in `on:`, which GitHub accepts as one name, a list, or a mapping."""
    if isinstance(triggers, str):
        return {triggers}
    if isinstance(triggers, dict | list):
        return {str(name) for name in triggers}
    return set()


def _strings(node: object) -> Iterator[str]:
    """Every mapping key and scalar under `node`, as text.

    Comments are gone by the time a file is parsed, so prose about a rule can neither
    satisfy nor break a check made over these.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from _strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)
    elif node is not None:
        yield str(node)


def _values(node: object, key: str) -> Iterator[object]:
    """The value of every `key:` under `node`, at any depth."""
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield value
            yield from _values(value, key)
    elif isinstance(node, list):
        for item in node:
            yield from _values(item, key)


def _run_scripts(document: dict[Any, Any]) -> list[str]:
    """The body of every `run:` step."""
    return [script for script in _values(document, "run") if isinstance(script, str)]


def _uses(document: dict[Any, Any]) -> list[str]:
    """Every action or reusable workflow the file calls."""
    return [str(target) for target in _values(document, "uses")]


def _steps(job: dict[Any, Any], action: str) -> list[dict[Any, Any]]:
    """The job's steps that call `action` (matched up to its `@version`)."""
    steps = job.get("steps")
    return [
        step
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, dict) and str(step.get("uses", "")).split("@")[0] == action
    ]


def _job(workflow: dict[Any, Any], name: str) -> dict[Any, Any]:
    """One job's mapping; empty when the workflow has no such job."""
    return _mapping(_mapping(workflow.get("jobs")).get(name))


def _job_if(job: dict[Any, Any]) -> str:
    """A job's `if:` expression, or "" when it has none or it is not text."""
    condition = job.get("if")
    return condition if isinstance(condition, str) else ""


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


def problems(workflow_text: str, action_text: str) -> list[str]:
    """Every way the two files fall short of the deploy protections.

    Args:
        workflow_text: The text of `.github/workflows/deploy.yml`.
        action_text: The text of `.github/actions/deploy-mcp/action.yml`.

    Returns:
        One line per broken rule; empty when the files are as they should be.
    """
    found: list[str] = []
    workflow = _load(workflow_text)
    action = _load(action_text)
    both = "\n".join([*_strings(workflow), *_strings(action)])
    raw = workflow_text + "\n" + action_text

    # Triggers: a pull request must never be able to start this workflow, and neither
    # must another workflow.
    triggers = _triggers(workflow)
    names = _trigger_names(triggers)
    if names != {"push", "schedule", "workflow_dispatch"}:
        found.append(f"triggers are {sorted(names)}")
    for banned in ("pull_request", "workflow_run", "workflow_call", "issue_comment"):
        if banned in both:
            found.append(f"mentions {banned}")
    push = _mapping(_mapping(triggers).get("push"))
    if push.get("branches") != ["main"]:
        found.append("push is not limited to the main branch")
    if set(push) - {"branches", "paths"}:
        found.append("push has a branch or tag filter other than `branches: [main]`")

    # Permissions: none by default, and exactly two for a job that deploys.
    if "permissions" not in workflow or workflow["permissions"] != {}:
        found.append("top-level permissions are not `{}`")
    if "write-all" in both or "read-all" in both:
        found.append("a blanket permission is used")

    concurrency = _mapping(workflow.get("concurrency"))
    if concurrency.get("cancel-in-progress") is not False:
        found.append("a running deploy could be cancelled part-way")
    group = concurrency.get("group")
    if not isinstance(group, str) or not group or "${{" in group:
        found.append("the concurrency group is missing or varies between runs")

    jobs = sorted(str(name) for name in _mapping(workflow.get("jobs")))
    if jobs != sorted(EXPECTED_JOBS):
        found.append(f"jobs are {jobs}; update EXPECTED_JOBS and its reasoning")
    for name, (environment, events) in EXPECTED_JOBS.items():
        job = _job(workflow, name)
        # Compared as a value, so the mapping form (`environment: {name: ...}`) and an
        # expression both fail: the name must be readable without evaluating anything.
        if job.get("environment") != environment:
            found.append(f"job {name}: environment is not the literal `{environment}`")
        permissions = job.get("permissions")
        if permissions != {"contents": "read", "id-token": "write"}:
            found.append(f"job {name}: permissions are {permissions!r}")
        if "concurrency" in job:
            found.append(f"job {name}: overrides the workflow's concurrency group")
        if "continue-on-error" in "\n".join(_strings(job)):
            found.append(f"job {name}: a failing step could be ignored")
        checkouts = _steps(job, "actions/checkout")
        if not checkouts or any(
            _mapping(step.get("with")).get("persist-credentials") not in (False, "false")
            for step in checkouts
        ):
            found.append(f"job {name}: checkout leaves a token in the working tree")
        if name == "refresh":
            deploys = _steps(job, LOCAL_ACTION)
            if not deploys or any(
                _mapping(step.get("with")).get("index-gate") != "enforce" for step in deploys
            ):
                found.append("job refresh: the unattended run does not enforce the index gate")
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

    # Supply chain: every action is this repository's own or pinned to a commit.
    used = [target for target in _uses(workflow) + _uses(action) if not target.startswith("./")]
    for target in used:
        if not PINNED_USE.match(target):
            found.append(f"action not pinned to a full commit SHA: {target}")
    # The version each SHA stands for is a comment, which only the text still has.
    written = []
    for line in raw.splitlines():
        match = USES_LINE.match(line)
        if match and not match.group(1).startswith("./"):
            written.append(match.group(1))
            if not VERSION_COMMENT.match(match.group(2)):
                found.append(f"action not pinned with its version in a comment: {line.strip()}")
    if sorted(written) != sorted(used):
        found.append(f"a `uses:` is written in a way the version check cannot read: {used}")

    # Nothing secret, and no long-lived credential. `secrets` is looked for in the text
    # as written, comments included: nothing in either file has a reason to say it.
    if "secrets" in raw:
        found.append("mentions secrets")
    for banned in ("credentials_json", "token_format", "access_token", "GITHUB_TOKEN"):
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


def test_the_parser_reads_the_real_files(workflow: str, action: str):
    # If these fail, the parsed files are not shaped the way the rules below walk them
    # and those rules would be checking nothing.
    parsed, composite = _load(workflow), _load(action)
    assert set(parsed) == {"name", True, "permissions", "concurrency", "jobs"}
    assert _trigger_names(_triggers(parsed)) == {"push", "schedule", "workflow_dispatch"}
    assert set(parsed["jobs"]) == set(EXPECTED_JOBS)
    assert parsed["jobs"]["deploy"]["environment"] == "production"
    assert "github.event_name == 'push'" in _job_if(_job(parsed, "deploy"))
    assert "\n" not in _job_if(_job(parsed, "deploy"))
    assert _run_scripts(parsed) == []
    assert len(_run_scripts(composite)) == 2
    assert any("deploy-mcp.sh" in script for script in _run_scripts(composite))
    assert len(_uses(parsed)) == 4 and len(_uses(composite)) == 2
    for name in EXPECTED_JOBS:
        assert len(_steps(_job(parsed, name), "actions/checkout")) == 1
        assert len(_steps(_job(parsed, name), LOCAL_ACTION)) == 1


def test_the_deploy_workflow_keeps_its_protections(workflow: str, action: str):
    assert problems(workflow, action) == []


def test_a_quoted_on_key_is_read_like_a_bare_one(workflow: str, action: str):
    # The bare key parses as the boolean True and the quoted one as a string; a reader
    # that knew only one would report a correct workflow as having no triggers.
    assert "\non:\n" in workflow
    quoted = workflow.replace("\non:\n", '\n"on":\n')
    assert "on" in _load(quoted) and True not in _load(quoted)
    assert problems(quoted, action) == []


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request:\n", "pull_request"),
        (
            "  workflow_dispatch:\n",
            "  workflow_dispatch:\n  pull_request_target:\n",
            "pull_request",
        ),
        ("  workflow_dispatch:\n", "  workflow_dispatch:\n  workflow_run:\n", "workflow_run"),
        ("    branches: [main]\n", "    branches: [main, staging]\n", "main branch"),
        ("    branches: [main]\n", "    branches: [main]\n    tags: ['v*']\n", "tag filter"),
        ("permissions: {}\n", "permissions: write-all\n", "top-level permissions"),
        ("permissions: {}\n", "", "top-level permissions"),
        (
            "      id-token: write\n",
            "      id-token: write\n      packages: write\n",
            "permissions",
        ),
        (
            # Flow style, which a reader going by indentation would not have followed.
            "    permissions:\n      contents: read\n      id-token: write\n",
            "    permissions: {contents: write, id-token: write}\n",
            "job deploy: permissions",
        ),
        ("  cancel-in-progress: false", "  cancel-in-progress: true", "cancelled"),
        ("  group: pf-helper-deploy", "  group: deploy-${{ github.ref }}", "concurrency group"),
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
            # The right name, but no longer a plain string.
            "    environment: production\n",
            "    environment:\n      name: production\n",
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
        (
            "@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
            "@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "version in a comment",
        ),
        ("          persist-credentials: false\n", "", "checkout leaves a token"),
        (
            "          persist-credentials: false\n",
            "          persist-credentials: true\n",
            "checkout leaves a token",
        ),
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
    parsed = _load(workflow)
    running = [name for name in EXPECTED_JOBS if _if_allows(_job_if(_job(parsed, name)), event)]
    assert len(running) == 1, f"{event} starts {running}"
    environment = _job(parsed, running[0])["environment"]
    assert isinstance(environment, str)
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
    others = [
        path
        for path in sorted((REPO / ".github" / "workflows").glob("*.y*ml"))
        if path != WORKFLOW_PATH
    ]
    assert others, "the CI workflow should be here; the glob has stopped matching"
    for path in others:
        parsed = _load(path.read_text(encoding="utf-8"))
        assert _mapping(parsed.get("jobs")), f"{path.name} did not parse as a workflow"
        everything = "\n".join(_strings(parsed))
        assert "id-token" not in everything, f"{path.name} asks for an identity token"
        assert "google-github-actions" not in everything, f"{path.name} authenticates to Google"
        for environment in _values(parsed, "environment"):
            # Either form GitHub accepts: a plain name, or a mapping with `name:`.
            named = "\n".join(_strings(environment))
            assert "production" not in named, f"{path.name} names a deploy environment"
            assert "${{" not in named, f"{path.name} computes its environment's name"


def test_bootstrap_prints_exactly_the_variables_the_workflow_reads(workflow: str):
    # The owner sets the variables from what bootstrap.sh prints; a name that differs
    # between the two shows up only as a failed first run.
    read = set(re.findall(r"vars\.([A-Z_]+)", "\n".join(_strings(_load(workflow)))))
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


def test_the_yaml_parser_stays_a_development_dependency():
    # It is here to read the workflow in tests. The image installs only the runtime
    # dependencies, so an import from shipped code would fail there and nowhere else.
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    shipped = [
        *project["project"]["dependencies"],
        *(name for extra in project["project"]["optional-dependencies"].values() for name in extra),
    ]
    assert not [name for name in shipped if "yaml" in name.lower()]
    assert any(name.lower().startswith("pyyaml") for name in project["dependency-groups"]["dev"])
    for directory in ("pf_helper", "deploy"):
        for path in sorted((REPO / directory).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            assert not re.search(r"^\s*(import|from)\s+yaml\b", source, re.MULTILINE), path
