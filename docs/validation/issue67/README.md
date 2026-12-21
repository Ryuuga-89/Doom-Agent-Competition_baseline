# Issue #67 K12 検証記録

実装 SHA `0441524`、Docker 29.9.2、Python 3.12.13、ViZDoom 1.3.2、Node.js 22.23.4、Playwright 1.66.1、Headless Chromium 161.0.8219.4。K12のループバック HTTPS/WSS、固定シナリオ ssl2 / MAP01 で検証した。旧Gatewayを起動せず、HumanイメージとMatchRuntimeの読み込み時に旧Gateway用IPCモジュールが読み込まれないことも確認した。

## 再現条件

[Quickstart](../../../web/README.md#quickstart) の Docker イメージをタグ `:issue67` でビルドし、`ASSET_DIR` と `RUN_DIR` に絶対パスを設定する。Playwright の `index.mjs` と Chromium 実行ファイルの絶対パスを `PLAYWRIGHT_MODULE`、`CHROMIUM_EXECUTABLE` に設定し、K12ホストの作業ツリー直下から実行する。

```bash
uv run --project human --locked python ingress/scripts/validate_operator.py \
  --assets "$ASSET_DIR" --output "$RUN_DIR/operator.json"
uv run --project human --locked python ingress/scripts/validate_operator.py --stop \
  --assets "$ASSET_DIR" --output "$RUN_DIR/operator-stop.json"
for case_name in pair reverse ai; do
  uv run --project human --locked python ingress/scripts/validate_participants.py \
    --case "$case_name" --assets "$ASSET_DIR" --server-image vizdoom-battle:issue67 \
    --ai-image vizdoom-random-agent:issue67 --human-image vizdoom-human-agent:issue67 \
    --output "$RUN_DIR/$case_name.json"
done
uv run --project human --locked python ingress/scripts/validate_match_runtime.py \
  --mode faults --assets "$ASSET_DIR" --server-image vizdoom-battle:issue67 \
  --ai-image vizdoom-random-agent:issue67 --human-image vizdoom-human-agent:issue67 \
  --output "$RUN_DIR/faults.json"
uv run --project human --locked python human/scripts/validate_local.py \
  --image vizdoom-human-agent:issue67 \
  --cases security invite_expired session_expired prepare_timeout prepare_disconnect readiness_lost idle_timeout terminate \
  --output "$RUN_DIR/human-local.json"
uv run --project human --locked python ingress/scripts/validate_local.py \
  --image vizdoom-human-agent:issue67 --output "$RUN_DIR/ingress-local.json"
```

## 結果

| 検証 | 実測 |
|---|---|
| ホスト CLIからの起動・ブラウザ参加 | 招待用の私有パイプを使い、ChromiumがSSH転送なしで接続した。Human vs AIは8,400 tic完走、結果の標準出力に招待が含まれないことを確認した。SIGTERMによる停止と、同じ台帳での回収も成功した。 |
| 対戦行列 | 人間同士、両配置の人間対AI、AI同士はそれぞれ8,400 tic完走。Realtimeの3構成は240.000秒で終了し、遅延は0〜2 ticだった。 |
| ブラウザと認証 | 試合・slot違いの招待、未認証接続、Origin/Host違反を拒否。招待の再利用、招待とセッションの期限切れ、接続数と入力が上限を超えた場合の拒否を確認した。認証情報は検証ログ・結果から検出されなかった。 |
| Ingressの制限と分離 | 固定回数の健全性試験で要求数・接続数の上限超過を429で拒否。対象試合の操作・映像中継を失効しても別試合の接続を維持した。両中継と入口にDocker管理ソケットはなかった。 |
| 停止・障害・再戦 | 準備期限、READY後の切断、準備中・進行中の停止、Worker、AI、Human、Server、Ingressの強制終了とオペレーターホスト側プロセスの再起動を検証。古いルートは404、接続済みWSSは終了、対象コンテナと試合リソースは残存0だった。共有Ingressの別試合は同じコンテナと操作世代を維持した。 |

イメージID、試合結果、失効と回収の結果は `results.json` を参照。公開されたGame I/O・MatchConfigのSchemaと標準例は開始時点の `main` と一致した。

| コマンド | 結果 |
|---|---|
| Battle `uv lock --check`、`uv run --locked pytest -q`、`export_contracts.py --check` | 366 pass、18 skip、公開契約一致 |
| `bash battle/scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/engine-match" match-tests` | 12 pass |
| `bash battle/scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/engine-poc" tests` | 372 pass。上の18 skipの残り6件を含む |
| Human / Ingress `uv lock --check`、`uv run --locked pytest -q` | 26 / 30 pass |
| `cd human/ui && npm ci && npm test && npm run build` | 10 pass、型検査・ビルド成功 |
| 非推奨Web Backend `uv lock --check`、`uv run --locked python -m unittest discover -s tests -q` | 12 pass |
| 非推奨Web Frontend `npm ci && npm test && npm run build` | 1 pass、型検査・ビルド成功 |
| Training `uv lock --check && uv run --locked --only-group dev pytest -q` | 3 pass、3 skip |

macOS Chrome実機、公衆インターネットへの接続、分散負荷、SF/Torchの実推論・学習は未検証。公開環境の前提と残る確認項目は [運用と信頼境界](../../human-operations.md) に記載した。
