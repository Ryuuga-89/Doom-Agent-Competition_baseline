# Issue #65 K12 検証記録

## 再現手順

検証対象は `c602ca4`。Docker 29.9.2、ViZDoom 1.3.2、Chromium 159.0.8154.6、Python 3.12 の locked 環境を使用した。シナリオは標準 ssl2 / MAP01。素材と Profile の SHA-256、コンテナのイメージ ID は正式結果の `provenance` に記録した。

リポジトリ直下で実行する。Playwright と Chromium のパスは K12 のローカル配置に合わせる。

```bash
docker build -f human/Dockerfile -t vizdoom-human-agent:issue65-final .
(cd battle && docker build -f docker/Dockerfile --target runtime -t vizdoom-battle:issue65-final .)
(cd battle && docker build -f docker/Dockerfile --target random-agent -t vizdoom-random-agent:issue65-final .)

export PLAYWRIGHT_MODULE=/path/to/playwright/index.mjs
export CHROMIUM_EXECUTABLE=/path/to/chrome
export PYTHONPATH="$PWD/battle/src"
for mode in full faults; do
  uv run --project human --locked python ingress/scripts/validate_match_runtime.py \
    --mode "$mode" --server-image vizdoom-battle:issue65-final \
    --ai-image vizdoom-random-agent:issue65-final --human-image vizdoom-human-agent:issue65-final \
    --output "artifacts/issue65/$mode-final.json"
done
```

新経路の正常系は K12 のループバック HTTPS/WSS、試験用の自己署名証明書、実 Docker と実 Engine で実施した。ブラウザは専用コンテキストでテスト証明書を許可し、HTTP 検査は生成した証明書を指定して TLS を検証した。新経路の完走中、旧 Gateway は起動していない。記録ファイルの一時ディレクトリのパスは掲載用 JSON から除き、回収した内容のサイズとハッシュを保持した。

## 試験と証拠

- Human vs AI の正式結果・Docker inspect・Chromium 実測（`full.json`）
- 異常系・共有 Ingress・再起動後回収（`faults.json`）
- AI vs AI の正式結果（`ai-vs-ai.json`）
- 旧 Gateway の Chromium 回帰（`legacy.json`）

標準 `duel-human-vs-ai@1.0.0` は AI slot 0 が160×120、Human slot 1 が640×480、K=1。新経路は8,400 tic を240.000秒で完走し、遅延 tic は0。正式な `MatchResult` は `time_limit`、勝者なし、frags 0–0。実行中に独立した Server 1個、AI Agent 1個、Human Agent 1個の Docker ID を取得した。Human の4マウントと非root・read-only・network none・CPU 1・512 MiB・64 PID を照合した。

Chromium は640×480の canvas に8,400フレームを受信し、映像ペイロードは492,827,395 B、時間平均2,005 KiB/s。Pointer Lock、WASD、マウス旋回、射撃、武器2、フォーカス喪失、Control 再接続を実行し、Engine 側の Human Action 記録で照合した。フォーカス喪失と接続断の後は各5 ticの連続した中立入力を確認した。再接続後、操作世代2で進行し、全体で12,083件の Control 応答を受信した。終了時は確立済み WSS が閉じ、HTTP 404 と対象の残存資源ゼロを確認した。

異常系は、未接続の準備期限切れ、不正招待の拒否、READY 後・開始要求前の切断、準備中と実行中の Stop、worker・AI・Human・Server・Ingress の強制終了を確認した。Server 作成前は2 Agentだけが存在した。別試合では同じ Docker ID の Agent が稼働し、WSS の操作世代を維持して入力への応答が増加した。対象試合の既存 WSS が閉じ、通常のルート失効後は HTTP 404。Ingress を停止した場合は接続を拒否し、同一台帳で再起動すると古いルートは HTTP 404。ホスト強制終了時は独立の監視期限が既存 WSS を閉じ、ルート廃止後に所有記録から対象資源を回収した。

| 対象 | コマンド（各プロジェクトの cwd） | 結果 |
| --- | --- | --- |
| Battle | `uv lock --check && uv run --locked pytest -q -rs && uv run --locked python scripts/export_contracts.py --check` | 361 pass、18 skip。公開契約一致 |
| Battle 実 Engine | `bash scripts/run_sync_container.sh artifacts/scenario ../artifacts/issue65/engine-match match-tests` | 12 pass。通常テストで skip した MatchController 統合分 |
| Battle PoC 実 Engine | `bash scripts/run_sync_container.sh artifacts/scenario ../artifacts/issue65/engine-poc tests` | 367 pass。通常テストで skip した PoC 6件を含む |
| Human | `uv lock --check && uv run --locked pytest -q` | 24 pass。招待・セッション期限切れを含む |
| Ingress | `uv lock --check && uv run --locked pytest -q` | 29 pass |
| Training 軽量 | `uv lock --check && uv run --locked --only-group dev pytest -q` | 38 pass |
| Web Backend | `uv lock --check && uv run --locked python -m unittest discover -s tests -q` | 12 pass |
| Web Frontend | `npm test && npm run build` | 11 pass、build 成功 |

AI vs AI は標準設定例の2 Agentイメージを `vizdoom-random-agent:issue65-final` に置き換えて `uv run --project battle --locked python -m vizdoom_battle.match_runtime --config artifacts/issue65/ai-final-config.json --assets battle/artifacts/scenario --server-image vizdoom-battle:issue65-final --state-dir "$state_dir"` で実行した。

旧 Gateway は `web/backend` で `PYTHONPATH=. uv run --locked python tests/validate_browser.py --assets ../../battle/artifacts/scenario --server-image vizdoom-battle:issue65-final --ai-image vizdoom-random-agent:issue65-final --mode "$mode" --output "$output_dir"` を実行した。`mode` は `smoke` と `full`、`output_dir` には各回で異なる未作成のディレクトリを指定した。Stop・再戦・操作切断に加え、標準8,400 ticで `time_limit`・引き分けを確認した。旧経路は8,399フレーム、341,857,528 B（平均1,391 KiB/s）。両経路とも JPEG quality 80 を使用する計測で、入力系列と画面内容が異なる。帯域差は各試合の実測値として記録した。

未実施は macOS Chrome 実機、600秒を実際に使い切って開始する試験、HUD の視覚比較、Sample Factory / Torch の実推論と学習、本番公開。Human slot 0、Human vs Human、Profile の一般化は Issue #66 で扱う。
