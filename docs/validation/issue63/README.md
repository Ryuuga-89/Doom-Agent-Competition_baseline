# Issue #63 K12検証

検証対象の実装SHA: **`6947cf8ce06e8973973f22fb6fbfcd2ba7fa4b00`**。
この記録を追加する後続コミットは検証データと文書のみで、実装を変更しない。
2026-11-23 JST、K12 / Linux 7.0.0-42-generic x86_64、Python 3.12.13（ホストuv環境）、
Python 3.12.16（Docker buildで確認）、uv 0.12.0、Node 22.23.4、Docker Engine 29.9.2、Chromium 159.0.8154.6。

| 対象 | 最終結果 |
| --- | --- |
| Human lock / 単体テスト | **24 pass / 0 fail / 0 skip**、0.80秒 |
| Human UI TypeScript / Vite | **pass** |
| Battle lock / pytest | **360 pass / 0 fail / 18 skip**、4.96秒 |
| 公開Game I/O契約生成物 | **pass**、既存schema/exampleと一致 |
| 旧Backend lock / unittest | **12 pass / 0 fail / 0 skip**、4.96秒 |
| 旧Frontend test / build | **11 pass / 0 fail / 0 skip**、build pass |
| 新Human実Docker + UDS + Chromium | **9 case pass / 0 fail / 0 skip**、証拠（`local.json`） |
| 実ViZDoom AI vs AI | **8,400 tic完走 / pass**、結果（`ai-vs-ai.json`） |
| 旧Gateway + 実Docker + Chromium smoke | **2試合 pass**（操作/再接続後Stop、別試合Stop）、証拠（`legacy-browser/status.json`） |

18 skipは`VIZDOOM_SSL2_CONFIG`を必要とするopt-in実Engineテスト。ホストにEngineの内部通信をbindさせず、別途`--network none`の実DockerでAI vs AI完走と旧GatewayのHuman操作を確認した。skipした18件をpassと数えていない。
Human TestClientのhttpx非推奨警告1件と、既存Backendのlegacy WebSocket非推奨警告は残る。失敗ではなく、今回依存更新は行わない。

## 再現コマンド

すべてリポジトリ直下から。課金リソース、公開Ingress、GitHub Actionsは利用していない。

```bash
uv lock --check --project human
uv run --project human --locked pytest -q human/tests
web/frontend/node_modules/.bin/vite build --config human/ui/vite.config.mjs
web/frontend/node_modules/.bin/tsc --noEmit --target ES2022 --module ESNext \
  --moduleResolution bundler --lib ES2023,DOM human/ui/main.ts
(cd battle && uv lock --check && uv run --locked pytest -q -rs && \
  uv run --locked python scripts/export_contracts.py --check)
(cd web/backend && uv lock --check && uv run --locked python -m unittest discover -s tests -q)
(cd web/frontend && npm test && npm run build)

docker build -f human/Dockerfile -t vizdoom-human-agent:issue63 .
(cd battle && docker build -f docker/Dockerfile --target runtime -t vizdoom-battle:issue63 .)
(cd battle && docker build -f docker/Dockerfile --target random-agent -t vizdoom-random-agent:issue63 .)
export PLAYWRIGHT_MODULE=/tmp/vz52-browser/node_modules/playwright/index.mjs
export CHROMIUM_EXECUTABLE=/tmp/geniac-viewer-browsers/chromium-1255/chrome-linux64/chrome
uv run --project human --locked python human/scripts/validate_local.py \
  --output artifacts/issue63/local-final.json
uv run --project battle --locked python docs/validation/issue63/validate_ai.py
(cd web/backend && PYTHONPATH=. uv run --locked python tests/validate_browser.py \
  --assets ../../battle/artifacts/scenario --server-image vizdoom-battle:issue63 \
  --ai-image vizdoom-random-agent:issue63 --mode smoke \
  --output ../../artifacts/issue63/legacy-browser-final)
```

PlaywrightとChromiumはK12の既存インストールを使用。別環境では上記パスを置換し、[Web検証手順](../../../web/README.md#自動検証)で用意する。必要なFrontend依存は`cd web/frontend && npm ci`で復元できる。Humanテスト前にUIをビルドする。

イメージID:

```text
vizdoom-human-agent:issue63  sha256:cc5afb2b06baec2067c5b1429c23e7d296c0b994b1b96f5d11c913fc31fd5bed
vizdoom-battle:issue63       sha256:25505222ba689e07ddf8be7a0bee8bdf3732edac3b9e54186137d468ec99dfec
vizdoom-random-agent:issue63 sha256:8bb233b3f93d2f0444c9f13c7d48b3f8253add7fbdff8bf1d459ddfd57c886d1
```

## 新Human試験の内容

| case | 実測・異常系・終了 |
| --- | --- |
| browser | 認証済みUI、接続だけではPREPARING、Pointer Lock後READY、START後INIT/RESET、PublicObservation→JPEG→Canvas **57 frame**。WASD/Shift/E/Space/左クリック/1〜7/旋回のSafeActionをホストで照合。blur/Pointer Lock解除/操作再接続後は中立。遅いframe creditで古いticが置換され、Game I/Oは継続。MATCH_END後UI接続終了、exit 0。 |
| security | 未認証操作/映像、不正Origin、他試合/slot、query、招待再利用、同時操作、1025 byte入力を拒否。Cookie属性確認。認証前の20本接続で上限超過を拒否。 |
| prepare_timeout | ブラウザ未接続で独立した準備期限を超え、exit 1。 |
| prepare_disconnect | READY前に準備ソケットを切断し、期限を待たずexit 1。 |
| invite_expired | 期限切れ招待をHTTP 401で拒否。 |
| session_expired | Cookie期限切れで操作を解放し、新しいWSも拒否。 |
| readiness_lost | READY後START前の映像切断で制御接続を閉じ、ホストが準備失敗を検出、exit 1。 |
| idle_timeout | RESET後の操作切断で保持Wを解放し、最後のactive入力から**5.022秒**でGame I/Oを中断、exit 1。 |
| terminate | 操作中SIGTERMでRunner/接続/Web/Join UDSを回収、exit 0。 |

単体テストは追加で、旧generation・seq再利用、無効キー/重複キー、NaN、binary入力、毎秒120件超過、pending frameへの二重credit、250ms失効、準備入力のRESET破棄、Linux実UDSの別UID拒否、映像だけの切断時の操作解除、資格情報失効を検証した。

全9ケースでDocker inspectの制限・mount完全一致を照合。非root 21002:22002、cap-drop ALL、no-new-privileges、read-only rootfs、CPU 1、RAM 512MiB、64 PID、network none、公開ポートなし。コンテナ内実測でもUID 21002、CapEff=0、NoNewPrivs=1、network interfaceはloだけ、Docker socketなし。mountは専用Web/Join RWとGame I/O/PREPARE ROの4個のみ。全ケースで秘密のログ混入なし。

全ケースでコンテナ0、Web/Join UDS 0、中継task 0、専用一時ディレクトリ削除済み。AI vs AIのRuntime/Recoveryも残存0、旧Gatewayの2試合もコンテナ・ソケット・プロセス0を確認。

## 修正に結び付いた開発中の失敗

- 初回実Docker試験でSIGTERM後のUDS残留を検出。Uvicornの終了後シグナル再送出で外側finallyが走らないため、Humanのevent loopがシグナルを所有する実装へ修正。最終9ケースで回収を確認。
- 初期WebSocket実装の非推奨警告を既存Docker helperが制限警告として扱った。HumanはSansIO実装を使用し、ハーネスのログ取得とコンテナ回収を分離した。
- ブラウザハーネスの成功後、標準入力待機で子プロセスが終了しない問題を修正。最終実行は正常終了。
- 制限付きサンドボックスではTestClientが進まなかったため中断し、K12ホスト権限で全24件を確認。旧ブラウザ試験の初回は`PYTHONPATH=.`不足でimport失敗し、既存手順どおり設定して再実行した。

## 未検証・制約

- macOS Chrome実機、Windows/Safari/Firefoxは未検証。K12 Headless Chromiumの自動入力だけで手元のマウス体験を保証しない。
- 新Human側は公開I/O fixtureとのローカル単体試験。実EngineのHuman vs AI正式完走は#65、Human vs Humanは#66。
- 公開HTTPS/WSS、Ingress経路・TLS運用、実インターネット、長時間/多数試合負荷は対象外。#64には進んでいない。
- SIGKILL後のHumanプロセス内finallyは保証しない。所有ホストが専用ディレクトリ・ルートを回収する正式な結合は#65で検証する。
- 旧Gatewayは削除していない（後続の整理対象）。
- 今回の検証で課金リソースは起動していない。外部公開ポートは作成していない。
