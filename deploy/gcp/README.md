# PF_Helper on Google Cloud: owner runbook

> **Run for real on 2026-12-07.** Both scripts were run against a real project:
> `bootstrap.sh` (stages `base`, `mcp` and `deploy`, then re-run, which created
> nothing new) and `deploy-mcp.sh`, after which Claude Code connected to the
> deployed server and called its tools. Two faults found on the way are fixed and
> described under [Not yet verified](#not-yet-verified), which also lists what is
> still untested. Use `--dry-run` first.
>
> **The deploy workflow (step 9) was set up and run for real once, by hand, on
> 2026-12-07, and it worked.** That run, approved by the owner, deployed the MCP server
> with `deploy-mcp.sh --ci`, index sanity gate included. The unattended weekly refresh
> has not fired yet: the first is the next Monday at 09:17 UTC, and it should be
> checked (9.3). Step 9 marks each claim that has still not been checked against the
> real services as UNVERIFIED.
>
> **The bot half was run for real on 2026-12-07 and works.** The `bot` stage of
> `bootstrap.sh` (both passes), `deploy-bot.sh`, `cloud-init.yaml`, `Dockerfile` and
> `entrypoint.py` in this directory (rollout Phase 5) put the bot on a VM, where it
> connected to Discord. One fault found on the way is fixed. Parts of it are still
> UNVERIFIED: rolling back, rotating a secret, a shell on the VM and memory under
> load among them. See [section 10](#10-the-discord-bot-on-a-vm) and
> [Not yet verified](#not-yet-verified).

## What you need to supply

| Input | Flag | Environment variable | Default |
|---|---|---|---|
| Project ID | `--project` | `PF_HELPER_GCP_PROJECT` | none, required |
| Region | `--region` | `PF_HELPER_GCP_REGION` | `us-central1` |
| Billing account ID | `--billing-account` | `PF_HELPER_GCP_BILLING_ACCOUNT` | the account linked to the project |
| Budget amount | `--budget-amount` | `PF_HELPER_GCP_BUDGET_AMOUNT` | `10USD` |

No notification email is needed: budget alerts go to the billing account's
administrators and users by default, and the script leaves that default on. If your
billing account is not in US dollars, pass `--budget-amount` in its currency (for
example `10EUR`).

**The budget and a shared billing account.** A budget belongs to a billing account,
not to a project. The script creates it on the billing account (the one linked to the
project, or the one you name with `--billing-account`) with a filter that limits it to
this one project, so spending by other projects on the same account does not count
toward it. Its name, `pf-helper monthly (<PROJECT_ID>)`, carries the project ID, and a
re-run looks for a budget with that exact name on the account before creating one.
To create it you need the `billing.budgets.create` permission on the billing account:
the Billing Account Administrator or Billing Account Costs Manager role. Project Owner
alone is not enough.

## 1. Prerequisites

1. **A Google Cloud project with billing enabled.** Create it in the
   [console](https://console.cloud.google.com/projectcreate) and link a billing
   account. You need the Owner role on the project. To create the budget you also need
   Billing Account Administrator (or Costs Manager) on the billing account; if you do
   not have it, pass `--skip-budget` and set the budget up in the console.
2. **A shell with `gcloud`, Docker and bash.** Either:
   - **Cloud Shell** (the `>_` button in the console). It already has the gcloud CLI,
     Docker and git, and you are already logged in. Clone this repository there.
   - **Windows.** Install the Google Cloud CLI with Google's installer
     (`GoogleCloudSDKInstaller.exe`, from
     <https://cloud.google.com/sdk/docs/install>) and Docker Desktop. Run the scripts
     from **Git Bash**, not PowerShell or cmd: they are bash scripts.
3. **Log in** (not needed in Cloud Shell):

   ```bash
   gcloud auth login
   ```

The bootstrap script checks all of this before changing anything and names the fix
for whatever is missing.

## 2. Run the bootstrap

Look first, then run:

```bash
deploy/gcp/bootstrap.sh --project <PROJECT_ID> --stage all --dry-run
deploy/gcp/bootstrap.sh --project <PROJECT_ID> --stage all
```

`all` runs four stages in order. Each can also be run alone with `--stage`.

| Stage | Creates |
|---|---|
| `base` | Enables the APIs (Cloud Run, Artifact Registry, Secret Manager, IAM, IAM Credentials, Security Token Service, Resource Manager, Cloud Billing, Billing Budgets). Docker repository `pf-helper` in Artifact Registry. A monthly budget of $10 on this project with alerts at 50%, 90% and 100%. Data Access audit logs for Secret Manager. |
| `mcp` | Service account `pf-helper-mcp` (what the server runs as). The **empty** secret `mcp-access-token`. Permission for `pf-helper-mcp`, and nobody else, to read that one secret. |
| `deploy` | Service account `pf-helper-deploy` (what GitHub Actions deploys as, Phase 6), with rights on single resources only: push to the one repository, deploy the one Cloud Run service, run things as `pf-helper-mcp`. It gets **no** role on the project and **no** access to any secret. A Workload Identity Federation pool and GitHub provider that accept a token only from this repository (by numeric ID), on `refs/heads/main`, in the `production` environment, or in `production-refresh` when the run was started by the schedule. Only `pf-helper-deploy` can be used through the pool. |
| `bot` | Run for real on 2026-12-07; section 10 says what is still UNVERIFIED. Service account `pf-helper-bot`, the **empty** secrets `discord-bot-token` and `claude-oauth-token`, a network with no inbound rules and the e2-micro VM. Run twice, with the secrets entered in between: see [section 10](#10-the-discord-bot-on-a-vm). |

Things to know:

- **A budget alerts; it does not cap spending.** Nothing is switched off at $10.
- **The audit-log step rewrites the project's IAM policy.** Google offers no narrower
  way to do it from the command line: the script reads the policy, adds the Secret
  Manager entry and writes the whole policy back, and it refuses to write a policy
  that has lost its bindings. If you would rather click it, pass `--skip-audit-logs`
  and in the console open *IAM & Admin > Audit Logs*, pick *Secret Manager API* and
  tick the three Data Access types.
- **Service-account keys.** No key is ever created. A project inside an organization
  can also forbid creating them: pass `--enforce-no-sa-keys` (needs the Organization
  Policy Administrator role). A personal project with no organization cannot set that
  policy; the script says so and carries on.
- **The `deploy` stage needs two passes.** A role on one Cloud Run service cannot be
  granted before the service exists, and your first manual deploy is what creates it.
  The first pass skips that grant and says so. After step 4, run
  `bootstrap.sh --project <PROJECT_ID> --stage deploy` again. The deploy workflow
  (step 9) is the only thing that uses `pf-helper-deploy`, and it cannot deploy until
  this second pass has run.
- **Re-running is safe.** Existing resources are detected from listings and left
  alone. Bindings are applied again each time, which changes nothing when they are
  already there. If the GitHub provider's condition differs from the script's, it is
  put back.
- If the script fails right after creating a service account with "does not exist",
  wait a minute and run it again; new accounts can take a moment to become visible.

## 3. Enter the access token

The script creates the secret empty and never sees its value. You enter it once:

```bash
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add mcp-access-token --data-file=- --project=<PROJECT_ID>
```

That generates 32 random bytes and pipes them straight into Secret Manager, so the
value is not typed, not echoed and not in your shell history. You will need it for the
clients in step 5. Read it back when you get there (this is recorded in the audit log,
as intended). **Send it to the clipboard; do not copy it off the screen.** The value
is printed with no line break after it, and on the first real setup the terminal's
next prompt was drawn over the start of it, so the token that was copied was
incomplete and every request got `401`:

```bash
# Git Bash or PowerShell on Windows (use `| pbcopy` on macOS, `| xclip -sel clip` on Linux)
gcloud secrets versions access <VERSION> --secret=mcp-access-token --project=<PROJECT_ID> | clip

# Should print 64
gcloud secrets versions access <VERSION> --secret=mcp-access-token --project=<PROJECT_ID> | wc -c
```

Paste it into the client or a password manager, then copy something else so it does
not stay on the clipboard.

Never put the token in the repository, a GitHub variable, `config.toml` or a chat.

## 4. First deploy

This script builds the `mcp` target of the repository's generic `Dockerfile` (see
`docs/docker.md`) and does nothing Google-specific to it. The build downloads the
rules from github.com and elasticsearch.aonprd.com and takes several minutes.

```bash
deploy/gcp/deploy-mcp.sh --project <PROJECT_ID> --dry-run
deploy/gcp/deploy-mcp.sh --project <PROJECT_ID>
```

What it does, in order:

1. Finds the newest enabled version of `mcp-access-token`. The service is pinned to
   that version **number**, never to `latest`.
2. Builds the `mcp` image for `linux/amd64` with a new `INDEX_CACHE_BUST` value, so
   every deploy carries a freshly built rules index instead of a cached one. Tags it
   with the git commit SHA (it refuses a checkout with uncommitted changes unless you
   pass `--allow-dirty`). Then the **index sanity gate** runs (below), and only if it
   passes is the image pushed to
   `<REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/mcp`.
3. Deploys the Cloud Run service `pf-helper-mcp` **by image digest**, running as
   `pf-helper-mcp`, with request-based billing, 0 to 1 instances, 1 vCPU, 512 MiB, a
   60-second request timeout and the token injected as `PF_HELPER_MCP_TOKEN`. The
   container's command is left as the image defines it: it binds `0.0.0.0` on
   `$PORT`, and Cloud Run sets `PORT`.
4. Sets `PF_HELPER_MCP_ALLOWED_HOSTS` to the service's own hostnames (see below).
5. Smoke test: a `POST` and a `GET` to `/mcp` without the token must both answer
   `401`. It then moves the `live` tag to the image (a label for people; the service
   runs the digest) and prints the URL and the `claude mcp add` command.

**Index sanity gate.** An upstream layout change or a partial download can produce an
index that builds without error and is missing whole categories. The generic image
carries its entry counts per category in `/app/data/index-stats.json`. Between the
build and the push, the script reads that file from the new image and from the image
the service is running (pulled by the digest the service reports) and hands both to
`deploy/gcp/index_gate.py`. The deploy stops, with nothing pushed and the service
untouched, when:

- the total number of entries fell by **more than 5%** (a drop of exactly 5% passes;
  growth always passes);
- a category that had entries before has none now;
- either file is missing from an image that should have it, or cannot be read. "Could
  not find out" is a failure, not a first deploy.

It passes with nothing to compare when no service exists yet, or when the running
image was built before the stats file existed. A new category is reported and allowed.
The gate needs `python3` (or `python`) 3.9 or newer on the machine that runs the
script. Options: `--index-gate warn` prints the same report and deploys anyway, for a
drop you expect (dropping a batch of superseded entries, say); `--index-gate off`
skips the comparison and needs no Python. The 5% figure is a starting value from the
design spec; change `DEFAULT_MAX_DROP_PERCENT` in `index_gate.py` once real
week-to-week churn is known.

**Public access.** The service is deployed with `--allow-unauthenticated`. Connector
traffic comes from Anthropic's cloud, which has no Google identity, so Google's own
caller check has to be off; the bearer token is the gate. Google's documentation now
recommends a different switch for the same result, `--no-invoker-iam-check`; pass
`--public-access no-invoker-check` to use it. You need it if your project sits in an
organization with domain-restricted sharing, where `--allow-unauthenticated` fails.

**Host allow-list, in two steps.** A Cloud Run service answers on two hostnames: a
deterministic one, `pf-helper-mcp-<PROJECT_NUMBER>.<REGION>.run.app`, and an older
hash-based one such as `pf-helper-mcp-<hash>-uc.a.run.app`. The first can be worked out
before the service exists, so the very first revision already checks the `Host`
header against it. The second can only be read back afterwards, so after the deploy
the script reads the service's hostnames and, if there are more, updates the variable
(one extra revision, first deploy only). On later runs both are known up front.

Afterwards, run the `deploy` stage again as described in step 2.

## 5. Add the server to Claude

The endpoint is `https://<service-hostname>/mcp`, printed at the end of the deploy.
Do not register both this remote server and the local stdio one in the same client;
the tools would appear twice.

**Claude Code:**

```bash
claude mcp add --transport http pf-helper https://<service-hostname>/mcp \
  --header "Authorization: Bearer <token>"
```

**Claude Desktop / claude.ai** (it then also appears in the mobile apps).
*Checked against the live form on 2026-12-07: after the URL is entered the form
detects the API-key sign-in by itself, and "Authorization: Bearer" is offered among
the ways to send it.*

1. Open *Customize > Connectors*.
2. Click *+ Add*, then *Add custom connector*.
3. Enter the URL, `https://<service-hostname>/mcp`, and click *Continue*.
4. Under *Sign-in method* choose **API key**.
5. Paste the token, and under *Send as* choose **Authorization: Bearer** (Claude adds
   the word "Bearer" itself; paste only the token).
6. Click *Add*.

Checking it: a request with the right token to a hostname on the allow-list works. A
`401` means the token is wrong or missing. A `421` means the hostname you used is not
on the allow-list. A `403` comes from Google, not from the server: public access is
not on.

## 6. Rotate the token

Rotation is done by hand, with your own login. The deploy workflow cannot do it: it
has no access to Secret Manager, and each of its deploys keeps the version the
service is already pinned to.

1. Add a new version (same command as step 3). Note its number.
2. Redeploy, which pins the service to the newest enabled version:
   `deploy/gcp/deploy-mcp.sh --project <PROJECT_ID>`. From this moment the old token
   stops working.
3. Update every client. In Claude Code: `claude mcp remove pf-helper`, then add it
   again with the new token. A custom connector cannot be edited: remove it and add it
   again.
4. Destroy the old version, so it can no longer be read and stops counting toward
   Secret Manager's free allowance:

   ```bash
   gcloud secrets versions destroy <OLD_VERSION> --secret=mcp-access-token --project=<PROJECT_ID>
   ```

## 7. What it costs

The design target for the MCP half is $0 a month: Cloud Run's free tier covers this
traffic, and the service scales to zero. Artifact Registry charges a few cents once
stored images pass its free half gigabyte, and the weekly refresh pushes a new image
every week, so set the cleanup policy in step 9.

- **See the spend:** console, *Billing > Reports*, filtered to this project.
- **The budget:** *Billing > Budgets & alerts*, named `pf-helper monthly
  (<PROJECT_ID>)`. Alert emails go to the billing account's administrators and users
  at 50%, 90% and 100% of $10. It is an alarm, not a limit.
- **Who read a secret:** console, *Logging > Logs Explorer*, with the query
  `protoPayload.methodName="google.cloud.secretmanager.v1.SecretManagerService.AccessSecretVersion"`.

## 8. Tear it down

Simplest, and removes everything including anything created by hand:

```bash
gcloud projects delete <PROJECT_ID>
```

To remove only what these scripts made and keep the project:

```bash
gcloud run services delete pf-helper-mcp --region=<REGION> --project=<PROJECT_ID>
gcloud secrets delete mcp-access-token --project=<PROJECT_ID>
gcloud artifacts repositories delete pf-helper --location=<REGION> --project=<PROJECT_ID>
gcloud iam workload-identity-pools delete pf-helper-github --location=global --project=<PROJECT_ID>
gcloud iam service-accounts delete pf-helper-mcp@<PROJECT_ID>.iam.gserviceaccount.com --project=<PROJECT_ID>
gcloud iam service-accounts delete pf-helper-deploy@<PROJECT_ID>.iam.gserviceaccount.com --project=<PROJECT_ID>
gcloud billing budgets list --billing-account=<BILLING_ACCOUNT_ID>
gcloud billing budgets delete <BUDGET_NAME_FROM_THE_LIST>
```

And for the bot (section 10). **UNVERIFIED**: none of these has been run. Deleting the
VM deletes its disk, and with it the answer cache and the query log:

```bash
gcloud compute instances delete pf-helper-bot --zone=<ZONE> --project=<PROJECT_ID>
gcloud compute networks subnets delete pf-helper-bot --region=<REGION> --project=<PROJECT_ID>
gcloud compute networks delete pf-helper-bot --project=<PROJECT_ID>
gcloud secrets delete discord-bot-token --project=<PROJECT_ID>
gcloud secrets delete claude-oauth-token --project=<PROJECT_ID>
gcloud iam service-accounts delete pf-helper-bot@<PROJECT_ID>.iam.gserviceaccount.com --project=<PROJECT_ID>
gcloud projects remove-iam-policy-binding <PROJECT_ID> --member=serviceAccount:pf-helper-bot@<PROJECT_ID>.iam.gserviceaccount.com --role=roles/logging.logWriter
gcloud iam roles delete pfHelperBotRestart --project=<PROJECT_ID>
```

A deleted custom role keeps its ID reserved for a while, like a pool. If the bootstrap
then fails to create it, restore it: `gcloud iam roles undelete pfHelperBotRestart
--project=<PROJECT_ID>`. Then reset the bot token in the Discord portal, so the copy
that was in Secret Manager is worthless.

A deleted workload identity pool is kept for a while before it is purged and its ID
cannot be reused meanwhile. If the bootstrap then fails to create the pool, restore
it: `gcloud iam workload-identity-pools undelete pf-helper-github --location=global
--project=<PROJECT_ID>`. The audit-log setting and the enabled APIs are left in place;
neither costs anything on its own.

## 9. The deploy workflow (GitHub Actions)

> **Set up and run for real once, by hand, on 2026-12-07; working.** The owner did
> all of 9.2 except the cleanup policy (f), switched the workflow on, started one run
> by hand and approved it. It deployed the MCP server with `deploy-mcp.sh --ci` on
> the real services: the federation, the index sanity gate, the deploy and the smoke
> test (9.3 says what was seen).
>
> **Not yet run:** the weekly refresh. The first is the next Monday at 09:17 UTC;
> check it (9.3). Also unrun: a deploy started by a push with the switch on, a
> rejected approval, a failing gate on real data, `index_gate=warn`, a rollback (9.5)
> and the cleanup policy. **UNVERIFIED** marks each such command or claim below.

### 9.1 What it does

The workflow deploys the MCP server only. (The bot has no job yet; the workflow file
has a marked place for it.)

| Started by | Job | GitHub environment | Waits for you? |
|---|---|---|---|
| A push to `main` that changes the image or how it is deployed (`pf_helper/**`, `Dockerfile`, `.dockerignore`, `pyproject.toml`, `uv.lock`, `deploy/gcp/deploy-mcp.sh`, `deploy/gcp/index_gate.py`, the workflow and its action) | `deploy` | `production` | Yes: approval |
| *Run workflow* / `gh workflow run` | `deploy` | `production` | Yes: approval |
| The schedule, Mondays 09:17 UTC | `refresh` | `production-refresh` | No |

Both jobs run the same steps: check that the variables are set, authenticate to
Google by Workload Identity Federation, then `deploy/gcp/deploy-mcp.sh --ci`. That is
the script from step 4 with these differences:

- It **only updates a service that already exists**. The first deploy is yours (step 4).
- It **does not touch the access token.** It makes no Secret Manager call; the new
  revision keeps the token version the service is pinned to.
- It **does not touch who may call the service.** Neither public-access flag is passed.
- It takes the project number from a variable, because the deploy identity has no
  role on the project and cannot look it up.
- The image is tagged `<commit SHA>-<run ID>-<attempt>`, since a re-run and the weekly
  refresh build the same commit again.

The index sanity gate (step 4) runs in both jobs. The weekly refresh always enforces
it; a manual run can choose `warn`.

**Why two environments.** Google gives this workflow access only when GitHub's token
for the job says: this repository (by numeric ID), branch `main`, and either
environment `production`, or environment `production-refresh` *on a run the schedule
started*. That rule lives in Google (the provider condition from `bootstrap.sh
--stage deploy`), so it holds even if the workflow file or these GitHub settings are
wrong. A manual run or a push that somehow reached `production-refresh` would be
refused, as would a pull request, a fork, or a job with no environment.
`tests/test_deploy_workflow.py` checks the workflow file against that condition.

Nothing secret is stored in GitHub. There is no service-account key. The five
settings below are *variables*, and because the repository is public, so are they and
the run logs: project ID and number, region, the identity names and the service URL.
None of them grants access.

### 9.2 One-time setup

Do these in order; the order matters for (b) and (g). Until (g) the workflow does
nothing at all, so merging it changes nothing. `gh` commands are run from a checkout
of the repository, logged in as the owner (`gh auth status`); `{owner}/{repo}` is
filled in by `gh` itself.

**a. Finish the bootstrap.** The deploy identity needs its role on the Cloud Run
service, which could only be granted once the service existed. If you have not run
this since your first deploy, do it now; running it again is harmless:

```bash
deploy/gcp/bootstrap.sh --project <PROJECT_ID> --stage deploy
```

It ends by printing the five `gh variable set` commands for (c), with your values
filled in. Done on 2026-12-07: the first pipeline run then deployed with the role on
the one service.

**b. Create the two environments.** In the browser: *Settings > Environments > New
environment*.

- `production`: tick *Required reviewers* and add yourself. Leave *Prevent
  self-review* **unticked**: you are the only reviewer, and with it ticked you could
  not approve a run you started. Under *Deployment branches and tags* choose *Selected
  branches and tags* and add `main`.
- `production-refresh`: **no** reviewer. The same branch rule, `main` only.

Or with `gh`. These ran exactly as written on 2026-12-07 and worked:

```bash
OWNER_ID="$(gh api user --jq .id)"

gh api --method PUT "repos/{owner}/{repo}/environments/production" --input - <<EOF
{
  "reviewers": [{"type": "User", "id": ${OWNER_ID}}],
  "prevent_self_review": false,
  "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}
}
EOF
gh api --method POST "repos/{owner}/{repo}/environments/production/deployment-branch-policies" \
  -f name=main -f type=branch

gh api --method PUT "repos/{owner}/{repo}/environments/production-refresh" --input - <<'EOF'
{
  "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}
}
EOF
gh api --method POST "repos/{owner}/{repo}/environments/production-refresh/deployment-branch-policies" \
  -f name=main -f type=branch
```

Check the result, whichever way you made them. `production` must list you as a
reviewer, `production-refresh` must list none, and both must allow only `main`:

```bash
gh api "repos/{owner}/{repo}/environments" \
  --jq '.environments[] | {name, rules: [.protection_rules[].type], branches: .deployment_branch_policy}'
gh api "repos/{owner}/{repo}/environments/production/deployment-branch-policies" --jq '.branch_policies[].name'
gh api "repos/{owner}/{repo}/environments/production-refresh/deployment-branch-policies" --jq '.branch_policies[].name'
```

On 2026-12-07 the first printed `production` with the rules `required_reviewers` and
`branch_policy`, and `production-refresh` with `branch_policy` only; the other two
each printed `main`. The reviewer rule named the owner, with `prevent_self_review`
false.

Do not skip the reviewer on `production`. Without it a merge deploys by itself, and
Google cannot tell: it sees the environment's name, not its rules.

**c. Set the five repository variables.** Use the commands the bootstrap printed, or
fill these in. They are variables, not secrets; never put the access token here.

```bash
gh variable set GCP_PROJECT_ID --body "<PROJECT_ID>"
gh variable set GCP_PROJECT_NUMBER --body "<PROJECT_NUMBER>"
gh variable set GCP_REGION --body "us-central1"
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER \
  --body "projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/pf-helper-github/providers/github-actions"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --body "pf-helper-deploy@<PROJECT_ID>.iam.gserviceaccount.com"

gh variable list
```

Done on 2026-12-07: all five are set.

**d. Protect `main`.** Until 2026-12-07 `main` had no branch protection and no
rulesets (`gh api repos/{owner}/{repo}/branches/main/protection` answered "Branch not
protected"). It was applied that day with the `gh` command below, so this step is
done for this repository; the same GET now reads the rule back. Without it, the
approval on `production` is the only thing between a push to `main` and a deploy, and
the weekly refresh builds whatever `main` holds with no approval at all. In the
browser: *Settings > Branches > Add branch ruleset* (or *Add classic branch
protection rule*) for `main`: require a pull request before merging, require the
status checks `ruff`, `pytest`, `pytest (Windows)` and `pytest (Python 3.12)`, block
force pushes and deletions, and do not exempt administrators. With `gh` (ran as
written on 2026-12-07 and worked; zero required approvals because there is one
maintainer):

```bash
gh api --method PUT "repos/{owner}/{repo}/branches/main/protection" --input - <<'EOF'
{
  "required_status_checks": {
    "strict": false,
    "contexts": ["ruff", "pytest", "pytest (Windows)", "pytest (Python 3.12)"]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": {"required_approving_review_count": 0},
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false
}
EOF
```

From then on a change reaches `main` only by a pull request whose four checks have
passed, for administrators too.

**e. Fork pull requests.** *Settings > Actions > General > Approval for running fork
pull request workflows from contributors*: choose *Require approval for all external
contributors*. The deploy workflow never runs on a pull request; this is for the
other workflows. With `gh` (ran on 2026-12-07 and worked; the setting was
`first_time_contributors` before), and a GET on the same path to read it back:

```bash
gh api --method PUT "repos/{owner}/{repo}/actions/permissions/fork-pr-contributor-approval" \
  -f approval_policy=all_external_contributors
gh api "repos/{owner}/{repo}/actions/permissions/fork-pr-contributor-approval"
```

**f. Image cleanup (recommended).** Each deploy pushes an image and nothing removes
old ones. `cleanup-policy.json` here keeps the three newest images of each kind and
whatever carries the `live` tag, and deletes anything else older than a week. Without
`--no-dry-run` the policy only logs what it would delete, so start there
(**UNVERIFIED**: the file follows Google's documented format and has not been applied):

```bash
gcloud artifacts repositories set-cleanup-policies pf-helper \
  --project=<PROJECT_ID> --location=<REGION> --policy=deploy/gcp/cleanup-policy.json

gcloud artifacts repositories list-cleanup-policies pf-helper --project=<PROJECT_ID> --location=<REGION>
```

When the listing shows the three rules, run the first command again with
`--no-dry-run` added. Google applies cleanup about once a day. A rollback (9.5) can
only reach a revision whose image still exists, so this limits rollbacks to the last
three images. **UNVERIFIED** how many "versions" one push counts as: Docker can push
an image index plus an attestation manifest, in which case three versions are fewer
than three deploys. While the policy is in dry run, count the rows one deploy adds in
`gcloud artifacts docker images list <REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/mcp`
and raise `keepCount` to match before adding `--no-dry-run`.

**g. Switch the workflow on. Last, and only after (b).** Both jobs are skipped until
this variable is exactly `true`:

```bash
gh variable set PF_HELPER_DEPLOY_ENABLED --body true
```

The switch exists because of how GitHub treats an environment that does not exist: a
job that names it runs anyway, and GitHub creates the environment on the spot with
no reviewer and no branch rule. Without the switch, merging the workflow would have
created an unprotected `production`, and the first Monday an unprotected
`production-refresh`. Seen on 2026-12-07: with the variable unset, two pushes to
`main` started the workflow, both runs concluded "skipped", and
`gh api "repos/{owner}/{repo}/environments"` afterwards, before (b), listed no
environment. So a `deploy` job skipped on a push creates none. The same was never
seen for the `refresh` job skipped on its schedule, and for this repository it no
longer matters: both environments now exist with their rules, and the switch was set
to `true` on 2026-12-07. On a new repository, if that command ever lists an
environment you did not make, give it its rules as in (b) before going on.

### 9.3 Deploying

**The first run.** Start it by hand and watch it:

```bash
gh workflow run deploy.yml --ref main
gh run list --workflow deploy.yml --limit 3
gh run view <RUN_ID> --web
```

The run stops at *Waiting for review*. Open it in the browser, click *Review
deployments*, tick `production`, *Approve and deploy*. Then check, in order: the
*Authenticate* and gcloud steps pass (the federation works); the run summary shows
the index gate's table; the script prints `401` for both smoke-test requests; and
Claude Code still reaches the server with the token it already has. If a step is
refused for a permission, see 9.4.

This was done on 2026-12-07, and it worked. What that run showed, from its log and
the repository's records:

- The run waited for review and the owner approved it, so *Prevent self-review*
  unticked does let you approve a run you started. The `refresh` job in the same run
  was skipped.
- Google accepted GitHub's token: this repository's ID, `main`, environment
  `production`, with the provider condition as `bootstrap.sh` writes it.
- Under those federated credentials `gcloud auth configure-docker`, `docker pull` of
  the served image by digest and `docker push` worked, and so did
  `gcloud run services describe` and `gcloud run deploy` with the deploy identity's
  role on the one service.
- The index gate read the stats from the served image and from the new one and
  printed `PASSED`; the new index had 32,242 entries.
- The image was tagged `<commit SHA>-<run ID>-<attempt>` and its digest was read on
  the runner. The deploy made a new revision serving 100%, and the Host allow-list
  was applied again.
- Both smoke-test requests without a token, the POST and the GET, got `401`. That
  also shows the deploy kept the token without `--update-secrets` (the server will
  not start without one) and kept public access without either flag (the request
  reached the container). `live` was moved after the smoke test.
- The job took about two minutes, of which the fresh ingest was about 45 seconds.

Only a run started by hand has been through this. **UNVERIFIED**: a run started by a
push with the switch on, and rejecting an approval.

**After a merge.** A push to `main` that touches the paths in 9.1 starts the same
job. Nothing is deployed until you approve it. If you do not want that deploy,
*reject* it rather than leaving it.

**Rejecting only delays the code.** The weekly refresh builds whatever `main` holds,
with no approval, so a commit whose deploy you rejected, or one that changed only
files outside the paths in 9.1, goes out the next Monday anyway. The approval decides
*when* reviewed code ships; what may ship at all is decided by what is on `main`. To
keep code from being deployed, revert it on `main`, or pause the workflow. This is
why (d) in 9.2 matters.

**Do not leave a run waiting.** Only one run of this workflow proceeds at a time.
Assume a run that is waiting for approval counts as running, so that the weekly
refresh queues behind it until you approve or reject. (**UNVERIFIED**: GitHub's
documentation of `concurrency` does not say which way this goes.) A newer queued run
replaces an older queued one, so a queue never builds up. The same rule means a
refresh that is queued behind a waiting run is dropped if another push arrives; it
runs again the following Monday.

**With the gate relaxed, once.** For a drop you expect (**UNVERIFIED**: `warn` has
not been used against the real services, and the gate has not yet failed on real
data):

```bash
gh workflow run deploy.yml --ref main -f index_gate=warn
```

**The weekly refresh** needs nothing from you. It rebuilds the code on `main` with a
fresh rules index, and deploys it if the gate passes. **UNVERIFIED**: no scheduled
run has happened yet. The first is the Monday after 2026-12-07, at 09:17 UTC. Check
that one: that it ran as a `schedule` event, that Google accepted
`production-refresh` for it, and that it deployed. That Google refuses
`production-refresh` to anything but a scheduled run is also untried.

```bash
gh run list --workflow deploy.yml --event schedule --limit 5
```

GitHub switches a scheduled workflow off after 60 days without activity in a public
repository; `gh workflow enable deploy.yml` turns it back on. To pause it yourself,
which also stops deploys after a merge: `gh workflow disable deploy.yml`, or set the
switch from 9.2 (g) to anything but `true`.

### 9.4 Reading a failed run

`gh run view <RUN_ID> --log-failed` prints the failing step's log. The service keeps
running the previous image in every case below except the last. More generally: once
the log shows `Deploying Cloud Run service`, the new revision may be serving even if
a later line fails (the Host allow-list update, the smoke test, moving the `live`
tag), so treat any failure after that line as a reason to check the service.

| Where it failed | What it means | What to do |
|---|---|---|
| *Check the repository variables* | A variable from 9.2 (c) is missing | `gh variable list`, set it, re-run |
| The first `gcloud` or `docker` call, with "rejected by the attribute condition" or a federation error | Google refused GitHub's token: wrong environment name, a branch other than `main`, a manual run in `production-refresh`, or the provider's condition has changed | Check 9.2 (b); re-run `bootstrap.sh --stage deploy`, which restores the condition |
| A `gcloud` call, with `PERMISSION_DENIED` | The deploy identity lacks a role. Most likely 9.2 (a) was not run after the first deploy. The first pipeline run needed nothing wider than its roles on single resources, so a grant has probably been removed or changed | Run 9.2 (a). If it persists, do not hand the identity a project-wide role to get past it; deploy by hand (step 4) and work out the narrowest grant |
| `could not read Cloud Run service` | The service does not exist, or as above | Step 4, then 9.2 (a) |
| The image build | github.com or elasticsearch.aonprd.com was unreachable, or the ingest failed | Re-run later: `gh run rerun <RUN_ID>` |
| **Index sanity gate failed** | The new index lost more than 5% of its entries or a whole category, or the stats could not be read. Nothing was pushed | Below |
| *Smoke test failed* | **The new revision is already serving** and answered something other than `401` to a request without the token | Roll back now (9.5), then investigate |

**A failed gate.** The run's summary page (the *Summary* tab, or `gh run view
<RUN_ID> --web`) shows the report: the reasons, then every category with its previous
count, new count and change. The same text is in the step's log.

An example of the shape, with made-up figures:

```text
Index sanity gate: FAILED
  - category 'hazard' had 512 entries and has none in the new index
  - total entries fell from 32242 to 29480, a drop of 8.6%; the limit is 5%

  category    previous       new   change
  TOTAL          32242     29480    -2762
  action          1443      1443       +0
  ...
```

Read which categories moved. One or two categories at zero usually means an upstream
source changed its layout or a download was cut short: look at the build step's log
for the ingest's own counts, and check both sites. If the next scheduled run would
hit the same thing, it will fail the same way and nothing will be deployed; there is
no need to switch the workflow off. Once fixed on `main`, or if upstream recovers,
`gh run rerun <RUN_ID>` or wait for next Monday. If the drop is real and wanted, deploy
once with `index_gate=warn` (9.3), which needs your approval; the next run then
compares against the smaller index.

"could not pull the image being served" or "could not read ... from the image being
served" is the gate failing closed, not a bad index: the registry or the service
description could not be read. Re-run; if it repeats, see the `PERMISSION_DENIED` row.

### 9.5 Rolling back

**UNVERIFIED**: these are the commands Google documents; none has been run here.
Rolling back is done by hand with your own login. Every deploy is a Cloud Run
revision, and the previous ones are kept:

```bash
gcloud run revisions list --service=pf-helper-mcp --region=<REGION> --project=<PROJECT_ID>

gcloud run services update-traffic pf-helper-mcp --to-revisions=<GOOD_REVISION>=100 \
  --region=<REGION> --project=<PROJECT_ID>
```

That takes effect at once and builds nothing. The token is unchanged, so clients keep
working. Three things follow from it:

1. **The service is now pinned to that revision.** Later deploys, including the
   weekly refresh, create revisions that receive no traffic, and their smoke test
   passes against the old one. The `live` tag would also move to an image that is
   not serving. Pause the workflow while pinned: `gh workflow disable deploy.yml`.
2. **To resume**, fix the cause on `main`, then send traffic to the newest revision
   again and switch the workflow back on:

   ```bash
   gcloud run services update-traffic pf-helper-mcp --to-latest --region=<REGION> --project=<PROJECT_ID>
   gh workflow enable deploy.yml
   ```

   `--to-latest` serves whatever the last deploy built, so deploy the fix first
   (9.3) if the newest revision is still the bad one.
3. **The gate compares against the last image deployed, not the one serving.** If you
   rolled back because of a bad index, the next deploy is measured against that bad
   index. Read its gate table yourself before trusting a pass.

A revision can only be rolled back to while its image exists; with the cleanup policy
from 9.2 (f) that is the last three images.

If the fault is in the code rather than the index, the other route is forward:
revert the commit on `main` by pull request and approve the deploy that follows.


## 10. The Discord bot on a VM

> **Run for real on 2026-12-07, and working.** The owner ran 10.1 to 10.5 against a
> real project: both passes of the `bot` stage of `bootstrap.sh`, the two secrets,
> `deploy-bot.sh` (twice) and the checks in 10.5. `cloud-init.yaml` booted the VM,
> `entrypoint.py` read both secrets from inside the container, and the bot connected
> to Discord. One fault was found and fixed on the way (10.5, "A container that exits
> at once").
>
> **Still UNVERIFIED**, and marked so where it appears below: rolling back and rotating
> a secret (10.6), a shell on the VM (10.7), how much memory is left during `/ask`
> and under sustained use, and every command in this section that the run did not
> need. [Not yet verified](#not-yet-verified) lists what was proven and what was not.
> Use `--dry-run` first.

What gets built:

| Thing | Name | Notes |
|---|---|---|
| Service account | `pf-helper-bot` | Can read its two secrets, pull from the `pf-helper` repository and write logs. Nothing else |
| Secrets | `discord-bot-token`, `claude-oauth-token` | Created empty; you enter the values |
| Network | `pf-helper-bot`, one subnet in your region | No firewall rules, so nothing can connect in. Outbound is allowed by default |
| VM | `pf-helper-bot` | e2-micro, Container-Optimized OS, 30 GB standard disk, Shielded VM, OS Login on, project SSH keys blocked, ephemeral external address |
| Custom role | `pfHelperBotRestart` | Get, stop and start, granted to `pf-helper-deploy` on this one VM, for the bot job the deploy workflow does not have yet (9.1) |
| Image | `<REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/bot` | The generic `bot` image plus `entrypoint.py`; tagged with the commit SHA and `live` |

How the pieces fit: the VM's boot configuration (`cloud-init.yaml`, stored as the
`user-data` metadata) writes a systemd unit on every boot. The unit pulls the image
named in the `pf-helper-image` metadata (`...bot:live`), gives
`/mnt/stateful_partition/pf-helper` to user `10001` and runs the container with that
directory mounted at `/state`. Inside the container `entrypoint.py` asks the metadata
server for the VM's own access token, reads the two secrets from Secret Manager, puts
them in the environment and replaces itself with `pf-helper bot`. The values are never
on the VM's disk, in metadata or in `docker inspect`. systemd restarts the container
whenever it exits, a minute later.

The `/ask` provider is Claude on the subscription token, the bot's default, and the
image keeps the bundled Claude CLI. `ANTHROPIC_API_KEY` must stay unset: it would take
precedence over the subscription token without a warning. Nothing here sets it.

### 10.1 Prepare (first pass of the `bot` stage)

```bash
deploy/gcp/bootstrap.sh --project <PROJECT_ID> --stage bot --dry-run
deploy/gcp/bootstrap.sh --project <PROJECT_ID> --stage bot
```

This enables the Compute Engine and Cloud Logging APIs and creates everything in the
table except the VM. The VM waits until both secrets hold a value, because a bot
without them would only be restarted in a loop. The stage refuses a region or machine
type outside the free tier (`us-west1`, `us-central1`, `us-east1`; `e2-micro`) unless
you pass `--outside-free-tier`. The zone defaults to `<REGION>-a`; pass `--zone` to
both scripts if you want another. (**UNVERIFIED** on real Google Cloud: the real run
triggered neither this refusal nor the refusal to create a second VM in another
zone. Both are covered by tests against a stand-in `gcloud` only.)

Enabling the Compute Engine API also gives the project a `default` network and a
default service account, as it does on every project. The bot uses neither.

If the first run stops at a "could not list" error straight after enabling the APIs,
the Compute Engine API may not have finished switching on: wait a minute and run the
stage again. It picks up where it stopped.

### 10.2 Enter the two secrets

Run each line **in bash** (Git Bash or Cloud Shell), paste the value and press Enter.
`read -s` shows nothing, the value is not part of the command line, and so it is not in
your shell history:

```bash
read -rs V && printf '%s' "$V" | gcloud secrets versions add discord-bot-token --data-file=- --project=<PROJECT_ID>; unset V
read -rs V && printf '%s' "$V" | gcloud secrets versions add claude-oauth-token --data-file=- --project=<PROJECT_ID>; unset V
```

Both lines worked as written on the real run.

- **`discord-bot-token`**: in the Discord developer portal open your application,
  *Bot*, *Reset Token*, then *Copy*. If the PC bot uses the same application, resetting
  the token stops it, which is what you want once the VM takes over (see 10.4).
- **`claude-oauth-token`**: run `claude setup-token` on your PC. It prints the token on
  the screen; that cannot be avoided. Copy it, paste it at the `read` prompt, then clear
  the terminal and its scrollback. The token lasts one year.

If the value is already on the clipboard you can skip the prompt (**UNVERIFIED**:
the real run used the `read` lines above, and these are not confirmed by it):

```bash
cat /dev/clipboard | gcloud secrets versions add discord-bot-token --data-file=- --project=<PROJECT_ID>   # Git Bash
pbpaste | gcloud secrets versions add discord-bot-token --data-file=- --project=<PROJECT_ID>              # macOS
```

```powershell
Get-Clipboard | gcloud secrets versions add discord-bot-token --data-file=- --project=<PROJECT_ID>        # PowerShell
```

A line break at the end of the stored value is harmless: the entrypoint trims it.
Afterwards copy something else, so the token does not stay on the clipboard.

To confirm a value went in without reading it back:

```bash
gcloud secrets versions list discord-bot-token --project=<PROJECT_ID>
gcloud secrets versions list claude-oauth-token --project=<PROJECT_ID>
```

Never put either value in the repository, a GitHub variable, instance metadata,
`config.toml` or a chat.

### 10.3 Build and push the image

```bash
deploy/gcp/deploy-bot.sh --project <PROJECT_ID> --dry-run
deploy/gcp/deploy-bot.sh --project <PROJECT_ID>
```

It checks that both secrets have a version, builds the generic `bot` target with a
fresh rules index (several minutes), builds `deploy/gcp/Dockerfile` on top of it,
pushes the result as `bot:<commit SHA>` and `bot:live`, and stops and starts the VM if
there is one. On this first run there is none, and it says so.

### 10.4 Create the VM (second pass)

**Stop the bot on your PC first.** Two processes with one Discord token both receive
every command and both answer. From here on, local development needs a second Discord
application.

```bash
deploy/gcp/bootstrap.sh --project <PROJECT_ID> --stage bot
```

This time both secrets hold a value, so the VM is created, and `pf-helper-deploy` is
given the right to stop and start it. Re-running the stage later stores the current
`cloud-init.yaml` on the VM again (it is used from the next start) and creates nothing.

`gcloud` prints two warnings about the disk as it creates the VM: that a disk under
200 GB may perform poorly, and that the 30 GB disk is larger than the 10 GB image.
Both are harmless here. The bot does little disk I/O, 30 GB is the size the free tier
covers, and the VM booted and ran with it.

### 10.5 Check that it is up

Give it two or three minutes: the first boot pulls an image of about 310 MB, which
unpacks to about 860 MB.

```bash
gcloud compute instances describe pf-helper-bot --project=<PROJECT_ID> --zone=<ZONE> --format="value(status)"
gcloud logging read 'resource.type="gce_instance" AND logName:"cos_containers"' --project=<PROJECT_ID> --freshness=15m --limit=40 --format="value(timestamp,jsonPayload.message)"
```

The first should print `RUNNING`. In the second (newest first), a healthy start shows:

- `pf-helper gcp entrypoint: DISCORD_BOT_TOKEN set from secret 'discord-bot-token'`,
  and the same for `CLAUDE_CODE_OAUTH_TOKEN`. The names appear; the values never do.
- `/ask answers at most N question(s) at once (...)`: the concurrency cap the bot chose
  from the VM's free memory. Note `N`; the design expects 1 or 2. On the real run it
  was 1: 528 MiB available, less 150 MiB for the bot, at 300 MiB per question.
- discord.py's lines about logging in and connecting to the gateway.

Each of the bot's own lines appears twice. That is a known cosmetic fault (two log
formatters are active), not two bots.

Then use `/about`, `/lookup`, `/search` and `/ask` in Discord.

What a failed start looks like, repeated once a minute until it is fixed:

| Log line contains | Meaning | Fix |
|---|---|---|
| `HTTP 404 NOT_FOUND` | The secret is missing or has no version | Step 10.2 |
| `HTTP 403 PERMISSION_DENIED` | `pf-helper-bot` may not read the secret, or the Secret Manager API is off | Re-run `bootstrap.sh --stage bot` |
| `FAILED_PRECONDITION` | The newest version of the secret is disabled or destroyed | Add a new version |
| `the metadata server did not answer` | The container cannot reach the VM's metadata server | See below |
| `Improper token has been passed` (discord.py) | The Discord token is wrong | Add a correct version, restart the VM |

**A container that exits at once.** If the log query shows nothing from the bot, the
container may have exited before its first line reached Cloud Logging, or never
started (a failed image pull, for instance). The first real run hit the first case: a
fault in `deploy/gcp/Dockerfile`, since fixed, left the bot's user unable to enter the
directory holding the entrypoint. The container exited with code 2 about once a
minute, and its own message (`can't open file ... Permission denied`) never arrived
in Cloud Logging. Two things found it:

1. **Docker's own events are logged even when the container says nothing.** Its
   create, start and die lines, the last with the exit code, are in the instance's
   `cos_system` logs, in `jsonPayload.MESSAGE` (capitals, unlike the container's
   lines). They were read there on the real run. The command below is **UNVERIFIED**
   as written; if it prints nothing, drop the `--format` flag or use the Logs
   Explorer:

   ```bash
   gcloud logging read 'resource.type="gce_instance" AND logName:"cos_system"' --project=<PROJECT_ID> --freshness=15m --limit=100 --format="value(timestamp,jsonPayload.MESSAGE)"
   ```

2. **Run the same image on your PC with the VM's flags.** The image `deploy-bot.sh`
   pushed is still in your local Docker under the same name. The flags are the ones in
   `cloud-init.yaml`, less the name and the state directory:

   ```bash
   docker run --rm --init --cap-drop ALL --security-opt no-new-privileges \
     --env PF_HELPER_GCP_SECRETS=DISCORD_BOT_TOKEN=discord-bot-token,CLAUDE_CODE_OAUTH_TOKEN=claude-oauth-token \
     <REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/bot:live
   ```

   This is how the fault above was found: the error the VM never logged was printed
   straight to the terminal. A PC has no metadata server, so an image without such a
   fault should stop at the entrypoint's `the metadata server did not answer`
   message, which is as far as this test goes. No secret is involved.

The serial console did **not** show the container's error on the real run, so do not
rely on it for this. Whether it shows the unit's output at all is **UNVERIFIED**:

```bash
gcloud compute instances get-serial-port-output pf-helper-bot --project=<PROJECT_ID> --zone=<ZONE> | tail -n 80
```

### 10.6 Restart, roll back, rotate

**Restart** (also how the VM picks up a newly pushed `bot:live`). `deploy-bot.sh`
ran these two commands on the real run, under the owner's own login, and the VM then
pulled the new image:

```bash
gcloud compute instances stop pf-helper-bot --project=<PROJECT_ID> --zone=<ZONE>
gcloud compute instances start pf-helper-bot --project=<PROJECT_ID> --zone=<ZONE>
```

**Roll back** to an earlier image: point `live` back at its commit tag, then restart.
**UNVERIFIED**: no rollback has been done, and neither command below has been run.

```bash
gcloud artifacts docker images list <REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/bot --include-tags --project=<PROJECT_ID>
gcloud artifacts docker tags add \
  <REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/bot:<EARLIER_SHA> \
  <REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/bot:live
```

An earlier image carries its own, older rules index, and the answer cache is keyed to
the index, so cached `/ask` answers start again from empty after a rollback, as they
do after any deploy.

**Roll back all of Phase 5**: stop the VM (first command above) and start the bot on
your PC again. Nothing on the PC was changed by any of this. If you reset the Discord
token in 10.2, the PC needs the new one.

**Rotate a secret** (**UNVERIFIED**: neither secret has been rotated): add a new
version (10.2), restart the VM, check the bot is up, then destroy the old version so
that it stops counting toward the free allowance:

```bash
gcloud secrets versions destroy <OLD_VERSION> --secret=discord-bot-token --project=<PROJECT_ID>
```

The bot always reads the *newest* version. Disabling the newest version does not make
it fall back to the one before; the start fails with `FAILED_PRECONDITION` until a new
version is added.

### 10.7 Getting a shell on the VM

**UNVERIFIED**: nothing in this subsection has been run. The real run was diagnosed
without a shell on the VM.

You should not need one. There is no inbound firewall rule, so there is no SSH, public
or otherwise, until you add a rule for Google's Identity-Aware Proxy range. Add it,
use it, and delete it again; `bootstrap.sh --stage bot` reports any inbound rule it
finds on the bot's network.

```bash
gcloud compute firewall-rules create pf-helper-bot-iap-ssh --project=<PROJECT_ID> \
  --network=pf-helper-bot --direction=INGRESS --action=allow --rules=tcp:22 \
  --source-ranges=35.235.240.0/20
gcloud compute ssh pf-helper-bot --project=<PROJECT_ID> --zone=<ZONE> --tunnel-through-iap
gcloud compute firewall-rules delete pf-helper-bot-iap-ssh --project=<PROJECT_ID>
```

On the VM, `sudo journalctl -u pf-helper-bot -n 100` shows the unit's output and
`docker stats --no-stream` the container's memory use.

### 10.8 Cost, and what is left to do by hand

The VM and its disk are inside the free tier. The external IPv4 address is not: about
$3.65 a month at the list price the design spec recorded. Reads of the two secrets at
each start and the logs are small beside their free allowances. Each deploy stores
another image; the cleanup policy in 9.2 (f) covers the bot's images too once you
apply it, and it also limits a rollback (10.6) to the images it keeps.

Still to do now that the bot is up, from the design spec's "done when" for Phase 5:
measure memory headroom under two back-to-back `/ask` calls (two were answered in
order on the real run, but nothing was measured; 10.7 shows how to look, and is itself
unverified), and retire the PC bot.

## Not yet verified

Marked `# UNVERIFIED:` in the scripts, or otherwise untested until the first real run:

- **Found and fixed on the first real run.** `bootstrap.sh` stopped once, when a
  workload identity pool created seconds earlier answered NOT_FOUND for its
  providers; it no longer asks a new pool for its providers and retries the
  provider create while the pool settles. `deploy-mcp.sh` deployed correctly but
  its smoke test reported status 000: a POST with no body has no Content-Length
  and Google's front end drops the connection, so the POST now carries a body.
- **Proven by that run:** the budget's project-ID filter, the audit-log edit, the
  listing field names, the no-organization path, the image starting in 512 MiB
  and picking up Cloud Run's `PORT`, both hostnames appearing in the service
  description, the Host allow-list, and Claude Code connecting with
  `claude mcp add --transport http` (so the 405 on an authenticated `GET` does
  not trouble that client).
- **Also proven on 2026-12-07:** a custom connector on claude.ai, once the full
  token was pasted. Its first attempts got `401` because the token had been
  copied off a terminal that had overwritten part of it; step 3 now says to use
  the clipboard.
- **Explained, fixed and checked on 2026-12-07:** the "Truncated response body"
  lines a minute apart were clients on the 2026-07-28 protocol POSTing
  `subscriptions/listen`, which the SDK held open as an event stream until the
  60-second timeout, after which the client asked again. That kept the instance
  billed for as long as any client stayed connected. The server now turns
  subscriptions off, so the request is refused at once. A revision built with the
  fix then served the Claude desktop app for several minutes: no request took
  longer than 6 seconds (the longest was a cold start), and no "Truncated response
  body" line appeared.
- **A re-deploy over the existing service, done by hand on 2026-12-07:**
  `deploy-mcp.sh` was run again over the running service and succeeded. That was the
  script as it stood before the index sanity gate and `--ci` were added for the
  deploy workflow. The owner reports a later manual re-deploy with the current
  script, gate included; its output was not recorded here. What is recorded is that
  the pipeline's gate afterwards found a served image carrying index stats.
- **Still untested:** token rotation.
- **The deploy workflow's setup (9.2), done for real on 2026-12-07:** the second
  bootstrap pass (a); the two environments and their branch policies (b), with `gh`,
  read back with the three check commands; the five variables (c); branch protection
  on `main` (d), with `gh`; the fork pull request setting (e), with `gh`; and the
  switch (g). Before the switch was on, the two pushes that started the workflow
  concluded "skipped", and no environment was created. **Not done:** the cleanup
  policy (f).
- **The deploy workflow has run once** (step 9): started by hand on `main` on
  2026-12-07, job `deploy` in environment `production`, approved by the owner. Checked
  before that: reading `/app/data/index-stats.json` out of the image built by the
  first deploy with the script's exact `docker run` line, from Git Bash on Windows;
  the workflow file passing `actionlint`; both scripts passing `shellcheck`. Proven by
  the run, on the real services:
  - Google accepts GitHub's token: the issuer form without a trailing slash, the
    claim mapping, and the condition as `bootstrap.sh` writes it (repository ID,
    `main`, environment `production`).
  - The run waits for approval, and the owner can approve a run the owner started.
  - `gcloud auth configure-docker`, `docker pull` and `docker push` work under the
    federated credentials the `auth` action writes.
  - `roles/artifactregistry.writer` lets the deploy identity pull the image being
    served: the gate pulled it by digest.
  - `gcloud run services describe` and `gcloud run deploy` work with the deploy
    identity's role on the one service and nothing on the project.
  - `spec.template.spec.containers[0].image` is where `describe` reports the image.
  - The index gate reads the stats from both images through a registry and passes:
    `PASSED`, with 32,242 entries in the new index.
  - A deploy that passes no `--update-secrets` keeps the token, and one that passes
    no public-access flag leaves public access on: both smoke-test requests without a
    token got `401` from the server itself, which will not start without a token.
  - The image tag `<commit SHA>-<run ID>-<attempt>`; a registry digest read on the
    runner's Docker after the push; a new revision serving 100%; the Host allow-list
    applied again; `live` moved after the smoke test.
  - The build, with its ingest, is far inside the job's 45-minute limit: the whole
    job took about two minutes, the ingest about 45 seconds of it.
- **Still unverified for the deploy workflow:**
  - **The weekly refresh, end to end**: the `schedule` event, environment
    `production-refresh` accepted by Google for it, and the unattended deploy. None
    has fired yet; the first is the next Monday at 09:17 UTC and should be checked.
  - That Google refuses `production-refresh` to a run the schedule did not start.
  - A deploy started by a push with the switch on. Only a manual run has deployed.
  - Rejecting an approval.
  - The gate failing on real data, and `--index-gate warn`.
  - Whether a run waiting for approval holds back the weekly refresh (9.3).
  - The rollback commands in 9.5.
  - The cleanup policy (9.2 (f)), and how many "versions" one push creates.
  - `gh run rerun` on a scheduled run (next item).
  - The bot deployed by the pipeline identity. The workflow has no bot job.
  - Whether a `refresh` job skipped on its schedule creates an environment. This no
    longer matters here: both environments exist with their rules.
- **A person can re-run a scheduled run.** `gh run rerun` on a weekly refresh runs
  again as a `schedule` event, so it reaches `production-refresh` without approval.
  It builds the commit that run was started for, which had already been through the
  same path; it is not a way to deploy new code unattended.
- **The Cloud Run `metadata.name` listing field when the service exists.** The first
  deploy only exercised the "no service yet" answer. If the field were wrong, a
  re-deploy would cost one extra revision and `bootstrap.sh --stage deploy` would
  keep skipping the service-level grant. Indirect evidence that it is right: that
  stage makes the grant only when the listing shows the service, and the pipeline
  then deployed with the grant. The listing's own output was not looked at.
- **Missing `environment` claim** (`bootstrap.sh`). A job with no environment carries
  no such claim. The condition cannot accept such a token, but whether Google reports
  that as "condition false" or as an evaluation error was not confirmed.
- **Issuer URL form: settled.** Google's federation guide writes the GitHub issuer
  with a trailing slash; GitHub's own token and the `google-github-actions/auth`
  README use none. The script uses none, and the token exchange in the first pipeline
  run was accepted.
- **What `pf-helper-deploy` can do with service-level rights: settled for the MCP
  deploy.** Its roles are the ones Google documents for deploying, granted on single
  resources. The first workflow run deployed with them and nothing project-wide.
  Restarting the bot's VM with its custom role is still untried (below).

### The bot (Phase 5): run for real on 2026-12-07

The owner ran section 10.1 to 10.5 against a real project. What follows is what that
run showed, in the owner's terminal output and in Cloud Logging, and what it did not.
Each open item is also marked `UNVERIFIED` where it lives (`bootstrap.sh`,
`deploy-bot.sh`, `cloud-init.yaml`, section 10).

- **Found and fixed on the first real run.** `deploy/gcp/Dockerfile` copied the
  entrypoint with `COPY --chmod=0444`. The mode was also given to the directory `COPY`
  created, the bot's user could not enter it, and the container exited at once with
  code 2 and `can't open file ... Permission denied`. The mode is now 0555. A
  container that dies that fast did not get its own message into Cloud Logging; 10.5
  describes how it was found.
- **Proven: the `bot` stage of `bootstrap.sh`, both passes.** It enabled the APIs and
  created the service account, both secrets (empty, and found with versions on the
  second pass), the per-secret accessor grants, the Artifact Registry reader grant on
  the one repository, the project-level log writer grant, the network and subnet
  (with no firewall rule created), the VM (e2-micro, Container-Optimized OS, 30 GB
  standard disk, an ephemeral external address, status `RUNNING`), and the custom
  role `pfHelperBotRestart` with its grant on the VM. A re-run found what already
  existed and did not create it again.
- **Proven: entering both secrets** with the `read -rs` lines in 10.2.
- **Proven: `deploy-bot.sh`,** run twice, the second time after the fix above. It
  built both layers, pushed the commit tag and `live`, and stopped and started the VM,
  which then pulled the new `bot:live`. The owner's own login did those restarts.
- **Proven: `cloud-init.yaml` on Container-Optimized OS.** The unit was written and
  started on boot, the credential setup and the pull worked (so `/var/lib/pf-helper`
  works as `HOME` for `docker-credential-gcr`), the container ran, and
  `Restart=always` with `RestartSec=60` retried a failing container about once a
  minute.
- **Proven: `entrypoint.py` against the real endpoints.** From inside the container,
  on the VM's Docker bridge, the metadata server answered and both secrets were read
  (so the `cloud-platform` scope plus the per-secret role is enough). The bot then
  started as the container's command, logged in and connected to the Discord gateway.
  Only the success path ran: the 403, 404 and `FAILED_PRECONDITION` answers in 10.5's
  table have been met only in the tests.
- **Proven: log shipping, and the example query.** `google-logging-enabled=true`
  ships the container's output, and `resource.type="gce_instance" AND
  logName:"cos_containers"` with `jsonPayload.message` returns its lines. Docker's
  create, start and die events are in the instance's `cos_system` logs, in
  `jsonPayload.MESSAGE`.
- **Proven: the concurrency cap.** `auto` chose 1 on this VM: 528 MiB available, less
  150 MiB for the bot, at 300 MiB per question. Two `/ask` questions sent back to back
  were answered in order, one at a time.
- **Proven: `/ask` starts the bundled Claude CLI under `--cap-drop ALL` and
  `no-new-privileges`.** The log shows `Using bundled Claude Code CLI: ...`, and no
  container exit or out-of-memory event followed it.
- **The owner's observation in Discord, not visible in the logs:** `/about`,
  `/lookup`, `/search` and `/ask` were all used. `/about` showed the licence text and
  `/ask` returned sensible answers. The logs show only that the CLI started and the
  container kept running.

Still unverified:

- **Rolling back** by moving `live` to an earlier tag (10.6). The reference for
  `gcloud artifacts docker tags add` says "create or update"; that it moves an
  existing tag was not tried. `deploy-bot.sh` moves `live` by pushing, which is a
  different path.
- **Rotating a secret** (10.6), including that a disabled newest version fails the
  start rather than falling back.
- **A shell on the VM** (10.7): IAP access with OS Login on Container-Optimized OS,
  including which OS Login role your account needs beyond project Owner, the firewall
  rule commands, and `journalctl` and `docker stats` on the VM.
- **Memory.** `/ask` ran without an out-of-memory event, including two questions
  sent back to back, which the cap of 1 answered one after the other. Memory was not
  measured while they ran, so the headroom is unknown; sustained use on 1 GiB has not
  been tried, and the cap's reserve and per-ask figures have not been tuned against
  measurements.
- **A registry outage.** `cloud-init.yaml` starts the image already on the disk when
  the pull fails; every pull on the real run succeeded.
- **How the bot stops.** The stop and start of the VM completed. Whether `docker stop`
  from `ExecStop` ends the bot within its 30 seconds, and whether the bot handled
  `SIGINT` rather than being killed, was not looked at.
- **The restart role, used by the identity it is for.** The role exists and is
  granted, but only the owner's account has restarted the VM. Three permissions on
  one VM may not be enough for `pf-helper-deploy`: `gcloud` waits on the operation it
  starts, which may need `compute.zoneOperations.get`, and that cannot be granted on a
  single VM. Nothing uses the role yet.
- **The serial console** (10.5). It did not show the container's error on the real
  run. Whether it shows the unit's output at all is open.
- **The firewall listing fields** (`name,network,direction`), and so the stage's
  report of inbound rules. The network had no rule to report, so a wrong field name
  would have looked the same. For the same reason, that a new custom network gets no
  inbound rule is as Google documents it (implied deny in, allow out) and as the
  stage's empty report suggests, not independently checked.
- **The `bot` stage run again with the VM already there**, as far as the record of
  the real run shows: storing `cloud-init.yaml` again with `add-metadata`, and the
  custom-role lookup answering "exists". The VM lookup itself (`name,zone`) is the
  one `deploy-bot.sh` used to find the VM, and the lookups for the service account,
  secrets, network and subnet were exercised by the second pass.
- **The free-tier guards on real Google Cloud**: the refusal of a second VM in
  another zone, and `--outside-free-tier`.
- **The Artifact Registry cleanup policy** (9.2 (f)), which also covers the bot's
  images.
- **Every `gcloud` command in section 10 and under "Undoing it" that the run did not
  need**: the delete and undelete commands, the firewall rule commands, `compute
  ssh`, `secrets versions destroy`, `artifacts docker images list` and `tags add`,
  and the clipboard variants in 10.2.
- **The error rows in 10.5's table**, apart from the fault described above.

Known, and not a matter of verification:

- **Each bot log line appears twice in Cloud Logging**, because two log formatters
  are active. Cosmetic; recorded as a follow-up in the design spec.
- **Any other process in the container can ask the metadata server for the same
  token**, including the Claude CLI that `/ask` starts. That is inherent in fetching
  secrets with the VM's identity. What the token can do is bounded by the roles of
  `pf-helper-bot`: read its two secrets (one of which the CLI holds anyway), pull
  images, write logs.

## Sources

All read on 2026-12-07. Google's documentation now redirects from `cloud.google.com`
to `docs.cloud.google.com`.

gcloud reference (`docs.cloud.google.com/sdk/gcloud/reference/...`):
`services enable`; `artifacts repositories create`, `list`, `add-iam-policy-binding`,
`delete`; `billing budgets create`, `list`, `delete`; `billing projects describe`;
`projects describe`, `get-iam-policy`, `set-iam-policy`, `delete`;
`iam service-accounts create`, `list`, `add-iam-policy-binding`, `delete`;
`secrets create`, `list`, `add-iam-policy-binding`, `delete`;
`secrets versions add`, `list`, `access`, `destroy`;
`iam workload-identity-pools create`, `list`, `delete`, `undelete`;
`iam workload-identity-pools providers create-oidc`, `update-oidc`, `list`, `describe`;
`run deploy`; `run services describe`, `list`, `update`, `add-iam-policy-binding`,
`delete`; `resource-manager org-policies enable-enforce`; `auth list`;
`auth configure-docker`; `topic escaping`; the top-level `gcloud` page (`--project`,
`--billing-project`, `--format`, `--quiet`).

Google Cloud guides (`docs.cloud.google.com/...`):

- `iam/docs/workload-identity-federation-with-deployment-pipelines` (pool, provider,
  attribute mapping and condition, `principalSet://` members, required APIs)
- `iam/docs/reference/rest/v1/projects.locations.workloadIdentityPools.providers`
- `logging/docs/audit/configure-data-access` and `secret-manager/docs/audit-logging`
- `run/docs/deploying` and `run/docs/reference/iam/roles` (roles needed to deploy)
- `run/docs/configuring/billing-settings` (`--cpu-throttling` is request-based billing)
- `run/docs/configuring/services/secrets` (secret as an environment variable, pinning)
- `run/docs/triggering/https-request` (the two service URL forms)
- `run/docs/authenticating/public` (`--no-invoker-iam-check` and `allUsers`)
- `run/docs/container-contract` (x86-64 Linux)
- `run/docs/reference/rest/v2/projects.locations.services` (`urls`)
- `artifact-registry/docs/docker/pushing-and-pulling` and `artifact-registry/docs/access-control`
- `billing/docs/how-to/budgets`, `billing/docs/how-to/budget-api-overview`,
  `billing/docs/how-to/budget-api-setup`
- `resource-manager/docs/organization-policy/restricting-service-accounts`
- `sdk/docs/install-sdk` and `shell/docs/how-cloud-shell-works`
- The REST reference landing pages for Cloud Run, Artifact Registry, Secret Manager,
  IAM, IAM Credentials, Security Token Service, Resource Manager, Cloud Billing and
  the Billing Budget API (for the exact service names to enable)

For the bot (section 10), also read on 2026-12-07:

- `container-optimized-os/docs/how-to/run-container-instance` (the systemd unit in
  cloud-init, `docker-credential-gcr configure-docker --registries`, why `HOME` is set)
- `container-optimized-os/docs/how-to/create-configure-instance` (`user-data`,
  `write_files` and `runcmd` run on every boot, `systemctl enable` does not work)
- `container-optimized-os/docs/concepts/disks-and-filesystem` (`/etc` is not kept,
  `/var` and `/mnt/stateful_partition` are)
- `container-optimized-os/docs/how-to/logging` (`google-logging-enabled`,
  `cos_containers`, `roles/logging.logWriter`)
- `compute/docs/access/authenticate-workloads` (the metadata server's token address,
  header and answer)
- `secret-manager/docs/reference/rest/v1/projects.secrets.versions/access` (the
  address, the `latest` alias, the permission and scope)
- `free/docs/free-cloud-features` (one e2-micro in three US regions, 30 GB of standard
  disk, Secret Manager and Artifact Registry allowances)
- `firewall/docs/firewalls` (implied rules; the rules pre-populated on `default`)
- `iap/docs/using-tcp-forwarding` (the 35.235.240.0/20 range and the firewall rule)
- gcloud reference: `compute instances create`, `add-iam-policy-binding`,
  `add-metadata`, `stop` and `get-serial-port-output`; `compute networks create`;
  `compute networks subnets create` and `list`; `iam roles create` and `list`;
  `artifacts docker tags add`; `logging read`

Their reference pages were **not** read; these were written from memory:
`compute instances list`, `describe`, `start` and `delete`; `compute networks list`
and `delete`; `compute networks subnets delete`; `compute firewall-rules list` and
`delete`; `compute ssh`; `iam roles delete` and `undelete`;
`artifacts docker images list`; `projects remove-iam-policy-binding`. The real run of
2026-12-07 used `compute instances list`, `describe` and `start`,
`compute networks list` and `compute firewall-rules list` (the last with nothing to
list). The rest are part of what is unverified.

GitHub (`docs.github.com/en/...`):

- `actions/reference/security/oidc` and `actions/concepts/security/openid-connect`
  (the `repository_id`, `ref`, `environment` and `event_name` claims; the example token
  shows `repository_id` as a string)
- `actions/how-tos/deploy/configure-and-manage-deployments/manage-environments`
- `repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository`
- `github.com/google-github-actions/auth` README (issuer URL, `principalSet` example)

For the deploy workflow, read on 2026-12-07:

- `github.com/google-github-actions/auth` README at v3.0.0 (inputs for federation
  through a service account, the credentials file in the workspace, checkout first)
  and `github.com/google-github-actions/setup-gcloud` README at v3.0.1
- GitHub Actions documentation through Context7 (`/websites/github_en_actions`):
  `concurrency` and its one-pending-run rule, `workflow_dispatch` inputs, the `vars`
  context, the `schedule` event (default branch only; disabled after 60 days without
  activity in a public repository)
- Artifact Registry documentation through Context7
  (`/websites/cloud_google_artifact-registry`): the cleanup policy file format,
  `set-cleanup-policies`, dry run as the default, keep rules winning over delete rules
- Action commit SHAs were read from each repository's tag list with `gh api
  repos/<owner>/<repo>/tags`: `actions/checkout` v7.0.1,
  `google-github-actions/auth` v3.0.0, `google-github-actions/setup-gcloud` v3.0.1
- Not re-read for this step, and so from memory: GitHub's REST reference for
  environments, deployment branch policies and branch protection (the `gh api` calls
  in 9.2, which have since run as written), and the gcloud reference for `run services update-traffic` and
  `run revisions list` (9.5)

Anthropic and Docker:

- `support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp`
- `code.claude.com/docs/en/mcp` (`claude mcp add --transport http ... --header`)
- Docker documentation for `docker image inspect` and `RepoDigests`, read through
  Context7 (`/docker/docs`)
