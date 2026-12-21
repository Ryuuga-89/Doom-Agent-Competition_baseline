#!/usr/bin/env bash
set -euo pipefail
# Repository root. Requires existing K12 Docker images and artifacts/scenario.
# Use a fresh output directory/checkout; never overwrite previous evidence.
if [[ -e battle/artifacts/issue35/environment-final.json || -e battle/artifacts/issue35/public ]]; then
  echo '既存の試行を保全してください。再実行は新しいcheckout/成果物保存先で行います。' >&2
  exit 1
fi
mkdir -p battle/artifacts
(
  cd battle
  uv sync --locked
  uv lock --check > artifacts/issue35-battle-lock.log 2>&1
  uv run --locked pytest tests/test_transport.py tests/test_container_entry.py tests/test_sandbox.py > artifacts/issue35-targeted-tests.log 2>&1
  uv run --locked pytest > artifacts/issue35-battle-tests.log 2>&1
)
(
  cd training
  uv sync --locked
  uv lock --check > ../battle/artifacts/issue35-training-lock.log 2>&1
  uv run --locked pytest > ../battle/artifacts/issue35-training-tests.log 2>&1
)
bash battle/scripts/validation35/build.sh > battle/artifacts/issue35-release-build.log 2>&1
(
  cd battle
  uv run --locked python scripts/validation35/campaign.py --run-id final > artifacts/issue35-campaign-final.log 2>&1
  uv run --locked python scripts/validation35/public.py > artifacts/issue35-public.log 2>&1
  uv run --locked python scripts/validation35/timeouts.py > artifacts/issue35-threaded-timeouts.log 2>&1
  uv run --locked python scripts/validation35/collect.py
  # verify.py audits the published original 22 measured attempts. The final
  # campaign alone has 15 measured attempts (13 + 2 thread measurements).
  # To reproduce individual earlier attempts, see the commands below.
)
git diff --check
bash -n battle/scripts/validation35/build.sh docs/validation/issue35/commands.sh

# Actual initial exploration commands (run before the final campaign on K12):
# cd battle
# uv run --locked python scripts/validation35/run.py --output artifacts/issue35/before-first --server vizdoom-startup-before:issue35 --label before-first
# uv run --locked python scripts/validation35/run.py --output artifacts/issue35/before-warm --server vizdoom-startup-before:issue35 --label before-warm
# uv run --locked python scripts/validation35/parallel.py --phase before --server vizdoom-startup-before:issue35
# uv run --locked python scripts/validation35/campaign.py  # early version without --run-id; stopped after after-cold
# The two development failures use superseded buggy source/probe revisions and
# are preserved in cases/; do not reintroduce those bugs into the product.
# The archived original evidence can be independently verified at any time:
# cd battle && uv run --locked python scripts/validation35/verify.py
