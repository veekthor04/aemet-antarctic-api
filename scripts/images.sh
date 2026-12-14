#!/usr/bin/env bash
# The registry images the gate needs: the Dockerfile's bases and the compose services' images.
set -euo pipefail
cd "$(dirname "$0")/.."

{
  # A FROM naming an earlier stage (`FROM deps AS build`) is not a registry image.
  awk '$1 == "FROM" { if (!($2 in stages)) print $2; if ($3 == "AS") stages[$4] = 1 }' Dockerfile
  awk '$1 == "image:" { print $2 }' compose.yaml
} | sort -u
