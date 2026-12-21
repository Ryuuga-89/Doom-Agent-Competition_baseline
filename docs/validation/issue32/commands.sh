#!/usr/bin/env bash
# repository rootから。既存image/素材のみ使用し、学習・ダウンロードは行わない。
set -euo pipefail
cd battle
uv sync --locked
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
# UDSパス長を保ちながらstate実体をディスクへ置く。未使用名を指定すること。
mkdir -p artifacts/issue32-state-root-replay
ln -s "$PWD/artifacts/issue32-state-root-replay" /tmp/v32-replay
uv run --locked python scripts/validation32/run.py \
  --output artifacts/issue32-replay --state /tmp/v32-replay/r
uv run --locked python scripts/validation32/collect.py \
  --source artifacts/issue32-replay --output artifacts/issue32-replay-evidence
uv run --locked --with matplotlib==3.10.7 python scripts/validation32/plot.py \
  --source artifacts/issue32-replay-evidence
# 今回の公開成果物を再計算する場合（raw stateを保持したK12上）:
# uv run --locked python scripts/validation32/merge.py \
#   --core artifacts/issue32-final --visual artifacts/issue32-visual \
#   --output artifacts/issue32-combined-replay
# uv run --locked python scripts/validation32/collect.py \
#   --source artifacts/issue32-combined --output ../docs/validation/issue32 \
#   --attempt artifacts/issue32-run --attempt artifacts/issue32-main \
#   --faults artifacts/issue32-faults.json --budgets artifacts/issue32-budget/results.json
# 既知のSF起動失敗後、原因と回収を確認して未実施のVisualだけを実行したコマンド:
# uv run --locked python scripts/validation32/run.py --phase visual \
#   --output artifacts/issue32-visual --state /tmp/v32c/v
# 統計のみはDocker不要:
# uv run --locked python scripts/validation32/analyze.py \
#   --source artifacts/issue32-final --output artifacts/issue32-analysis
# 障害回収の既存検証は本試行の終了後に実施し、資源予算を重ねない:
# uv run --locked python scripts/validation32/faults.py --state /tmp/v32c/f \
#   --output artifacts/issue32-faults.json
# TMPDIR=/tmp/v32c uv run --locked python scripts/validate_orchestrator.py --assets artifacts/scenario \
#   --server-image vizdoom-battle:issue26 --agent-image vizdoom-random-agent:issue26 \
#   --modes budget_cpu budget_memory --output artifacts/issue32-budget
cd ../training
uv lock --check
uv sync --locked --only-group dev
uv run --locked --only-group dev pytest -q
