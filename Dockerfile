# Build the virtual environment with uv, then copy only it into a slim runtime image.
# ./scripts/prepare.sh tags the `deps` stage as aemet-antarctic-deps (needs the network); the gate
# builds with no network and that image in place of the stage, so it never downloads.
FROM ghcr.io/astral-sh/uv:0.12.3 AS uv

FROM python:3.14-slim AS deps
# supercronic runs the sync's schedule in compose: one static binary, pinned by its SHA-256.
ARG TARGETARCH
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) sha256=e618162b8c48b42027460defcfebf68349011c99c65e263a9965623a035be48f ;; \
      arm64) sha256=24b5a952bd025cb4d49f900b9c68e3d7c525e155296b08457cb9bc6514be2a1d ;; \
      *) echo "no pinned supercronic for architecture '$TARGETARCH': use amd64 or arm64" >&2; exit 1 ;; \
    esac; \
    python -c 'import sys, urllib.request as r; r.urlretrieve(*sys.argv[1:])' \
      "https://github.com/aptible/supercronic/releases/download/v0.2.52/supercronic-linux-$TARGETARCH" \
      /usr/local/bin/supercronic; \
    echo "$sha256  /usr/local/bin/supercronic" | sha256sum --check --strict; \
    chmod 755 /usr/local/bin/supercronic
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

FROM deps AS build
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# Offline: every dependency is already in the `deps` stage, so only the project is installed.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --offline

FROM python:3.14-slim
RUN useradd --system --no-create-home --uid 10001 app
COPY --from=deps /usr/local/bin/supercronic /usr/local/bin/supercronic
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
# Read by `alembic upgrade head` (compose's `migrate`; the migrations ship in the package) and by
# supercronic (compose's `sync`).
COPY alembic.ini crontab ./
USER app
EXPOSE 8000
CMD ["python", "-m", "aemet_antarctic.entrypoints.api"]
