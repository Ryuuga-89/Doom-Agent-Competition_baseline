# Issue #66 K12 検証記録

K12 の Docker 29.9.2、ViZDoom 1.3.2、Python 3.12.13、Node.js 22.23.4、Playwright 1.66.1、Headless Chromium 161.0.8219.4 を使用。シナリオはハッシュ固定の ssl2 / MAP01。ブラウザはループバック HTTPS/WSS に接続し、人間同士の試合は別々の Chromium プロセスから操作した。実行したコミットと Docker イメージ ID は 結果 JSON（`results.json`） に記録した。

## 再現

作業ツリーの入出力を設定し、`ASSET_DIR` と `RUN_DIR` に絶対パスを渡す。Chromium と Playwright の実ファイルを `CHROMIUM_EXECUTABLE`、`PLAYWRIGHT_MODULE` に設定する。 [Worktreeの入出力](../../agent-workflow.md#worktreeの入出力)

```bash
docker build -f human/Dockerfile -t vizdoom-human-agent:issue66 .
docker build --target runtime -f battle/docker/Dockerfile -t vizdoom-battle:issue66 battle
docker build --target random-agent -f battle/docker/Dockerfile -t vizdoom-random-agent:issue66 battle
docker pull nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3

for case_name in pair reverse existing ai stop fault isolation; do
  uv run --project human --locked python ingress/scripts/validate_participants.py \
    --case "$case_name" --assets "$ASSET_DIR" --output "$RUN_DIR/$case_name.json"
done
```

従来の操作と旧 Gateway の回帰も、同じイメージと Chromium で検証した。

```bash
uv run --project human --locked python ingress/scripts/validate_match_runtime.py \
  --mode smoke --assets "$ASSET_DIR" --server-image vizdoom-battle:issue66 \
  --ai-image vizdoom-random-agent:issue66 --human-image vizdoom-human-agent:issue66 \
  --output "$RUN_DIR/hvai-chrome-smoke.json"
(cd web/backend && PYTHONPATH=. uv run --locked python tests/validate_browser.py \
  --mode smoke --assets "$ASSET_DIR" --server-image vizdoom-battle:issue66 \
  --ai-image vizdoom-random-agent:issue66 --output "$RUN_DIR/legacy-gateway")
```

## 結果

- 人間同士は 8,400 ticを240.000秒で完走。遅延は15 tic、最大143 msで、ticを欠落させず追従した。各ブラウザで 640×480 の描画、全員 READY 前の Server 不在と、進行中の Server 1個＋Human 2個を確認した。
- 別slotの招待交換は両方向で HTTP 401。2人の Game I/O・準備制御・Join・Web マウント元は別々だった。Engine の Action 記録では、slot 0 に前進14 tic、slot 1 に右移動14 ticが入り、対応しないslotへの伝播は0 ticだった。
- slot 0 の Control が世代1から2へ再接続する間、slot 1 の世代は1のまま、既存接続の切断0、応答136→242件、映像20→94フレームを記録した。Stop は `cancelled`、slot 0 のコンテナ強制終了は該当slotの `agent_crash`。終了時に両クライアントの WSS を閉じ、両ルートが404、対象コンテナと試合リソースが残存0になった。
- Human slot 0 対 AI、既存の Human slot 1 対 AI、AI同士もそれぞれ8,400 ticで完走した。既存2Profileと既存MatchConfigの例、公開JSON Schemaに差分はなかった。

| 人間同士の試合 | CPUピーク | メモリピーク | 映像の平均受信量 | 操作応答 RTT p50 / p95 |
| --- | ---: | ---: | ---: | ---: |
| Server | 57.32% | 136.2 MiB | — | — |
| Human slot 0 | 14.15% | 52.89 MiB | 2.21 MiB/s | 0.90 / 1.70 ms |
| Human slot 1 | 14.52% | 52.55 MiB | 1.99 MiB/s | 0.70 / 1.50 ms |

CPUとメモリは `docker stats` の20回のサンプルにおける最大値（CPU 100%は1コア相当）。映像は最終取得サンプルの約8,105 ticまでの受信量、RTTは Control の送信から応答まで。平均映像量はゲーム内時刻を35 tic/sで秒換算して算出した。後半は一部の回帰試験を同じK12で実行した。Serverのメモリ上限1 GiBで完走したため、既定値を維持した。

| 実行 | 結果 |
| --- | --- |
| Battle `uv lock --check`、`uv run --locked pytest -q`、`export_contracts.py --check` | 366 pass、18 skip、公開契約一致 |
| `bash battle/scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/engine-match" match-tests` | 12 pass |
| `bash battle/scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/engine-poc" tests` | 372 pass。上の18 skipの残り6件を含む |
| Human / Ingress `uv run --locked pytest -q` | 25 / 30 pass |
| Web Backend `uv run --locked python -m unittest discover -s tests -q` | 12 pass |
| Web Frontend `npm ci && npm test && npm run build`、Human UI `vite build --config ../../human/ui/vite.config.mjs` | 11 pass、両方のビルド成功 |
| Training `uv lock --check && uv run --locked --only-group dev pytest -q` | 3 pass、3 skip |
| 従来の操作と旧 Gateway の Chromium smoke | 両方 pass |

macOS Chrome 実機、インターネット公開、SF/Torch の実推論・学習、複数ホストの負荷試験は未実施。初回の Headless Shell では既存 smoke のタブ切替でフォーカス待ちがタイムアウトし、同じ smoke はフル Chromium のヘッドレス実行で通過した。
