#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
output_dir=$(realpath -m "${1:?output directory required}")
image=${2:-vizdoom-sf-checkpoint:issue8}
mkdir -p "$output_dir"
probe=$(realpath scripts/validate_sf_reference.py)
container_name="vizdoom-sf-reference-$$"
trap 'docker rm -f "$container_name" >/dev/null 2>&1 || true' EXIT
timeout 120 docker run --rm --init --name "$container_name" --network none --ipc private \
  --read-only --tmpfs /tmp:rw,size=128m --shm-size 128m --pids-limit 128 --memory 2g --cpus 2 \
  --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  -e SDL_VIDEODRIVER=dummy -e SDL_AUDIODRIVER=dummy -e ALSOFT_DRIVERS=null \
  --mount "type=bind,src=$probe,dst=/probe.py,readonly" \
  --mount "type=bind,src=$output_dir,dst=/results" \
  -w /tmp --entrypoint python "$image" /probe.py --output /results/reference.json
