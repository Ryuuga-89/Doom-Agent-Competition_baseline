# Issue #35 — SF checkpointの起動準備期限と通信期限の分離

対象: `Issue #35`。
基準main: `9d95823`（GitHub Actions撤廃後）。K12ローカルCPU/Dockerのみ、標準ssl2/MAP01、Fast、K=1、8,400 tic。
GitHub Actions、GPU、有料クラウド、学習#13、Human実利用#33、外部公開は使用・実装していない。

## 結論と原因

**PASS（下記の測定限界あり）**。起動準備の有限期限をSandboxPolicyへ分離し、接続後の10秒期限を維持した。
コールド相当・ウォーム・並列SF対戦と、無接続・無応答・クラッシュ・wall deadlineを実Dockerで検証した。
計測なしの既存SF checkpointイメージによる公開evaluate経路でも、SF対Randomの並列2試合と
Custom Agent対Randomの並列2試合が全件8,400 ticで正常完走した。

修正前のServerはslot 0、slot 1の順に`accept()`し、各呼出しから10秒を数えた。
この待ち時間はServerのready表示後、ホストがAgentコンテナを順次startする時間も消費する。
受け付けたConnectionにも同じ10秒を適用していた。
SFはsf_adapterのimport、Torch/SF関連import、CheckpointPolicyのモデル構築・重み読込を終えてからUDSへ接続する。
全接続の受付が終わるまでINITを送らず、Controllerが両INITを並行処理した後にEngine起動、RESET、観測/行動交換へ進む。
したがって**通信可能になる前の準備が、試合中の通信と同じ10秒で切断される**構造だった。
先に接続したRandomも、相手の準備待ちの影響を受ける。

#32の2件はEngine進行0tic、OOMなしでモデル構築中にServerの期限に達した証拠を保持している。
一方、今回の自然な起動は修正前も全件成功し、Python開始からconnect完了は約3.6〜5.8秒だった。
**今回の実測で自然な10秒超過は再現していない。#32でTorch importとモデル構築のどちらが何秒を占めたかは復元できない。**
今回の主要所要時間はUDS接続処理ではなく接続前のimportで、単純なUDS通信の遅さを原因とする証拠はない。
準備を12秒遅延させた対照では旧Serverが10.010秒のaccept待ちで失敗し、
修正後は45秒遅延＋実SF初期化（Python開始からconnectまで50.108秒）でも正常完走した。
これは期限不整合を検証する意図的な遅延であり、実モデル準備が45秒かかったという意味ではない。

## 最小修正と設計判断

- `SandboxPolicy.startup_seconds`を追加。既定60秒、正の有限値、上限300秒。
- Serverは両UDSをlistenした後、ready表示直前に両slot共通の絶対期限を開始する。
  各acceptには残り時間だけを渡す。slotごとに期限を再開始せず、最大120秒にはならない。
  Serverへ渡す期限は`min(startup_seconds, wall_seconds)`。ホストのwall deadlineも従来どおり継続する。
- `AgentListener.accept(timeout=...)`の上書きは接続待ちにだけ適用する。
  返すConnectionは従来の10秒を維持し、INIT/RESET/Action等の各frame全体に適用する。
- 先に接続したクライアントが相手の準備とEngine起動を待てるよう、Runtimeの既存`--timeout`へ
  `startup_seconds + 40`（既定100秒）を渡す。Human Clientにも同じ待ちを渡す。
  このクライアント側受信待ちと、Serverが課すAction応答10秒は別の責務である。
- SFは準備してから接続する既存順序を維持する。先に接続してからINIT中に準備すると、停滞する場所を移すだけで
  INITの通信期限にも準備猶予が必要になる。新しいREADYメッセージ、モデル用子プロセス、Battle→Training依存を追加しない。

単なる全通信期限の引き上げではなく、準備・接続と通信の期限を独立させた。
60秒は今回の自然起動を大きく上回り、50秒超の対照でも動作する有限の既定値だが、全モデル/CPUでの起動を保証しない。
準備予算を超えるAgentは失敗させ、必要な場合は運用者がSandboxPolicyを指定する。
CPU/RAM/PID、Docker隔離、試合全体のwall deadline、Game Profile、公開Game I/O、UDS v1、Training依存は変更しない。
Serverイメージの更新が必要。古いServerは新引数を処理せず、準備期限は変わらない。

## 起動段階の実測

秒。C=対象イメージのファイルキャッシュ退避を要求した新規コンテナ、W=直後/既存キャッシュでの新規コンテナ。
各行でPythonプロセス・モデルは新規生成する。SFイメージ・モデルは同じ既存`vizdoom-sf-checkpoint:issue8`。

| 条件（case） | 起動→Python印 | adapter import | policy import計 | Torch部分 | SF関連部分 | Policy構築計 | 重み読込部分 | Python→connect |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 修正前C (`before-cold-final`) | .102 | .452 | 3.363 | 2.570 | .613 | .523 | .042 | 4.371 |
| 修正前W (`before-warm`) | .130 | .641 | 4.539 | 3.654 | .593 | .550 | .044 | 5.779 |
| 修正前並列slot0 | .170 | .387 | 2.884 | 2.441 | .272 | .328 | .008 | 3.643 |
| 修正前並列slot1 | .135 | .327 | 2.983 | 2.524 | .284 | .304 | .009 | 3.659 |
| 修正後C (`after-cold-final`) | .114 | .441 | 3.283 | 2.747 | .351 | .463 | .023 | 4.220 |
| 修正後W (`after-warm-final-final`) | .122 | .298 | 2.743 | 2.333 | .251 | .271 | .008 | 3.349 |
| 修正後並列slot0 | .118 | .307 | 2.854 | 2.415 | .271 | .298 | .008 | 3.493 |
| 修正後並列slot1 | .126 | .305 | 2.803 | 2.381 | .257 | .272 | .008 | 3.421 |

policy import計はgym等も含む。Torchはその部分時間、SF関連部分は最初のsample_factory importからsf_policy import完了までで、
SFとその依存を含む。Policy構築計はモデル生成・CPU配置・重み読込・初回resetの合計で、重み読込はその部分時間。
列をすべて足し合わせない。import/modelは変更しておらず、前後差を修正による高速化とは解釈しない。

| 条件 | UDS connect自体 | connect→INIT返信完了 | connect→RESET返信完了 | connect→最初のAction返信完了 |
|---|---:|---:|---:|---:|
| 修正前C | .000031 | .014 | 1.224 | 1.294 |
| 修正前W | .000072 | .014 | 2.440 | 2.504 |
| 修正前並列slot0 / slot1 | .000036 / .000037 | .014 / .012 | 1.285 / 1.287 | 1.291 / 1.293 |
| 修正後C | .000033 | .014 | 1.237 | 1.302 |
| 修正後W | .000035 | .013 | 1.230 | 1.237 |
| 修正後並列slot0 / slot1 | .000031 / .000034 | .014 / .012 | 1.255 / 1.251 | 1.262 / 1.258 |

これらはconnectからの累積時間。RESETまでにはEngine初期化も含む。
最初のObservation受信完了とAction送信完了は`cases/*.json`の別イベントで保存している。
起動→Python印はDockerの`State.StartedAt`からPython内最初の計測印までで、インタプリタ起動と計測器自身の標準importを含む。
秒数は同じホストのmonotonic時計を主に使用し、Docker時刻との比較だけUTC時刻を使う。

C条件では専用の短命コンテナがSF image内site-packagesとmodelの19,195ファイル（1,357,879,578 bytes）に
`POSIX_FADV_DONTNEED`を要求し、全件がエラーなしだった。ホスト全体のcache削除は行わない。
これはOSへの助言であり完全退避の保証ではない。ホスト再起動後の完全なストレージコールド起動は未検証。
`sys.setprofile`計測の負荷を含む。初期試行は試合全体に計測が残り、以降は最初のAction後に停止する。
性能の厳密な前後比較は行わず、計測なしの正式対戦も別途4件実行した。

## 正常・異常系と回収

最終13条件キャンペーンは309.84秒、全13 gate PASS。

| 条件 | 判定 | 実測結果（回収を含むRuntime秒） |
|---|---|---|
| 修正後SF C / W | PASS | 各8,400 tic、26.767 / 27.386秒 |
| 修正後SF 2試合並列、SF slot0/1 | PASS | 各8,400 tic、30.069 / 30.109秒 |
| SF準備45秒遅延、相手が先に接続 | PASS | 8,400 tic、75.860秒、connectまで50.108秒 |
| 修正前SF準備12秒遅延 | PASS（期待した故障） | startup_timeout、14.300秒、accept待ち10.010秒 |
| 永久に接続しないAgent、既定60秒 | PASS | startup_timeout、67.173秒、共有accept区間60.035秒 |
| 接続後INIT無応答 | PASS | agent_timeout、18.283秒 |
| 接続・INIT/RESET後Action無応答 | PASS | agent_timeout、20.615秒 |
| Agentクラッシュ、sleep子プロセスあり | PASS | agent_crash、8.294秒、子もコンテナごと回収 |
| 最初のAction中Server強制終了 | PASS | server_crash、10.283秒、Agentも回収 |
| wall_seconds=15、startup_seconds=60 | PASS | wall_timeout、16.661秒、wall期限が先に作動 |

通信スレッド内の追加2試行でもINIT無応答は**10.011秒**、Action無応答は**10.010秒**で失敗した。
準備60秒を接続後の応答に流用していないことを、実通信でも確認した。
Runtime秒にはDocker作成/起動・停止・ログ取得・回収を含むため、期限そのものとは一致しない。
無接続などEngine開始前のraw結果にはgame_ticsキーが存在せず、0を補って保存していない。
#32の正式MatchResultのgame_tics=0とは保存形式が異なる。

計測なしの`evaluate → run_batch → Docker/UDS`は4/4 PASS、全件time_limit、8,400 tic、不正Action 0。
SFはslotを入れ替えた並列2件、Custom/Randomもslotを入れ替えた並列2件。
公開MatchResultのJSON Schema、Engine/Worker回収、Orchestrator Worker終了を確認した。
所有コンテナ、resources（UDSを含む）、新規Host ViZDoom IPCの残存は全条件で0。
最終ライブ監査では他作業の無関係コンテナ1個を検出し、所有ラベルで区別した。停止・削除していない。
22件の計測試行について66コンテナの実設定を照合し、network none、private IPC、read-only rootfs、
CPU、RAM/swap、PID、専用UDSだけのAgent mount、cap-drop、no-new-privilegesを維持している。
ServerはCPU2/RAM1GiB/PID128、各AgentはCPU1/RAM512MiB/PID32、最大2試合でCPU8/RAM4GiB。
PID・shared memory・tmpfs・socket所有権等の適用は既存Runtimeのinspect検査も通過している。
全資源を使い切らず、キャンペーンはRAM残6GiB、空きディスク10GiB、全体1,500秒を起動前に検査した。
Host負荷を揃えた比較ではなく、他ジョブは停止していない。

## 全試行の保全・ローカルテスト

計測試行22件＋計測なし正式対戦4件を保持する。
正常完走15件、意図的故障9件、開発中の起動失敗2件を区別し、後者を成功として数えない。
開発中にはServer引数の数値変換誤り（`after-warm`）、計測ラッパーによる`-m`引数の消費漏れ（`after-cold`）を検出して修正した。
どちらもserver_crashで回収済み。初回の起動記録を消さず、別名の修正後試行を保存した。
引数変換の初回単体テストも2 failed / 42 passed、その後44 passedへ修正した。
最初の`before-first`はRuntimeのログ末尾制限により初期イベントが欠落している。
以降はvalidation側で回収直前の全ログを保存し、製品のログ上限は変更していない。

| 検証 | 結果 |
|---|---|
| 起動期限・transport・sandboxの対象単体テスト | 44 passed |
| Battle全テスト（Game Profile/UDS/Docker/Human等を含む） | 322 passed / 18 skipped |
| Training全テスト（SF Adapter、wire、実checkpoint推論比較を含む） | 38 passed / 0 skipped |
| Battle/Training `uv lock --check` | PASS |
| 公開MatchResult Schema・4件完走・回収 | PASS |
| 13条件キャンペーン＋通信スレッド追加2試行 | PASS |
| 全22計測ケース・66設定・manifest・#32保全の独立照合 | `verification.json`参照 |
| `git diff --check`、検証Python/シェル構文 | PASS |

Battleの18 skipは専用loopback環境のEngine統合テストで、今回再実行していない。
実DockerのEngine対戦は上記の別試験として実施しており、skipをpassへ読み替えない。
Humanの既存単体テストは実行したが、実Human/GUIは対象外で未検証。
未学習checkpoint fixtureによるCPU推論の成立を検証したもので、学習済みAgentの能力評価ではない。
数時間運用、他CPU/OS、ホスト完全コールド、全障害モード、daemon/OS再起動は未検証。

## 証拠と再実行

- `measurements.json` / `cases/*.json`: 全計測試行のraw結果、UTC/monotonicイベント、Docker開始時刻、回収監査。
- `campaign-final.json`: 13条件の期待結果とpass/fail。`final-audit-final.json`: その最終資源監査。
- `public-results.json` / `public-*-events.jsonl` / `public-audit.json`: 計測なし公開評価と並列入場/回収。
- `environment-final.json` / `public-environment.json`: 実行ソース/素材/image/modelのhashとSF依存の版。
  image IDは各case raw.runtime.resolved_imagesも参照。計測器修正や再build後のタグは同名でも異なり得る。
- `source-final.json`: 追加の通信スレッド計測・独立照合を含む最終ソースのhash。
- `final-live-audit.json`: 追加試験後も含めた所有資源の最終監査。他作業のコンテナは件数のみ記録する。
- `*-tests.txt` / `*-lock.txt`: 今回のローカル結果。`*-cache.json`: 限定的cache退避要求。
- `issue32-preservation.json`: Issue #35検証採取時点における#32成果物全ファイルのsize/hashを記録した当時のスナップショット（検証時の`main`との差分0を照合）。後続の公開向け文書整備後の`HEAD`のハッシュを示すものではない。
- `manifest.json` / `verification.json`: Issue #35検証採取時点の成果物（開発リポジトリ保管分を含む）のsize/hashと当時の独立検証スナップショット。
  manifest自身と検証後に生成するverification.jsonはhash対象から除外している。後続の文書整備後の`HEAD`のハッシュを示すものではない。
- [commands.sh](commands.sh) に当時のコマンドを記録した。実行にはGit作業ツリーと保全したIssue 32の検証データ、当時の素材・イメージを使う。rawログ・stateは`battle/artifacts/issue35*`に保持した。

#32の失敗診断（`../issue32/failure-diagnostics.json`）、[正式結果](../issue32/results.json)、
[当時の未解決事項](../issue32/sf-startup-followup.md)は変更・削除しない。
本タスク由来の稼働中有料資源はない。
