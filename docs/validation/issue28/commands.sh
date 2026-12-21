#!/usr/bin/env bash
# リポジトリrootから実行。既存CPU/Dockerのみ。各出力先は未作成であること。
set -euo pipefail
cd battle
export UV_CACHE_DIR=/tmp/issue28-uv
uv sync --locked
uv lock --check
# #26のローカルraw履歴があれば全件照合。なくても同一Actionを再生成できる。
uv run --locked python scripts/validation28/prepare.py
# 既存の同イメージ/素材はenvironment.jsonと照合。
# 未作成のホストでのみ、同じ製品ソースからruntimeを準備する:
# docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue26 .
bash scripts/validation28/build.sh
uv run --locked python scripts/validation28/run.py --output artifacts/issue28-baseline --modes baseline hash-only
uv run --locked python scripts/validation28/run.py --output artifacts/issue28-interventions --modes cmd no-prediction no-weapon-render random-no-select single
uv run --locked python scripts/validation28/run.py --output artifacts/issue28-fixed --modes noop move turn fire select-only --seeds 2026
uv run --locked python scripts/validation28/run.py --output artifacts/issue28-world --modes world world-no-prediction
uv run --locked python scripts/validation28/compare.py artifacts/issue28-baseline artifacts/issue28-interventions artifacts/issue28-fixed artifacts/issue28-world --output ../docs/validation/issue28
uv run --locked python scripts/validation28/angle_window.py
uv run --locked python scripts/validation28/summarize.py
uv run --locked python scripts/validation28/provenance.py
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue28-controller-tests match-tests
# 既存SF Adapterの回帰テスト。Trainingの実装・学習はしない。
(cd ../training && uv run --locked --no-sync pytest -q)
# 実Human/SF経路はCIでも実行。今回のローカル短縮回帰:
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' env SDL_VIDEODRIVER=x11 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  uv run --locked python scripts/validate_human.py --assets artifacts/scenario --server-image vizdoom-battle:issue26 \
  --random-image vizdoom-random-agent:issue26 --ai-image vizdoom-sf-checkpoint:issue8 \
  --modes normal --output artifacts/issue28-human
uv run --locked python scripts/validate_sf_agent.py --assets artifacts/scenario --server-image vizdoom-battle:issue26 \
  --custom-image vizdoom-random-agent:issue26 --sf-image vizdoom-sf-checkpoint:issue8 --output artifacts/issue28-sf.json
git diff --check
