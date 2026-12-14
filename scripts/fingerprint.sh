#!/usr/bin/env bash
# Fingerprint of the change: stage everything, then hash the staged files outside specs/,
# so writing a review into a spec leaves it unchanged. Prints 12 characters.
set -euo pipefail
cd "$(dirname "$0")/.."

git add --all
git ls-files --stage -- . ':(exclude)specs' | git hash-object --stdin | cut -c 1-12
