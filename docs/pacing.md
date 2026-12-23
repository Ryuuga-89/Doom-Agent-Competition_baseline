# Fast / Realtimeとプレイヤー別解像度

Game Profileの`pacing`と`decision_interval`は独立した設定。
Doomは両モードとも同期`PLAYER`で動かし、`set_ticrate(35)`を明示する。
ゲーム内の時間・移動・旋回・ルールを変えず、ControllerのPacerだけが壁時計の待機を担当する。

| 設定 | 動作 |
|---|---|
| `fast` | 意図的な待機なし。両Action収集・両Engineの1 tic並行進行を可能な限り繰り返す |
| `realtime` | RESET完了時刻を原点に、実進行n ticの完了期限を`原点 + n/35`秒とする。早ければ待機する |
| `decision_interval=K` | K ticごとに両観測/Actionを交換し、間は同じActionを毎tic適用。pacingは常に1 tic単位 |

K=1/2/4のRealtimeでは観測・意思決定の目標頻度が35/17.5/8.75回/秒になる。
ゲームの進行目標はすべて35 tic/s。K=4で送信量を減らす代わりに入力更新の間隔は約114.3 msとなる。
Human操作の快適性を保証する数値ではなく、処理時間や表示待ちを加える前の更新間隔である。

## 処理が間に合わない場合

- 遅れたticは待機しない。開始原点をずらさず、余力が戻れば一時的に35 tic/sを超えて追いつく。
  永続的な過負荷ではゲームの壁時計速度が35 tic/s未満になり、累積遅延が増える。
- tic・観測・Actionを捨てず、K・解像度・ticrate・Actionの意味を自動変更しない。
  新しいActionが両側から揃うまでは次のticへ進めない。K途中では直前のActionを保持する。
- 1/35秒は応答タイムアウトではない。UDSの既存の各フレーム送受信期限は、その操作開始から計算し、
  pacingの遅れによって短縮・延長しない。大会のACTION受信期限超過は当該slotをNo-opとして進める。
  その他のAgent応答期限超過は`agent_timeout`、Engine応答期限超過は`worker_timeout`で停止して回収する。
- 遅れだけで試合を失格・異常終了にはしない。Docker Runtimeの独立した壁時計上限は引き続き有効。
  Realtimeの試合時間（8400 ticなら最低240秒）に起動・回収の余裕を足して設定する必要がある。
- Agentが観測を待つ側の受信期限には、通常時でもK/35秒、処理・描画・通信の待ち時間が含まれる。
  極端に大きいKや過負荷ではこの待機期限にも到達しうる。無期限待機や暗黙の再接続は行わない。

## 解像度と互換性

標準の`duel-ai-vs-ai@1.0.0`は両側160×120、
`duel-human-vs-ai@1.0.0`はslot 0のAIが160×120、slot 1のHumanが640×480。
同じKなら両ProfileのAIの`GameIO`とfingerprintは完全一致する。
観測・行動の意味、許可測定項目、protocol v1、Agent Profileは変更していない。

pacingはGameIOに含まれず、同じ契約のまま切り替えられる。
一方、Kと自分の解像度はGameIOの一部であり、変更すればfingerprintが変わる。
運用時は既存Profile ID/versionを上書きせず、別のバージョン付きGame Profileを登録し、
Agentの要求I/Oとの完全一致検証を通すこと。特に既存`sf-doom-duel@1.0.0`の要求はK=1であり、
K=4の性能測定は同SF Profileの互換性を意味しない。
測定用の高解像度AIには専用fixture要求を使用する。

## 結果の統計

MatchResultに`pacing`を追加した。INIT・Engine起動・RESETを除き、Pacer開始から最後のticの
pacing完了までを進行区間とする。正常時は終了通知・cleanupを含まない。
異常時は例外捕捉まで（応答待ち時間を含む）。既存`elapsed_seconds`は起動・回収を含む。

- `mode`, `ticrate`, `overrun_policy`, `game_tics`, `elapsed_seconds`, `game_tics_per_second`
- `sleep_seconds`: 実際の待機時間（スケジューラによる超過も含む）
- `late_tics`: 処理完了時点で期限に遅れ、待機を省いたticの数
- `max_lag_seconds`, `last_lag_seconds`: 待機後を含む期限からの遅れの最大/最後の値

Fastの遅れは0。Realtimeの待機超過はlagに含み、処理が間に合わなかったlate_ticsと区別する。
進行しない終端通知を二重にtic計数しない。これは結果JSONへの追加であり、UDS wire形式の変更ではない。
正式な評価APIは[評価API](evaluation.md)を参照。

## 再測定

[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定し、`battle/`でlocked環境を同期する。各測定に専用のrunを使う。修正版を同梱したローカル runtime イメージを `BATTLE_TEST_IMAGE` に指定する。 [イメージのビルド](../battle/README.md#match-controller)

```bash
uv sync --locked
# 代表条件の予備検証と過負荷・タイムアウト
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/pacing-smoke" pacing --smoke --ticks 35
# 3解像度 × K=1/4 × 2モード × 3反復、各350 tic + 異常系2件
POC_TIMEOUT=600 bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/pacing" pacing
```

`measure_pacing.py`は信頼された検証harness。1つのnetwork noneコンテナ内にController、
独立したEngine/Worker 2組、公開UDSを話す自動クライアント2つを起動する。
CPU 2、RAM 1 GiB、private IPC、非root、read-only。Agent間を隔離した本番用兄弟コンテナ構成ではない。
測定ではHuman slotにも自動クライアントを使う。ブラウザから操作する手順はQuickstartを参照。 [Web Human Quickstart](../web/README.md#quickstart)

各条件のProfile全文・hash・I/O fingerprint、環境・ソースhash、結果・回収確認、集計をJSONへ保存する。
`status.json`は試合ごとに更新、`summary.json`の`ok=true`は全条件・異常系・回収の検証成功を示す。
エラー時は非0終了し、完了済みの個別JSONは残す。再実行時は別outputディレクトリを使う。
測定結果は実行環境ごとの基準値であり、異なるホスト上の性能を保証するものではない。

測定値の定義:

| 項目 | 定義 |
|---|---|
| game tic/s | 起動・回収を除く進行区間のgame_tics / 秒 |
| CPU % | 専用コンテナのcgroup v2 `cpu.stat usage_usec`差分 / 進行区間秒 ×100。100%=1コア、全子プロセスを含む |
| 通信量 | 完了したOBSERVATIONとACTIONのヘッダ36 byte＋payload実バイト数、slot別・双方向。INIT/RESET/終了/Engine内部通信を除く |
| exchange遅延 | Serverで観測をエンコードする直前からAction受信・検証完了まで |
| observation_to_applied遅延 | 同じ開始点から両Actionが揃い、最初の1 ticを両Engineが完了するまで |
| p95 | 各試合内の標本を整列し、ceil(0.95×件数)番目。平均・最大・件数も保存 |

遅延は実測したServer内部区間であり、画面に表示されてから人間がキーを押し結果を見るまでの時間ではない。
入力が次のK境界を待つ時間、GUI、ディスプレイは含まない。
実測値と未検証事項は[Issue #9検証記録](validation/issue-9-pacing.md)を参照。
