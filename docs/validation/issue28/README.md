# Issue #28: 同seed・同Actionの観測発散調査

測定: 2026-11-12、K12ローカルCPU/Docker、ViZDoom 1.3.2。
基準main: `7e2903b8f14bfc3648084627968410341de18340`（#26 / PR #27マージ後）。
対象: `#28`、親`#1`。
#26のREADME、trace、reproducibility、実測履歴、fixture、現行Engine/Controller/UDSとテストを確認した。

## 判定と影響

**NONDETERMINISTIC（現象の再確認）、原因特定はPARTIAL。**
初期公開観測と全受理Actionが一致しても、途中の画像・位置・角度・公開measurementが変わる。
画像レンダリングだけ、武器選択だけ、プレイヤー予測だけでは説明できない。
ViZDoom内部のマルチプレイヤー入力生成・バッファ処理が有力候補だが、
適用ticcmd（Engineが実際に使った入力コマンド）と通信パケットを直接記録できておらず、特定のコード行を原因と断定しない。

完全軌跡の決定性は親Issueの必須要件ではない。
本番のCLI/API、Game Profile、Actionの意味、UDS、Agent Profile、Docker隔離、製品ソースと依存は変更しない。
再現可能な製品契約違反を確認した段階ではないため、製品修正は行っていない。
#13の実装・学習と#29には着手していない。

## 実験設計とデータ

全試行は標準ssl2/MAP01、K=1、8,400 tic、160×120を基本とし、介入条件だけを下表で明示する。
#26の各seedのr0で**受理済みの全Action 16,800件**を再利用する。
`prepare.py`は同じRandomAgent(seed+slot)からも生成し、元記録と全件一致することを確認した。
大きな再生JSONはGitに入れず、生成方法とhashを`input-manifest.json`に保存する。

| 条件 | 操作 / 比較目的 |
|---|---|
| baseline | 信頼されたServerのみに位置・角度等の読み取りを追加。公開観測は同一 |
| hash-only | 位置等の診断を省き、画像hashと公開measurementのみ保存。診断追加負荷の対照 |
| cmd | 共有メモリを追加で読み取り。投入ボタン・初期seedの確認。実適用入力は取得不能 |
| no-prediction | 検証Engineだけ `+cl_noprediction 1`。先読みしたプレイヤー位置の影響を除く |
| no-weapon-render | 検証Engineだけ武器描画を無効化。Actionとゲームルールは維持 |
| random-no-select | 元Random系列のbuttons/turnはそのまま、weaponだけ0にする |
| single | 同じ2 Workerの各Engineを**別々の単独ゲーム**にする。2者対戦ではなく、deathmatch設定も外れるため厳密な一要因対照ではない |
| noop / move / turn / fire / select-only | 静止・前進・一定旋回・射撃・元系列の武器選択だけ。seed2026で2反復 |
| world / world-no-prediction | Referee専用objects情報で両プレイヤーの座標・角度・速度を取得。同ticの両Engine内の状態を照合。後者は予測も停止 |

baseline/hash-only/cmd/no-prediction/no-weapon-render/random-no-select/single/world/world-no-predictionは
seed42/123/2026を各2反復。固定入力はseed2026のみで、他seedへの一般化はしない。
smokeは本試行と分離し、失敗したsmokeも残す。成功だけの選別や自動再試行はしない。
全操作は既存`run_match`を使い、Server×1 + 専用UDSのAgent×2を兄弟コンテナとして実行する。
本番`EngineWorkers`の並行1 tic進行、`MatchController`の検証、SandboxPolicyの検査・回収をそのまま使用する。

証拠:

- `results.json`: 全試行、初回失敗、系列照合、初差分の値、slot別差分、cleanup、画像ID、時間、元ファイルsize/SHA-256。
- `divergence.csv`: 条件/seed別の最初の画像・公開measurement・内部診断差。
- `angle-window.json`: 予測停止seed42の発散前後の旋回入力・角度。
- `environment.json`: Python/uv/CPU/Docker、素材・実装・検証コードhash、Profile全文、イメージ識別。
- [commands.sh](commands.sh) に、Git作業ツリーと当時の試行データを使う測定時のコマンドを記録した。`verification.json` には回帰検証と失敗・未検証範囲を保存した。

全履歴は`battle/artifacts/issue28-*/*/recordings/artifacts/matches/*/history.jsonl`にローカル保存。
大量の画像/WAD/log/demoをGitへ入れない。画像は各frameのSHA-256を残し、画像そのものは保存していない。

## 最初の発散

| 条件 | seed42 | seed123 | seed2026 |
|---|---:|---:|---:|
| #26（既存証拠） | 927 | 424 | 14 |
| baseline（今回） | 165 | 234 | 8 |
| hash-only（今回） | 18 | 88 | 8 |

上表は**画像の最初の差**。全てslot1で、baselineでは同ticに位置・角度・速度も異なる。
公開measurementの初差はbaselineのseed42=442、123=247、2026=16。
最初のticは固定ではない。hash-onlyでも発散するため、今回追加した内部状態の読み取りだけを原因とはできない。
診断/保存の負荷は発散のタイミングに影響し得る。無計測Engineとビット同一の軌跡を保つという仮定は置かない。
全条件の結果はCSV/JSONを参照し、上表の条件だけを選別して結論にしない。

## 入力・画像・物理状態・乱数・同期の切り分け

### 入力と記録の整合

各試行の全Action/Observationについて`(kind,tic,slot)`の重複・欠落を拒否し、
両slotがtic1..8400の16,800件ずつを持つこと、全入力が受理されたことを検査する。
AgentRunner/ServerSessionは現行のmatch/step/fingerprint照合を継続する。
wire上のstep IDを別途傍受した実験ではない。
全再生入力と、介入で変更した成分が宣言どおりであることも全件照合する。

`get_last_action()`と直前に渡した`engine_action`は一致するが、これは適用の証明ではない。
ViZDoomのPLAYERモードでは`nextAction`を返すキャッシュである。
共有メモリ`BT`の旋回値には度→内部角度→度の往復による微小な浮動小数点差がある。
完全一致件数と最大絶対差を保存し、入力照合では旋回だけ絶対誤差`1e-12`、他成分は完全一致で検査する。
この許容値を画像・位置・角度の反復比較へ適用してはいない。それらは完全一致で比較する。

`CMD_BT`は今回のlive PLAYERでは全て0。
一次ソース上も`VIZ_ReadUserCmdState`は`G_ReadDemoTiccmd`からのみ呼ばれるため、
**実適用入力の取得に失敗した負の結果**として残す。0をNo-op適用の証拠として扱わない。

### 描画とゲーム内状態

baselineの最初の画像差と同時にPOSITION_X/Y、ANGLE、VELOCITY_X/Yが変わった。
ただし、これらはEngineから読み出したプレイヤー状態であり、予測が有効なら確定済み物理状態と同一とは限らない。
武器描画を止めても発散し、武器選択を止めても発散する。
予測を止めた条件でも位置・角度と画像の差が残る。
従って「武器の見た目だけ」「予測画像だけ」という単独説明を棄却する。

### 旋回応答とEngine入力生成の候補

予測停止seed42/slot1は両試行とも初期角135度、tic8まで135度。
投入tic7のturn=-11.731777…は内部角度へ量子化すると+11.7333984375度の向き変化に対応する。
r1ではtic9で146.733398…度になるが、r0は135度のまま。
tic10の-7.036743…度の変化は両者で共通で、その後も角度差が残る。
元Action、投入ボタン、初期seed、Engine ticは同じである。
**Action 1回分の旋回応答が片方に現れない**という観測であり、特定のパケットが欠落したと直接測定したわけではない。

ソースの`NetUpdate`には、受信状況に応じて非arbitrator（通常Join）側の`gametime`を戻す・`skiptics`を設定する処理がある。
`newtics`の数に応じて`G_BuildTiccmd`を呼ぶため、APIへのAction設定が同じでも、
Engine内部の入力生成回数・タイミングの一致はControllerのtic一致から導けない。
これが観測と整合する有力候補。パケット/`maketic`/`skiptics`/適用ticcmdの直接対応は未取得。

### 乱数

共有メモリから取得した`GAME_STATIC_SEED`は同seed内で一致する。
PythonのseedはEngineの初期seedそのものではなく、instance RNGを初期化して次のDoom seedを作る入力である。
PID/時刻によるseed作成コードが存在するというだけで、今回のゲーム乱数の原因にしない。
**乱数生成器の現在状態・各乱数呼び出し順は取得できていない**。
固定旋回等の対照と単独ゲームは乱数候補の検討材料だが、全てのゲーム内乱数の関与を否定する証明にはならない。

## 一次ソースと未解決点

参照タグ`1.3.2`のGit SHA: `53d758a64f113ef3ef8f67bea5b4b717e51e1c0a`。

- [ViZDoomGame.cpp updateState](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/lib/ViZDoomGame.cpp#L293): lastActionが投入値のキャッシュになる条件。
- [viz_input.cpp](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/viz_input.cpp#L120): CMD_BTと軸変換、入力ボタン処理。
- [g_game.cpp G_ReadDemoTiccmd](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/g_game.cpp#L2328): CMD_BTを更新するのはdemo再生経路。
- [d_net.cpp NetUpdate](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/d_net.cpp#L947): ticcmd生成、[非arbitratorの調整](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/d_net.cpp#L1310)、[同期待ち](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/d_net.cpp#L1912)。
- [p_user.cpp P_PredictPlayer](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/p_user.cpp#L2672): 読出し状態に影響し得る予測処理。
- [viz_main.cpp](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/viz_main.cpp#L149): 同期モードの時計と、状態更新・入力更新の順序。
- [ViZDoomController.cpp getNextDoomSeed](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/lib/ViZDoomController.cpp#L1177)、[初期seedの共有メモリ書込み](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/viz_game.cpp#L380)。

未解決: 入力生成回数の差を生む正確な条件とコード分岐、packet/適用ticcmd/乱数状態の直接記録、
Engine起動順・pacing・OS負荷を個別に操作した定量比較、他OS/CPU/バージョンへの一般化。
未実行の実験を合格扱いにしない。完全決定性の達成や設定変更による解決は今回の成果に含めない。

## 介入結果と評価への影響

| 仮説 / 対照 | 実測結果 | 判断 |
|---|---|---|
| 描画のみの差 | baselineで最初の画像差と同時に自己位置・角度・速度も差。武器非描画でも3/3 seedが発散 | 描画だけでは説明不能 |
| 武器選択だけが原因 | weapon=0でも3/3 seedが発散 | 武器選択は必要条件ではない |
| 予測だけが原因 | no-predictionでも3/3 seedが発散 | 予測だけでは説明不能 |
| 2 Engineの状態同期不良 | worldは両Engineのプレイヤー状態に差があるが、world-no-predictionの6試行は各8,400 tic、計50,400 ticで両Engine内の全プレイヤー位置・角度・速度が完全一致 | 予測有効時の読出し差と、確定状態の同期不良を区別。今回の予測停止条件では同期不良を検出せず |
| 単独ゲームでも同じ発散 | singleの3 seed×2回は画像・公開measurement・内部診断が全て一致 | マルチプレイヤー固有経路を支持。ただしdeathmatch設定も異なる対照なので単独で原因確定しない |
| 乱数が必要な入力だけが発散 | seed2026固定移動でもtic67に位置/速度と画像差。固定旋回ではtic93に角度差（画像差なし）。No-op/固定射撃は今回の全系列一致 | 複雑なRandom操作・武器選択なしでも状態差が出る。全乱数の無関与までは証明しない |
| 武器に無関係な表示差だけ | select-onlyは位置/角度は同じだが、tic259に武器/弾薬、tic260に画像差 | 表示差とmeasurement差を別々に検出できる |

worldの`players`はDoomPlayerの座標/角度/速度を辞書順に並べた集合であり、配列indexはslot番号ではない。
`diagnostic`は観測元slot自身の状態、`world`はそのEngineから見た両プレイヤー状態を表す。
同じticでworld差を最初に検出した観測元がslot0でも、slot0プレイヤーが最初に発散した意味ではない。
objects情報は信頼された検証Recorderにだけ保存し、Agentへ送信しない。

標準Profile/元Random再生のbaseline反復は今回いずれも0 frag/0 deathの引き分けだった。
しかしrandom-no-selectのseed42はr0=slot1勝利、r1=slot0勝利。
seed2026もr0=slot0勝利、r1=slot1勝利（後者のslot0はfrag=-1/death=1）。
これは**検証用Action変種**であり、元Random系列のbaselineで勝者逆転を観測したとは主張しない。
ただし、同seed・同じ全Actionでも評価値・勝敗が変わり得ることは実測できた。
推論Agentは画像の差で次のAction自体も変わる可能性があり、今回の固定Action再生より影響が増える場合もあるが、
学習済みAgentのばらつきや誤差幅を測った実験ではない。

評価ではseedと設定の記録に加え、反復数・勝敗/戦績のばらつき・実行環境を報告する必要がある。
特定の反復数で十分という統計的保証や、評価制度の変更は今回のスコープに含めない。

## 計測規模・負荷・失敗・回収

本試行64件、smoke4件（準備失敗1件を含む）、完走したController試行は計67件。
本試行は各slotの全Action/Observationを合計それぞれ1,075,200件検査し、
全32反復比較でActionと初期公開観測の一致を確認した。
元#26のAction digestも、全再生条件・全seedで一致する。
初期画像を意図的に変える武器非描画と、ゲーム形式が異なるsingleを除く条件では、元#26の初期公開hashにも全件一致した。

回収した全67履歴は計**1,582,977,961 bytes**。Recorderのhash・回収hash・実ファイルhashを照合した。
全試行の実行時間の合計は1,063.46秒（約17分43秒）。準備・解析・回帰・CI・待機は含まない。
world smokeの短時間だけ他の介入試行と重なっているため、この合計は壁時計の時間窓とは異なる。

Controller実行秒の中央値はbaseline=13.2655、hash-only=12.5830、cmd=14.1790、world=15.4520。
baselineのframe生成と診断取得はWorker内の中央値約0.407ms/frame、cmdは約0.472ms、worldは約0.518ms。
この時間は元のframe生成も含み、純粋な追加probe費用ではない。
IPC転送・RecorderのJSON化/保存費用はこのWorker計時に含まれない。
別時間帯の少数試行であり、普遍的な性能差・無負荷での軌跡・計測の無影響を保証しない。
共有入力欄の旋回値の最大差は1.7763568394002505e-15度。位置/画像の発散をこの丸め差と同一視しない。

最初のsmokeは所有記録ディレクトリの準備不足でEngine起動前に失敗。
次のsmokeは実試合・記録・回収は成功したが、検証スクリプトがcleanupのraw構造を誤解してKeyErrorで失敗判定した。
検証コードのみ修正し、失敗証拠を保持した上で本試行へ進んだ。製品不具合として扱わない。
実Engineを起動した全試行で、Worker/Engine/所有IPC/コンテナ/一時領域の残存は0。
無関係のDocker資源・プロセスを停止していない。有料資源・GPU・外部公開は使用していない。
