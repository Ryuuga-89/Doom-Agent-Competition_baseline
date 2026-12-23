# Match Controller

`battle/src/vizdoom_battle/match_controller.py`が、Game Profile・公開UDS・2つのViZDoom Workerを統合する。
Agentの推論・学習・Docker起動は担当しない。すべてBattle内に置き、Trainingへの依存は追加しない。

## 実行の順序と同期

1. MatchConfigを指定Profileに対して解決し、参加者の席、Sessionのmatch ID・slot・Profile、
   EngineのProfile・seedが一致することを確認する。
2. 両AgentのINITを並列に処理し、GameIOの完全一致を検証する。
3. 独立した2つのWorkerプロセスをspawnし、それぞれがDoomGameとEngineを所有する。
   Host/Joinを並列に初期化し、両初期ticと公開Observationを検証する。
4. 両AgentへRESETを送ってACKを待ち、同じticに対応する各自の公開観測を並列に渡す。
5. 両方のActionResultが揃ってから、両Workerへ進行要求を送る。
   **両要求を送信した後で応答を待つ**。片側のadvance_action終了を待ってから他方を進めない。
6. 各Workerはset_action → advance_action(1)を実行する。同じActionをK tic毎回適用する。
   Kの途中ではupdate_state=Falseを使い、次の意思決定境界ではTrueにする。
7. 1 tic進行ごとに両tic・終了状態・timeout状態を検証する。次の意思決定まで進めたら4～6を繰り返す。
8. 時間上限、frag上限または両Engineのepisode endで終了する。両Agentへ理由付きMATCH_ENDを通知し、
   接続・Worker・Engine・所有する共有メモリと一時ディレクトリを回収する。

frag（対人戦の得点）はEngineのFRAGCOUNT、死亡数はDEATHCOUNTから取得する。
自滅等でfragが減る場合もあるため、fragを常に「倒した人数」とは表記しない。
frag上限を指定した場合は毎tic状態を更新して到達を検出し、余分な進行要求を出さず終了する。
level_exitが許可される場合も終了時の戦績を古いまま返さないよう毎tic更新する。
時間上限の最後のticも更新する。Kで割り切れない残り時間は必要なticだけ進める。
通常は1 tic進行を必須とするが、両Engineが同じticのままepisode endを返す終了通知だけは許可し、
その通知をgame_ticsへ加算しない。片側だけの終了や時刻不一致は異常として停止する。

## ProfileからのEngine設定

`engine_workers.configure_game`はハッシュ検証済みのssl2.cfgを読み、Profileの設定を明示的に適用する。

- シナリオWADの絶対パス・map・Engine version・seed・episode timeout・deathmatch。
- Host/Joinと内部通信port。Host側にfrag上限、強制respawn・spawn保護・遠方spawn、
  autoaim/crouch/jump/freelook/level exitの可否、respawn遅延を設定する。
- slot別解像度、RGB8_CHW、HUD/crosshair/weapon/decals/particles。ウィンドウと音声は無効。
- 公開measurementの元変数と戦績用FRAGCOUNT/DEATHCOUNT。特権bufferは無効化する。
- Profileのボタン順＋TURN_LEFT_RIGHT_DELTA＋SELECT_WEAPON1..7を明示設定する。
  Action.weapon=0は切替なし、1～7は対応ボタン1個へ変換する。SF用のAction変換は行わない。

ViZDoom 1.3.2の`viz_respawn_delay`は整数秒であるため、respawn_delay_ticsが35で割り切れない
Profileは拒否する。丸めて別ルールを実行しない。標準Profileの70 ticsは2秒として適用できる。
根拠：[公式1.3.2のCVAR定義](https://github.com/Farama-Foundation/ViZDoom/blob/1.3.2/src/vizdoom/src/viz_main.cpp)。

episode_start_time=0を指定し、Profileのepisode_timeout分の進行を検証する。
今回の実測では初期tic=1、8400回進行後のtic=8401だった。
MatchResultはstart_tic/end_ticとその差game_ticsを区別し、初期ticを0と仮定しない。

公開観測はWorker内でproject_observationを通して生成する。
Refereeや戦績全体をAgentへ送らず、24項目とRGBだけを既存UDSで送る。
参考harnessはAI同士を受け付ける。Human Profileでの実対戦はホストCLIからMatchRuntimeを起動する。 [Web Human Quickstart](../web/README.md#quickstart)

## 期限と異常時の方針

| 条件 | 方針・結果reason |
|---|---|
| Actionの型・値域・同時押し違反 | 既存validate_actionによる全成分No-op。invalid_actions[slot]を加算し、通常のtic進行を続ける |
| 大会のACTION受信期限 | 超過したslotをその意思決定のNo-opとして進行。未応答の観測が残るslotは次の観測を省略してNo-opを適用 |
| その他のAgent応答期限 | agent_timeout。両Actionが揃わなければ当該意思決定のticを進めず対戦を停止 |
| Agent EOF・sequence違反・INIT/RESET異常 | agent_error。対戦を停止し、失敗slotと例外型を記録 |
| Worker初期化/応答の期限 | worker_timeout。停止したWorkerとEngineを含めて回収 |
| Workerクラッシュ・時刻/終了状態の不一致 | worker_error。最後に両側を確認できたticと戦績を返す |
| 回収失敗・所有プロセス/IPCの残存 | cleanup_error、completed=falseとする |
| 終了通知だけが失敗 | ゲームの結果は保持し、failure.phase=finishを記録する |

異常では停止を選び、自動的な勝者認定・再接続・再試合は行わない。
不正Actionの失格回数は設けず、時間上限までNo-opで進む。入力値や例外全文を結果へコピーしない。
正常終了のwinner_slotはfragが多い側。同点・異常停止はnullであり、同点を勝者ありと扱わない。

UDSの送受信期限は[UDSプロトコル仕様](uds-protocol.md)に従う。Controllerの停止ではshutdownで他threadのrecvも解除する。
Workerからのpipe受信は別threadで行い、pipeの途中送信中にWorkerが止まっても本体は期限で停止できる。
回収では通常closeを要求し、猶予後にterminate、残れば独立プロセスグループへSIGKILLを送る。
IPCの削除は取得/検出した自分のEngine instance IDに対応するものだけに限定する。
このプロセス管理は[同期検証](validation/issue-3-sync.md)の手順を利用し、共通のグループ検出処理だけをprocess_utilsへ移した。

AgentがRESETを待つ時間にはEngine初期化が含まれる。外部Agentはその待機期限を考慮して起動すること。
参考harnessはAgent側の待機期限をmax(agent_timeout, worker_timeout)+5秒とし、
ServerのAction応答期限とは分ける。Agentコードが計算中に停止しても、Server側の応答期限は有効。

## 結果と速度制御

MatchResult.to_payload()はmatch ID、Profile ID/version、seed、参加者、終了理由、完了可否、
start/end tic、実際の進行tic数、意思決定回数、slot別frag/death、勝者、
不正Action数、失敗箇所、Controller経過秒、cleanup結果を返す。
異常時の戦績は最後に両Workerの状態を更新した時点であり、stats_ticでそのticを示す。
K途中のupdate_state=Falseの状態で停止した場合は、戦績がend_ticより古いことを明示する。
片側だけ進んだ未確認の状態を混ぜない。
Worker初期化に失敗した場合はticをnull、戦績を空配列とする。

Pacerは壁時計上の待機だけを担当する。fastでは待たず、realtimeでは開始時刻から
進行tic数/35秒を目標として待つ。遅れたときは余分に待たず、ticを飛ばしたりKを変えたりしない。
進行区間のpacing統計とK・解像度別の挙動は[pacing仕様](pacing.md)、実測値は[検証記録](validation/issue-9-pacing.md)を参照。
Human入力の快適性は未検証。

## 参考harnessと再実行

Linuxのloopback専用namespaceが必要。ViZDoomのUDP実装がINADDR_ANYへbindするため、
外部IFが存在する環境ではEngine起動を拒否する。[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定し、既存の検証用containerを各実行の専用runで利用する。

```bash
cd battle
uv sync --locked
# Controller単体・UDS回帰・依存分離（実Engine試験はskip）
uv run --locked pytest
docker build --target runtime -t vizdoom-battle:local -f docker/Dockerfile .
export BATTLE_TEST_IMAGE=vizdoom-battle:local
# 新しい実Engine統合試験だけ。必要に応じ末尾へ -k attack_death 等を付ける
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/controller-tests" match-tests
# 標準Profile、独立RandomAgent 2プロセス、8400 ticsの1試合
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/controller" controller
# 従来PoCの回帰試験（Controller統合試験は上のmodeへ分離）
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/poc-tests" tests
```

loopback専用namespace内からの直接実行では、同梱の修正版を使うか、修正版の絶対パスを
`BATTLE_VIZDOOM_PATH` に指定する。 [Engine の選択と起動手順](../battle/README.md#match-controller)

```bash
uv run --locked python -m vizdoom_battle.local_match \
  --match ../docs/examples/match-duel-ai-vs-ai.json \
  --assets "$ASSET_DIR" --output "$RUN_DIR/match.json"
```

run_local_matchは準備済みの信頼されたPython Agentを独立spawnプロセスで実行する参考harness。
agent_factoryは同環境にある信頼されたcallableを受け付け、検証用Agentの注入に使える。
Prepared imageの起動、SandboxPolicyの適用、MatchConfig.recordingで指定する詳細履歴の保存は行わない。
結果JSONだけを出力し、harness_elapsed_secondsにAgent起動・回収まで含む時間を加える。
Agentは同じ検証用container内のプロセスであり、相互に隔離されたコンテナではない。
未信頼コードの実行環境として使わない。実Docker隔離は[Docker隔離Runtime](docker-sandbox.md)が担当する。
評価向けの正式CLI/API・結果契約は[評価API](evaluation.md)を参照。

検証用containerは既存のread-only・network none・非root設定を継続し、公開契約docsもread-only参照する。
`scripts/run_sync_container.sh`で統合試験（`match-tests` / `tests`）と標準Profile試合（`controller`）をローカル実行できる。`controller`モードは指定した出力ディレクトリ配下に`match.json`を書き出す。pytestやコマンドの標準出力・標準エラーは呼出側へ出力されるため、ログを残す場合は呼出側でリダイレクトして保存する。
実測値・テスト用WADの変更範囲と未検証事項は[Match Controller検証記録](validation/issue-6-match.md)を参照。
