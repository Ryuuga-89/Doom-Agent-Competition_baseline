#!/usr/bin/env bash
# 上流PoCと修正版EngineでのBattle統合検証を起動する。
set -euo pipefail
cd "$(dirname "$0")/.."
battle_dir=$(pwd)
scenario_dir=$(realpath "${1:?ssl2.cfg/WAD directory required}")
output_dir=$(realpath -m "${2:?output directory required}")
mkdir -p "$output_dir"
python_root=$(uv run --locked python -c 'import sys; from pathlib import Path; print(Path(sys.base_prefix).parent)')
if [[ "$python_root" == / || "$python_root" == /usr ]]; then
  echo 'Use a uv-managed Python interpreter for this PoC container probe.' >&2
  exit 2
fi
run_id=$(uv run --locked python -c 'from uuid import uuid4; print(uuid4())')
container_name="vizdoom-sync-poc-$run_id"
image=ubuntu:24.04
image_options=()
environment=()
mode=${3:-match}
case "$mode" in
  match) probe=(-m vizdoom_battle.sync_poc --scenario /scenario/ssl2.cfg
    --resolutions 160x120 640x480 --ticks 2100 --output /results/mixed.json) ;;
  measure) probe=(scripts/measure_sync.py --scenario /scenario/ssl2.cfg --output /results) ;;
  tests) probe=(-m pytest -q -p no:cacheprovider --ignore=tests/test_match_integration.py) ;;
  match-tests) probe=(-m pytest -q -s -p no:cacheprovider tests/test_match_integration.py "${@:4}") ;;
  match-engine-patch-tests)
    environment=(-e BATTLE_TEST_ENGINE_PATCH=1)
    probe=(-m pytest -q -s -p no:cacheprovider tests/test_match_integration.py "${@:4}") ;;
  controller) probe=(-m vizdoom_battle.local_match --match ../docs/examples/match-duel-ai-vs-ai.json
    --assets /scenario --output /results/match.json) ;;
  pacing) probe=(scripts/measure_pacing.py --assets /scenario --output /results "${@:4}") ;;
  *) echo 'mode must be match, measure, tests, match-tests, match-engine-patch-tests, controller, or pacing' >&2; exit 2 ;;
esac
case "$mode" in
  match-tests|match-engine-patch-tests|controller|pacing)
    image=${BATTLE_TEST_IMAGE:?set BATTLE_TEST_IMAGE to a local patched Battle runtime image}
    image_options=(--pull never) ;;
esac
trap 'docker rm -f "$container_name" >/dev/null 2>&1 || true' EXIT
timeout "${POC_TIMEOUT:-180}" docker run --rm --init --name "$container_name" --network none --ipc private \
  "${image_options[@]}" \
  --read-only --tmpfs /tmp:rw,size=128m --shm-size "${POC_SHM_SIZE:-64m}" \
  --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 64 --memory 1g --cpus 2 --ulimit core=0:0 \
  -e VIZDOOM_SSL2_CONFIG=/scenario/ssl2.cfg \
  "${environment[@]}" \
  -v "$battle_dir:$battle_dir:ro" -v "$(realpath "$battle_dir/../docs"):$(realpath "$battle_dir/../docs"):ro" \
  -v "$python_root:$python_root:ro" \
  -v "$scenario_dir:/scenario:ro" -v "$output_dir:/results:rw" \
  -w "$battle_dir" --entrypoint "$battle_dir/.venv/bin/python" "$image" "${probe[@]}"
