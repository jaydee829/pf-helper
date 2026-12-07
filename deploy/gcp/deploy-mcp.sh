#!/usr/bin/env bash
# Manual deploy of the PF_Helper MCP server to Cloud Run: build the generic `mcp`
# image, push it to Artifact Registry and deploy it by digest. Used for the first
# deploy, before the GitHub workflow exists; safe to run again.
#
# First run against a real project on 2026-12-07; Claude Code then connected to the
# deployed server. A re-deploy over an existing service is still untested. See
# README.md here.
#
# The access token is never read, printed or put on a command line: Cloud Run reads
# it from Secret Manager, and this script only names the secret and a version number.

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

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PROJECT_ID="${PF_HELPER_GCP_PROJECT:-}"
REGION="${PF_HELPER_GCP_REGION:-us-central1}"
SOURCE_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
IMAGE_TAG=""
PUBLIC_ACCESS="allow-unauthenticated"
ALLOW_DIRTY=0
DRY_RUN=0
SMOKE_ATTEMPTS="${PF_HELPER_GCP_SMOKE_ATTEMPTS:-6}"
SMOKE_WAIT_SECONDS="${PF_HELPER_GCP_SMOKE_WAIT_SECONDS:-5}"

usage() {
  cat <<'EOF'
Usage: deploy-mcp.sh --project PROJECT_ID [options]

Builds the `mcp` image with local Docker, pushes it, deploys the Cloud Run service
pf-helper-mcp by image digest, sets the Host allow-list to the service's own
hostnames and checks that a request without the token is refused.

Run bootstrap.sh (stages base and mcp) and enter the token first.

Options:
  --project ID          Google Cloud project ID        (env PF_HELPER_GCP_PROJECT)
  --region REGION       default us-central1            (env PF_HELPER_GCP_REGION)
  --source DIR          build context holding the Dockerfile (default: repo root)
  --image-tag TAG       image tag (default: the git commit SHA of --source)
  --allow-dirty         build even with uncommitted changes in --source
  --public-access MODE  allow-unauthenticated (default) or no-invoker-check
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

  local account
  account="$(gcloud auth list --filter=status:ACTIVE --format="value(account)")" ||
    die "could not read the gcloud login state: run 'gcloud auth login'"
  [[ -n "$account" ]] || die "gcloud is not logged in: run 'gcloud auth login'"

  [[ -f "$SOURCE_DIR/Dockerfile" ]] ||
    die "no Dockerfile in '$SOURCE_DIR': pass --source with the repository root"
}

project_number() {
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

# UNVERIFIED for a service that exists: the `metadata.name` field. If it is wrong the service always looks
# new, which costs one extra revision per run and nothing else.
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

build_and_push() {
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
  run docker build --platform linux/amd64 --target mcp \
    --build-arg "INDEX_CACHE_BUST=${cache_bust}" -t "${image}:${tag}" "$SOURCE_DIR"

  say "Pushing ${image}:${tag}"
  run docker push "${image}:${tag}"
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
    --update-secrets="${TOKEN_ENV}=${SECRET}:${version}"
    # The value holds commas, which gcloud would read as separating variables;
    # ^@^ switches the separator to a character that cannot occur in a host name.
    --update-env-vars="^@^${HOSTS_ENV}=${hosts}"
    --quiet
  )

  # Connectors reach the server from Anthropic's cloud, which has no Google
  # identity, so Google's own caller check has to be off and the bearer token is
  # the gate. Both forms below make the service public; Google recommends the
  # second, and the first is the one the design spec names.
  if [[ "$PUBLIC_ACCESS" == "no-invoker-check" ]]; then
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

main() {
  parse_args "$@"

  local image="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}/${IMAGE_NAME}"

  if ((DRY_RUN)); then
    say "Dry run: nothing is read or changed"
    local tag="${IMAGE_TAG:-<GIT_SHA>}"
    build_and_push "$image" "$tag"
    deploy "${image}@sha256:<DIGEST>" "<VERSION>" "${SERVICE}-<PROJECT_NUMBER>.${REGION}.run.app"
    note "after the deploy the script reads the service's hostnames and, if there are more, runs:"
    run gcloud run services update "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
      --update-env-vars="^@^${HOSTS_ENV}=<ALL_HOSTNAMES>" --quiet
    note "then: unauthenticated POST and GET to https://<SERVICE_URL>/mcp must answer 401"
    return 0
  fi

  preflight

  local number version tag hosts image_ref
  number="$(project_number)"
  version="$(secret_version)"
  say "Using version $version of secret '$SECRET'"
  tag="$(image_tag)"

  # The deterministic hostname is known before the service exists, so even the
  # first revision starts with Host checking on. Any other hostname can only be
  # read back from the service, hence the second step after the deploy.
  # Cloud Run forwards the hostname the client used, without a port, as the Host
  # header: an authenticated client got answers, where a mismatch would give 421.
  local deterministic="${SERVICE}-${number}.${REGION}.run.app"
  if service_exists; then
    hosts="$({ printf '%s\n' "$deterministic"; reported_hosts; } | join_hosts)"
  else
    hosts="$deterministic"
  fi

  build_and_push "$image" "$tag"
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
  print_result "$url"
}

main "$@"
