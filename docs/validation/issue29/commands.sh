#!/usr/bin/env bash
# リポジトリrootから実行。Dockerが利用できるK12ローカルCPU環境を想定。
# 初回素材取得だけネットワークが必要。WADをGitへ追加しない。
set -euo pipefail
cd battle
uv sync --locked
uv run python scripts/fetch_ssl2.py artifacts/scenario
# 測定時は既存issue26イメージを使用し、収集時に全製品ソースhashをmainと照合。
# 新規環境では同じ製品Dockerfileから基準イメージを作る（image IDは変わり得る）。
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue26 .
docker build --network none --target server -t vizdoom-evidence:issue29 scripts/validation29
for mode in visual fire explore wall; do
  docker build --network none --target agent --build-arg MODE="$mode" \
    -t "vizdoom-$mode:issue29" scripts/validation29
done
# 既存成果物を上書きしない。各試行8400tic、試行ごとのwall上限360秒。
# 測定時の出力名はissue29-smoke / smoke2 / smoke3 / main。
# 最初の2種類の記録圧縮形式はattempts.jsonとREADMEに保存。現コードはpalette形式。
campaign="artifacts/issue29-rerun-$(date +%Y%m%d-%H%M%S)"
uv run python scripts/validation29/run.py --output "$campaign-smoke" --smoke
uv run python scripts/validation29/analyze.py --input "$campaign-smoke" --output "$campaign-smoke-analysis"
uv run python scripts/validation26/sample.py --output "$campaign-usage.json" \
  --image vizdoom-evidence:issue29 --image vizdoom-visual:issue29 \
  --image vizdoom-fire:issue29 --image vizdoom-explore:issue29 --image vizdoom-wall:issue29 \
  -- uv run python scripts/validation29/run.py --output "$campaign-main"
uv run python scripts/validation29/analyze.py --input "$campaign-main" --output "$campaign-analysis"
uv run pytest
uv run python scripts/export_contracts.py --check
# 当初の測定成果物全12試合の回収・hash/隔離/cleanup照合に使ったコマンド:
# uv run python scripts/validation29/collect.py
# 全試合の元入力はMatchResult.recording.pathに、長期ローカル保存先はrecording-manifest.jsonに記載。
