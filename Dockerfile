# Build the virtual environment with uv, then copy only it into a slim runtime image.
# ./scripts/prepare.sh tags the `deps` stage as aemet-antarctic-deps (needs the network); the gate
# builds with no network and that image in place of the stage, so it never downloads.
FROM ghcr.io/astral-sh/uv:0.12.3 AS uv

FROM python:3.14-slim AS deps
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
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
# `alembic upgrade head` (compose's `migrate`) reads it; the migrations ship in the package.
COPY alembic.ini ./
USER app
EXPOSE 8000
CMD ["python", "-m", "aemet_antarctic.entrypoints.api"]
