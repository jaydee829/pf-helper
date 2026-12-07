#!/usr/bin/env bash
# Manual deploy of the PF_Helper Discord bot: build the generic `bot` image, add the
# Google Cloud entrypoint on top of it (deploy/gcp/Dockerfile), push the result to
# Artifact Registry as `bot:<tag>` and `bot:live`, and restart the VM so that it pulls
# `bot:live`. Used until the GitHub workflow has a bot job; safe to run again.
#
# Run against a real project on 2026-12-07 (rollout Phase 5), twice: both builds, the
# push of both tags, and the stop and start of the VM, which then pulled the new
# `bot:live`. The owner's own login did those restarts. UNVERIFIED: the same restart
# done by the deploy identity, and --no-restart and --image-tag against the real
# services. README.md here lists what else is unproven. Use --dry-run first.
#
# No secret is read, printed or put on a command line, and none goes into the image:
# the container fetches its own at start. This script only asks whether each secret
# has a version.

set -euo pipefail

readonly REPOSITORY="pf-helper"
readonly IMAGE_NAME="bot"
# The generic image stays on this machine under a local name; only the image with the
# entrypoint is pushed.
readonly LOCAL_IMAGE="pf-helper-bot"
readonly VM="pf-helper-bot"
readonly SECRETS=(discord-bot-token claude-oauth-token)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PROJECT_ID="${PF_HELPER_GCP_PROJECT:-}"
REGION="${PF_HELPER_GCP_REGION:-us-central1}"
ZONE="${PF_HELPER_GCP_ZONE:-}"
SOURCE_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
IMAGE_TAG=""
ALLOW_DIRTY=0
RESTART=1
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: deploy-bot.sh --project PROJECT_ID [options]

Builds the generic `bot` image with local Docker, layers deploy/gcp/Dockerfile on
top, pushes it as bot:<tag> and bot:live, then stops and starts the VM pf-helper-bot
so that it pulls bot:live (about a minute of downtime).

Run bootstrap.sh --stage bot and enter the two secrets first. If the VM does not
exist yet the image is still pushed; run bootstrap.sh --stage bot again afterwards.

Options:
  --project ID      Google Cloud project ID            (env PF_HELPER_GCP_PROJECT)
  --region REGION   default us-central1                (env PF_HELPER_GCP_REGION)
  --zone ZONE       the VM's zone; default REGION-a    (env PF_HELPER_GCP_ZONE)
  --source DIR      build context holding the generic Dockerfile (default: repo root)
  --image-tag TAG   image tag (default: the git commit SHA of --source)
  --allow-dirty     build even with uncommitted changes in --source
  --no-restart      push the image and leave the VM as it is
  --dry-run         print every command that would change something; run
                    nothing, not even read-only calls
  -h, --help        this text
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

parse_args() {
  while (($#)); do
    case "$1" in
      --project) PROJECT_ID="${2:-}"; shift 2 || die "--project needs a value" ;;
      --project=*) PROJECT_ID="${1#*=}"; shift ;;
      --region) REGION="${2:-}"; shift 2 || die "--region needs a value" ;;
      --region=*) REGION="${1#*=}"; shift ;;
      --zone) ZONE="${2:-}"; shift 2 || die "--zone needs a value" ;;
      --zone=*) ZONE="${1#*=}"; shift ;;
      --source) SOURCE_DIR="${2:-}"; shift 2 || die "--source needs a value" ;;
      --source=*) SOURCE_DIR="${1#*=}"; shift ;;
      --image-tag) IMAGE_TAG="${2:-}"; shift 2 || die "--image-tag needs a value" ;;
      --image-tag=*) IMAGE_TAG="${1#*=}"; shift ;;
      --allow-dirty) ALLOW_DIRTY=1; shift ;;
      --no-restart) RESTART=0; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      -h | --help) usage; exit 0 ;;
      *) die "unknown argument: $1 (see --help)" ;;
    esac
  done
  [[ -n "$PROJECT_ID" ]] || die "--project is required (or set PF_HELPER_GCP_PROJECT)"
  [[ -n "$REGION" ]] || die "--region must not be empty"
  ZONE="${ZONE:-${REGION}-a}"
  [[ "$ZONE" == "$REGION"-* ]] ||
    die "zone '$ZONE' is not in region '$REGION': pass a zone such as ${REGION}-a, or the matching --region"
}

preflight() {
  say "Checking prerequisites"
  command -v gcloud >/dev/null 2>&1 ||
    die "gcloud is not installed: install the Google Cloud CLI (https://cloud.google.com/sdk/docs/install) or use Cloud Shell"
  command -v docker >/dev/null 2>&1 ||
    die "docker is not installed: install Docker Desktop, or use Cloud Shell, which has it"
  docker info >/dev/null 2>&1 ||
    die "the Docker daemon is not running: start Docker Desktop and try again"

  local account
  account="$(gcloud auth list --filter=status:ACTIVE --format="value(account)")" ||
    die "could not read the gcloud login state: run 'gcloud auth login'"
  [[ -n "$account" ]] || die "gcloud is not logged in: run 'gcloud auth login'"

  [[ -f "$SOURCE_DIR/Dockerfile" ]] ||
    die "no Dockerfile in '$SOURCE_DIR': pass --source with the repository root"
  [[ -f "$SCRIPT_DIR/Dockerfile" && -f "$SCRIPT_DIR/entrypoint.py" ]] ||
    die "Dockerfile or entrypoint.py is missing from $SCRIPT_DIR"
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

# A bot started without one of its secrets exits at once and is restarted in a loop,
# so an empty secret is caught here, before several minutes of building.
require_secret_values() {
  local secret out
  for secret in "${SECRETS[@]}"; do
    out="$(gcloud secrets versions list "$secret" --project="$PROJECT_ID" \
      --filter="state=ENABLED" --format="value(name)")" ||
      die "could not list versions of secret '$secret': run bootstrap.sh --stage bot first"
    [[ -n "${out//[[:space:]]/}" ]] ||
      die "secret '$secret' has no enabled version: enter it with the command bootstrap.sh --stage bot printed, then run this again"
  done
}

# The zone of the VM, or nothing when there is none. The same lookup as bootstrap.sh.
vm_zone() {
  local out name zone
  out="$(gcloud compute instances list --project="$PROJECT_ID" \
    --format="value(name,zone)")" || die "could not list VM instances"
  while IFS=$'\t' read -r name zone; do
    zone="${zone%$'\r'}"
    if [[ "$name" == "$VM" ]]; then
      printf '%s' "${zone##*/}"
      return 0
    fi
  done <<<"$out"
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
  # --platform: the VM is x86-64; without it an ARM machine builds an image that
  # cannot start there.
  say "Building the generic bot image with a fresh rules index (several minutes; needs github.com and elasticsearch.aonprd.com)"
  run docker build --platform linux/amd64 --target bot \
    --build-arg "INDEX_CACHE_BUST=${cache_bust}" -t "${LOCAL_IMAGE}:${tag}" "$SOURCE_DIR"

  say "Adding the Google Cloud entrypoint"
  # --provenance/--sbom off, on the image that is pushed: see deploy-mcp.sh.
  run docker build --platform linux/amd64 \
    --provenance=false --sbom=false \
    --build-arg "BOT_IMAGE=${LOCAL_IMAGE}:${tag}" \
    -f "$SCRIPT_DIR/Dockerfile" -t "${image}:${tag}" "$SCRIPT_DIR"

  # The VM pulls `live`; the commit tag is what a rollback points `live` back to.
  run docker tag "${image}:${tag}" "${image}:live"
  say "Pushing ${image}:${tag} and ${image}:live"
  run docker push "${image}:${tag}"
  run docker push "${image}:live"
}

# Stop, then start: a restart from inside the guest would not re-run the pull, and a
# reset would cut the bot off without its stop signal.
restart_vm() {
  say "Stopping VM '$VM' (the bot goes offline for about a minute)"
  run gcloud compute instances stop "$VM" --project="$PROJECT_ID" --zone="$ZONE" ||
    die "could not stop VM '$VM'; it was left as it is and the new image is not running yet"
  say "Starting VM '$VM'"
  run gcloud compute instances start "$VM" --project="$PROJECT_ID" --zone="$ZONE" ||
    die "VM '$VM' is stopped and could not be started: run 'gcloud compute instances start $VM --project=$PROJECT_ID --zone=$ZONE'"
}

print_result() {
  local image="$1" tag="$2"
  cat <<EOF

Pushed ${image}:${tag} (also tagged live).

Check the bot (give it two or three minutes after a start):

  gcloud compute instances describe $VM --project=$PROJECT_ID --zone=$ZONE --format="value(status)"
  gcloud logging read 'resource.type="gce_instance" AND logName:"cos_containers"' --project=$PROJECT_ID --freshness=15m --limit=40 --format="value(timestamp,jsonPayload.message)"

Then try /lookup in Discord. deploy/gcp/README.md says what the log lines mean and
how to roll back to an earlier tag.
EOF
}

main() {
  parse_args "$@"

  local image="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}/${IMAGE_NAME}"

  if ((DRY_RUN)); then
    say "Dry run: nothing is read or changed"
    local tag="${IMAGE_TAG:-<GIT_SHA>}"
    build_and_push "$image" "$tag"
    if ((RESTART)); then
      note "the next two commands run only when the VM '$VM' exists"
      restart_vm
    fi
    return 0
  fi

  preflight
  require_secret_values

  # Looked up before the build, so that a wrong --zone costs seconds and not a build.
  local found_zone
  found_zone="$(vm_zone)"
  if [[ -n "$found_zone" && "$found_zone" != "$ZONE" ]]; then
    die "VM '$VM' is in zone '$found_zone', not '$ZONE': re-run with --zone $found_zone (and its region)"
  fi

  local tag
  tag="$(image_tag)"
  build_and_push "$image" "$tag"

  if [[ -z "$found_zone" ]]; then
    note "VM '$VM' does not exist yet, so nothing was restarted. Create it with: deploy/gcp/bootstrap.sh --project $PROJECT_ID --region $REGION --zone $ZONE --stage bot"
  elif ((RESTART)); then
    restart_vm
  else
    note "VM '$VM' was not restarted (--no-restart); it keeps running the image it has until its next start"
  fi
  print_result "$image" "$tag"
}

main "$@"
