# Issue #32 — 大量試合の安定性と評価統計

対象: `#32`、親`#1`。
基準main: `94230b4`（#29の検証記録マージ後）。K12ローカルCPU/Docker、ViZDoom 1.3.2。
AGENTS.md、公開評価契約、#26の総合監査、#28の非決定性、#29の公開観測Agentによる交戦記録を引き継ぐ。

## 最終判定: PARTIAL（SF起動の制約あり）

本試行は**132件中130件完走、2件startup_timeout**。
Random同士の100試合とVisualAgent同士の3 seed×10反復30試合は全件完走した。
SF checkpoint対Randomの2件はEngine開始前に失敗したため、SFの長時間推論完走は今回確認できていない。
失敗を除外・再試行せず、初回の結果を保存する。製品の期限や勝敗規則は変更しない。
全132件のSchema・勝敗規則・回収、396コンテナの隔離記録、全バッチのFIFO/予約予算を独立照合した。
照合の `ok=true` は**失敗を含む証拠の整合性**を示し、SF完走のgateはfalseのままである。
所有コンテナ・UDSを含むresources・Worker・Host側ViZDoom IPCは最終残存0。

測定は2026-11-12 **02:59:45〜03:34:28 UTC（11:59:45〜12:34:28 JST）**、時間窓34分43.55秒。
coreと統計の実行区間は合計33分16.98秒、間の原因確認・手動再開の空白は約86.58秒。
初期調査、別枠smoke、後述の故障/予算回帰、解析、PR/CI待ちはこの時間窓に含めない。
957標本を取得した。CPUはAMD Ryzen 7 H 255、16論理CPU、RAM 30,028,076kB、uv 0.12.0。

| 条件 | 試行 | 完走 | 異常終了 | ゲーム内進行 |
|---|---:|---:|---:|---:|
| Random対Random | 100 | 100 | 0 | 各8,400 tic |
| SF checkpoint対Random | 2 | 0 | 2 startup_timeout | 各0 tic |
| Visual対Visual | 30 | 30 | 0 | 各8,400 tic |

本試行全体の異常終了率は **2/132=1.52%**、記述的な95% Wilson区間0.42〜5.36%。
試合中のtimeout、OOM、意図しない残存資源は観測していない。SFの起動timeoutを正常扱いにしない。
300〜1000試合への任意延長、数時間・日単位の運用は実施していない。

### 性能・累積変化

同じRandom負荷を初期30/中期40/末期30試合で比較した。値は今回の実測で、過去#26の値とは混ぜない。

| 区間 | 平均 / 中央値 / p95 tic/s | Controller平均秒 | Runtime平均秒 | Controller＋子CPU平均秒 | 観測コンテナpeak最大MiB |
|---|---|---:|---:|---:|---:|
| 初期30 | 440.10 / 436.28 / 571.19 | 21.16 | 23.39 | 31.29 | 151.80 |
| 中期40 | 408.58 / 407.99 / 454.14 | 22.40 | 25.30 | 33.20 | 135.32 |
| 末期30 | 474.59 / 461.88 / 576.85 | 19.61 | 25.91 | 29.39 | 130.40 |

進行速度・CPU時間・RAMに単調な悪化や増加は観測しなかった。
一方、Runtime平均は初期より末期が約10.8%長く、Docker起動/回収を含む所要時間の悪化なしとは言えない。
ホスト1分平均負荷の区間平均は10.22→14.60→12.50で、他ジョブの負荷を制御していない。
したがって速度変動やRuntime増加の原因を累積劣化だけに帰属したり、完全に否定したりしない。
長期傾向の保証には、より長い実行とホスト負荷を揃えた対照が必要である。

全本試行のコンテナRAM合計の標本最大は**501.42MiB**、利用可能ホストRAMの最小は10.74GiB。
同条件Randomのコンテナpeakは上表のとおり増加していない。所有出力は結果の保存に伴う数MiBの増加で、2GiB上限に達しなかった。
時系列の出力サイズは**各実行区間のoutput＋state**で、coreから統計区間への切替時に集計対象が変わる。
図の下降を過去結果の削除・ディスク回収とは解釈しない。raw結果・ログは保持している。
コンテナ・IPC・一時領域・Workerの残存は各バッチと最終照合の両方で0。今回の範囲でリークの証拠はない。

![資源とホスト負荷](resources.svg)

### 30試合の統計結果

VisualAgentの最終fragが少なくとも片方で正となった試合は27/30。
全試合のdeath合計はA=57、B=65。全員が各試合で交戦したという判定や、全deathの原因の特定は行わない。
今回は履歴を保存しておらず、#29のような全fragイベントと相手deathの対応付けを再実行した結果ではない。

| 集計 | A勝 / B勝 / 引分け | A勝率（引分けを分母に含む） | A−B frag差平均 |
|---|---|---:|---:|
| 全30試合 | 15 / 10 / 5 | 50.0% | +0.267 |
| seed42 | 4 / 3 / 3 | 40.0% | +0.100 |
| seed123 | 6 / 3 / 1 | 60.0% | +0.500 |
| seed2026 | 5 / 4 / 1 | 50.0% | +0.200 |
| Aがslot0の15試合 | 12 / 1 / 2 | 80.0% | 詳細はJSON |
| Aがslot1の15試合 | 3 / 9 / 3 | 20.0% | 詳細はJSON |

A勝率の記述的な95% Wilson区間は**33.15〜66.85%**。
勝敗が付いた25試合だけでは15/25=60.0%、同区間40.74〜76.60%。
frag差の標本標準偏差（試合間のばらつき）は**1.437**、最小−3、最大+4。
試合単位bootstrapのfrag差平均95%区間は−0.233〜+0.767で、0を含む。
同seed群のbootstrapでは+0.100〜+0.500と狭くなるが、3つのseed平均が近いことの反映であり、
群数3だけの結果を根拠に能力差があるとは結論しない。
同じポリシー同士の役割比較から、AというAgentがBより強いとも言えない。

slot0は**21勝、slot1は4勝、引分け5**。slot0の単純勝率は70.0%、記述的なWilson区間52.12〜83.34%。
seed2026は10件中9件がslot0勝利で、偏りはseedに依存している。
今回の観測は一方のslotだけで評価することの危険を示すが、Host/Joinの因果的な優位、一般的な先手有利、
異なるAgentでの優劣を証明しない。次の能力比較ではseedとslotを均等に配分した結果を併記するのが妥当である。

| 試合数 | A勝率 | 95% Wilson区間 | 区間幅 | frag差平均 / 標準偏差 |
|---:|---:|---|---:|---|
| 5 | 60.0% | 23.07〜88.24% | 65.17ポイント | +0.400 / 0.894 |
| 10 | 60.0% | 31.27〜83.18% | 51.91ポイント | +0.600 / 1.350 |
| 20 | 55.0% | 34.21〜74.18% | 39.97ポイント | +0.350 / 1.182 |
| 30 | 50.0% | 33.15〜66.85% | 33.69ポイント | +0.267 / 1.437 |

![試合数と推定値](convergence.svg)

全seedで初期公開観測hashは1種類だが、最終frag/deathの組はseed42/123/2026でそれぞれ7/6/3種類、
受理Action系列hashは9/8/4種類だった。初期状態の一致と、閉ループAction・最終結果の変動を分けて確認した。
同seed・同Actionの発散を再検証した実験ではなく、その既知制約は#28から引き継ぐ。

### 失敗の保全

最初の別枠smoke10件は全件完走・回収成功だが、検証コードが `engines_alive={}` を空リストと比較し停止した。
判定だけ修正し、初回結果を `attempts.json` に保持した。製品の試合失敗として数えない。
次の起動試行は `/tmp` の `Disk quota exceeded` で公開Resultを生成できず停止した。
10件の要求のうちWorker起動イベントは1件、9件は未起動。Engine完走数に加えない。
所有資源を既存Orchestratorで回収し、state実体をリポジトリ側ディスクへ移してから本試行を開始した。
空き容量だけではユーザー割当上限を検出できないことも、今回の環境上の制約である。
その後の100試合と統計30試合を成功として選び直したのではなく、各失敗の原因と範囲を分離して全記録を保存する。

SF 2件は `setup_error / startup_timeout`、Engine進行0tic、OOMKilled=false。
Serverの固定10秒accept待ちと、SFがCheckpointPolicy初期化後に接続する経路が失敗と整合する。
ログはモデル構築途中まで進んでいる。初期化各処理の時間やcold/warm差を直接測定しておらず、
CPU負荷だけが原因と断定しない。SF失敗後は新規試合を停止し、回収と原因確認後に未実施のVisualだけを別区間で実行した。
[後続Issueの記録](sf-startup-followup.md)を保存し、Issue #35として起票した。本検証時点では製品修正には未着手。
集約開始のタイミングと故障fixture所有記録の準備不足によるツール側エラーも `tooling-errors.json` に残す。
これらはEngine開始前の処理で、製品の試合失敗とは分ける。

### 追加の故障・予算回帰

本試行の終了後、既存 `validate_sandbox.fault_command` のexit/timeoutを準備済みimageで再利用した。
exitは子のsleepを残してAgentを終了するfixture、timeoutは応答しないfixture。
それぞれ `agent_crash` / `agent_timeout`、aborted、勝者なしと判定され、コンテナ・Engine・Worker・IPC・一時領域を回収した。
これは意図的な異常2件であり、本試行132件の異常終了率へ加算しない。

既存 `validate_orchestrator.py` のbudget_cpu/budget_memoryも再実行し、各3試合（計6試合）が完走した。
重い先頭ジョブを軽い後続が追い越さず、入場は順次になった。
予約ピークはCPU条件がCPU6/RAM1.5GiB、RAM条件がCPU4/RAM3GiB。
監視用コンテナを含むDocker上限合計もCPU8/RAM4GiB内で、監視用コンテナの生存と試験後の回収を確認した。
CPU条件の入場制御RAM予算設定自体は既存スクリプトの6GiBだが、実際に同時予約したのは上記1.5GiBまでである。
他の既存故障全種、daemon/OS再起動、Host OOMは今回再実行していない。

`regressions.json` に追加8試行の生結果を保存した。`all-attempts.csv` は本試行132、
別枠smoke10、quota時の要求10（起動失敗1＋未起動9）、追加回帰8の計160行。
正常完走146、意図的aborted2、本試行SFのaborted2、公開Resultなし起動失敗1、未起動9を区別する。
`final-resource-audit.json` は追加試験後も所有コンテナ・resources・Host ViZDoom IPCが0であることを記録する。

## 条件と測定範囲

全本試行は標準 `duel-ai-vs-ai@1.0.0`、ssl2/MAP01、Fast、K=1、両slot 160×120、8,400 tic。
`evaluate → run_batch → 兄弟Docker Server×1 + Agent×2 → 専用UDS → 並行2 Engine` を使用する。
製品のEngine、Controller、Game Profile、勝敗規則、依存、lockfileは変更しない。
準備済みの#26 Server/Random、#29 Visual、#8 SF checkpointイメージを再利用する。
Serverの全Pythonソースが現在の製品ソースと一致することも照合する。
WAD/cfg/Profile・image・実行コードのhashは `environment.json`、モデルのhashは `collection.json`。
素材の再配布条件は[#3記録](../issue-3-sync.md)を継承し、WAD・モデル重みはGitに含めない。

16論理CPU、RAM約28.6GiBのK12上で、試合用予約はCPU 8相当、RAM 4GiB、同時実行2。
各ServerはCPU 2/RAM 1GiB、各AgentはCPU 1/RAM 512MiB。swap追加使用なし、PID制限あり。
Dockerログはコンテナごと1MiB×2、tmpfsは128MiB。公開RGB/Action履歴はOFF。
各実行区間の状態・出力は2GiBまで、利用可能RAM 6GiB未満、ディスク空き10GiB未満、状態保存先空き1GiB未満、
実測コンテナRAM合計4GiB超、または2時間の上限到達で新規起動を停止する。
監視は約2秒＋Docker探索の所要時間ごと。異常を観測するまでの間隔があり、瞬時の停止保証ではない。
試合失敗・回収漏れも新規起動停止の条件にする。自動再試合はしない。

Randomは累計10→30→100試合へ拡張し、10試合ずつの有限バッチでFIFOを検査する。
追加のSF 2試合とVisual 30試合も同じ隔離・入場制御・公開APIを使う。
SFは既存の**未学習checkpoint fixture**によるCPU推論で、学習済みAgentの能力を評価する試験ではない。
学習・GPU・有料資源・外部公開・OS/Docker daemon再起動は行わない。
他ジョブの負荷変化を記録し、無関係のコンテナ・プロセスは停止しない。

`tic/s` は進行区間だけ、Controller秒数は初期化とEngine回収を含み、Runtime秒数はDocker起動・回収も含む。
公開Resultの `resources.controller` はControllerと回収した子Worker/EngineのCPU時間差分とプロセス最大RSS。
独立Agent、Docker daemon、Host Orchestratorの使用量は含まない。RSS最大値は同時RAM合計ではない。
外部samplerは所有ラベルで限定したcgroup v2のCPU累計、memory.current、memory.peakを読み取る。
削除直前を取得できないためCPU累計は下限。RAMの標本最大・観測されたpeakも全寿命の厳密な最大保証ではない。
interval CPUは隣接する両標本に存在するcgroupだけの差分で、短命・消失した区間を含まない下限。
Docker設定上限と実測量を分離し、製品Resultの `container_usage=null` は変更しない。
ディスク時系列の所有出力サイズは論理ファイルサイズで、Docker管理領域の全書き込み量ではない。
ホスト空き容量の変化には他ジョブの出力も含む。

## 統計の定義と限界

同一の#29 VisualAgentポリシー同士で、seed 42/123/2026をそれぞれ10反復する。
反復ごとにseed順で投入し、役割名A/Bのslotを交互に入れ替える（各seedでAのslot0/1が各5試合）。
Agent乱数は従来どおり `match seed + slot`。A/Bは同じ実装の役割名で、異なる能力のモデル比較ではない。
slot別勝数とAのslot別結果を点検するが、役割名の入替えだけからslot効果の因果推定はしない。

単純勝率は「Aの勝数 / 正常完走数」。引き分けは分母に含め、勝数には加えない。
補助的に勝敗が付いた試合だけの勝率も保存する。abortedはdrawと分け、勝率の分母から除外し、
異常終了率の分母は全試行とする。欠測戦績を0で補わない。frag差はA−B、deathも役割別に集計する。
`kills=null` は維持し、frag/deathからkill数を推定しない。

勝率の95% Wilson区間、frag差の標本標準偏差、10,000回のbootstrapを保存する。
bootstrapは元の標本を復元抽出して推定値の変動を調べる方法。試合単位の復元抽出に加え、
同seedの10反復をひとまとまりにして抽出する感度分析も行う。後者は**3群だけ**なので区間の安定性は保証できない。
Wilson区間と試合単位bootstrapは独立な試行という近似を含む。同seed反復・連続運転・同じホストの時間変化に
相関がある可能性を除けず、正式な一般化保証や有意差検定として扱わない。
3 seed以外、異なるAgent・CPU・OS・Engine、Humanへの一般化はしない。

開始順の5/10/20/30試合で勝率と区間幅、frag差平均とばらつきを比較する。
小さいprefixはseed/slotの比率も異なる。試行数の増加で区間幅が毎回単調に減るとは限らない。
#28で確認した非決定性を前提とし、初期観測hash、受理Action系列hash、最終戦績を別々に比較する。
初期観測の一致から途中の軌跡や勝敗の一致を推論しない。今回は完全RGB保存による再演算照合は行わない。

## 保存先と再実行

公開版の試合結果、照合結果、統計、試合単位CSV、要約図は [公開データのチェックサム](public-manifest.json) で照合できます。以下には開発側で保管する原本のファイル名も示します。

- `results.json` / `matches.csv`: 本試行の全公開Resultと試合単位CSV。
- `attempts.json` / `all-attempts.csv`: 初回の判定誤りとquota起動失敗も含めた全バッチ要求。未起動を試合失敗と混同しない。
- `timeseries.jsonl` / `resources.svg`: 資源・出力・ホスト負荷の時系列。
- `performance.json` / `events.json`: 初期/中期/末期の比較、待ち時間、FIFO、予約CPU/RAM、cgroup集計。
- `statistics.json` / `convergence.csv` / `convergence.svg`: seed/反復/slot別の統計と試行数依存。
- `verification.json` / `isolation.json`: 全結果の独立照合、コンテナ隔離、所有ラベルを使う最終残存検査。
- `failures.json`: 本試行の失敗、停止理由、未実施数。初回試行の記録は `attempts.json` に分離。
- `environment.json` / `collection.json` / `manifest.json`: 環境・実行コード・素材・イメージ・モデル・公開成果物のsize/hash。
- [commands.sh](commands.sh) に測定当時の手順を記録した。試行コードはGit作業ツリーの `HEAD` を記録し、収集・分析には当時の出力やイメージを使う。グラフは固定版Matplotlibのuv一時環境で生成した。

現在の公開版から評価する場合は [評価 CLI](../../evaluation.md) を参照。

raw状態・Dockerログは `battle/artifacts/issue32-*` に保持する。stateは `/tmp/v32c` の所有symlinkを介し、
実体を `battle/artifacts/issue32-state-root/` に置く。UDSパス長を短く保ちつつtmpfsの割当制約を避けるためであり、
アクセス権・隔離設定・資源上限は緩めない。大量の画像・rawログ・モデルはリポジトリに含めない。

## 回帰と未検証事項

Battle全テストは **311 passed / 18 skipped（4.44秒）**。
18件のスキップは専用loopback環境で実行するEngine統合テストで、本試行の実Docker/Engine経路とは別である。
Trainingの既存軽量CI手順は **3 passed / 3 skipped**。開発用依存のみで実行し、Torch/SFをimportする3件は未実行。
SF CPU checkpointの代表条件は上記の実測起動失敗であり、軽量CIの成功で置き換えない。
Battle/Trainingのlockfile、公開Schema/設定例、検証コードの構文、再実行シェルの構文を確認した。

数時間以上の連続稼働、300試合以上、他OS/CPU、学習済みSFの能力、SFの正常な長時間推論、
実Human、全故障モードの再実行、Docker daemon/OS再起動、ディスク障害下の耐久性は未検証。
課金リソース・GPU・学習ジョブ・外部公開サービスは使用しておらず、本タスク由来の稼働中有料資源はない。
