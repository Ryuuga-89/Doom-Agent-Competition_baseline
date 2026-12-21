#!/usr/bin/env bash
# リポジトリroot、当PRの検証コードを含むcheckoutで実行。
# K12ローカルCPU/Dockerのみ。既存成果物を上書きしない新しい出力先を用意すること。
# 既存SF checkpoint fixture imageが必要。学習/イメージ自動取得は行わない。
set -euo pipefail
cd battle
uv sync --locked
uv lock --check
uv run --locked pytest -q --tb=short
uv run --locked python scripts/export_contracts.py --check
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue26 .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:issue26 .
docker build --target trace-server -f scripts/validation26/Dockerfile -t vizdoom-trace-server:issue26 scripts/validation26
docker build --target custom-agent -f scripts/validation26/Dockerfile -t vizdoom-custom-agent:issue26 scripts/validation26
docker image inspect vizdoom-sf-checkpoint:issue8 >/dev/null
# assetsは既存のartifacts/scenario。hashはenvironment.jsonと照合。
bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue26/controller-tests match-tests > artifacts/issue26-controller-tests.log 2>&1
uv run --locked python scripts/validate_orchestrator.py --assets artifacts/scenario --server-image vizdoom-battle:issue26 --agent-image vizdoom-random-agent:issue26 --sf-image vizdoom-sf-checkpoint:issue8 --output artifacts/issue26/orchestrator > artifacts/issue26-orchestrator.log 2>&1
uv run --locked python scripts/validation26/run.py trace --output artifacts/issue26/trace > artifacts/issue26-trace.log 2>&1
uv run --locked python scripts/validation26/run.py derived --output artifacts/issue26/derived > artifacts/issue26-derived.log 2>&1
uv run --locked python scripts/validate_sandbox.py --assets artifacts/scenario --image vizdoom-battle:issue26 --agent-image vizdoom-random-agent:issue26 --output artifacts/issue26/sandbox.json > artifacts/issue26-sandbox.log 2>&1
POC_TIMEOUT=240 bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue26/pacing pacing --ticks 350 --repeats 1 > artifacts/issue26-pacing.log 2>&1
# 上記の機能試験が全て終了してから、以下の性能試験を順番に実行する。
uv run --locked python scripts/validation26/sample.py --output artifacts/issue26/baseline-usage.json --image vizdoom-battle:issue26 --image vizdoom-random-agent:issue26 -- uv run --locked python scripts/validation26/run.py baseline --output artifacts/issue26/baseline > artifacts/issue26-baseline.log 2>&1
uv run --locked python scripts/validation26/sample.py --output artifacts/issue26/human-usage.json --image vizdoom-battle:issue26 --image vizdoom-sf-checkpoint:issue8 --image vizdoom-random-agent:issue26 -- xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' env SDL_VIDEODRIVER=x11 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 uv run --locked python scripts/validate_human.py --assets artifacts/scenario --server-image vizdoom-battle:issue26 --random-image vizdoom-random-agent:issue26 --ai-image vizdoom-sf-checkpoint:issue8 --output artifacts/issue26/human > artifacts/issue26-human.log 2>&1
uv run --locked python scripts/validation26/sample.py --output artifacts/issue26/parallel-usage.json --image vizdoom-battle:issue26 --image vizdoom-random-agent:issue26 --image vizdoom-sf-checkpoint:issue8 -- uv run --locked python scripts/validate_orchestrator.py --assets artifacts/scenario --server-image vizdoom-battle:issue26 --agent-image vizdoom-random-agent:issue26 --sf-image vizdoom-sf-checkpoint:issue8 --modes normal --output artifacts/issue26/parallel > artifacts/issue26-parallel.log 2>&1
uv run --locked python scripts/validation26/collect.py
# SF依存は既存Training環境に限定。既存Adapterのテストであり学習ではない。
uv lock --project ../training --check
uv run --project ../training --locked --no-sync pytest -q
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
git diff --check
