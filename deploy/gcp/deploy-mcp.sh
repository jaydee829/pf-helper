#!/usr/bin/env bash
# Deploy of the PF_Helper MCP server to Cloud Run: build the generic `mcp` image,
# check its rules index against the one being served, push it to Artifact Registry
# and deploy it by digest. Run by hand by the owner (the first deploy has to be),
# and with --ci by the GitHub workflow (.github/workflows/deploy.yml).
#
# First run by hand against a real project on 2026-12-07; Claude Code then connected
# to the deployed server. The same day the workflow ran it once with --ci, started by
# hand and approved: the index sanity gate against the registry, the deploy by the
# pipeline identity and the smoke test all passed. Still untested for real: --ci on
# the weekly schedule, a failing gate and --index-gate warn. See README.md here.
#
# The access token is never read, printed or put on a command line: Cloud Run reads
# it from Secret Manager, and this script only names the secret and a version number.
# With --ci it does not even do that: the service keeps the version it is pinned to.

set -euo pipefail

readonly REPOSITORY="pf-helper"
readonly IMAGE_NAME="mcp"
readonly SERVICE="pf-helper-mcp"
readonly RUNTIME_SA="pf-helper-mcp"
readonly SECRET="mcp-access-token"
readonly TOKEN_ENV="PF_HELPER_MCP_TOKEN"
readonly HOSTS_ENV="PF_HELPER_MCP_ALLOWED_HOSTS"
# A tool call is one index lookup; a minute is ample and stops a stuck request from
# being billed for Cloud Run's five-minute default.
readonly REQUEST_TIMEOUT="60"
# Where the generic image keeps its per-category entry counts (see the Dockerfile).
readonly STATS_PATH="/app/data/index-stats.json"
# Moved to an image only after it is serving and has passed the smoke test.
readonly LIVE_TAG="live"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PROJECT_ID="${PF_HELPER_GCP_PROJECT:-}"
REGION="${PF_HELPER_GCP_REGION:-us-central1}"
SOURCE_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
IMAGE_TAG=""
PUBLIC_ACCESS="allow-unauthenticated"
ALLOW_DIRTY=0
DRY_RUN=0
CI_MODE=0
PROJECT_NUMBER="${PF_HELPER_GCP_PROJECT_NUMBER:-}"
INDEX_GATE="enforce"
PYTHON=""
TMP_DIR=""
SMOKE_ATTEMPTS="${PF_HELPER_GCP_SMOKE_ATTEMPTS:-6}"
SMOKE_WAIT_SECONDS="${PF_HELPER_GCP_SMOKE_WAIT_SECONDS:-5}"

usage() {
  cat <<'EOF'
Usage: deploy-mcp.sh --project PROJECT_ID [options]

Builds the `mcp` image with local Docker, compares its rules index with the one
the service is running (the index sanity gate), pushes it, deploys the Cloud Run
service pf-helper-mcp by image digest, sets the Host allow-list to the service's
own hostnames and checks that a request without the token is refused. Nothing is
pushed or deployed when the gate fails.

Run bootstrap.sh (stages base and mcp) and enter the token first.

Options:
  --project ID          Google Cloud project ID        (env PF_HELPER_GCP_PROJECT)
  --region REGION       default us-central1            (env PF_HELPER_GCP_REGION)
  --source DIR          build context holding the Dockerfile (default: repo root)
  --image-tag TAG       image tag (default: the git commit SHA of --source)
  --allow-dirty         build even with uncommitted changes in --source
  --public-access MODE  allow-unauthenticated (default) or no-invoker-check
  --index-gate MODE     enforce (default): stop when the new index lost more than
                        5% of its entries or a whole category. warn: report it
                        and deploy anyway. off: do not compare (needs no python)
  --ci                  pipeline mode, for the deploy identity: needs
                        --project-number, updates a service that already exists,
                        leaves its token version and public access as they are,
                        and reads nothing from Secret Manager
  --project-number N    the project's number, where it cannot be looked up
                                              (env PF_HELPER_GCP_PROJECT_NUMBER)
  --dry-run             print every command that would change something; run
                        nothing, not even read-only calls
  -h, --help            this text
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

run() {
  if ((DRY_RUN)); then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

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

parse_args() {
  while (($#)); do
    case "$1" in
      --project) PROJECT_ID="${2:-}"; shift 2 || die "--project needs a value" ;;
      --project=*) PROJECT_ID="${1#*=}"; shift ;;
      --region) REGION="${2:-}"; shift 2 || die "--region needs a value" ;;
      --region=*) REGION="${1#*=}"; shift ;;
      --source) SOURCE_DIR="${2:-}"; shift 2 || die "--source needs a value" ;;
      --source=*) SOURCE_DIR="${1#*=}"; shift ;;
      --image-tag) IMAGE_TAG="${2:-}"; shift 2 || die "--image-tag needs a value" ;;
      --image-tag=*) IMAGE_TAG="${1#*=}"; shift ;;
      --public-access) PUBLIC_ACCESS="${2:-}"; shift 2 || die "--public-access needs a value" ;;
      --public-access=*) PUBLIC_ACCESS="${1#*=}"; shift ;;
      --index-gate) INDEX_GATE="${2:-}"; shift 2 || die "--index-gate needs a value" ;;
      --index-gate=*) INDEX_GATE="${1#*=}"; shift ;;
      --project-number) PROJECT_NUMBER="${2:-}"; shift 2 || die "--project-number needs a value" ;;
      --project-number=*) PROJECT_NUMBER="${1#*=}"; shift ;;
      --ci) CI_MODE=1; shift ;;
      --allow-dirty) ALLOW_DIRTY=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      -h | --help) usage; exit 0 ;;
      *) die "unknown argument: $1 (see --help)" ;;
    esac
  done
  [[ -n "$PROJECT_ID" ]] || die "--project is required (or set PF_HELPER_GCP_PROJECT)"
  [[ -n "$REGION" ]] || die "--region must not be empty"
  case "$PUBLIC_ACCESS" in
    allow-unauthenticated | no-invoker-check) ;;
    *) die "unknown --public-access '$PUBLIC_ACCESS': use allow-unauthenticated or no-invoker-check" ;;
  esac
  case "$INDEX_GATE" in
    enforce | warn | off) ;;
    *) die "unknown --index-gate '$INDEX_GATE': use enforce, warn or off" ;;
  esac
  if [[ -n "$PROJECT_NUMBER" && ! "$PROJECT_NUMBER" =~ ^[0-9]+$ ]]; then
    die "--project-number must be digits only (the project number, not the project ID)"
  fi
  # The deploy identity has no role on the project, so it cannot look the number up.
  if ((CI_MODE)) && [[ -z "$PROJECT_NUMBER" ]]; then
    die "--ci needs --project-number (or PF_HELPER_GCP_PROJECT_NUMBER)"
  fi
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

preflight() {
  say "Checking prerequisites"
  command -v gcloud >/dev/null 2>&1 ||
    die "gcloud is not installed: install the Google Cloud CLI (https://cloud.google.com/sdk/docs/install) or use Cloud Shell"
  command -v docker >/dev/null 2>&1 ||
    die "docker is not installed: install Docker Desktop, or use Cloud Shell, which has it"
  command -v curl >/dev/null 2>&1 || die "curl is not installed: it is needed for the smoke test"
  docker info >/dev/null 2>&1 ||
    die "the Docker daemon is not running: start Docker Desktop and try again"

  # In a pipeline the credentials come from a federated credential file, and
  # whether `gcloud auth list` shows those as an active account is UNVERIFIED. A
  # missing login fails at the first real call either way.
  if ! ((CI_MODE)); then
    local account
    account="$(gcloud auth list --filter=status:ACTIVE --format="value(account)")" ||
      die "could not read the gcloud login state: run 'gcloud auth login'"
    [[ -n "$account" ]] || die "gcloud is not logged in: run 'gcloud auth login'"
  fi

  [[ -f "$SOURCE_DIR/Dockerfile" ]] ||
    die "no Dockerfile in '$SOURCE_DIR': pass --source with the repository root"

  if [[ "$INDEX_GATE" != "off" ]]; then
    PYTHON="$(find_python)" ||
      die "python3 is needed for the index sanity gate: install it, or pass --index-gate off to deploy without the comparison"
  fi
}

project_number() {
  if [[ -n "$PROJECT_NUMBER" ]]; then
    printf '%s' "$PROJECT_NUMBER"
    return 0
  fi
  local number
  number="$(gcloud projects describe "$PROJECT_ID" --format="value(projectNumber)")" ||
    die "project '$PROJECT_ID' was not found or this login cannot see it: check the ID with 'gcloud projects list'"
  number="${number%$'\r'}"
  [[ "$number" =~ ^[0-9]+$ ]] || die "could not read the project number of '$PROJECT_ID'"
  printf '%s' "$number"
}

image_tag() {
  if [[ -n "$IMAGE_TAG" ]]; then
    printf '%s' "$IMAGE_TAG"
    return 0
  fi
  command -v git >/dev/null 2>&1 || die "git is not installed: pass --image-tag"
  local sha
  sha="$(git -C "$SOURCE_DIR" rev-parse HEAD)" ||
    die "'$SOURCE_DIR' is not a git checkout: pass --image-tag"
  # The tag says which commit is running, which is only true for a clean tree.
  if ! ((ALLOW_DIRTY)) && [[ -n "$(git -C "$SOURCE_DIR" status --porcelain)" ]]; then
    die "'$SOURCE_DIR' has uncommitted changes, so a commit SHA would mislabel the image: commit them, or pass --allow-dirty"
  fi
  printf '%s' "${sha%$'\r'}"
}

# The newest enabled version of the token, as a number. Cloud Run resolves a secret
# environment variable when an instance starts, so `latest` would let instances of
# one revision disagree about the token after a rotation; a number cannot.
secret_version() {
  local out line number newest=0
  out="$(gcloud secrets versions list "$SECRET" --project="$PROJECT_ID" \
    --filter="state=ENABLED" --format="value(name)")" ||
    die "could not list versions of secret '$SECRET': run bootstrap.sh --stage mcp first"
  while IFS= read -r line; do
    line="${line%$'\r'}"
    number="${line##*/}"
    if [[ "$number" =~ ^[0-9]+$ ]] && ((number > newest)); then
      newest="$number"
    fi
  done <<<"$out"
  ((newest > 0)) ||
    die "secret '$SECRET' has no enabled version: enter the token with the command bootstrap.sh printed, then run this again"
  printf '%s' "$newest"
}

# UNVERIFIED for a service that exists: the `metadata.name` field. If it is wrong the
# listing never shows the service, so main() also asks for the service by name before
# it concludes there is none.
service_exists() {
  local out
  out="$(gcloud run services list --project="$PROJECT_ID" --region="$REGION" \
    --format="value(metadata.name)")" || die "could not list Cloud Run services in $REGION"
  has_name "$SERVICE" <<<"$out"
}

# Every run.app hostname the service answers on, one per line. A service has two:
# the deterministic one (SERVICE-PROJECT_NUMBER.REGION.run.app) and an older
# hash-based one, and a client may have been given either.
# The describe output listed both forms on the first real deploy. The hostnames are scraped
# from the whole JSON rather than read from one named field, so any form the API
# reports is picked up; a form it does not report is answered with 421 by the
# server's Host check, which fails closed.
reported_hosts() {
  local json
  json="$(gcloud run services describe "$SERVICE" --project="$PROJECT_ID" \
    --region="$REGION" --format=json)" || die "could not describe Cloud Run service '$SERVICE'"
  # grep exits 1 when nothing matches, which is not an error here.
  printf '%s\n' "$json" | { grep -oE 'https://[a-z0-9.-]+\.run\.app' || true; } |
    sed -e 's|^https://||'
}

# Sorted, de-duplicated, comma-separated: the format PF_HELPER_MCP_ALLOWED_HOSTS takes.
join_hosts() {
  sort -u | sed -e '/^$/d' | paste -sd, -
}

service_url() {
  local url
  url="$(gcloud run services describe "$SERVICE" --project="$PROJECT_ID" \
    --region="$REGION" --format="value(status.url)")" ||
    die "could not read the URL of Cloud Run service '$SERVICE'"
  url="${url%$'\r'}"
  [[ "$url" == https://* ]] || die "Cloud Run service '$SERVICE' reported no URL"
  printf '%s' "$url"
}

# The image the service is set to run, as IMAGE@sha256:... (this script only ever
# deploys by digest). Empty output with status 0 means the service reported none.
# The field path is the one Cloud Run's v1 Service resource documents, and it returned
# the served image on the first pipeline run. Were it ever wrong the answer would be
# empty, and the gate would stop the deploy and say so; it cannot make a bad index
# pass.
deployed_image() {
  local ref
  ref="$(gcloud run services describe "$SERVICE" --project="$PROJECT_ID" \
    --region="$REGION" --format="value(spec.template.spec.containers[0].image)")" || return 1
  printf '%s' "${ref%$'\r'}"
}

# Write the index stats an image carries to a file. Status 0: written. 3: the image
# has no stats file (it predates them). 1: anything else.
image_stats() {
  local ref="$1" dest="$2" errors="$3"
  # The image's own `cat`, with no network and no command of ours inside it.
  # MSYS_NO_PATHCONV: Git Bash on Windows would rewrite the in-container path into a
  # Windows one before Docker saw it.
  if MSYS_NO_PATHCONV=1 docker run --rm --network none --platform linux/amd64 \
    --entrypoint cat "$ref" "$STATS_PATH" >"$dest" 2>"$errors"; then
    return 0
  fi
  if grep -q "No such file or directory" "$errors"; then
    return 3
  fi
  # Nobody is watching an unattended run, so the cause has to be in its log.
  cat "$errors" >&2
  return 1
}

# Show the gate's report, and put it on the run's summary page when there is one.
publish_gate_report() {
  local report="$1"
  cat "$report"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    {
      printf '### Index sanity gate\n\n```text\n'
      cat "$report"
      printf '```\n'
    } >>"$GITHUB_STEP_SUMMARY"
  fi
}

# Runs between the build and the push, so an index that fails never reaches the
# registry, let alone the service.
index_gate() {
  local new_ref="$1" previous_ref="$2"
  if [[ "$INDEX_GATE" == "off" ]]; then
    note "index sanity gate skipped (--index-gate off)"
    return 0
  fi
  say "Index sanity gate: comparing the new index with the one being served"

  TMP_DIR="$(mktemp -d)"
  local new="$TMP_DIR/new.json" previous="$TMP_DIR/previous.json"
  local errors="$TMP_DIR/docker.err" report="$TMP_DIR/report.txt"
  local -a gate_args=(--new "$new")
  local problem="" status=0

  if ! image_stats "$new_ref" "$new" "$errors"; then
    problem="could not read $STATS_PATH from the image just built"
  elif [[ -z "$previous_ref" ]]; then
    note "no served image to read (no service yet, or it reported none), so there is no previous index"
  elif ! docker pull --quiet --platform linux/amd64 "$previous_ref" >/dev/null; then
    problem="could not pull the image being served ($previous_ref) to read its index stats"
  else
    image_stats "$previous_ref" "$previous" "$errors" || status=$?
    case "$status" in
      0) gate_args+=(--previous "$previous") ;;
      3) note "the image being served has no $STATS_PATH (it predates the file), so there is no previous index" ;;
      *) problem="could not read $STATS_PATH from the image being served ($previous_ref)" ;;
    esac
  fi

  if [[ -z "$problem" ]]; then
    : >"$report"
    if "$PYTHON" "$SCRIPT_DIR/index_gate.py" "${gate_args[@]}" >"$report"; then
      publish_gate_report "$report"
      return 0
    fi
    [[ -s "$report" ]] || printf 'Index sanity gate: FAILED\n  - the comparison itself did not run\n' >"$report"
    problem="the new index failed the comparison above"
  else
    printf 'Index sanity gate: FAILED\n  - %s\n' "$problem" >"$report"
  fi
  publish_gate_report "$report"

  if [[ "$INDEX_GATE" == "warn" ]]; then
    note "the gate FAILED and --index-gate warn was given: deploying anyway"
    return 0
  fi
  # A workflow command: GitHub shows it as an error on the run's summary page.
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
    printf '::error title=Index sanity gate failed::%s. Nothing was pushed; the service is unchanged.\n' "$problem"
  fi
  die "index sanity gate failed: $problem. Nothing was pushed and the service is unchanged. If the change is expected, deploy once with --index-gate warn"
}

build_image() {
  local image="$1" tag="$2"
  say "Letting Docker push to ${REGION}-docker.pkg.dev"
  run gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

  # INDEX_CACHE_BUST: without a new value Docker reuses the cached index layer and
  # the deploy would ship old rules without saying so.
  local cache_bust="<TIMESTAMP>"
  if ! ((DRY_RUN)); then
    cache_bust="$(date +%s)"
  fi
  # --platform: Cloud Run runs x86-64 Linux only; without it an ARM machine builds
  # an image that cannot start there.
  say "Building the mcp image with a fresh rules index (several minutes; needs github.com and elasticsearch.aonprd.com)"
  # --provenance/--sbom off: with attestations, a push is an image index plus the
  # image and an attestation manifest. That is three registry versions for one
  # deploy, the tag sits on the index rather than the image, and the cleanup
  # policy (cleanup-policy.json) counts and ages each of the three on its own.
  run docker build --platform linux/amd64 --target mcp     --provenance=false --sbom=false \
    --build-arg "INDEX_CACHE_BUST=${cache_bust}" -t "${image}:${tag}" "$SOURCE_DIR"
}

push_image() {
  local image="$1" tag="$2"
  say "Pushing ${image}:${tag}"
  run docker push "${image}:${tag}"
}

# The service runs the digest, not this tag; the tag is a label for people, saying
# which image last went live.
mark_live() {
  local image="$1" tag="$2"
  say "Moving the '$LIVE_TAG' tag to this image"
  run docker tag "${image}:${tag}" "${image}:${LIVE_TAG}"
  run docker push "${image}:${LIVE_TAG}"
}

# The digest the registry assigned to the pushed tag, as IMAGE@sha256:...
pushed_digest() {
  local image="$1" tag="$2" digests line
  digests="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' \
    "${image}:${tag}")" || die "could not inspect the pushed image ${image}:${tag}"
  while IFS= read -r line; do
    line="${line%$'\r'}"
    if [[ "$line" == "${image}@sha256:"* ]]; then
      printf '%s' "$line"
      return 0
    fi
  done <<<"$digests"
  die "Docker reported no registry digest for ${image}:${tag}; was the push refused?"
}

deploy() {
  local image_ref="$1" version="$2" hosts="$3"
  local runtime_sa="${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com"

  local -a args=(
    gcloud run deploy "$SERVICE"
    --project="$PROJECT_ID"
    --region="$REGION"
    --image="$image_ref"
    --service-account="$runtime_sa"
    # Request-based billing: CPU is allocated, and charged, only while a request
    # is being handled.
    --cpu-throttling
    --min-instances=0
    # One instance at most, so traffic to the public URL cannot scale up the bill.
    --max-instances=1
    --cpu=1
    --memory=512Mi
    --timeout="$REQUEST_TIMEOUT"
    # The value holds commas, which gcloud would read as separating variables;
    # ^@^ switches the separator to a character that cannot occur in a host name.
    --update-env-vars="^@^${HOSTS_ENV}=${hosts}"
    --quiet
  )

  # With no version (pipeline mode) the flag is left out and the new revision
  # keeps the version the service is already pinned to: the deploy identity cannot
  # list a secret's versions, and rotating the token stays a manual act.
  if [[ -n "$version" ]]; then
    args+=(--update-secrets="${TOKEN_ENV}=${SECRET}:${version}")
  fi

  # Connectors reach the server from Anthropic's cloud, which has no Google
  # identity, so Google's own caller check has to be off and the bearer token is
  # the gate. Both forms below make the service public; Google recommends the
  # second, and the first is the one the design spec names.
  # The pipeline passes neither: who may call the service was decided by the
  # owner's first deploy, and the deploy identity is not allowed to change it.
  if ((CI_MODE)); then
    :
  elif [[ "$PUBLIC_ACCESS" == "no-invoker-check" ]]; then
    args+=(--no-invoker-iam-check)
  else
    args+=(--allow-unauthenticated)
  fi

  # No command, arguments or port are passed: the image's own command binds
  # 0.0.0.0 on $PORT, and Cloud Run sets PORT to the port it routes to.

  say "Deploying Cloud Run service '$SERVICE'"
  run "${args[@]}"
}

http_status() {
  curl --silent --output /dev/null --max-time 30 --write-out '%{http_code}' "$@" || true
}

# A request without the token must be refused by the server itself. 403 means
# Google's caller check is still on (public access can take a moment to apply), so
# that is retried; anything else is a failure.
smoke_test() {
  local endpoint="$1" method status attempt
  say "Smoke test: requests without the token must get 401"
  for method in POST GET; do
    local -a request=(--request "$method")
    if [[ "$method" == "POST" ]]; then
      # A POST with no body has no Content-Length, and Google's front end drops
      # the connection before the request reaches the container. On the first
      # real deploy that showed up as status 000 from a healthy service.
      request+=(--header "Content-Type: application/json" --data "{}")
    fi
    status=""
    for ((attempt = 1; attempt <= SMOKE_ATTEMPTS; attempt++)); do
      status="$(http_status "${request[@]}" "$endpoint")"
      [[ "$status" == "401" ]] && break
      if ((attempt < SMOKE_ATTEMPTS)) && ((SMOKE_WAIT_SECONDS > 0)); then
        sleep "$SMOKE_WAIT_SECONDS"
      fi
    done
    [[ "$status" == "401" ]] ||
      die "smoke test failed: unauthenticated $method $endpoint answered ${status:-nothing}, expected 401 (000 means curl got no HTTP answer at all: check the network, then run the request by hand with 'curl -v')"
    say "  $method without a token: 401"
  done
}

print_result() {
  local url="$1"
  if ((CI_MODE)); then
    printf '\nDeployed. MCP endpoint: %s/mcp\n' "$url"
    return 0
  fi
  cat <<EOF

Deployed. MCP endpoint: ${url}/mcp

Add it to Claude Code (replace <token> with the access token; never commit it):

  claude mcp add --transport http pf-helper ${url}/mcp --header "Authorization: Bearer <token>"

With the token, an answer of 421 means the Host allow-list does not include the
hostname you used; 401 means the token is wrong.

If this was the first deploy, give the deploy identity its rights on the service:

  deploy/gcp/bootstrap.sh --project $PROJECT_ID --region $REGION --stage deploy
EOF
}

cleanup() {
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
  fi
}

main() {
  parse_args "$@"
  trap cleanup EXIT

  local image="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}/${IMAGE_NAME}"

  if ((DRY_RUN)); then
    say "Dry run: nothing is read or changed"
    local tag="${IMAGE_TAG:-<GIT_SHA>}" dry_version="<VERSION>"
    if ((CI_MODE)); then
      dry_version=""
    fi
    build_image "$image" "$tag"
    if [[ "$INDEX_GATE" == "off" ]]; then
      note "index sanity gate skipped (--index-gate off)"
    else
      note "index sanity gate ($INDEX_GATE): the script reads $STATS_PATH from the new image and from the image the service is running, and stops here if the new index lost more than 5% of its entries or a whole category"
    fi
    push_image "$image" "$tag"
    deploy "${image}@sha256:<DIGEST>" "$dry_version" "${SERVICE}-${PROJECT_NUMBER:-<PROJECT_NUMBER>}.${REGION}.run.app"
    note "after the deploy the script reads the service's hostnames and, if there are more, runs:"
    run gcloud run services update "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
      --update-env-vars="^@^${HOSTS_ENV}=<ALL_HOSTNAMES>" --quiet
    note "then: unauthenticated POST and GET to https://<SERVICE_URL>/mcp must answer 401"
    mark_live "$image" "$tag"
    return 0
  fi

  preflight

  local number version="" tag hosts image_ref previous_image="" exists=0
  number="$(project_number)"
  if ((CI_MODE)); then
    # Listing services needs a role on the project, which the deploy identity does
    # not have; describing the one service it holds a role on does not.
    previous_image="$(deployed_image)" ||
      die "could not read Cloud Run service '$SERVICE'. The pipeline only updates a service that exists and that the deploy identity has rights on: do the first deploy by hand with this script, then run bootstrap.sh --stage deploy again"
    exists=1
    say "Pipeline mode: the service keeps its token version and its public-access setting"
  else
    version="$(secret_version)"
    say "Using version $version of secret '$SECRET'"
    if service_exists; then
      exists=1
      previous_image="$(deployed_image)" ||
        die "could not read the image Cloud Run service '$SERVICE' is running"
    else
      # A listing that wrongly came back empty must not turn the gate into "first
      # deploy, nothing to compare": a service that answers by name exists.
      previous_image="$(deployed_image 2>/dev/null)" || previous_image=""
      if [[ -n "$previous_image" ]]; then
        exists=1
      fi
    fi
  fi
  if ((exists)) && [[ -z "$previous_image" && "$INDEX_GATE" == "enforce" ]]; then
    die "Cloud Run service '$SERVICE' exists but reported no image, so the index sanity gate has nothing to compare with. Check 'gcloud run services describe $SERVICE'; to deploy without the comparison pass --index-gate warn"
  fi
  tag="$(image_tag)"

  # The deterministic hostname is known before the service exists, so even the
  # first revision starts with Host checking on. Any other hostname can only be
  # read back from the service, hence the second step after the deploy.
  # Cloud Run forwards the hostname the client used, without a port, as the Host
  # header: an authenticated client got answers, where a mismatch would give 421.
  local deterministic="${SERVICE}-${number}.${REGION}.run.app"
  if ((exists)); then
    hosts="$({ printf '%s\n' "$deterministic"; reported_hosts; } | join_hosts)"
  else
    hosts="$deterministic"
  fi

  build_image "$image" "$tag"
  index_gate "${image}:${tag}" "$previous_image"
  push_image "$image" "$tag"
  image_ref="$(pushed_digest "$image" "$tag")"
  say "Image digest: ${image_ref##*@}"

  deploy "$image_ref" "$version" "$hosts"

  local all_hosts
  all_hosts="$({ printf '%s\n' "$deterministic"; reported_hosts; } | join_hosts)"
  if [[ "$all_hosts" != "$hosts" ]]; then
    say "Adding the service's other hostname(s) to the Host allow-list"
    run gcloud run services update "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
      --update-env-vars="^@^${HOSTS_ENV}=${all_hosts}" --quiet
  fi
  say "Host allow-list: $all_hosts"

  local url
  url="$(service_url)"
  smoke_test "${url}/mcp"
  mark_live "$image" "$tag"
  print_result "$url"
}

main "$@"
