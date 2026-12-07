#!/usr/bin/env bash
# One-time Google Cloud setup for PF_Helper. Run by the project owner under their
# own `gcloud` login; safe to run again at any time.
#
# First run against a real project on 2026-12-07 (stages base, mcp and deploy, then
# again to confirm nothing is created twice). README.md in this directory says what
# that proved, what is still untested, and which documentation pages each command
# was checked against.
#
# The `bot` stage (rollout Phase 5) was run against a real project on 2026-12-07, both
# passes, and the bot came up on the VM it created. Comments marked UNVERIFIED in that
# stage are what the run did not exercise; README.md lists them. Run it with --dry-run
# first.
#
# The script never generates, reads, prints or logs a secret value. It creates the
# empty secrets and ends by printing the commands the owner runs to fill them.

set -euo pipefail

# Fixed names. The spec (docs/superpowers/specs/2026-12-06-gcp-deployment-design.md)
# and deploy-mcp.sh refer to these, so they are not options.
readonly REPOSITORY="pf-helper"
readonly MCP_SERVICE="pf-helper-mcp"
readonly MCP_SA="pf-helper-mcp"
readonly DEPLOY_SA="pf-helper-deploy"
readonly MCP_SECRET="mcp-access-token"
readonly WIF_POOL="pf-helper-github"
readonly WIF_PROVIDER="github-actions"

# The bot (rollout Phase 5). cloud-init.yaml and deploy-bot.sh use the same names.
readonly BOT_SA="pf-helper-bot"
readonly BOT_VM="pf-helper-bot"
readonly BOT_IMAGE_NAME="bot"
readonly BOT_SECRETS=(discord-bot-token claude-oauth-token)
# The bot gets a network of its own, so the inbound rules that Google pre-populates on
# a project's `default` network (SSH, RDP, ICMP) never apply to it. A new network has
# no rules, which leaves only the implied ones: all inbound denied, all outbound allowed.
readonly BOT_NETWORK="pf-helper-bot"
readonly BOT_SUBNET="pf-helper-bot"
readonly BOT_SUBNET_RANGE="10.80.0.0/24"
readonly BOT_RESTART_ROLE="pfHelperBotRestart"
# The free tier covers one e2-micro in one of these regions and 30 GB of standard disk.
readonly FREE_TIER_REGIONS=(us-west1 us-central1 us-east1)
readonly FREE_TIER_MACHINE_TYPE="e2-micro"
readonly BOT_DISK_SIZE="30GB"
readonly BOT_DISK_TYPE="pd-standard"
readonly BOT_APIS=(
  compute.googleapis.com
  logging.googleapis.com
)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# The GitHub repository allowed to deploy, by numeric ID: a name can be re-registered
# by someone else after a rename or deletion, an ID cannot.
readonly GITHUB_REPOSITORY_ID="1254069261"
readonly GITHUB_REF="refs/heads/main"
# UNVERIFIED until a GitHub token is exchanged (Phase 6): the form without a
# trailing slash. The provider was created with it. It matches the `iss` claim in
# GitHub's token and the google-github-actions/auth README; Google's federation
# guide writes it with a trailing slash.
readonly GITHUB_ISSUER="https://token.actions.githubusercontent.com"

# Every claim the condition reads is also mapped: Google's guide says a condition
# field needs a mapping, and the binding below is on attribute.repository_id.
readonly WIF_ATTRIBUTE_MAPPING="google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,attribute.ref=assertion.ref,attribute.environment=assertion.environment,attribute.event_name=assertion.event_name"

# `production` is the approved deploy; `production-refresh` has no reviewer, so it is
# accepted only for the weekly scheduled run. A job with no environment carries no
# `environment` claim and is rejected.
# UNVERIFIED: that a missing `environment` claim makes the condition fail rather than
# error in some other way. Either outcome rejects the token.
readonly WIF_ATTRIBUTE_CONDITION="assertion.repository_id == '${GITHUB_REPOSITORY_ID}' && assertion.ref == '${GITHUB_REF}' && (assertion.environment == 'production' || (assertion.environment == 'production-refresh' && assertion.event_name == 'schedule'))"

readonly APIS=(
  run.googleapis.com
  artifactregistry.googleapis.com
  secretmanager.googleapis.com
  iam.googleapis.com
  iamcredentials.googleapis.com
  sts.googleapis.com
  cloudresourcemanager.googleapis.com
  cloudbilling.googleapis.com
  billingbudgets.googleapis.com
)

PROJECT_ID="${PF_HELPER_GCP_PROJECT:-}"
REGION="${PF_HELPER_GCP_REGION:-us-central1}"
ZONE="${PF_HELPER_GCP_ZONE:-}"
MACHINE_TYPE="${PF_HELPER_GCP_BOT_MACHINE_TYPE:-$FREE_TIER_MACHINE_TYPE}"
OUTSIDE_FREE_TIER=0
BILLING_ACCOUNT="${PF_HELPER_GCP_BILLING_ACCOUNT:-}"
BUDGET_AMOUNT="${PF_HELPER_GCP_BUDGET_AMOUNT:-10USD}"
STAGE=""
DRY_RUN=0
SKIP_BUDGET=0
SKIP_AUDIT_LOGS=0
ENFORCE_NO_SA_KEYS=0
# A service account is not always visible to IAM the moment it is created.
# Ten seconds was enough on the first real run. If a binding fails with "does not
# exist", re-run.
SA_SETTLE_SECONDS="${PF_HELPER_GCP_SA_SETTLE_SECONDS:-10}"

# How many times a create is tried while the resource it depends on settles.
SETTLE_ATTEMPTS="${PF_HELPER_GCP_SETTLE_ATTEMPTS:-6}"

PROJECT_NUMBER=""
TMP_DIR=""

usage() {
  cat <<'EOF'
Usage: bootstrap.sh --project PROJECT_ID --stage base|mcp|deploy|bot|all [options]

Stages (each is safe to re-run):
  base     enable APIs, Artifact Registry repository, billing budget, Secret
           Manager Data Access audit logs
  mcp      runtime identity pf-helper-mcp, the empty secret mcp-access-token, and
           access to that one secret for that one identity
  deploy   identity pf-helper-deploy with roles on single resources only, the
           Workload Identity Federation pool and GitHub provider
  bot      runtime identity pf-helper-bot, the empty secrets discord-bot-token and
           claude-oauth-token, a network with no inbound rules, and the e2-micro
           VM pf-helper-bot. The VM is created only once both secrets hold a
           value, so this stage is run twice
  all      base, then mcp, then deploy, then bot

Options:
  --project ID            Google Cloud project ID      (env PF_HELPER_GCP_PROJECT)
  --region REGION         default us-central1          (env PF_HELPER_GCP_REGION)
  --zone ZONE             the bot VM's zone; default REGION-a (env PF_HELPER_GCP_ZONE)
  --machine-type TYPE     the bot VM's size; default e2-micro
                                               (env PF_HELPER_GCP_BOT_MACHINE_TYPE)
  --outside-free-tier     allow a region or machine type the free tier does not cover
  --billing-account ID    default: the account linked to the project
                                                (env PF_HELPER_GCP_BILLING_ACCOUNT)
  --budget-amount AMOUNT  default 10USD; must be in the billing account's currency
  --skip-budget           do not create the budget (set it up in the console)
  --skip-audit-logs       do not edit the project's audit-log configuration
  --enforce-no-sa-keys    in an organization, turn on the policy that forbids
                          service-account keys
  --dry-run               print every command that would change something; run
                          nothing, not even read-only calls
  -h, --help              this text
EOF
}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

say() {
  printf '==> %s\n' "$*"
}

note() {
  printf '    note: %s\n' "$*"
}

# Run a command that changes something. In a dry run it is only printed.
run() {
  if ((DRY_RUN)); then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

# True when one line of stdin, or its last path segment, equals $1. gcloud prints
# some resources by short ID and others by full resource name.
has_name() {
  local wanted="$1" line
  while IFS= read -r line; do
    line="${line%$'\r'}"
    if [[ "$line" == "$wanted" || "${line##*/}" == "$wanted" ]]; then
      return 0
    fi
  done
  return 1
}

# Existence is decided from a listing, not from a failed `describe`: a listing
# succeeds with no rows when the resource is absent, so any failure here is a real
# error (permissions, network) and stops the script instead of looking like "absent".
# The fields asked for (name, email, displayName) were confirmed by a real re-run,
# which found every resource. UNVERIFIED: `metadata.name` for a Cloud Run service
# that exists. A wrong field makes a resource look absent, and the create that
# follows then fails with "already exists"; it cannot delete or overwrite anything.
listed() {
  local wanted="$1" out
  shift
  out="$("$@")" || die "could not list resources with: $*"
  has_name "$wanted" <<<"$out"
}

# Run a create that depends on a resource made a moment ago. Google's control
# plane is eventually consistent: the first real run of this script created a pool
# and was told NOT_FOUND when it used it seconds later. Only the wait is repeated;
# a failure that outlasts the attempts is left for the caller to report.
run_until_settled() {
  if ((DRY_RUN)); then
    run "$@"
    return 0
  fi
  local attempt
  for ((attempt = 1; attempt <= SETTLE_ATTEMPTS; attempt++)); do
    if "$@"; then
      return 0
    fi
    if ((attempt < SETTLE_ATTEMPTS)); then
      note "not ready yet; trying again (attempt $((attempt + 1)) of $SETTLE_ATTEMPTS)"
      if ((SA_SETTLE_SECONDS > 0)); then
        sleep "$SA_SETTLE_SECONDS"
      fi
    fi
  done
  return 1
}

sa_email() {
  printf '%s@%s.iam.gserviceaccount.com' "$1" "$PROJECT_ID"
}

parse_args() {
  while (($#)); do
    case "$1" in
      --project) PROJECT_ID="${2:-}"; shift 2 || die "--project needs a value" ;;
      --project=*) PROJECT_ID="${1#*=}"; shift ;;
      --region) REGION="${2:-}"; shift 2 || die "--region needs a value" ;;
      --region=*) REGION="${1#*=}"; shift ;;
      --zone) ZONE="${2:-}"; shift 2 || die "--zone needs a value" ;;
      --zone=*) ZONE="${1#*=}"; shift ;;
      --machine-type) MACHINE_TYPE="${2:-}"; shift 2 || die "--machine-type needs a value" ;;
      --machine-type=*) MACHINE_TYPE="${1#*=}"; shift ;;
      --outside-free-tier) OUTSIDE_FREE_TIER=1; shift ;;
      --billing-account) BILLING_ACCOUNT="${2:-}"; shift 2 || die "--billing-account needs a value" ;;
      --billing-account=*) BILLING_ACCOUNT="${1#*=}"; shift ;;
      --budget-amount) BUDGET_AMOUNT="${2:-}"; shift 2 || die "--budget-amount needs a value" ;;
      --budget-amount=*) BUDGET_AMOUNT="${1#*=}"; shift ;;
      --stage) STAGE="${2:-}"; shift 2 || die "--stage needs a value" ;;
      --stage=*) STAGE="${1#*=}"; shift ;;
      --skip-budget) SKIP_BUDGET=1; shift ;;
      --skip-audit-logs) SKIP_AUDIT_LOGS=1; shift ;;
      --enforce-no-sa-keys) ENFORCE_NO_SA_KEYS=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      -h | --help) usage; exit 0 ;;
      *) die "unknown argument: $1 (see --help)" ;;
    esac
  done

  case "$STAGE" in
    base | mcp | deploy | bot | all) ;;
    "") die "--stage is required: base, mcp, deploy, bot or all" ;;
    *) die "unknown stage '$STAGE': use base, mcp, deploy, bot or all" ;;
  esac
  [[ -n "$PROJECT_ID" ]] || die "--project is required (or set PF_HELPER_GCP_PROJECT)"
  [[ -n "$REGION" ]] || die "--region must not be empty"
  ZONE="${ZONE:-${REGION}-a}"
  if [[ "$STAGE" == "bot" || "$STAGE" == "all" ]]; then
    check_bot_shape
  fi
}

# Run before anything is read or changed, so a shape that would be billed is refused
# with nothing half-made.
check_bot_shape() {
  [[ "$ZONE" == "$REGION"-* ]] ||
    die "zone '$ZONE' is not in region '$REGION': pass a zone such as ${REGION}-a, or the matching --region"
  [[ -n "$MACHINE_TYPE" ]] || die "--machine-type must not be empty"
  [[ -f "$SCRIPT_DIR/cloud-init.yaml" ]] ||
    die "cloud-init.yaml is missing from $SCRIPT_DIR: the bot VM's boot configuration is read from it"
  if ((OUTSIDE_FREE_TIER)); then
    return 0
  fi
  local region covered=0
  for region in "${FREE_TIER_REGIONS[@]}"; do
    if [[ "$region" == "$REGION" ]]; then
      covered=1
    fi
  done
  ((covered)) ||
    die "region '$REGION' is outside the free tier for the bot VM (covered: ${FREE_TIER_REGIONS[*]}): choose one of those, or pass --outside-free-tier to accept the charge"
  [[ "$MACHINE_TYPE" == "$FREE_TIER_MACHINE_TYPE" ]] ||
    die "machine type '$MACHINE_TYPE' is outside the free tier (covered: $FREE_TIER_MACHINE_TYPE): pass --outside-free-tier to accept the charge"
}

preflight() {
  if ((DRY_RUN)); then
    PROJECT_NUMBER="<PROJECT_NUMBER>"
    say "Dry run: nothing is read or changed; every resource is assumed to be missing"
    return 0
  fi

  say "Checking prerequisites"
  command -v gcloud >/dev/null 2>&1 ||
    die "gcloud is not installed: install the Google Cloud CLI (https://cloud.google.com/sdk/docs/install) or use Cloud Shell"

  local account
  account="$(gcloud auth list --filter=status:ACTIVE --format="value(account)")" ||
    die "could not read the gcloud login state: run 'gcloud auth login'"
  [[ -n "$account" ]] || die "gcloud is not logged in: run 'gcloud auth login'"

  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format="value(projectNumber)")" ||
    die "project '$PROJECT_ID' was not found or this login cannot see it: check the ID with 'gcloud projects list'"
  PROJECT_NUMBER="${PROJECT_NUMBER%$'\r'}"
  [[ "$PROJECT_NUMBER" =~ ^[0-9]+$ ]] ||
    die "could not read the project number of '$PROJECT_ID': check the ID with 'gcloud projects list'"

  # This runs before the base stage enables the Cloud Billing API; on a new project
  # it answered all the same.
  local billing
  billing="$(gcloud billing projects describe "$PROJECT_ID" --format="value(billingEnabled)")" ||
    die "could not read billing for '$PROJECT_ID': link a billing account at https://console.cloud.google.com/billing/projects"
  billing="${billing%$'\r'}"
  [[ "$billing" == "True" || "$billing" == "true" ]] ||
    die "billing is not enabled on '$PROJECT_ID': link a billing account at https://console.cloud.google.com/billing/projects"
}

# ---------------------------------------------------------------------------
# base
# ---------------------------------------------------------------------------

enable_apis() {
  say "Enabling APIs"
  run gcloud services enable "${APIS[@]}" --project="$PROJECT_ID"
}

ensure_repository() {
  if ! ((DRY_RUN)) && listed "$REPOSITORY" gcloud artifacts repositories list \
    --project="$PROJECT_ID" --location="$REGION" --format="value(name)"; then
    say "Artifact Registry repository '$REPOSITORY' exists"
    return 0
  fi
  say "Creating Artifact Registry repository '$REPOSITORY' in $REGION"
  run gcloud artifacts repositories create "$REPOSITORY" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --repository-format=docker \
    --description="PF_Helper container images"
}

ensure_budget() {
  if ((SKIP_BUDGET)); then
    note "budget skipped (--skip-budget): create one in the console under Billing > Budgets & alerts"
    return 0
  fi

  local account="$BILLING_ACCOUNT" display_name="pf-helper monthly (${PROJECT_ID})"
  if ((DRY_RUN)); then
    account="${account:-<BILLING_ACCOUNT_ID>}"
  else
    if [[ -z "$account" ]]; then
      account="$(gcloud billing projects describe "$PROJECT_ID" --format="value(billingAccountName)")" ||
        die "could not read the billing account of '$PROJECT_ID': pass --billing-account"
      account="${account%$'\r'}"
    fi
    account="${account#billingAccounts/}"
    [[ -n "$account" ]] || die "no billing account found for '$PROJECT_ID': pass --billing-account"

    # --billing-project: the Budget API is called on behalf of this project, where
    # base has just enabled it; without it gcloud may use a shared quota project.
    # The commands work with the flag; whether they would without it was not tried.
    local existing
    existing="$(gcloud billing budgets list --billing-account="$account" \
      --billing-project="$PROJECT_ID" --format="value(displayName)")" ||
      die "could not list budgets on billing account '$account': this needs Billing Account Administrator or Costs Manager on the account, or re-run with --skip-budget"
    if has_name "$display_name" <<<"$existing"; then
      say "Budget '$display_name' exists"
      return 0
    fi
  fi

  # A budget sends alerts; it does not stop spending. With no notification channel
  # given, the alerts go to the billing account's administrators and users.
  # --filter-projects: a billing account can pay for other projects too, and
  # without the filter this budget would count their spending as well.
  # The project-ID form of the filter, as gcloud documents it, was accepted on the
  # first real run. Had it been refused the create would have failed outright; it
  # cannot create an unscoped budget.
  say "Creating budget '$display_name' ($BUDGET_AMOUNT a month, alerts at 50%, 90% and 100%)"
  run gcloud billing budgets create \
    --billing-account="$account" \
    --billing-project="$PROJECT_ID" \
    --display-name="$display_name" \
    --budget-amount="$BUDGET_AMOUNT" \
    --calendar-period=month \
    --filter-projects="projects/${PROJECT_ID}" \
    --threshold-rule=percent=0.5 \
    --threshold-rule=percent=0.9 \
    --threshold-rule=percent=1.0
}

find_python() {
  local candidate
  for candidate in python3 python; do
    # Run it rather than trust the name: on Windows `python3` can be a Store
    # placeholder that exists on PATH and does nothing.
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  return 1
}

# Data Access audit logs are part of the project's IAM policy (`auditConfigs`), and
# gcloud has no command that edits only that part. Google's documented route is
# get-iam-policy, edit, set-iam-policy. set-iam-policy always rewrites `bindings`
# and `etag`, so the policy is passed through whole and the write is refused unless
# both are still present: a policy without bindings would lock everyone out.
ensure_secret_audit_logs() {
  if ((SKIP_AUDIT_LOGS)); then
    note "audit logs skipped (--skip-audit-logs): in the console open IAM & Admin > Audit Logs, pick Secret Manager API and tick all three Data Access types"
    return 0
  fi
  if ((DRY_RUN)); then
    say "Would enable Data Access audit logs (ADMIN_READ, DATA_READ, DATA_WRITE) for secretmanager.googleapis.com"
    printf '[dry-run] gcloud projects get-iam-policy %q --format=json > POLICY_FILE\n' "$PROJECT_ID"
    printf '[dry-run] (add the secretmanager.googleapis.com entry to auditConfigs in POLICY_FILE)\n'
    printf '[dry-run] gcloud projects set-iam-policy %q POLICY_FILE --quiet\n' "$PROJECT_ID"
    return 0
  fi

  local python
  python="$(find_python)" ||
    die "python3 is needed to edit the audit-log configuration: install it, or re-run with --skip-audit-logs and enable the logs in the console"

  TMP_DIR="$(mktemp -d)"
  local policy="$TMP_DIR/policy.json" outcome
  gcloud projects get-iam-policy "$PROJECT_ID" --format=json >"$policy" ||
    die "could not read the IAM policy of '$PROJECT_ID'"

  outcome="$("$python" - "$policy" <<'PY'
import json
import sys

SERVICE = "secretmanager.googleapis.com"
WANTED = ("ADMIN_READ", "DATA_READ", "DATA_WRITE")

path = sys.argv[1]
with open(path, encoding="utf-8") as handle:
    policy = json.load(handle)

if not isinstance(policy, dict) or not policy.get("bindings") or not policy.get("etag"):
    print("refused")
    sys.exit(0)

configs = policy.setdefault("auditConfigs", [])


def enabled(service: str) -> set[str]:
    """Log types switched on for `service` with nobody exempted."""
    return {
        entry.get("logType")
        for config in configs
        if config.get("service") == service
        for entry in config.get("auditLogConfigs", [])
        if not entry.get("exemptedMembers")
    }


if set(WANTED) <= enabled(SERVICE) | enabled("allServices"):
    print("present")
    sys.exit(0)

config = next((c for c in configs if c.get("service") == SERVICE), None)
if config is None:
    config = {"service": SERVICE, "auditLogConfigs": []}
    configs.append(config)
entries = config.setdefault("auditLogConfigs", [])
for log_type in WANTED:
    # An existing entry is kept as it is, exemptions included: removing an
    # exemption somebody chose is not this script's call.
    if not any(entry.get("logType") == log_type for entry in entries):
        entries.append({"logType": log_type})

with open(path, "w", encoding="utf-8") as handle:
    json.dump(policy, handle, indent=2)
print("changed")
PY
  )" || die "could not edit the audit-log configuration"
  outcome="${outcome%$'\r'}"

  case "$outcome" in
    present)
      say "Data Access audit logs for Secret Manager are already on"
      ;;
    changed)
      say "Enabling Data Access audit logs for Secret Manager"
      gcloud projects set-iam-policy "$PROJECT_ID" "$policy" --quiet >/dev/null ||
        die "could not write the IAM policy (if it changed in the meantime, re-run)"
      ;;
    *)
      die "the IAM policy read from '$PROJECT_ID' has no bindings or etag; refusing to write it back"
      ;;
  esac
}

# The policy that forbids service-account keys can only be set where there is an
# organization. A personal project has none, and that is not an error.
check_sa_key_policy() {
  if ((DRY_RUN)); then
    if ((ENFORCE_NO_SA_KEYS)); then
      run gcloud resource-manager org-policies enable-enforce \
        iam.disableServiceAccountKeyCreation --project="$PROJECT_ID"
    fi
    return 0
  fi

  local parent
  parent="$(gcloud projects describe "$PROJECT_ID" --format="value(parent.type)")" ||
    die "could not read the parent of project '$PROJECT_ID'"
  parent="${parent%$'\r'}"
  if [[ -z "$parent" ]]; then
    note "this project is not in an organization, so the 'no service-account keys' policy cannot be set; the rule is kept by never creating a key"
    return 0
  fi
  if ((ENFORCE_NO_SA_KEYS)); then
    say "Enforcing the policy that forbids service-account keys"
    run gcloud resource-manager org-policies enable-enforce \
      iam.disableServiceAccountKeyCreation --project="$PROJECT_ID"
  else
    note "this project is in an organization: re-run with --enforce-no-sa-keys to forbid service-account keys (needs Organization Policy Administrator)"
  fi
}

stage_base() {
  say "Stage: base"
  enable_apis
  ensure_repository
  ensure_budget
  ensure_secret_audit_logs
  check_sa_key_policy
}

# ---------------------------------------------------------------------------
# mcp
# ---------------------------------------------------------------------------

ensure_service_account() {
  local name="$1" display="$2"
  if ! ((DRY_RUN)) && listed "$(sa_email "$name")" gcloud iam service-accounts list \
    --project="$PROJECT_ID" --format="value(email)"; then
    say "Service account '$name' exists"
    return 0
  fi
  say "Creating service account '$name'"
  run gcloud iam service-accounts create "$name" \
    --project="$PROJECT_ID" \
    --display-name="$display"
  if ! ((DRY_RUN)) && ((SA_SETTLE_SECONDS > 0)); then
    sleep "$SA_SETTLE_SECONDS"
  fi
}

# An empty secret that one identity, and nobody else, may read.
ensure_secret_for() {
  local secret="$1" account="$2"
  if ! ((DRY_RUN)) && listed "$secret" gcloud secrets list \
    --project="$PROJECT_ID" --format="value(name)"; then
    say "Secret '$secret' exists"
  else
    # Created empty on purpose. The owner adds the value; this script never has it.
    say "Creating the empty secret '$secret'"
    run gcloud secrets create "$secret" --project="$PROJECT_ID"
  fi

  say "Letting '$account' read '$secret' (that secret only)"
  run gcloud secrets add-iam-policy-binding "$secret" \
    --project="$PROJECT_ID" \
    --member="serviceAccount:$(sa_email "$account")" \
    --role=roles/secretmanager.secretAccessor \
    --condition=None \
    --quiet
}

stage_mcp() {
  say "Stage: mcp"
  ensure_service_account "$MCP_SA" "PF_Helper MCP server (runtime)"
  ensure_secret_for "$MCP_SECRET" "$MCP_SA"
}

# ---------------------------------------------------------------------------
# deploy
# ---------------------------------------------------------------------------

ensure_wif() {
  local pool_created=0
  if ! ((DRY_RUN)) && listed "$WIF_POOL" gcloud iam workload-identity-pools list \
    --project="$PROJECT_ID" --location=global --format="value(name)"; then
    say "Workload identity pool '$WIF_POOL' exists"
  else
    say "Creating workload identity pool '$WIF_POOL'"
    run gcloud iam workload-identity-pools create "$WIF_POOL" \
      --project="$PROJECT_ID" \
      --location=global \
      --display-name="PF_Helper GitHub Actions" \
      --description="GitHub Actions deploys of PF_Helper"
    pool_created=1
  fi

  # A pool made a moment ago has no providers, and asking for them can still be
  # answered NOT_FOUND, so the question is only put to a pool that already existed.
  local provider_exists=0
  if ! ((DRY_RUN)) && ! ((pool_created)) && listed "$WIF_PROVIDER" \
    gcloud iam workload-identity-pools providers list \
    --project="$PROJECT_ID" --location=global --workload-identity-pool="$WIF_POOL" \
    --format="value(name)"; then
    provider_exists=1
  fi

  if ((provider_exists)); then
    local current
    current="$(gcloud iam workload-identity-pools providers describe "$WIF_PROVIDER" \
      --project="$PROJECT_ID" --location=global --workload-identity-pool="$WIF_POOL" \
      --format="value(attributeCondition)")" ||
      die "could not read workload identity provider '$WIF_PROVIDER'"
    current="${current%$'\r'}"
    if [[ "$current" == "$WIF_ATTRIBUTE_CONDITION" ]]; then
      say "Workload identity provider '$WIF_PROVIDER' exists with the expected condition"
    else
      # The condition is the Google-side gate on who may deploy, so a provider that
      # has drifted from this script is put back rather than left as found.
      say "Workload identity provider '$WIF_PROVIDER' has a different condition; restoring it"
      run gcloud iam workload-identity-pools providers update-oidc "$WIF_PROVIDER" \
        --project="$PROJECT_ID" \
        --location=global \
        --workload-identity-pool="$WIF_POOL" \
        --attribute-mapping="$WIF_ATTRIBUTE_MAPPING" \
        --attribute-condition="$WIF_ATTRIBUTE_CONDITION"
    fi
  else
    say "Creating workload identity provider '$WIF_PROVIDER' for GitHub Actions"
    run_until_settled gcloud iam workload-identity-pools providers create-oidc "$WIF_PROVIDER" \
      --project="$PROJECT_ID" \
      --location=global \
      --workload-identity-pool="$WIF_POOL" \
      --display-name="GitHub Actions" \
      --issuer-uri="$GITHUB_ISSUER" \
      --attribute-mapping="$WIF_ATTRIBUTE_MAPPING" \
      --attribute-condition="$WIF_ATTRIBUTE_CONDITION" ||
      die "could not create workload identity provider '$WIF_PROVIDER'. If the error above is NOT_FOUND, the new pool is not visible yet: wait a minute and re-run with --stage deploy"
  fi
}

stage_deploy() {
  say "Stage: deploy"
  ensure_service_account "$DEPLOY_SA" "PF_Helper deploy (GitHub Actions)"
  local deploy_member
  deploy_member="serviceAccount:$(sa_email "$DEPLOY_SA")"

  # Every grant below is on one resource. The deploy identity gets no role on the
  # project and no Secret Manager role anywhere.
  say "Letting '$DEPLOY_SA' push to the '$REPOSITORY' repository (that repository only)"
  run gcloud artifacts repositories add-iam-policy-binding "$REPOSITORY" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --member="$deploy_member" \
    --role=roles/artifactregistry.writer \
    --condition=None \
    --quiet

  say "Letting '$DEPLOY_SA' deploy as '$MCP_SA' (that identity only)"
  run gcloud iam service-accounts add-iam-policy-binding "$(sa_email "$MCP_SA")" \
    --project="$PROJECT_ID" \
    --member="$deploy_member" \
    --role=roles/iam.serviceAccountUser \
    --condition=None \
    --quiet

  # A role on one Cloud Run service can only be granted once the service exists,
  # and the owner's first manual deploy (deploy-mcp.sh) is what creates it. Until
  # then this step is skipped; re-run this stage after the first deploy.
  local service_missing=0
  if ! ((DRY_RUN)) && ! listed "$MCP_SERVICE" gcloud run services list \
    --project="$PROJECT_ID" --region="$REGION" --format="value(metadata.name)"; then
    service_missing=1
  fi
  if ((DRY_RUN)); then
    note "the next command runs only when the Cloud Run service '$MCP_SERVICE' already exists"
  fi
  if ((service_missing)); then
    note "Cloud Run service '$MCP_SERVICE' does not exist yet, so '$DEPLOY_SA' has no deploy rights on it. After the first deploy (deploy-mcp.sh) re-run: bootstrap.sh --project $PROJECT_ID --region $REGION --stage deploy"
  else
    say "Letting '$DEPLOY_SA' deploy the '$MCP_SERVICE' service (that service only)"
    run gcloud run services add-iam-policy-binding "$MCP_SERVICE" \
      --project="$PROJECT_ID" \
      --region="$REGION" \
      --member="$deploy_member" \
      --role=roles/run.developer \
      --condition=None \
      --quiet
  fi

  ensure_wif

  # Bound on the deploy identity alone, so no token from the pool can act as either
  # runtime identity. The member names the repository again, so a second provider
  # added to this pool later would not inherit the right.
  say "Letting GitHub Actions in repository $GITHUB_REPOSITORY_ID act as '$DEPLOY_SA' (that identity only)"
  run gcloud iam service-accounts add-iam-policy-binding "$(sa_email "$DEPLOY_SA")" \
    --project="$PROJECT_ID" \
    --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/attribute.repository_id/${GITHUB_REPOSITORY_ID}" \
    --role=roles/iam.workloadIdentityUser \
    --condition=None \
    --quiet
}

# ---------------------------------------------------------------------------
# bot (run for real on 2026-12-07; comments marked UNVERIFIED were not exercised)
# ---------------------------------------------------------------------------

# True when the secret has at least one enabled version. Only version names are
# listed; the value is never asked for.
secret_has_value() {
  local out
  out="$(gcloud secrets versions list "$1" --project="$PROJECT_ID" \
    --filter="state=ENABLED" --format="value(name)")" ||
    die "could not list versions of secret '$1'"
  [[ -n "${out//[[:space:]]/}" ]]
}

ensure_bot_network() {
  if ! ((DRY_RUN)) && listed "$BOT_NETWORK" gcloud compute networks list \
    --project="$PROJECT_ID" --format="value(name)"; then
    say "Network '$BOT_NETWORK' exists"
  else
    say "Creating network '$BOT_NETWORK' (no firewall rules, so nothing can connect in)"
    run gcloud compute networks create "$BOT_NETWORK" \
      --project="$PROJECT_ID" \
      --subnet-mode=custom \
      --description="PF_Helper bot: outbound only"
  fi

  if ! ((DRY_RUN)) && listed "$BOT_SUBNET" gcloud compute networks subnets list \
    --project="$PROJECT_ID" --network="$BOT_NETWORK" --regions="$REGION" \
    --format="value(name)"; then
    say "Subnet '$BOT_SUBNET' exists in $REGION"
  else
    say "Creating subnet '$BOT_SUBNET' in $REGION"
    run_until_settled gcloud compute networks subnets create "$BOT_SUBNET" \
      --project="$PROJECT_ID" \
      --network="$BOT_NETWORK" \
      --region="$REGION" \
      --range="$BOT_SUBNET_RANGE" ||
      die "could not create subnet '$BOT_SUBNET'. If the error above says the network was not found or is not ready, wait a minute and re-run with --stage bot"
  fi
}

# This script creates no firewall rule, so any inbound rule on the bot's network was
# added by hand (for example to reach the VM through IAP). It is reported, not removed:
# deleting somebody's rule is not this script's call.
# UNVERIFIED: the `network` and `direction` field names of the listing. If they are
# wrong no rule is reported; nothing is created or removed either way. The real run
# had no rule to report, which a wrong field name would also have produced.
report_inbound_rules() {
  local out name network direction
  out="$(gcloud compute firewall-rules list --project="$PROJECT_ID" \
    --format="value(name,network,direction)")" ||
    die "could not list firewall rules"
  while IFS=$'\t' read -r name network direction; do
    direction="${direction%$'\r'}"
    if [[ "${network##*/}" == "$BOT_NETWORK" && "$direction" == "INGRESS" ]]; then
      note "inbound firewall rule '$name' exists on network '$BOT_NETWORK'. The bot needs none. Remove it when you are done with it: gcloud compute firewall-rules delete $name --project=$PROJECT_ID"
    fi
  done <<<"$out"
}

# The zone of the VM named $BOT_VM, or nothing when there is none. The whole project
# is searched: a VM left in another zone would otherwise be joined by a second one,
# and only one is free.
bot_vm_zone() {
  local out name zone
  out="$(gcloud compute instances list --project="$PROJECT_ID" \
    --format="value(name,zone)")" || die "could not list VM instances"
  while IFS=$'\t' read -r name zone; do
    zone="${zone%$'\r'}"
    if [[ "$name" == "$BOT_VM" ]]; then
      printf '%s' "${zone##*/}"
      return 0
    fi
  done <<<"$out"
}

# gcloud is a Windows program under Git Bash and needs a Windows path; a path inside
# KEY=VALUE is not converted for it automatically.
cloud_init_path() {
  local path="$SCRIPT_DIR/cloud-init.yaml"
  if command -v cygpath >/dev/null 2>&1; then
    path="$(cygpath -m "$path")"
  fi
  printf '%s' "$path"
}

# Set by ensure_bot_vm to absent, waiting, exists or created, so that the grant on the
# VM is attempted only when there is a VM.
BOT_VM_STATE="absent"

ensure_bot_vm() {
  local image="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}/${BOT_IMAGE_NAME}:live"
  local user_data
  user_data="$(cloud_init_path)"

  if ! ((DRY_RUN)); then
    local existing_zone
    existing_zone="$(bot_vm_zone)"
    if [[ -n "$existing_zone" && "$existing_zone" != "$ZONE" ]]; then
      die "VM '$BOT_VM' already exists in zone '$existing_zone', not '$ZONE': re-run with --zone $existing_zone (and its region), or delete that VM first"
    fi
    if [[ -n "$existing_zone" ]]; then
      BOT_VM_STATE="exists"
      # Only the boot configuration is refreshed. Which image the VM runs
      # (pf-helper-image) is left as found: a rollback may have pinned it.
      say "VM '$BOT_VM' exists; storing the current cloud-init.yaml (used from its next start)"
      run gcloud compute instances add-metadata "$BOT_VM" \
        --project="$PROJECT_ID" \
        --zone="$ZONE" \
        --metadata-from-file="user-data=${user_data}"
      return 0
    fi

    local secret missing=0
    for secret in "${BOT_SECRETS[@]}"; do
      if ! secret_has_value "$secret"; then
        note "secret '$secret' has no value yet"
        missing=1
      fi
    done
    if ((missing)); then
      BOT_VM_STATE="waiting"
      note "the VM is not created until both secrets hold a value: without them the bot would only restart in a loop. Enter them (commands below), then re-run: bootstrap.sh --project $PROJECT_ID --region $REGION --zone $ZONE --stage bot"
      return 0
    fi
  else
    note "the VM is created only when both secrets already hold a value"
  fi

  if [[ "$MACHINE_TYPE" != "$FREE_TIER_MACHINE_TYPE" ]]; then
    note "machine type '$MACHINE_TYPE' is not covered by the free tier and will be billed"
  fi

  # No inbound path: its network has no allow rules. It keeps the default ephemeral
  # external address, which it needs to dial out to Discord and the model provider.
  # --scopes=cloud-platform: what the VM may do is decided by the roles on its service
  #   account, not by a second, coarser list of scopes.
  # pf-helper-image: read by cloud-init.yaml at each start. Not a secret.
  # google-logging-enabled: Container-Optimized OS then ships container logs.
  # enable-oslogin / block-project-ssh-keys: no SSH key in metadata can open the VM.
  say "Creating VM '$BOT_VM' ($MACHINE_TYPE, $ZONE, Container-Optimized OS, $BOT_DISK_SIZE $BOT_DISK_TYPE)"
  run gcloud compute instances create "$BOT_VM" \
    --project="$PROJECT_ID" \
    --zone="$ZONE" \
    --machine-type="$MACHINE_TYPE" \
    --image-family=cos-stable \
    --image-project=cos-cloud \
    --boot-disk-size="$BOT_DISK_SIZE" \
    --boot-disk-type="$BOT_DISK_TYPE" \
    --network="$BOT_NETWORK" \
    --subnet="$BOT_SUBNET" \
    --service-account="$(sa_email "$BOT_SA")" \
    --scopes=cloud-platform \
    --shielded-secure-boot \
    --shielded-vtpm \
    --shielded-integrity-monitoring \
    --metadata="pf-helper-image=${image},google-logging-enabled=true,enable-oslogin=TRUE,block-project-ssh-keys=TRUE" \
    --metadata-from-file="user-data=${user_data}" ||
    die "could not create VM '$BOT_VM'. If the error above says the service account or subnet does not exist, wait a minute and re-run with --stage bot"
  BOT_VM_STATE="created"
}

# What the deploy identity needs to make the VM pull a new image: stop it and start
# it, nothing else, and on this one VM only.
# UNVERIFIED: that these three permissions are enough for `gcloud compute instances
# stop` and `start` as run by the deploy workflow (Phase 6). gcloud also polls the
# operation it started, which may need a permission that cannot be granted on one VM.
# The role was created and granted on the real run, but every restart so far was done
# by the owner's own account.
ensure_restart_role_and_grant() {
  if ! ((DRY_RUN)) && listed "$BOT_RESTART_ROLE" gcloud iam roles list \
    --project="$PROJECT_ID" --format="value(name)"; then
    say "Custom role '$BOT_RESTART_ROLE' exists"
  else
    say "Creating custom role '$BOT_RESTART_ROLE' (get, stop and start a VM)"
    run gcloud iam roles create "$BOT_RESTART_ROLE" \
      --project="$PROJECT_ID" \
      --title="PF_Helper bot restart" \
      --description="Stop and start the PF_Helper bot VM so that it pulls a new image" \
      --permissions=compute.instances.get,compute.instances.start,compute.instances.stop \
      --stage=GA
  fi

  if ((DRY_RUN)); then
    note "the next command runs only when the VM and the '$DEPLOY_SA' identity both exist"
  else
    if [[ "$BOT_VM_STATE" != "exists" && "$BOT_VM_STATE" != "created" ]]; then
      return 0
    fi
    if ! listed "$(sa_email "$DEPLOY_SA")" gcloud iam service-accounts list \
      --project="$PROJECT_ID" --format="value(email)"; then
      note "identity '$DEPLOY_SA' does not exist yet, so it has no right to restart the VM. After --stage deploy, re-run --stage bot"
      return 0
    fi
  fi
  say "Letting '$DEPLOY_SA' stop and start VM '$BOT_VM' (that VM only)"
  run gcloud compute instances add-iam-policy-binding "$BOT_VM" \
    --project="$PROJECT_ID" \
    --zone="$ZONE" \
    --member="serviceAccount:$(sa_email "$DEPLOY_SA")" \
    --role="projects/${PROJECT_ID}/roles/${BOT_RESTART_ROLE}" \
    --condition=None \
    --quiet
}

stage_bot() {
  say "Stage: bot"
  # Enabled here and not in base, so that this stage can be run on a project where
  # base was run before the bot existed.
  say "Enabling the APIs the VM needs"
  run gcloud services enable "${BOT_APIS[@]}" --project="$PROJECT_ID"

  ensure_service_account "$BOT_SA" "PF_Helper Discord bot (runtime)"
  local bot_member secret
  bot_member="serviceAccount:$(sa_email "$BOT_SA")"

  for secret in "${BOT_SECRETS[@]}"; do
    ensure_secret_for "$secret" "$BOT_SA"
  done

  say "Letting '$BOT_SA' pull images from the '$REPOSITORY' repository (that repository only)"
  run gcloud artifacts repositories add-iam-policy-binding "$REPOSITORY" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --member="$bot_member" \
    --role=roles/artifactregistry.reader \
    --condition=None \
    --quiet

  # The one grant this script makes on the project itself: a log-writing role cannot
  # be granted on anything smaller. The output is the whole project policy, which
  # nobody needs on screen.
  say "Letting '$BOT_SA' write logs"
  if ((DRY_RUN)); then
    run gcloud projects add-iam-policy-binding "$PROJECT_ID" \
      --member="$bot_member" --role=roles/logging.logWriter --condition=None --quiet
  else
    gcloud projects add-iam-policy-binding "$PROJECT_ID" \
      --member="$bot_member" --role=roles/logging.logWriter --condition=None --quiet \
      >/dev/null || die "could not grant roles/logging.logWriter to '$BOT_SA'"
  fi

  ensure_bot_network
  if ! ((DRY_RUN)); then
    report_inbound_rules
  fi
  ensure_bot_vm
  ensure_restart_role_and_grant
}

print_bot_next_steps() {
  local secret
  cat <<EOF

Bot (this stage was run for real on 2026-12-07; deploy/gcp/README.md says what is
still unverified).

1. Enter the bot's secrets (skip any that already has a version). Run each line in
   bash, paste the value and press Enter. Nothing is shown, and the value is not in
   your shell history:

EOF
  for secret in "${BOT_SECRETS[@]}"; do
    printf "     read -rs V && printf '%%s' \"\$V\" | gcloud secrets versions add %s --data-file=- --project=%s; unset V\n" \
      "$secret" "$PROJECT_ID"
  done
  cat <<EOF

   discord-bot-token   the bot's token, from the Discord developer portal
   claude-oauth-token  the token that 'claude setup-token' prints

2. Build and push the bot image:
     deploy/gcp/deploy-bot.sh --project $PROJECT_ID --region $REGION --zone $ZONE
3. Create the VM (this stage again; it also lets '$DEPLOY_SA' restart the VM):
     deploy/gcp/bootstrap.sh --project $PROJECT_ID --region $REGION --zone $ZONE --stage bot
EOF
}

# ---------------------------------------------------------------------------

print_next_steps() {
  if [[ "$STAGE" == "bot" ]]; then
    printf '\nDone.\n'
    print_bot_next_steps
    return 0
  fi
  cat <<EOF

Done. Next steps:

1. Enter the MCP access token (once; skip if '$MCP_SECRET' already has a version).
   The value is generated on your machine and piped straight into Secret Manager:

     openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add $MCP_SECRET --data-file=- --project=$PROJECT_ID

2. First deploy:  deploy/gcp/deploy-mcp.sh --project $PROJECT_ID --region $REGION
3. Then re-run:   deploy/gcp/bootstrap.sh --project $PROJECT_ID --region $REGION --stage deploy
   (grants '$DEPLOY_SA' its rights on the Cloud Run service, which now exists)

Repository variables for the GitHub deploy workflow (.github/workflows/deploy.yml).
They are not secrets, and in a public repository they are public. Set them once,
from a checkout of the repository (README.md here, step 9, has the rest):

  gh variable set GCP_PROJECT_ID --body "$PROJECT_ID"
  gh variable set GCP_PROJECT_NUMBER --body "$PROJECT_NUMBER"
  gh variable set GCP_REGION --body "$REGION"
  gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --body "projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/$WIF_POOL/providers/$WIF_PROVIDER"
  gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --body "$(sa_email "$DEPLOY_SA")"
EOF
  if [[ "$STAGE" == "all" ]]; then
    print_bot_next_steps
  fi
}

cleanup() {
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
  fi
}

main() {
  parse_args "$@"
  trap cleanup EXIT
  preflight
  case "$STAGE" in
    base) stage_base ;;
    mcp) stage_mcp ;;
    deploy) stage_deploy ;;
    bot) stage_bot ;;
    all)
      stage_base
      stage_mcp
      stage_deploy
      stage_bot
      ;;
  esac
  print_next_steps
}

main "$@"
