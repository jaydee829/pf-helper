# syntax=docker/dockerfile:1

# Generic, host-neutral image for PF_Helper. Two final targets:
#
#   docker build --target mcp -t pf-helper-mcp .
#   docker build --target bot -t pf-helper-bot .
#
# Usage, the environment contract and the build arguments are in docs/docker.md.
# Nothing here may name a hosting provider: host-specific files build on top of
# these targets from their own directory.

# Tags, not digests: a rebuild is meant to pick up the base image's security
# patches (docs/docker.md, "Pinning"). Override either to pin harder.
ARG PYTHON_IMAGE=python:3.14-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.13

# Fixed IDs so a host can `chown` a bind-mounted state directory to match.
ARG APP_UID=10001
ARG APP_GID=10001

# `COPY --from` and `--mount=from` do not expand build arguments, so the uv
# image gets a stage name.
FROM ${UV_IMAGE} AS uv


FROM ${PYTHON_IMAGE} AS build-base
COPY --from=uv /uv /bin/uv
# UV_PYTHON_DOWNLOADS=0: the environment must use the base image's interpreter,
# because the final stages copy the environment and not a uv-managed Python.
# UV_LINK_MODE=copy: the cache mount is a different filesystem from /app.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /app


# Dependencies only, from uv.lock. Only the two files below are mounted, so
# editing the source never invalidates these layers.
FROM build-base AS deps-core
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project --extra google-oauth


FROM build-base AS deps-bot
# Comma-separated extras from pyproject.toml. `bot` is discord.py plus the
# Claude Agent SDK, which bundles the Claude CLI (about 430 MB).
ARG BOT_EXTRAS=bot
# Comma-separated packages to leave out of the environment. An API-key /ask
# provider needs discord.py from the `bot` extra but not the Agent SDK:
#   --build-arg BOT_EXTRAS=bot,openai --build-arg BOT_EXCLUDE_PACKAGES=claude-agent-sdk
ARG BOT_EXCLUDE_PACKAGES=
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    set -eu; \
    flags=""; \
    for extra in $(printf '%s' "${BOT_EXTRAS}" | tr ',' ' '); do \
        flags="${flags} --extra ${extra}"; \
    done; \
    for package in $(printf '%s' "${BOT_EXCLUDE_PACKAGES}" | tr ',' ' '); do \
        flags="${flags} --no-install-package ${package}"; \
    done; \
    uv sync --locked --no-dev --no-install-project ${flags}


# The project itself, as a wheel. It is installed on top of the dependency
# layer in each final image, so a source edit ships a layer of a few hundred
# kilobytes instead of a new copy of the whole environment.
FROM build-base AS wheel
COPY pyproject.toml README.md LICENSE ./
COPY pf_helper ./pf_helper
RUN --mount=type=cache,target=/root/.cache/uv \
    uv build --wheel --out-dir /dist


# Builds the rules index. The only stage that needs the network at run time of
# its commands: github.com (Foundry compendium) and elasticsearch.aonprd.com.
FROM ${PYTHON_IMAGE} AS index
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=deps-core /app/.venv /app/.venv
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=from=wheel,source=/dist,target=/dist \
    uv pip install --python /app/.venv/bin/python --no-deps --no-cache --offline /dist/*.whl
# PYTHONUNBUFFERED: the ingest's progress shows in the build log as it happens.
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PF_HELPER_DATA_DIR=/build/data
# Docker reuses this layer for as long as the layers above are unchanged, which
# would ship yesterday's rules without saying so. Pass a new value on every
# build that must carry a fresh index, e.g.
#   --build-arg INDEX_CACHE_BUST="$(date +%s)"
ARG INDEX_CACHE_BUST=
# The clone and the raw downloads are deleted in the same step so that they do
# not sit in the build cache; only pf2e.db is copied out of this stage.
RUN echo "index cache key: '${INDEX_CACHE_BUST}'" \
    && pf-helper ingest \
    && rm -rf /build/data/foundry-pf2e /build/data/aon /build/data/aon_links \
    && python -c "import sqlite3, sys; n = sqlite3.connect('file:/build/data/pf2e.db?mode=ro', uri=True).execute('SELECT count(*) FROM entries').fetchone()[0]; print(f'index holds {n} entries'); sys.exit(0 if n else 1)"
# Entry counts per category, kept beside the index so that a pipeline can
# compare a new image with the one it replaces before shipping it.
RUN python - <<'EOF'
import json
import sqlite3

conn = sqlite3.connect("file:/build/data/pf2e.db?mode=ro", uri=True)
rows = conn.execute("SELECT category, count(*) FROM entries GROUP BY category ORDER BY category")
categories = dict(rows.fetchall())
stats = {"entries": sum(categories.values()), "categories": categories}
with open("/build/data/index-stats.json", "w", encoding="utf-8") as f:
    json.dump(stats, f, indent=2)
print(json.dumps(stats))
EOF


FROM ${PYTHON_IMAGE} AS runtime-base
ARG APP_UID
ARG APP_GID
RUN groupadd --gid "${APP_GID}" pfhelper \
    && useradd --uid "${APP_UID}" --gid "${APP_GID}" --create-home --shell /usr/sbin/nologin pfhelper
# PYTHONUNBUFFERED: log lines reach `docker logs` as they are written.
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PF_HELPER_DATA_DIR=/app/data
WORKDIR /app
# The image redistributes the game content in the index, so the notices that
# cover that content travel with it.
COPY LICENSE NOTICE.md ./
COPY licenses ./licenses


FROM runtime-base AS mcp
ARG APP_UID
ARG APP_GID
COPY --from=deps-core /app/.venv /app/.venv
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=from=wheel,source=/dist,target=/dist \
    uv pip install --python /app/.venv/bin/python --no-deps --no-cache --offline \
        --compile-bytecode /dist/*.whl
COPY --from=index /build/data/pf2e.db /build/data/index-stats.json /app/data/
# A host that assigns the port itself overrides PORT at run time.
ENV PORT=8000
EXPOSE 8000
USER ${APP_UID}:${APP_GID}
# 0.0.0.0: the default loopback address is unreachable from outside a container.
CMD ["pf-helper", "serve", "--transport", "http", "--host", "0.0.0.0"]


FROM runtime-base AS bot
ARG APP_UID
ARG APP_GID
COPY --from=deps-bot /app/.venv /app/.venv
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=from=wheel,source=/dist,target=/dist \
    uv pip install --python /app/.venv/bin/python --no-deps --no-cache --offline \
        --compile-bytecode /dist/*.whl
COPY --from=index /build/data/pf2e.db /build/data/index-stats.json /app/data/
# Owned by the runtime user so that a named volume mounted here, which Docker
# initialises from the image, starts out writable. A bind mount keeps the
# host's ownership instead: see docs/docker.md.
RUN install -d -o "${APP_UID}" -g "${APP_GID}" -m 0700 /state /state/claude
ENV PF_HELPER_STATE_DIR=/state \
    CLAUDE_CONFIG_DIR=/state/claude
# The bot installs no SIGTERM handler, and a process running as PID 1 ignores
# signals it has no handler for, so `docker stop` would wait out its timeout
# and kill it. Python does handle SIGINT, and discord.py shuts down cleanly on it.
STOPSIGNAL SIGINT
USER ${APP_UID}:${APP_GID}
CMD ["pf-helper", "bot"]
