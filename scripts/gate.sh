#!/usr/bin/env bash
# The gate: format, lint, types, every test with coverage. Offline and deterministic;
# stops at the first failure, and fails (never skips) when something it needs is missing.
set -euo pipefail
cd "$(dirname "$0")/.."

fail() {
  echo "gate: $1" >&2
  exit 1
}
run() { uv run --locked --offline "$@"; }

docker info >/dev/null 2>&1 || fail "Docker is not reachable: start it, then run ./scripts/prepare.sh"
for image in $(./scripts/images.sh); do
  docker image inspect "$image" >/dev/null 2>&1 ||
    fail "image $image is missing: run ./scripts/prepare.sh"
done

run ruff format --check .
run ruff check .
run mypy
run coverage erase
run coverage run -m pytest
run coverage report
run coverage report --include='src/aemet_antarctic/core/*' --fail-under=100
