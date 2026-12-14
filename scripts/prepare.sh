#!/usr/bin/env bash
# Prepare a clone (needs the network): dependencies, git hooks, and every image the gate uses.
# Run again after uv.lock or the Dockerfile changes.
set -euo pipefail
cd "$(dirname "$0")/.."

missing=()
for tool in uv docker prek gitleaks; do
  command -v "$tool" >/dev/null || missing+=("$tool")
done
if ((${#missing[@]})); then
  echo "prepare: missing ${missing[*]}; see Develop in README.md" >&2
  exit 1
fi

uv sync --locked
prek install
for image in $(./scripts/images.sh); do
  docker pull "$image"
done
# The gate builds offline on top of this image of the Dockerfile's dependency stage.
docker build --target deps --tag aemet-antarctic-deps .
