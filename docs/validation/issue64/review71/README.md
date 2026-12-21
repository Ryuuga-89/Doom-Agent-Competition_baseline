# PR #71レビュー修正：READY待機時のWSS切断

検証対象の実装修正SHA: **`294afb1f161e6caef95d329ab754c0dbf4fb2e85`**（完全SHAは`checks.json`）。
後続コミットは証拠・文書・負の対照試験（既知の不正設定を検出する確認）だけ。
K12 / Linux 7.0.0-42 / Python 3.12.13 / Docker 29.9.2 / Node 22.23.4 / Headless Chromium 159.0.8154.6。
公開設定・課金サービス・Issue #65の実装は行っていない。

## 原因と修正

Framesは最初のObservationまで映像を送らない。旧設定は両段とも`proxy_read_timeout 15s`だったため、
READY後の開始待ちで切断し、HumanがREADYを失い得た。Controlの定期入力ではFramesの上流read待機時間は更新されない。

`ingress/src/vizdoom_ingress/config.py`で、共通転送設定をserver階層へ置き、通常HTTPのreadは15秒のまま継承。
両段の正確な`ws/control`・`ws/frames` locationだけreadを1020秒へ上書きした。
TLS入口は一般ルートより先の終端一致regex、中継はexact location。
Host/Origin保持、Forwarded除去、Upgrade、connect/write/header/body期限、接続数・頻度・サイズ制限は維持した。
Human・UI製品コード・Game I/O・MatchRuntimeは変更していない。

計算は **600秒 PREPARE + 6×60秒 Game I/O + 60秒余裕 = 1020秒**。
Game I/Oはconnect、INIT受信/送信、RESET受信/送信、初回Observation受信を保守的に各60秒と数える。
最後の60秒はスケジューリング・JPEG・転送の余裕。両段の時間を加算して2040秒待てる契約ではない。
詳細と[NGINX公式仕様](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_read_timeout)は[設計文書](../../../human-ingress.md#ready待機中のwss設定)を参照。

## 必須回帰の実測

`validate_waiting.py` / `waiting_browser.mjs`で、prepare=600秒・route/session=1200秒を設定した実Humanコンテナを使用。
各ケースでControl/Frames認証・実UIのPointer Lock・READYを確認し、START前に26秒以上待つ。
待機中は毎秒、ホストPREPARE状態とHumanの`operation_ready`・phase、両WSSのOPENを検査する。
作成数/OPEN数=2、CLOSE数=0、同じgeneration、frame数=0を必須にし、自動再接続で切断が隠れることを防ぐ。
Controlのack増加も確認する。別試合は同時にREADYを保ち、Game I/Oを開始しない。

| case | READY待機 | 待機後の確認 |
| --- | --- | --- |
| delayed_start | 26.011秒、再接続0 | START→canvas 3.096秒、画素・キーボード/マウスSafeAction一致 |
| unregister | 26.014秒、再接続0 | 両WSS CLOSEDまで 0.160秒、別試合READY維持 |
| human_sigkill | 26.013秒、再接続0 | 両WSS CLOSEDまで 0.340秒、別試合READY維持 |
| owner_stop | 26.009秒、再接続0 | 両WSS CLOSEDまで 0.417秒、別試合READY維持 |

正常開始ケースは待機後STARTし、RESET後もfixtureの最初のObservationを3秒遅らせる。
その後、canvasの画素（濃さ42）を照合し、W・マウス左クリック・旋回がSafeActionに届くことをGame I/O側で確認。
MATCH_END・Human exit 0・ルート404も照合する。

取消とHuman SIGKILLは同じ共有入口に接続する別試合のREADY・同じWSSを維持したまま実施。
owner停止は、そのownerの全ルートが停止対象になるため独立ownerの入口を停止し、別ownerの試合が影響を受けないことを照合する。
owner停止後はTLS listener自体が接続拒否。取消/SIGKILL後はURL 404、対象の元の両WSSはCLOSED、新しいOPEN接続なし。
全ケースで別試合のREADY、同じ2本・同じgenerationのWSS、frame未生成を再確認する。

## 既存回帰

| 対象 | pass / fail / skip |
| --- | --- |
| Ingress lock / pytest | **29 / 0 / 0** |
| Human lock / pytest | **24 / 0 / 0** |
| Battle lock / pytest | **360 / 0 / 18**、公開契約export check pass |
| 旧Backend lock / unittest | **12 / 0 / 0** |
| 旧Frontend test / build | **11 / 0 / 0**、build pass |
| Human UI TypeScript / Vite | pass |
| 既存Ingress実Docker / HTTPS/WSS / Chromium | 全ケースpass、0 fail / 0 skip |
| 既存Human実Docker / Chromium | **9 case pass / 0 fail / 0 skip** |
| 新READY待機実Docker / NGINX / Chromium | **4 case pass / 0 fail / 0 skip** |

全9検証コマンドとexit code・時間・完全SHAは`checks.json`。
新しい待機は`waiting.json`、既存Ingressは`ingress.json`、Humanは`human.json`。
Battleの18 skipは既存の`VIZDOOM_SSL2_CONFIG`が必要なopt-in実Engine条件不足で、成功扱いしていない。
今回の修正でGame I/O/Engineを変更しておらず、AI vs AI実Engine・旧Gateway実Dockerは[初版の実測](../README.md)を参照。
既存httpx/WSの非推奨警告は残る。

既存Ingress回帰では、未認証・Origin/Host・別試合/slot・Cookie転用拒否、リクエスト数/接続数429、
Human異常終了、入口再起動、ホストowner SIGKILL後の独立8秒lease失効も再検証した。
全試験の終了後、所有Human/NGINXコンテナ・ルート・専用network・一時ディレクトリの残留は0。

## 再現コマンド

リポジトリ直下。イメージは初版と同じdigest/IDを使い、Humanは再ビルドしていない。

```bash
export PLAYWRIGHT_MODULE=/tmp/vz52-browser/node_modules/playwright/index.mjs
export CHROMIUM_EXECUTABLE=/tmp/geniac-viewer-browsers/chromium-1255/chrome-linux64/chrome
uv lock --check --project ingress
uv run --project ingress --locked pytest -q ingress/tests
uv lock --check --project human
uv run --project human --locked pytest -q human/tests
uv run --project human --locked python ingress/scripts/validate_waiting.py \
  --output artifacts/issue64/review71/final/waiting.json
uv run --project human --locked python ingress/scripts/validate_local.py \
  --output artifacts/issue64/review71/final/ingress.json
uv run --project human --locked python human/scripts/validate_local.py \
  --output artifacts/issue64/review71/final/human.json
(cd battle && uv lock --check && uv run --locked pytest -q -rs && \
  uv run --locked python scripts/export_contracts.py --check)
(cd web/backend && uv lock --check && uv run --locked python -m unittest discover -s tests -q)
(cd web/frontend && npm test && npm run build)
web/frontend/node_modules/.bin/vite build --config human/ui/vite.config.mjs
web/frontend/node_modules/.bin/tsc --noEmit --target ES2022 --module ESNext \
  --moduleResolution bundler --lib ES2023,DOM human/ui/main.ts
```

2つのIngressハーネスは共通の検証labelを使うため同時実行しない。
最終検証では順番に実行し、各ハーネスの回収完了を確認してから次へ進めた。

## 残る制約・セキュリティ

- 600秒全体の待機や全Game I/O操作を60秒ずつ遅らせる合成ケースは未実測。600秒上限との整合は上記計算と両段の設定・実際の`nginx -T`で確認した。
- 既定route/session各600秒では600秒待機＋プレイを保証しない。呼出元は準備・開始・プレイを収める期限を明示する。正式統合は#65のままで、今回は実装していない。
- 認証済み無通信WSが接続枠を長く保持できる影響がある。無期限化せず1020秒のidle上限と、既存接続数/頻度/資源制限、Human認証・session期限・入力失効を維持する。
- unregister/Human終了/owner停止/独立8秒leaseはread timeoutと独立して転送を終了する。1020秒を待って回収しない。
- インターネット、本番TLS、macOS実機/他ブラウザ、大規模負荷は未検証。公開設定・課金リソースの変更なし。

## 元の問題を検出する負の対照

同じ実Human/Chromiumハーネスで、テスト内だけ両段WS readを15秒に戻した。
26秒待機を完了する前に`PreparationError`を検出し、元の両WSSがCLOSED、frame数0、Humanルート404を確認した。
開始準備と回収を含む所要時間は18.583秒（WS切断までの正確な計測値ではない）。
結果（`short-timeout.json`）の`PASS_EXPECTED_FAILURE`は「不正設定の失敗を検出した」という意味で、READY維持成功とは数えない。
全所有資源の残留0も照合した。

```bash
uv run --project human --locked python docs/validation/issue64/review71/reproduce_short_timeout.py \
  --output artifacts/issue64/review71/short-timeout.json
```
