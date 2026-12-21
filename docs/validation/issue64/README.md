# Issue #64 K12検証

実装SHA: **`863883edb1ee8ac15f3b8a018bb51a37486835c3`**。
後続コミットは本記録・証拠と文書表記のみで、実装を変更しない。
2026-11-23 JST、K12 / Linux 7.0.0-42-generic x86_64、Python 3.12.13、
Docker 29.9.2、Node 22.23.4、Headless Chromium 159.0.8154.6。

| 対象 | pass / fail / skip |
| --- | --- |
| Ingress lock / pytest | **28 / 0 / 0** |
| Human lock / pytest | **24 / 0 / 0**、既存httpx非推奨警告1件 |
| Battle lock / pytest | **360 / 0 / 18** |
| Battle契約export --check | **pass**、schema/example差分なし |
| Training lock / 軽量pytest | **38 / 0 / 0** |
| 旧Backend lock / unittest | **12 / 0 / 0**、既存WS非推奨警告あり |
| 旧Frontend test / build | **11 / 0 / 0**、build pass |
| Human UI TypeScript / Vite | **pass** |
| Ingress実Docker / HTTPS / WSS / Chromium | **全ケースpass、0 fail / 0 skip**、証拠（`ingress.json`） |
| 既存Human実Docker / Chromium | **9 case pass / 0 fail / 0 skip**、証拠（`human-regression.json`） |
| 実Engine AI vs AI | **8,400 tic完走**、結果（`ai-vs-ai.json`） |
| 旧Gateway実Docker / Chromium | **2試合pass**（操作/再接続/Stop、別試合Stop）、結果（`legacy-browser.json`） |

最終実行11コマンドは全てexit 0：コマンド・SHA・所要時間（`checks.json`）。
Battleの18 skipは`VIZDOOM_SSL2_CONFIG`が必要な既存opt-in実Engineテスト。
ホストにEngine通信用TCP/UDPをbindさせず、別途network noneの実Dockerで上記の実Engineと旧Gatewayを検証した。
Trainingの軽量テストはSF/Torchのimportや実推論の確認ではない。

## 実通信・拒否・回収

| case | 実測 |
| --- | --- |
| isolation | 共有TLS入口1個と試合専用NGINX2個の全mount元・先・RWを照合。中継は各Human Web UDSファイル1個だけをRO mount。全3コンテナから各10パス（Join / Game I/O / PREPAREのホスト実パスと標準パス、Docker socket）へのcurl AF_UNIX接続を試し、**全30接続拒否**。Docker socketなし。Humanはnetwork none・既存SandboxPolicy一致。 |
| security | 未登録試合/別slot/ID prefixは404。未認証statusは401、操作・映像WSSは403。不正Origin/Host/query、偽Forwarded付き不正Hostは403。別試合への招待転用・無効招待は401。HTTP body 1025byteは413。 |
| two_browsers | 2つのHumanを同時起動し、独立Chromiumで実UI・Pointer Lock・操作/映像WSS。42/180の異なる濃さのJPEGをcanvas画素で照合。CookieはSecure/HttpOnly/SameSite Strictと試合/slot Pathを検査。別試合にCookieが送られず401、Cookieを手動転用しても401。WASD/Shift/E/Space/クリック/武器1〜7/旋回をGame I/O側で照合。一方でWを保持しながら他方の入力を変え、混入なしを確認。 |
| normal_exit | Aの正常終了でAのルートのみ削除。Bの確立済みWSS・入力・映像は継続し、その後Bも正常終了。両コンテナexit 0、残留ルート0、終了URLは404。 |
| human_sigkill | Cookie認証したWSS接続中にHumanをSIGKILL。WSS切断、ルート失効、URLは404。古いWeb inodeがホストに残っていても到達不可。 |
| restart | 生存Humanと死亡Humanの両方の旧routeを保持した状態から入口を再起動。one-shotマーカーとowner検出で中継全体を停止・回収。同じstateで再起動して旧4 URLは404、同一ID再登録も拒否。 |
| lease_expiry | 2秒のルート期限で404へ失効、Human本体は生存。失効後のunregisterは無害。 |
| rate_limit | 有効ルートに120 HTTP要求を送信し429を確認。正常な未認証401と制限429を区別。 |
| connection_limit | body未送信のHTTP要求20本をTLSで確立。16本上限を超える要求を429で拒否。 |
| explicit_unregister | 生存Humanのルートを明示取消、再取消、URL 404を確認。Human本体は生存。 |
| owner_sigkill | 所有ホストプロセスをSIGKILL。独立8秒leaseで全NGINXが停止。実測秒数はJSON（`ingress.json`）。同じstateで起動して旧URLは404、孤児コンテナ/ルート復活なし。 |

自己署名SAN証明書、ランダムなloopbackポートを使用。HTTP/WSSクライアントはテスト証明書を検証する。
Chromiumのみ自己署名警告を無視。資格情報はUID検査付きJoin UDSと子プロセスstdinで渡し、URL/コマンド引数/JSONに載せない。
全NGINXのaccess/errorログ・Docker log driverは無効。Humanログへの招待・Cookie混入なしも照合。

最終回収はHumanコンテナ0、NGINXコンテナ0、専用network0、ルート0、一時ディレクトリ削除済み。
AI vs AIのruntime/recoveryと既存Human9ケース・旧Gateway2試合も各所有資源を回収した。
DNS・ルーター・ファイアウォール・公開サービス設定は変更していない。
課金サービス・外部クラウドは使用しておらず、本タスクの有料稼働資源は0。

## 再現コマンド

リポジトリ直下から。各環境のuv.lockを使用する。

```bash
uv sync --project ingress --locked
docker pull nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3
# Human / Battle / random-agentイメージは#63と同じものを再利用。
# 再ビルド方法は docs/validation/issue63/README.md を参照。
export PLAYWRIGHT_MODULE=/tmp/vz52-browser/node_modules/playwright/index.mjs
export CHROMIUM_EXECUTABLE=/tmp/geniac-viewer-browsers/chromium-1255/chrome-linux64/chrome

uv lock --check --project ingress
uv run --project ingress --locked pytest -q ingress/tests
uv lock --check --project human
uv run --project human --locked pytest -q human/tests
(cd battle && uv lock --check && uv run --locked pytest -q -rs && \
  uv run --locked python scripts/export_contracts.py --check)
(cd training && uv lock --check && uv run --locked --only-group dev pytest -q)
(cd web/backend && uv lock --check && uv run --locked python -m unittest discover -s tests -q)
(cd web/frontend && npm test && npm run build)
web/frontend/node_modules/.bin/vite build --config human/ui/vite.config.mjs
web/frontend/node_modules/.bin/tsc --noEmit --target ES2022 --module ESNext \
  --moduleResolution bundler --lib ES2023,DOM human/ui/main.ts
uv run --project human --locked python ingress/scripts/validate_local.py \
  --output artifacts/issue64/final/ingress.json
uv run --project human --locked python human/scripts/validate_local.py \
  --output artifacts/issue64/final/human.json
uv run --project battle --locked python docs/validation/issue63/validate_ai.py
(cd web/backend && PYTHONPATH=. uv run --locked python tests/validate_browser.py \
  --assets ../../battle/artifacts/scenario --server-image vizdoom-battle:issue63 \
  --ai-image vizdoom-random-agent:issue63 --mode smoke \
  --output ../../artifacts/issue64/final/legacy-browser)
```

K12の既存Playwright/Chromiumを再利用した。別環境では環境変数を置換する。
イメージID/digestはIngress JSON（`ingress.json`）と既存Human JSON（`human-regression.json`）に保存。

## 開発中に検出・修正した事項

- NGINXのHTTP設定にstream用TLS timeoutを誤用し起動失敗。HTTP側のheader timeoutを使用する構成へ修正。
- `{0,63}`を含むlocation regexのquote不足、read-only rootfs上の未使用モジュール一時ディレクトリを修正。
- Docker internal bridgeはK12でloopbackへの公開ポートに接続できず、入口だけ専用bridgeへ変更。Human/試合専用中継はnetwork noneを維持。入口の外向きTCPを禁止する保証は置いていない。
- NGINXの`-e`はUnix socketの公開判定に使えなかったため、待受後に作る通常ファイル`active`で判定し、取消時は最初に除去。
- rewrite段階で即404を返すパスはrate計数前に終了するため、有効ルートで実際の429を検証するようハーネスを修正。
- 同時入力の比較ではキーイベント直後の未到達期間を除き、Game I/OでW受信を確認してから照合を開始するようハーネスを修正。

これら開発途中の失敗は成功として数えず、上表は修正後の確定SHAでの最終結果。

## 未検証・制約

- インターネット公開、実DNS/ACME、本番TLS、macOS Chrome/他ブラウザ、長時間・最大32試合での負荷は未検証。
- 新Ingress経由のゲーム状態は公開Game I/O fixture。Human vs AIの正式MatchRuntime統合・実Engine完走は#65。本PRでは着手していない。
- Human slot 0 / Human vs Humanは#66、旧Gateway削除は#67。
- 入口はTLS転送を行い、認証や試合管理を実装しない。TLS入口は専用bridgeであり、外向きTCPを遮断するホスト全体のネットワーク方針は今回追加していない。
- Docker管理不能時の即時物理削除までは保証しない。独立leaseで通信を停止し、同じ永続stateを使う次回ownerが回収する。
- 現行の起動順・失効順・state保持・失敗処理は [MatchRuntimeの運用](../../human-operations.md) を参照。

## PR #71レビュー修正

初版の15秒read timeoutでREADY待機中のFramesが切れる問題を修正した。
両段WSだけ1020秒、通常HTTPは15秒を維持し、各26秒のREADY待機・START後映像/操作と待機中失効を確認。
最新のSHA・実測・再実行結果・600秒上限との計算は[レビュー修正検証](review71/README.md)を参照。
