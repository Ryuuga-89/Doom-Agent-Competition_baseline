# Issue #51 Web Human Client v1 品質監査

> Phase 5当時の検証記録。再実行コマンドは当時のコミットとローカルイメージが対象です。現行の起動と検証はWeb版を参照してください。 [Web Human Quickstart](../../web/README.md#quickstart)

対象は旧 Gateway の Phase 5。ベースは PR #56 マージ時点の main `9bcda8ee07933378137a44e67fac5399776cd6f5`。

検証対象の実装・試験コードは `e53a3f90876ba2285f33e6eb43b6c255a0dff31c`。

## 試験環境

- K12、Ubuntu 26.04.1 LTS、Linux 7.0.0-42-generic x86_64、AMD Ryzen 7 H 255（16論理CPU）、Docker 29.9.2、uv 0.12.0、Python 3.12.13、Node 22.23.4、Playwright 1.65.1、Chromium Headless Shell 159.0.8154.6。
- Gatewayとブラウザを同一ホストの `127.0.0.1` に配置。標準 `duel-human-vs-ai@1.0.0`、35 tic/s、判断間隔1 tic、Humanの解像度640×480、AIは160×120、JPEG quality 80。完走はseed 42、再試合はseed 43。
- 準備済みローカルイメージを使用。Server `vizdoom-battle:human-vnc` は `sha256:0931677564a280d34d9b597b7d92285856cb5be1fb5fcade69dd3b66999be2de`、AI `vizdoom-random-agent:human-vnc` は `sha256:a573d38d3ba05adc342717e9d56ab160d949dbc390efb3b526c89d705d16fdda`。SF fixture `vizdoom-sf-checkpoint:issue8` は `sha256:d0e4d069b6c2ea5633abf2a92b2405d280a8b95356867f7ca5665c2c4b951a62`。
- シナリオは既存の `battle/artifacts/scenario`。SHA-256 は `ssl2.cfg` が `f2ad91c6265dcdd3ca16670d895d314b464db429a59a6dd75a3aa08734a7828d`、`ssl2.wad` が `3a3165f3cc3e34ede782e2cb2e986802dba641a19ccf2bb8b65f60065f86a601`。
- 生の試合結果、計測JSON、ログ、イメージと素材のハッシュはK12の `artifacts/issue51/` に保存。監査スクリプトは `web/backend/tests/` と `web/frontend/tests/browser-smoke.mjs` に収録。鍵、Cookie、シナリオ、モデルはコミット対象外。

## 比較条件と性能基準

Phase 1の合成映像はK12で24.22 fps、待機枠の最大1枚。macOS Chromeは29.40 fps、描画間隔p95 97.00 ms、echo RTT p95 75.10 msだった。正式試合の基準には、実際のDoom映像と操作を使ったPR #56の結果を用いた。

| 条件 | 判定基準 |
| --- | --- |
| K12ループバック、標準試合 | 8,400 tic・8,400判断・8,400 Human Action、34.0〜35.1 tic/s、無効Action 0、Agent側の映像tic欠番 0。明示的に再接続した後は新しいgenerationとseq 1を使用。安定区間でControlの送信間隔が250 msの失効期限に接近しないことを確認。 |
| K12ブラウザ、通常表示 | 平均29 fps以上、描画間隔p95 ≤110.40 ms、echo RTT p95 ≤85.30 msを比較の目安とする。macOSと異なる画像、負荷、ブラウザ実行形態が含まれる。 |
| 映像待ち・描画停止 | Gatewayの待機枠の上限1枚と、Mediaの応答待ち要求1件を維持。Controlが再接続せず、応答はすべて転送済み、echo RTT p95 ≤85.30 ms、各RTTと送信間隔 <200 ms。古い操作を復元しない。 |
| macOS Chrome、SSH転送 | PR #56の操作性、標準試合の完走と回収を機能の実機基準とする。描画間隔p95 110.40 ms、echo RTT p95 85.30 msで比較する。再計測は別途実機で行う。 |

Game tic/sは試合本体の進行率。描画fpsはCanvasに渡した枚数毎秒。Mediaは最新フレームを表示するため、描画率と置換数を併記した。操作の無効化通知が届く場合は次のActionから中立化し、無通知で止まった場合は最後の受理入力から250 ms以内を失効境界とする。最後の有効入力から約5秒で試合を中断する。

## 保存失敗の修正

- 原因と影響。Gatewayは `web-result.json` が未作成の場合だけを扱っていた。保存先が読み取れない状態では、回収後に試合状態を読もうとするたびに `IsADirectoryError` が発生し、状態APIがHTTP 500を返した。
- 修正。読み取り不能なファイル、壊れたJSON、完了・回収状態を判定できないJSONを有効な試合結果として採用しない。既存の所有記録で回収を再確認し、障害が続く場合は既存の `cleanup_error` と新規試合のHTTP 503を返す。保存先を復旧してGatewayを再起動すると、所有記録を再確認し正式結果を再発行する。
- 回帰試験。実Docker試合中に専用ディレクトリの結果公開先をディレクトリにしてStopを要求し、APIの異常通知、新規試合拒否、所有コンテナ・ソケットの不在、修復後の再起動と公式結果を確認する。基準コードの例外は `artifacts/issue51/artifact-before/` に保存。

## 計測の定義

- ブラウザの送信間隔、echo RTT、受信・JPEGデコード・Canvas呼び出しはブラウザの `performance.now()` で測定。表示欄のp50/p95は直近600件。区間別の値は全試合にわたって7 ticごとに採った標本で算出。Canvas呼び出しの戻り時刻までを測定した。
- Gatewayのecho内 `process_ms` は受信後、入力検証からIPC書き込み完了までの時間を含む。AgentのAction時点で有効な最新スナップショットについて、Gatewayの受信、Agentでの受理、Action生成をK12の同じ単調時計で比較した。次のActionまでに上書きされたスナップショットもあるため、この遅延分布は全ブラウザイベントを1対1で追跡したものではない。
- Agentが受け取った公開ObservationからGatewayのRGB受信、待機、JPEG変換、WebSocket送信までを同じticで照合。ブラウザ側は要求からJPEG受信、デコード、描画を測定。K12とブラウザの絶対時刻の差は使用していない。ブラウザからGatewayへの片道、WebSocket送信からブラウザ受信への片道、物理入力からモニター表示までの遅延は未計測。
- JPEGのCPU時間はエンコードスレッドのCPU時計。プロセスのCPUは0.5秒ごとの `/proc/<pid>/stat` のユーザー＋システム時間の差を1コア比で表示。RAMは同じ時点で取った常駐メモリ（RSS）の最大。映像帯域はWebSocketペイロードで、8バイトのticヘッダーを含む。
- 正常終了時は最後のAgent計測からブラウザが終了を確認するまで、障害時は注入から状態APIで終端を確認するまでを測定した。ステータスポーリングと通知の時間を含む。

## 標準8,400 ticの実測

| 指標 | PR #56 macOS Chrome | K12計測なし `b306ce9a094e53e6` | K12区間計測あり `f13f375466a23077` |
| --- | ---: | ---: | ---: |
| 結果 | Human勝利、回収成功 | 引き分け、回収成功 | 引き分け、回収成功 |
| ゲーム進行 | 8,400 tic完走 | 8,400 tic、35.0000 tic/s | 8,400 tic、35.0000 tic/s |
| 描画枚数 / fps | 7,374 / 30.74 | 7,663 / 31.93 | 7,265 / 30.28 |
| Gateway置換 / Agent側tic欠番 / ブラウザ破棄 | 1,026 / 0 / 0 | 737 / 0 / 0 | 1,135 / 0 / 0 |
| 描画間隔 p50 / p95 (ms) | 28.70 / 110.40 | 31.70 / 74.50 | 31.60 / 54.00 |
| JPEG受信→Canvas p50 / p95 (ms) | 3.10 / 3.70 | 2.20 / 45.30 | 2.50 / 30.60 |
| Control送信間隔 p50 / p95 (ms) | 20.00 / 21.10 | 18.50 / 41.60 | 17.90 / 39.40 |
| echo RTT p50 / p95 (ms) | 5.40 / 85.30 | 0.60 / 16.40 | 0.60 / 15.40 |
| 平均映像帯域 (KiB/s) | 1,835.43 | 1,305.31 | 1,468.60 |
| Agentで失効を数えたAction | 報告値なし | 2 | 0 |
| 起動からブラウザの終端確認まで (s) | 報告値なし | 245.23 | 246.99 |

K12の両試合で8,400判断、8,400 Human Action、両slotの無効Action 0、Agentのフレーム破棄0、試合進行の遅延tic 0。どちらの試合もPointer Lock解除とControl切断を意図的に1回ずつ挿入した。区間計測ありの試合では連続seqの転送済みControl送信間隔がp95 49.5 ms、最大188.9 msで、Actionの失効は0だった。計測なし試合では2件の失効を観測したが、記録に個々の失効時刻がないため発生区間は特定できなかった。

区間計測ありの試合で観測したJPEGサイズはp50 49,590 B、p95 49,674 B、最大63,747 B（n=1,033）。JPEGスレッドの平均CPU時間1.108 ms × 30.28 fpsから、JPEG変換だけでは1コアの約3.4%と推定される。両試合で映像の平均サイズと表示枚数が異なったため、計測追加によるfps差をこの2試合から分離して定量化することはできない。性能最適化のコード変更は行っていない。

### 区間計測ありの試合

| Control区間（ms） | 標本数 | p50 | p95 |
| --- | ---: | ---: | ---: |
| ブラウザ送信→echo受信（全試合の転送済みecho） | 9,975 | 0.600 | 20.500 |
| Gateway受信→IPC書き込み | 9,975 | 0.114 | 0.154 |
| Gateway受信→Agent受理 | 1,199 | 0.242 | 0.317 |
| Agent受理→Action生成 | 1,199 | 12.722 | 40.004 |
| Gateway受信→Action生成 | 1,199 | 12.979 | 40.260 |

| 映像区間（ms） | 標本数 | p50 | p95 |
| --- | ---: | ---: | ---: |
| Agentの公開Observation→GatewayのRGB受信完了 | 1,200 | 7.823 | 10.683 |
| GatewayのRGB受信完了→エンコード開始 | 1,033 | 0.155 | 18.187 |
| GatewayでMedia要求を受信→エンコード開始 | 1,033 | 11.369 | 30.055 |
| JPEG変換の経過時間 / スレッドCPU時間 | 1,033 | 1.117 / 1.107 | 1.526 / 1.498 |
| JPEG変換完了→WebSocket送信開始 | 1,033 | 0.082 | 0.126 |
| GatewayのWebSocket送信処理 | 1,033 | 0.078 | 0.107 |
| ブラウザのMedia要求→JPEG受信 | 1,033 | 17.00 | 35.20 |
| JPEG受信→デコード開始 | 1,033 | 0.10 | 0.30 |
| デコード呼び出し→完了通知 | 1,033 | 2.50 | 53.10 |
| デコード完了→Canvas呼び出し完了 | 1,033 | 0.00 | 0.10 |

| K12プロセス | CPU平均（1コア比） | 最大RSS |
| --- | ---: | ---: |
| Web Gateway | 9.13% | 61.45 MiB |
| Gatewayホストワーカー | 0.04% | 33.28 MiB |
| Battleワーカー | 0.45% | 32.15 MiB |
| Web Human Agent | 3.95% | 37.41 MiB |

K12で映像の待ち時間が大きい区間は、Media要求から次のフレームの準備を待つ区間と、ブラウザのデコード完了通知までだった。GatewayのJPEG変換p95は1.526 ms、送信処理p95は0.107 ms。ControlはGateway内部の処理より、ブラウザの送受信とイベント処理を含むechoの幅が大きい。Agentまで届いた後は、次に適用できるActionまでの待ち時間が支配的だった。macOSの描画間隔p95 110.40 msとecho RTT p95 85.30 msの内訳は、PR #56の集計結果からは特定できない。K12とmacOSで各区間の百分位を引き算して片道遅延を推定していない。

区間計測ありの完走では、最後のAgentサンプルからブラウザの終端確認まで1.73秒。両完走と再試合で試合所有のコンテナ、Unixソケット、生存プロセスはすべて0だった。

## ブラウザと映像負荷

| 条件 | 結果 |
| --- | --- |
| Pointer Lock解除とControl切断・再接続 | **PASS**。解除とともに中立入力を送信。実WebSocketを押下中に閉じ、新しいgenerationとseq 1で再接続した。押し直すまでキー、射撃、旋回、武器を持ち越さなかった。 |
| フォーカス喪失、タブ非表示 | **PASS**。Chromium上でblurイベントと非表示状態を模擬し、押下中に中立化を確認。操作可能に戻した際は押下を復元しなかった。OSのウィンドウ切替と物理入力はPR #56の総合実機評価の範囲。 |
| Media切断 | **PASS**。Mediaソケットを閉じ、新規接続で昇順ticのJPEGを受信。Control generationは継続した。 |
| Media読み手を150 ms遅延 | **PASS**。次フレームの要求を150 ms遅らせた区間で描画14枚、転送済みecho 120件、echo RTT p95 14.70 ms、最大21.40 ms、最大Control送信間隔48.30 ms。 |
| 200 msの一時的な描画待ちを連続挿入 | **PASS**。JPEGデコードを200 ms保留した区間で描画11枚、転送済みecho 120件、echo RTT p95 14.90 ms、最大20.80 ms、最大Control送信間隔61.00 ms。 |
| 操作中にブラウザのJavaScriptを停止 | **PASS**。Chromiumのデバッガで停止を確認してから5.77秒で終端。Action 181件中172件が中立。試合は `gateway_input_timeout` で中断し、所有資源0件を確認した。 |

負荷試験はMediaを読む速度と描画側の待ちを模擬した。映像だけをネットワーク層で帯域制限する試験は **NOT TESTED**。試合 `77ff5b66e5e7d1d8` でHuman ActionとGatewayの受信RGBは各238件、Agent側の欠番・破棄は0件、Gateway置換は174件。Agentが記録した最初と最後のサンプルから、負荷区間を含む試合全体で35.0001 tic/sを確認した。待機用の `LatestFrame` は1枚、処理中は1枚。Mediaの受信側で要求1件を保ち、同じ応答待ち中の2件目は拒否した。ブラウザ停止は試合 `84c1e83e81795f08`。原記録は `artifacts/issue51/browser-audit-final/`。

## セキュリティ監査

| 項目 | 結果 |
| --- | --- |
| 未認証HTTP / WebSocket、旧Cookie、期限切れ | **PASS**。保護APIは401、Control / Media接続は拒否。再認証で旧Cookieが無効になり、Gateway再起動でも旧Cookieは401。セッション期限時は試合の停止経路を確認。 |
| 不正Origin・Host、二重接続 | **PASS**。不正OriginのAPIと両WebSocketを拒否。HTTPの不正Hostは403、WebSocketの単独の不正Hostも403。同時Controlと同時Mediaを拒否。 |
| 旧generation・旧seq、入力形式・サイズ・頻度 | **PASS**。再接続後に旧generationを拒否。同じgenerationでの重複seqと飛びseqを拒否。不正JSON、バイナリ制御、非有限値、重複キー、無効時の操作、1 KiB超、1秒あたり120件超を拒否した。 |
| 許可外のAgent、コマンド、イメージ、ホストパス | **PASS**。試合の開始JSONで各追加指定を個別に拒否。DockerイメージはGateway起動時に準備済みの許可リストから固定。 |
| Gatewayの待受、AF_UNIX | **PASS**。`ss` で試験Gatewayのループバック限定待受を確認。所有ディレクトリ0700、ソケット0600、所有UID、権限不一致を確認。両側で実ソケットの `SO_PEERCRED` を使い、UID不一致の分岐はテスト内で模擬した。別OSユーザーのプロセスを用いる試験は **NOT TESTED**。 |
| 認証情報の露出 | **PASS**。テスト鍵、旧・現CookieがGatewayログ、ワーカーログ、ホストの試合結果、API応答に出ていないことを障害試験で検査。オペレーター鍵ファイルは0600、ブラウザのセッションCookieはHttpOnly。 |

## Runtimeの異常終了と回収

Gatewayの状態APIで終端を確認した時点までの秒数。各試験で、所有ラベルのDockerコンテナ、試合専用IPC、記録されたPIDの生存がすべて0であることを確認した。別途起動した試験外のDockerコンテナとホストプロセスは、各試験の前後で動作を継続した。

| 注入した障害 | 結果と状態 | 終端まで (s) |
| --- | --- | ---: |
| Stop | **PASS**。 `operator_stop` | 1.031 |
| 操作無効化 | **PASS**。197 Action中175件が中立、`gateway_input_timeout` | 5.528 |
| Control無通信 | **PASS**。197 Action中168件が中立、`gateway_input_timeout` | 5.446 |
| Control切断 | **PASS**。197 Action中175件が中立、`gateway_input_timeout` | 5.534 |
| Control再接続 | **PASS**。旧状態を消去し、新規入力で復帰。6秒間の復帰確認後にStop | 6.620 |
| Gateway SIGTERM | **PASS**。 `gateway_shutdown` | 0.684 |
| Gateway SIGKILL | **PASS**。再起動前に自動回収。再認証後に結果を取得 | 1.039 |
| Gateway＋ホストワーカーのSIGKILL | **PASS**。再起動直前に結果未発行であることを確認。起動時に記録から回収 | 0.534 |
| Gatewayホストワーカー SIGKILL | **PASS**。 `worker_crash` | 0.412 |
| Battleワーカー SIGKILL | **PASS**。 `worker_crash` | 0.309 |
| Web Human Agent SIGKILL | **PASS**。 `agent_error` | 0.616 |
| Web Human Agent SIGSTOP | **PASS**。 `agent_timeout` と強制終了 | 14.689 |
| Serverコンテナ停止 | **PASS**。 `server_crash` | 0.497 |
| AIコンテナ停止 | **PASS**。 `agent_error` | 0.687 |
| Gateway結果の保存失敗 | **PASS**。 `cleanup_error`、HTTP 503で追加起動拒否、資源0件。保存先修復後は再起動から0.428秒で公式結果を取得 | 0.514 |

原記録は `artifacts/issue51/gateway-verified/`、`restart-proof/`、`agent_hang/`、`server_kill/`、`ai_kill/`、`artifact_error/`。障害注入前の比較試験 `artifact-before` では状態APIのHTTP 500を再現した。

## 回帰試験結果

| 試験 | 結果 |
| --- | --- |
| Frontend | **PASS 11、FAIL 0、SKIP 0**。TypeScript / Viteの本番ビルドも成功。 |
| Web Backend | **PASS 12、FAIL 0、SKIP 0**。HTTP、WebSocket、私用IPCを実通信で試験。 |
| Chromium E2E・Web Human vs AI（実Docker） | **PASS**。短いスモーク、標準8,400 ticの2回、映像・操作の障害試験、各試合のStopと再試合。 |
| Gateway障害と回収（実Docker） | **PASS**。Runtime表の15条件と再起動回収の再試行。 |
| Battle通常テスト | **PASS 353、FAIL 0、SKIP 18**。実Engine用の素材環境変数がない通常ランでは専用テスト18件をスキップ。 |
| Battle公開契約 | **PASS**。Schemaと公開サンプルを再生成せずに照合。 |
| 実Engine専用、`--network none` | **PASS**。`tests` は359件（実同期の6件を含む）、`match-tests` は実Match Controllerの12件。各実行でSKIP 0。通常ランの18件とは別に結果を記録。 |
| Web Human起動・実行期限 | **PASS 2**。接続が遅いAIで起動期限、82枚まで進行した試合で実行期限を確認。実行期限はRuntimeの時計だけを301秒進める障害注入。全資源回収。 |
| 既存pygame Human＋Xvfb＋実Docker | **PASS 2**。実X11イベントでEsc停止（77 tic）とフォーカス喪失（255 tic）。両試合で回収。 |
| TrainingとSF Adapter | **PASS 38、FAIL 0、SKIP 0**。準備済みlocked環境の既存テスト。 |
| SFチェックポイントのCPU推論（実Docker） | **PASS**。ローカルの既存fixtureイメージ対Randomで8,400 tic、無効Action 0、回収成功。準備済みfixtureで推論経路を検証した。 |
| AI vs AI・Docker隔離と制約違反拒否 | **PASS 11条件**。Random vs Randomで8,400 tic・無効Action 0。Agentの名前空間とUDS隔離、不正な制約での起動拒否、異常時の回収を確認。 |
| Orchestratorの親プロセス強制終了と回復 | **PASS**。実Dockerの `parent_restart` で旧ジョブ回収と新規試合の完了を確認。 |

監査ハーネスの初期試行では、blurを送る直前の正常な入力まで集計したため失敗した。入力の集計開始点をブラウザ内で同期させて再実行した。ChromiumのライフサイクルAPIを使った初回の停止試行ではJavaScriptが実際には止まらず、デバッガの停止イベントを確認する試験に切り替えた。区間計測の初回はUvicorn終了後のSIGTERM再通知で計測ファイルを保存できないことが判明し、試験専用ラッパーを修正して標準試合を再実行した。これらの試行と、製品で再現した保存障害の修正前ログは別ディレクトリに保持した。

## 残存する制約と受け入れ判定

- **NOT TESTED**。今回のコードでのmacOS物理操作の再試行、Windows・Firefox・Safariの実機、実ネットワークのMedia単独帯域制限、別UIDのOSプロセスを使う私用IPC接続、物理入力→モニター表示の厳密な遅延。macOSでの操作性の根拠はPR #56のユーザー実機検証。
- 本番の長時間運転に関するメモリ増加率や、全状態ディレクトリが書き込めなくなる障害は未評価。標準試合2回と短い障害・再試合の範囲で所有資源の回収を確認した。K12のWebSocket実装にはUvicornの非推奨警告が出るため、依存を更新する際は受信サイズとキュー上限の確認が必要。
- **受け入れ判定 PASS（検証範囲内）**。K12の正常・異常系、入力失効、キュー上限、認証、所有資源の回収と既存経路の回帰基準を満たした。

## 再実行コマンド

次の変数をリポジトリ直下で設定し、各コードブロックを示された作業ディレクトリで実行する。出力先には未使用の絶対パスを指定する。Chromiumの準備は [Webの自動検証手順](../../web/README.md#自動検証) を参照。

```bash
AUDIT="$(pwd)/artifacts/issue51-replay"
ASSETS="$(pwd)/battle/artifacts/scenario"
SERVER=vizdoom-battle:human-vnc
AI=vizdoom-random-agent:human-vnc
mkdir -p "$AUDIT"
```

`web/frontend`

```bash
npm ci --offline && npm test && npm run build
```

`web/backend`

```bash
uv lock --check
uv run --locked python -m unittest discover -s tests -v
PYTHONPATH=. uv run --locked python tests/validate_browser.py --assets "$ASSETS" \
  --server-image "$SERVER" --ai-image "$AI" --output "$AUDIT/browser-smoke" --mode smoke
PYTHONPATH=. uv run --locked python tests/validate_browser.py --assets "$ASSETS" \
  --server-image "$SERVER" --ai-image "$AI" --output "$AUDIT/browser-full" --mode full
PYTHONPATH=. uv run --locked python tests/validate_browser.py --assets "$ASSETS" \
  --server-image "$SERVER" --ai-image "$AI" --output "$AUDIT/browser-profiled" --mode full --timing
PYTHONPATH=. uv run --locked python tests/validate_browser.py --assets "$ASSETS" \
  --server-image "$SERVER" --ai-image "$AI" --output "$AUDIT/browser-audit" --mode audit --timing
uv run --locked python tests/summarize_browser_audit.py "$AUDIT/browser-profiled"
modes=()
for mode in stop inactive silence disconnect agent_kill agent_hang worker_kill battle_worker_kill \
  gateway_shutdown gateway_kill restart_recovery reconnect server_kill ai_kill artifact_error; do
  modes+=(--mode "$mode")
done
PYTHONPATH=. uv run --locked python tests/validate_gateway.py --assets "$ASSETS" \
  --server-image "$SERVER" --ai-image "$AI" --output "$AUDIT/gateway" "${modes[@]}"
```

`battle`

```bash
uv lock --check
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
bash scripts/run_sync_container.sh "$ASSETS" "$AUDIT/engine-sync" tests
bash scripts/run_sync_container.sh "$ASSETS" "$AUDIT/engine-match" match-tests
uv run --locked python scripts/validate_web_human.py --assets "$ASSETS" \
  --server-image "$SERVER" --ai-image "$AI" --output "$AUDIT/web-deadlines" --modes startup_timeout wall_timeout
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' \
  env SDL_VIDEODRIVER=x11 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  uv run --locked python scripts/validate_human.py --assets "$ASSETS" --server-image "$SERVER" \
  --ai-image "$AI" --random-image "$AI" --output "$AUDIT/pygame" --modes escape focus_timeout
uv run --locked python scripts/validate_sf_agent.py --assets "$ASSETS" --server-image "$SERVER" \
  --sf-image vizdoom-sf-checkpoint:issue8 --custom-image "$AI" --output "$AUDIT/sf.json"
uv run --locked python scripts/validate_sandbox.py --assets "$ASSETS" --image "$SERVER" \
  --agent-image "$AI" --output "$AUDIT/sandbox.json"
uv run --locked python scripts/validate_orchestrator.py --assets "$ASSETS" --server-image "$SERVER" \
  --agent-image "$AI" --output "$AUDIT/orchestrator" --modes parent_restart
```

`training`（準備済みのlocked環境）

```bash
uv lock --check && uv run --locked --no-sync pytest -q
```
