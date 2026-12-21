#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
docker build -t vizdoom-probe:issue28 -f scripts/validation28/Dockerfile scripts/validation28
for mode in world world-no-prediction cmd no-prediction baseline hash-only no-weapon-render single noop move turn fire random-no-select select-only; do
  docker build -t "vizdoom-probe-${mode}:issue28" -f - . <<DOCKERFILE
FROM vizdoom-probe:issue28
ENV V28_MODE=${mode}
DOCKERFILE
done
