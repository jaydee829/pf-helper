# PF_Helper on Google Cloud: owner runbook

> **Run for real on 2026-12-07.** Both scripts were run against a real project:
> `bootstrap.sh` (stages `base`, `mcp` and `deploy`, then re-run, which created
> nothing new) and `deploy-mcp.sh`, after which Claude Code connected to the
> deployed server and called its tools. Two faults found on the way are fixed and
> described under [Not yet verified](#not-yet-verified), which also lists what is
> still untested. Use `--dry-run` first.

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

`all` runs three stages in order. Each can also be run alone with `--stage`.

| Stage | Creates |
|---|---|
| `base` | Enables the APIs (Cloud Run, Artifact Registry, Secret Manager, IAM, IAM Credentials, Security Token Service, Resource Manager, Cloud Billing, Billing Budgets). Docker repository `pf-helper` in Artifact Registry. A monthly budget of $10 on this project with alerts at 50%, 90% and 100%. Data Access audit logs for Secret Manager. |
| `mcp` | Service account `pf-helper-mcp` (what the server runs as). The **empty** secret `mcp-access-token`. Permission for `pf-helper-mcp`, and nobody else, to read that one secret. |
| `deploy` | Service account `pf-helper-deploy` (what GitHub Actions will deploy as, in Phase 6), with rights on single resources only: push to the one repository, deploy the one Cloud Run service, run things as `pf-helper-mcp`. It gets **no** role on the project and **no** access to any secret. A Workload Identity Federation pool and GitHub provider that accept a token only from this repository (by numeric ID), on `refs/heads/main`, in the `production` environment, or in `production-refresh` when the run was started by the schedule. Only `pf-helper-deploy` can be used through the pool. |
| `bot` | Nothing. Exits with an error: it arrives with Phase 5. |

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
  `bootstrap.sh --project <PROJECT_ID> --stage deploy` again. Until Phase 6 nothing
  uses `pf-helper-deploy`, so there is no hurry.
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
as intended), and paste it straight into the client or a password manager:

```bash
gcloud secrets versions access <VERSION> --secret=mcp-access-token --project=<PROJECT_ID>
```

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
   pass `--allow-dirty`) and pushes it to
   `<REGION>-docker.pkg.dev/<PROJECT_ID>/pf-helper/mcp`.
3. Deploys the Cloud Run service `pf-helper-mcp` **by image digest**, running as
   `pf-helper-mcp`, with request-based billing, 0 to 1 instances, 1 vCPU, 512 MiB, a
   60-second request timeout and the token injected as `PF_HELPER_MCP_TOKEN`. The
   container's command is left as the image defines it: it binds `0.0.0.0` on
   `$PORT`, and Cloud Run sets `PORT`.
4. Sets `PF_HELPER_MCP_ALLOWED_HOSTS` to the service's own hostnames (see below).
5. Smoke test: a `POST` and a `GET` to `/mcp` without the token must both answer
   `401`. It then prints the URL and the `claude mcp add` command.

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
*These labels are taken from Anthropic's help article and have not been checked
against the live screens; they may differ.*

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
stored images pass its free half gigabyte, so delete old images now and then until the
Phase 6 workflow does it.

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

A deleted workload identity pool is kept for a while before it is purged and its ID
cannot be reused meanwhile. If the bootstrap then fails to create the pool, restore
it: `gcloud iam workload-identity-pools undelete pf-helper-github --location=global
--project=<PROJECT_ID>`. The audit-log setting and the enabled APIs are left in place;
neither costs anything on its own.

## 9. GitHub settings for the deploy workflow

**Needed for Phase 6, not for the first manual deploy.** The workflow does not exist
yet. These settings live in GitHub, not in the repository, so nothing in the code can
check them; the provider condition from step 2 is the backstop if one is wrong.

1. **Environment `production`** (*Settings > Environments > New environment*): tick
   *Required reviewers* and add yourself; under *Deployment branches and tags* choose
   *Selected branches and tags* and allow only `main`.
2. **Environment `production-refresh`**: no reviewer; the same branch rule, `main`
   only. It is for the weekly scheduled index refresh, and Google accepts it only when
   the run was started by the schedule.
3. **Branch protection on `main`** (*Settings > Branches* or *Rules*): require a pull
   request, require the CI checks to pass, and do not allow force pushes.
4. **Fork pull requests** (*Settings > Actions > General > Approval for running fork
   pull request workflows from contributors*): choose *Require approval for all
   external contributors*.
5. **Variables, not secrets** (*Settings > Secrets and variables > Actions >
   Variables*): the project ID, the region, and the two values the bootstrap prints at
   the end (the workload identity provider's full name and the deploy service
   account's email). None of them grants access on its own.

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
- **Still untested:** a custom connector in Claude Desktop / claude.ai, a re-deploy
  over the existing service, token rotation, and anything the deploy identity
  does (Phase 6).
- **Missing `environment` claim** (`bootstrap.sh`). A job with no environment carries
  no such claim. The condition cannot accept such a token, but whether Google reports
  that as "condition false" or as an evaluation error was not confirmed.
- **Both hostnames in `describe` output** (`deploy-mcp.sh`). The documentation says a
  service has two `run.app` hostnames and shows how to read one (`status.url`). The
  script scrapes every `run.app` URL from the JSON description; whether the hash-based
  one appears there was not confirmed. If it does not, requests to that hostname get
  `421` and the deterministic one works.
- **The `Host` header Cloud Run forwards.** Assumed to be the `run.app` hostname the
  client used, with no port. A `421` on an authenticated request means it is not.
- **The budget's project filter** (`bootstrap.sh`). gcloud documents
  `--filter-projects` as `projects/{project_id}`, which is what the script passes;
  the Budget API's own reference says only `projects/{project}`. If the ID form is
  refused, the create fails (it does not fall back to an unscoped budget): create the
  budget in the console, scoped to this project, and re-run with `--skip-budget`.
  After the first run, check in *Billing > Budgets & alerts* that the budget's scope
  shows this project only.
- **The image on Cloud Run.** The image was built and run locally, not on Cloud Run:
  that its command picks up Cloud Run's `PORT`, and that the index fits in 512 MiB
  there, are untested.
- **Listing field names.** Existence checks read `name`, `email`, `displayName` and
  `metadata.name` from `gcloud ... list --format=value(...)`. These follow the REST
  resources, but the exact output was not seen. A wrong field makes a resource look
  absent, and the following `create` then fails with "already exists"; it cannot
  delete or overwrite anything. The same goes for the other values read back:
  `billingEnabled` (expected to print `True`), `parent.type`, `attributeCondition`,
  and the `state=ENABLED` filter on secret versions. Each fails closed: the script
  stops with a message rather than going on.
- **`gcloud billing projects describe` before the Cloud Billing API is enabled.** The
  preflight calls it first. If it fails on a brand-new project, enable the API by
  hand (`gcloud services enable cloudbilling.googleapis.com --project=<PROJECT_ID>`)
  and run again.
- **`--billing-project` on the budget commands.** A documented gcloud-wide flag, used
  so the Budget API call is counted against this project; not confirmed to be needed.
- **Issuer URL form.** Google's federation guide writes the GitHub issuer with a
  trailing slash; GitHub's own token and the `google-github-actions/auth` README use
  none. The script uses none.
- **What `pf-helper-deploy` can actually do with service-level rights.** Its roles are
  the ones Google documents for deploying, granted on single resources. Whether
  `gcloud run deploy` also needs something project-wide is a Phase 6 question.
- **Connector form labels.** From the help article, not the live UI.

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

GitHub (`docs.github.com/en/...`):

- `actions/reference/security/oidc` and `actions/concepts/security/openid-connect`
  (the `repository_id`, `ref`, `environment` and `event_name` claims; the example token
  shows `repository_id` as a string)
- `actions/how-tos/deploy/configure-and-manage-deployments/manage-environments`
- `repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository`
- `github.com/google-github-actions/auth` README (issuer URL, `principalSet` example)

Anthropic and Docker:

- `support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp`
- `code.claude.com/docs/en/mcp` (`claude mcp add --transport http ... --header`)
- Docker documentation for `docker image inspect` and `RepoDigests`, read through
  Context7 (`/docker/docs`)
