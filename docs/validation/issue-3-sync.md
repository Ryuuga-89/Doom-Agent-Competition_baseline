# Issue #3 — ViZDoom 2 Engine同期の技術検証

2026-11-11、main `d221724`を起点としてK12で実測した。
対象はViZDoom 1.3.2 / Sample Factory 2.1.1同梱の`ssl2.cfg`・`ssl2.wad`。
**2 Engineの並行進行、同解像度・異解像度での有限試合、初期観測のseed再現を確認した。**
製品用Battle Server、公開観測/Action契約、Docker Orchestratorは実装していない。

## 再実行

リポジトリrootから:

```bash
cd battle
uv sync --locked
uv run --locked python scripts/fetch_ssl2.py artifacts/scenario
bash scripts/run_sync_container.sh artifacts/scenario artifacts/tests tests
bash scripts/run_sync_container.sh artifacts/scenario artifacts/measurements measure
bash scripts/run_sync_container.sh artifacts/scenario artifacts/container64
POC_SHM_SIZE=16m bash scripts/run_sync_container.sh artifacts/scenario artifacts/container16
# 不足条件の故障試験。終了コード1が想定結果。
POC_SHM_SIZE=1m bash scripts/run_sync_container.sh artifacts/scenario artifacts/container1
```

Dockerが必要。ホスト側でuv管理Python 3.12を使用する。
シナリオ取得時に固定wheelと素材自身のSHA-256を検証する。
SFをBattleへインストール・importしない。WAD・cfgのコピーをGitへ追加しない。
取得物を含む`artifacts/`はignore対象で、検証用途にローカル展開する。
外部素材の再配布条件をこの検証で確定したわけではない。

| 素材 | SHA-256 |
|---|---|
| Sample Factory 2.1.1 wheel | `4acaef95c3790f4328bf839e07631737879f3c6409d22ee6e5d67635db8482a7` |
| ssl2.cfg（1578 bytes） | `f2ad91c6265dcdd3ca16670d895d314b464db429a59a6dd75a3aa08734a7828d` |
| ssl2.wad（330798 bytes） | `3a3165f3cc3e34ede782e2cb2e986802dba641a19ccf2bb8b65f60065f86a601` |

## 実行方法と環境

- Linux x86_64 / K12 kernel 7.0.0-42-generic、CPU、CPython 3.12.13、uv 0.12.0。
- 主結果はUbuntu 24.04コンテナ（glibc 2.39）内。`--network none --ipc private`、非root、rootfs read-only、`/tmp`は128 MiB tmpfs、メモリ上限1 GiB、CPU上限2、PIDs上限64。
- コンテナ起動はホストのDocker Engine 29.9.2。Docker-in-Docker、ポート公開、Dockerソケットのマウントは行わない。
- コンテナは`--init`を付け、突然死したworkerから残った子プロセスの終了回収も行う。
- Python環境・シナリオをread-onlyマウントし、結果ディレクトリだけ書き込み可能にする。これは検証用の実行方法であり、配布用Battleイメージではない。
- `multiprocessing`のspawn方式でworkerを2つ起動し、各workerが`DoomGame`を1つ所有する。
- Hostは`-host 2 -port <port> -deathmatch`、Joinは`-join 127.0.0.1:<port>`。SFのサーバー設定を参考に、自動respawn、autoaim無効、spawn保護、遠方spawn、crouch/jump/freelook/exit禁止、respawn遅延2秒を指定する。
- 同期`PLAYER`モード、35 tics/ゲーム内秒、CRCGCB画像。壁時計のRealtime pacingは実装しない。
- Engineの分単位timelimitは0とし、両方の`set_episode_timeout(2100)`で有限試合を定義する。SFの既定4分試合と同じ条件ではない。
- 親は両workerへstepを送ってから両者の応答を待つ。workerは`set_action()`後に`advance_action(1)`する。親は各応答のtic一致・増分1・同時終了を検証する。
- RandomAgentはplayer別のPython乱数（Host seed、Host seed+1）を使用。各ボタンを確率0.3で押し、旋回量は-15〜15から選ぶ。cfgのボタン集合を使用し、画像や記録した内部値を意思決定に使わない。SFのAction Adapter互換性は対象外。
- 位置・体力等は検証者用の内部状態記録。製品のAgent公開観測へ追加したわけではない。

ViZDoom 1.3.2の[UDP実装](https://github.com/Farama-Foundation/ViZDoom/blob/1.3.2/src/vizdoom/src/i_net.cpp)は受信を`INADDR_ANY`にbindする。
Join先を127.0.0.1にするだけではHostの待受先は限定されないため、PoCは`/sys/class/net`に`lo`しか存在しない名前空間でのみ起動を許す。
初期調査のホスト実行から切り替え、最終15条件とCIを隔離コンテナ内で実行した。
外部ネットワークがない状態でHost/Joinとも接続・完走できたので、この条件でlocalhost通信は成立している。

## 実測結果

機械可読の抜粋ログは`issue-3-results.json`に保存した。
各実行の全ticのtrace、初期・最終状態、所要時間、環境、ハッシュ、cleanupは再実行先のJSONへ保存される。
CIでも全traceをActions artifactとして7日間保持する。WADやモデル重みはartifactへ含めない。

| 条件 | 試合数 | 結果 | 所要時間（壁時計） |
|---|---:|---|---:|
| 160×120 / 160×120、seed 42を3回、43を2回、44を2回、Host/Join seed変更を各1回 | 9 | 全て2100 step、両者tic 1→2101、tic不一致0 | 1.756〜2.882秒 |
| 160×120 / 640×480、seed 42を2回、43を1回 | 3 | 全て2100 step、両者tic 1→2101、tic不一致0 | 5.858〜7.326秒 |
| Join workerがstep時に停止 | 1 | timeoutを記録、worker・Engine・新規IPC残存0 | 6.305秒 |
| Join workerがstep時に`os._exit(23)` | 1 | エラーを記録、残った所有IPC 3個を回収、残存0 | 6.019秒 |
| Joinが初期化前に停止 | 1 | timeoutを記録、Host待機を打ち切り、所有IPC 2個を回収、残存0 | 7.014秒 |

全通常試合で両者のFRAGCOUNT / DEATHCOUNTを取得したが、最終値は全て0だった。
したがって**得点・死亡数を読めることまでの確認であり、非ゼロ時の集計・死亡・respawnの正しさは未検証**。
攻撃が当たることや勝敗判定まで確認するには、接近・攻撃を制御した別試験が必要。

### seedの挙動

- 同じHost/Join seed 42の3回は、役割別の初期tic・位置・角度・体力・武器等12変数、画像shape・SHA-256が一致。
- seed 43・44もそれぞれ2回の初期スナップショットが一致。seed 42・43・44間では初期spawn/状態が異なる。
- Host=42を固定してJoinのみ999へ変更した場合、初期スナップショットは42/42と一致。
- Join=42を固定してHostのみ999へ変更した場合、初期スナップショットは42/42と異なった。
- 160×120と640×480を混在させても、同じseedの初期12変数は両側とも低解像度同士の試合と一致。画像shape・ハッシュは解像度に応じて異なる。
- seed 43・44のtic 1ではHostが`dead=true` / `HEALTH=-999900`となった。seed 44は両者の記録位置も重複した。初期spawn付近での死亡の原因は切り分けていない。最初から両者が生存する保証は置かない。

この結果は「このマップ・版・起動引数・役割で、観測した初期状態が再現した」という実証であり、未観測の全内部状態や全seedの保証ではない。
Hostのseedが今回の初期状態を決めるという解釈に整合するが、一般化はしない。
**同seedでも試合全体のtraceは一致しなかった。** 原因は未特定で、入力の適用ticやネットワーク処理の切り分けが必要。
完全な行動系列の再現は本Issueの要件外。将来の再現性検証では要求Actionと適用ticを対応づけて追加記録する。
両者生存状態が必要なら、初期状態を検査し、不適切なspawnを拒否するか、同期したNo-opの準備期間を設けて、その条件を公開仕様へ記録する方法が候補となる。

### 共有メモリ

| 条件 | /dev/shm容量 | 結果 |
|---|---:|---|
| 異解像度、2100 tics | 64 MiB | 完走、cleanup成功 |
| 異解像度、2100 tics | 16 MiB | 完走、cleanup成功 |
| 異解像度、2100 tics | 1 MiB | 容量を使い切り、workerがSIGBUS（exitcode -7）で停止。約23.1秒でtimeout・全所有IPC回収 |

共有メモリの論理ファイルサイズ合計は低解像度同士21,382,240 bytes、異解像度22,246,240 bytesだった。
tmpfsでは論理サイズと実際にページを使った量は異なる。64 MiBでの行列測定では、
各step後の使用量差分の最大値は低解像度196,608 bytes、異解像度1,056,768 bytesだった。
これは連続監視の厳密なpeakや全プロセスのメモリ使用量ではない。
16 MiBで完走しても全設定で十分とはいえず、1 MiBの失敗から厳密な最小容量も導けない。
このPoCの再実行には、成功を確認したDocker既定の64 MiBを使用する。高解像度追加・補助buffer追加・多試合同居時は再測定が必要。

### 異常終了と後始末

初期化・各stepに共通の応答期限を設け、故障注入時は3秒、通常は20秒。
cleanupではcloseを要求して合計2秒待ち、SIGTERMでさらに合計2秒、最後に専用プロセスグループへSIGKILLを送る。
workerとそのEngineだけを停止し、`/proc`のグループ・Engine起動引数から得た識別子に属するIPCだけを削除する。
初期化中のハングでPythonの終了ハンドラが動かないケースも検証した。
コンテナ外側にも180秒の上限と、終了時に当該コンテナだけを削除するtrapを設ける。
正常終了、停止、突然死、初期化停止の各試験でworker・Engine・新規IPC残存0を確認した。

初回PoCでは共通cwdでの`_vizdoom/`作成競合により片側がSIGSEGVとなった。
Engineごとに一時cwdを分けて解消した。初期試験で残った自分のIPC・設定ファイルは、対応Engineの非稼働を確認して回収済み。
最終実装では他試合のIPCを全削除しない。CPUメモリ上限超過・Docker daemon障害・親PythonのSIGKILL時のホスト側回収は未検証。

## テストと残る制約

- 通常のBattleテストは5 passed / 6 skipped（素材指定なしで実Engine試験はskip）。
- 素材指定・隔離コンテナ内で同期、異解像度、seed反復、停止、突然死、初期化停止を検証。CIでは独立ジョブで実施する。
- 隔離コンテナ内の全テストは11 passed（外部ネットワークを拒否するテストも含む）。
- 依存追加・バージョン更新なし。Trainingファイルの変更なし。Battle側の学習依存禁止テストも成功。
- 非ゼロfrag/death、死亡後のrespawnの精度、長時間安定性、Realtime性能、複数試合競合、他OS、他ViZDoom版、SF Adapter完全互換性は未検証。
- 一時UDPポートを選んでからEngineがbindするまでに競合する可能性はある。現在は失敗を期限付きで報告し、再試行する。製品用のポート割当は実装していない。
- 製品用のGame Profile / UDS / Docker隔離・制御は後続Issueの範囲。本PRでは着手しない。

参照：ViZDoom 1.3.2 [公式複数インスタンス例](https://github.com/Farama-Foundation/ViZDoom/blob/1.3.2/examples/python/multiple_instances.py)、
[IPC・起動・close実装](https://github.com/Farama-Foundation/ViZDoom/blob/1.3.2/src/lib/ViZDoomController.cpp)、
Sample Factory 2.1.1 wheel内`sf_examples/vizdoom/doom/multiplayer/doom_multiagent.py` / `doom_utils.py` / `scenarios/ssl2.cfg`（インストール済み固定版と取得wheelを参照）。
