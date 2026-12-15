#!/usr/bin/env bash
# Fast check while building, in seconds and without Docker: format, lint, types, fast tests.
# Rewrites formatting and lint fixes unless given --no-fix (the commit hook passes it).
set -euo pipefail
cd "$(dirname "$0")/.."

run() { uv run --locked --offline "$@"; }

if [[ "${1:-}" == "--no-fix" ]]; then
  run ruff format --check .
  run ruff check .
else
  run ruff format .
  run ruff check --fix .
fi
run mypy
# The API tests that need PostgreSQL (Docker) run only in the gate.
run pytest tests/unit tests/api --ignore=tests/api/test_measurements.py \
  --ignore=tests/api/test_aggregated.py --ignore=tests/api/test_contract.py \
  --ignore=tests/api/test_health.py
