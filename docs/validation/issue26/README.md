# Battle Platform v1 総合検証（Issue #26）

測定日: 2026-11-12 JST、K12ローカルCPU/Docker。
基準main: `3daa8c7c02b8e674b4116129c6539f9cfd7d647b`（PR #25、Issue #12までマージ済み）。
作業ブランチ: `issue/26-battle-v1-validation`。
初期ロードマップの要件と実装・テスト、過去の検証記録を照合した。 [設計](../../architecture.md)

## 総合判定

**PARTIAL（MVPと主要な対戦・評価経路は適合、v1全体の無条件合格は保留）。**
標準MAP01のRandom対Random、SF未学習checkpoint対Custom、自動GUI、並列実行、障害分離と回収は動作する。
専用対面spawnマップでは攻撃・命中・死亡・復活・非ゼロfrag/death・勝敗まで成立した。
一方、今回の標準MAP01のRandom/固定/移動射撃Agentでは有意な交戦を確認できず、
初期状態が一致しても全観測系列は発散した。発散原因は未特定。
学習済みSFの能力、動画/demo、数時間以上の連続稼働、物理Human操作等も本結果から保証しない。

要件ごとの最終判定・件数は[matrix.md](matrix.md) / [matrix.json](matrix.json)。
全82要件は **PASS 67 / FAIL 0 / PARTIAL 8 / NOT_TESTED 1 / OUT_OF_SCOPE 6**。
要件行数と試験ケース数を混同しない。
PASSはその行に明記した範囲、PARTIALは確認済み部分と未確認部分があること、
FAILは実際の未解消不具合、NOT_TESTEDは未実行、OUT_OF_SCOPEは今回の対象外を表す。

## 証拠の構成と追跡

表は当時の保管目録です。公開用スナップショットには、リンクを付けた検証データと再現手順を収録します。 [切り出し方法](../../agent-workflow.md#公開用スナップショット)

| 証拠 | 内容 |
|---|---|
| `environment.json` | OS/CPU/RAM/Python/uv/Docker/依存、全Battle実装hash、Profile全文、image ID、cfg/WADのsize/hash |
| [baseline.json](baseline.json) | 無改変の製品Server/Random Agentを公開evaluateから起動。3seed×2回の記録ONとseed42 OFF×2、全8試合 |
| [trace.json](trace.json) | 専用Serverで全公開画像のSHA-256と測定値を記録。3seed×2回の全意思決定系列 |
| [derived.json](derived.json) | 対面spawn、frag上限、自滅試行、K2/4、高解像度、標準MAP移動射撃、Engine worker kill |
| `reproducibility.json` | seed反復・両slotの最初の発散点、measurement差分、baseline/traceと混在解像度の照合 |
| `sandbox.json`, `orchestrator.json` | 今回再実行した隔離・正常/障害・予算・再起動回収の生データから冗長なDockerログのみ省略 |
| `human.json` | SF対自動Human、Fast baselineとRealtime正常・中断4条件、XTest注入・遅延・表示枚数 |
| `pacing.json` | 既存#9スクリプトを350tic×1反復で再実行。12条件＋過負荷/timeout。単一検証containerでの数値 |
| [performance.csv](performance.csv), `performance.json` | 未集約の22試行のController/Runtime/進行秒・速度・通信量・記録量 |
| `baseline-usage.json`, `human-usage.json`, `parallel-usage.json` | 各containerのcgroup実測。設定上限と別物 |
| `parallel-measured.json` | SFを含む並列3試合と同時実行の証拠 |
| `sf-provenance.json` | SF推論image内の固定依存と未学習モデル/設定のsize・hash |
| `container-usage.csv` | 3性能campaign、全46containerの計測値を表形式化 |
| `recording-manifest.json` | 全回収履歴のサイズ・SHA-256とローカル保管先 |
| [verification.json](verification.json), `test-cases.json` | 正式結果Schema照合数、回収hash照合数、実行phase/case判定 |
| [commands.sh](commands.sh) | 測定当時のコマンド。集約には当時の `origin/main` を含むGit作業ツリーと保存済みの出力が必要 |
| `execution-inventory.json` | 実行回数、時間窓、成果物容量と測定対象の定義 |
| `final-cleanup.json` | 全試験終了後のcontainer/UDS一時領域/Host IPCの残存ゼロ |

完全ログは `./battle/artifacts/issue26-*.log` と
`battle/artifacts/issue26/`、全履歴の長期ローカル保管先は `battle/artifacts/issue26/recordings/`。
初回Runtimeの保存先（`/tmp/v26-*/jobs/...` 等）もmanifestに併記する。
WAD、画像、モデル重み、Dockerログ全文はGitへ含めない。成果物hashで照合する。
元素材は既存Sample Factory 2.1.1配布物のssl2。取得・再配布の扱いは[既存#3記録](../issue-3-sync.md)に従い、
今回新たな素材取得・配布許諾の主張はしない。

現在の公開版で対戦や検証を実行する場合は [Battleの手順](../../../battle/README.md) を参照。

## 測定系と製品経路

製品の本番経路は `evaluate → run_batch → Host worker → run_match → Docker CLI → Docker Engine API`。
同一daemonがServer 1個とAgent 2個を直接起動し、Server内のHost/Join Engineを並行進行する。
Docker SDKの直接呼出ではなくCLIを使用する。DinD、GPU公開、外部サービス公開はない。
製品のPython実装、依存、公開Profile、UDS、SandboxPolicyを変更せずに測定した。

`scripts/validation26/fixture.py` は別名の検証専用イメージにのみ追加する。
製品のRecorderを派生し、画像本体の代わりに画像hashを保存するが、Engine/Controller/Agentの進行処理は使い回す。
Connectionの成功した送受信について36byte header＋payload長を数え、初期化・終了を含む両slot双方向の実wire bytesを得る。
これはAF_UNIXのアプリケーション層のバイト数であり、カーネル内コピーやsyscallコストの測定ではない。
fixtureの計測負荷を製品性能に混ぜない。

検証専用Profileは同fixture内に明示登録する。現公開CLIは任意Profileの外部登録口を持たないため、
派生Profile試験はHostのregistryの既定値を検証プロセス内で差し替え、製品`run_match`から実兄弟containerを起動する。
この8試行を無改変公開`evaluate`全経路の証拠とは呼ばない。
標準Profileのbaseline/traceとSF/自動Human/Orchestratorは既存の起動経路を使用する。

## B: 実戦成立性

標準 `duel-ai-vs-ai@1.0.0` / ssl2/MAP01、seed 42/123/2026、K=1、160×120×2で、
製品baselineの6反復試合が8400tic（ゲーム内240秒）を完走した。記録OFFの追加2試合も完走。
開始tic=1、終了tic=8401、decision数8400、invalid_actions=[0,0]。
実測した両slotのfrag/deathはゼロ。引分けは異常終了と区別され、killsはnullを維持する。
固定射撃と前進・旋回・射撃を組み合わせたCustom Agentでも標準mapの戦績はゼロだった。

0frag自体は不具合ではない。Randomは観測画像を照準に使わず、固定射撃は探索せず、
移動射撃も壁回避や敵追跡を持たない。遠方spawn、壁・通路、武器選択/弾薬、
autoaim無効の条件では交戦しない可能性があるが、どれが主因かは今回切り分けていない。
成功が出るまでseed/Agent試行を追加する方法は採らなかった。

戦闘の機構は別条件で検証した。既存`combat_assets`を再使用し、
THINGSのspawnだけを対面2地点へ変えた派生WAD
`c5492477eb8d287ea72c334d1e82572e16901a78fd0af6effc02122f83157685` を使用。
respawn保護を無効化した別Profileで、公開I/Oだけを使う独立Custom AgentがATTACKを保持する。
敵座標をAgentへ渡したり戦績を書き換えたりしていない。

| 専用map条件 | 実進行 | frag 0/1 | death 0/1 | 公開dead→alive遷移 0/1 | 判定 |
|---|---:|---|---|---|---|
| 時間上限1050tic | 1050 | 1 / 8 | 8 / 1 | 8 / 1 | slot1勝利、time_limit |
| frag上限2 | 247 | 0 / 2 | 2 / 0 | 2 / 0 | slot1勝利、frag_limit |

被弾による生存時health低下、ammo消費、dead、復活も同じ全tic記録で照合した。
**この専用mapの成功は、標準MAP01での有意な交戦の証拠ではない。**
標準mapでロケットを選択する自滅用Agentも試したが、武器/弾薬を取得できず0fragで終了した。
負fragの型・勝敗規則は今回のunitと既存#10の実Engine実測を参照し、今回の負frag実測とは区別する。

## C: seedと系列の整合性

3seed×2回で初期公開画像＋全測定値のhash、受理済みAction系列hashが一致。
全6試合について両slotの観測・Action各8400レコード、合計100800観測＋100800Actionを全件照合した。
各意思決定のticは1〜8400、両slotのtic一致、欠落・重複・取り違えなし。
標準製品Serverとの初期hash/Action hashも比較し、計測fixtureが入力系列を変えていないことを確認する。

| seed | 最初の画像差（slot1） | 最初のmeasurement差 slot0 / slot1 |
|---|---:|---|
| 42 | tic 927 | 1550 / 1151（弾薬） |
| 123 | tic 424 | 8125（武器取得） / 914（武器・弾薬） |
| 2026 | tic 14 | 4998（武器取得） / 18（武器・弾薬） |

最初の差は画像hashのみで、当該ticの公開measurementは一致。
後の武器・弾薬差は初回画像差の原因を説明する証拠にはならない。
観測発散の直接原因をUDSやAgent乱数に特定する証拠はなく、
Engineの内部ネットワーク処理・適用タイミング等は候補に留まる。内部状態全体は計測していない。
親計画の必須条件である初期公開状態の再現は確認したが、試合全体の完全決定性は確認できなかった。

## D: 統合・障害・隔離

既存`validate_orchestrator.py`の全11条件を現Server/Agent imageで再実行し成功。
normalはRandom/RandomとRandom/SFを重ねて2試合同時実行し、3試合目をFIFOで起動。
CPU/RAM不足の別条件では先頭を追い越さず、全開始/終了イベントの予約予算を検査した。
Agent timeout/exit/OOM/pause、Server killでは対象試合がaborted、並走試合は完走。
OOMはDocker `OOMKilled=true`を確認し、exit 137からの推定ではない。
Host SIGTERM、HostのみSIGKILL、Host＋worker SIGKILL後の別プロセスrecoverを検証し、2回の回収で冪等性を確認した。
Engine worker SIGKILLは別の専用fault imageでも検証。

既存隔離検証も全条件を実行し、network none、nonroot/readonly/seccomp/NNP、CPU/RAM/PIDs、
Host/peer実listener非到達、他UID/GIDのUDS拒否、Docker socket等の非公開、制限欠落時の起動拒否を確認した。
各試験の終了後に所有container/UDS/IPCの残存0を確認。
所有外扱いの自作sentinelが動作を継続することも確認し、終了後はその自分のIDだけを削除した。

HumanはXvfbの専用画面にXTestのキー/マウスを注入する。実際の人間による操作ではない。
正常・Esc・focus timeout・切断・freezeを試験し、画面選択、非ゼロAction、focus復帰、
protocol thread終了、Host GUI終了も検査する。
同じSF image/AI fingerprintでAI対AIとHuman対AIを使い、AI低解像度とHuman高解像度を混在させた。

## E: 性能と計測範囲

性能測定は他の本検証ジョブの終了後に順次実行した。ホスト全体を専有した測定ではない。
機能検証用のtrace/derivedは互いの試験と重なっており、その速度を製品baselineと比較しない。
ServerはCPU上限2/RAM1GiB、標準AgentはCPU上限1/RAM256MiB。
SF/Human/並列SFのAgentはRAM1GiB・PIDs64にする。いずれも設定上限を実使用量として扱わない。

Hostから約0.5秒間隔＋Docker発見処理の時間でcgroup v2を読み取る。
CPUは`cpu.stat`の`usage_usec`、RAMは`memory.current`の標本最大と`memory.peak`の観測値。
最終sample後〜削除までのCPUは取得できず、**CPU値は全生存期間に対する下限**。
memory.peakにも終了直前の未取得区間がある。page cacheやDocker exec probeも含み、プロセスRSSとは異なる。
samplerにcontainer内execは使わない。Docker発見/inspectのHost負荷は存在する。
Host Human GUI、Xvfb、Orchestrator、Docker daemonのCPU/RAMはこのcontainer値に含まない。

製品Random/Random、Fast、8400tic、記録ON（events＋Action）6試行の平均は
**832.52 tic/s、Controller 11.477秒、Runtime 12.976秒、Controller＋子CPU 17.353秒**。
範囲は822.91〜848.72 tic/s。初期化/回収を含むControllerと進行区間だけのtic/sを区別する。
同seed42でON/OFF各2試行も実施し、全未集約値をJSON/CSVへ残す。
ONが先、OFFが後で、初期化時間と通常の変動を含むため、この小標本から記録の速度改善/劣化を断定しない。
seed42のController平均はON11.318秒、OFF11.7925秒（平均比-4.02%）だが、
進行速度は843.39対844.59tic/sとほぼ同じで、記録ONの高速化を示す結果と解釈しない。

代表ケースのcontainer実使用量（CPU秒は最終生存sampleまでの下限、RAMは取得できたmemory.peak、MiB=2²⁰bytes）:

| 条件・試合 | tic/s | Controller / Runtime秒 | Server CPU秒 / RAM MiB | Agent 0 CPU秒 / RAM MiB | Agent 1 CPU秒 / RAM MiB |
|---|---:|---|---|---|---|
| Fast Random/Random seed42反復0 | 848.72 | 11.209 / 12.651 | 17.417 / 123.63 | 1.209 / 25.26 | 1.148 / 24.62 |
| Realtime SF/自動Human | 34.99990 | 241.422 / 244.475 | 81.500 / 134.03 | 11.524 / 175.69 | Host GUI、未計測 |
| 同時2試合中のRandom/SF | 460.05 | 19.613 / 23.521 | 22.861 / 122.16 | 1.703 / 25.72 | 8.201 / 177.02 |

SF/Randomの単独Fast baselineは519.16tic/s、Controller17.509秒、Runtime20.752秒。
並列のServer稼働重複は14.847秒で、別試合の負荷を含むため単独性能と分ける。
自動Humanは8400フレーム・8400Action（非ゼロ5355）、late_tics=0、最大lag1.132ms。
入力取得→次tic以降の仮想画面flipは2386標本、平均49.939ms/p95 61.029ms。
これは物理入力遅延や、特定の画像変化との因果的な遅延を保証しない。

既存#12のON平均834.47 tic/s・Controller11.464秒に対し、今回ON平均は832.52・11.477秒。
同CPU/同じ標準Profile/同じ試合長だが、今回には外部samplerの負荷がある。
既存#12に記録された製品Pythonソース22ファイルは今回と全てhash一致する。
既存#12のOFF/ON各6試行の記録overhead約2.20%を、このON/OFF各2試行と同じ推定精度で比較しない。
#9の低Fast K1中央値1036.83tic/s等は単一検証container内の350tic試行で、
今回の独立Agent containerを持つ8400tic本番Runtimeの値に置き換えない。

通信の実wireカウンタは別計測fixture、全系列hash記録の速度も別行として保存する。
標準MAP01の計測fixtureでは送信971,531,726〜971,531,730 bytes、受信1,784,157〜1,784,187 bytes/試合。
送信メッセージ16806、受信16804で、各slotのINIT/RESET/8400観測・Action/終了に対応する。
製品RandomのAction数・hashと照合できるが、製品Human試合の全双方向wire量は直接計測していない。
Human画像本体の転送量だけなら`8400×(160×120×3＋640×480×3)` bytesで計算できるが、
それをINIT/Action/header等を含む実通信量と称さない。

## 不具合と修正前後

製品コードの意味を変える修正は行っていない。
最初のpytestで `test_human_child_dies_with_parent` が
`ProcessLookupError: [Errno 3] No such process` を発生させ、295 passed / 18 skipped / 1 failed。
`/proc/<child>/stat`が存在するか確認してから読む間に、対象childが終了する競合だった。
このテストの読取りを`try`で囲み、FileNotFoundError/ProcessLookupErrorなら消失済みとして終了する最小修正を行った。
終了期限や判定条件は緩めていない。修正後、当初の296 testsは全成功、18 skip。
専用コンテナの実Engine統合は12成功。skipは実Engine未実行の成功として数えない。

修正前ログ: `battle/artifacts/issue26-unit.log`、修正後: `battle/artifacts/issue26-unit-after.log`。
失敗箇所の全文は`failures.json`にも保存する。
さらに公開JSON/CSV/schemaと要件件数の整合性を軽量CIで維持する2テストを追加した。
追加後のBattleテストは **298 passed / 18 skipped**、既存SF Adapter/checkpoint/wireは **38 passed**、
両project lock check・公開schema照合・`git diff --check`も成功。当時のリモートCIの記録は開発側の`checks.json`に保存した。

初回PR CI（`055648f`）は9ジョブ成功、`battle-orchestrator`がjob全体の10分上限でcancelled。
GitHub annotationの理由、時刻、artifact hash、全11条件のpassed/cleanupは
`ci-first-run.json`に保存した。
最後のbudget_memory完了イベントは17:43:55.055300 UTC、cancelログは17:43:55.700718 UTC。
保存artifact自体はok=trueで全11条件成功だったが、jobのcancelledを成功へ読み替えない。
Hosted CPUでの全試行・セットアップ・後処理を収めるため、当該CIジョブ全体の予算だけ10→15分に変更。
各match/Agentの期限、DockerのCPU/RAM/隔離、試行数、assertionは一切緩めない。

## 未検証・今後の判断

実Engine関連の検証は計93ケース/起動試行（主要22、Orchestrator25、隔離11、自動Human6、計測並列3、
pacing14、Controller12）。Controllerには1Engineだけのマウス方向試験1件、隔離にはEngine起動前の拒否1件を含む。
unit298件・SF38件はこの93件に加算しない。
最初のpytestログ生成から初回の成果物集計まで908.09秒（約15分8秒）。準備・重なった機能試験・待ちを含む時間窓であり、
全試験のCPU時間の合計ではない。初期調査とリモートCIは含まない。
順次実行した3性能campaignは計442.22秒、ローカルraw成果物は93,061,828 bytes（記録時点）。
全履歴20ファイルをサイズ/hash照合、正式MatchResult22件をJSON Schemaと勝敗規則で検証した。

- 標準MAP01で探索・照準する準備済みAgentによる実交戦。必要なら別Issueで観測だけを使うfixtureを設計する。
- 全観測系列の発散原因。画像/measurementの最初の差を起点にEngine内部の適用ticやネットワーク状態を調べる。
- 実学習済みSF policyの能力、他モデル/OS/CPU、GPU推論。未学習fixtureの成功から一般化しない。
- 製品結果自体のcontainer_usageはnull。今回の外部samplerを本実装へ取り込むかは別判断。
- Humanの実双方向wire量、Host GUI/daemon/Orchestratorの資源使用量、終了までの厳密なcontainer CPU/peak。
- 数時間の連続稼働、Docker daemon/OS再起動、ディスク障害。今回の再起動はOrchestratorプロセスのみ。
- 動画/Doom demoは未実装。物理Human・遠隔Gateway・提出物受付/ランキング・ランダムマップ生成は対象外。

Training/#13の実装・学習は行わない。依存分離とlockを維持した。
有料クラウド・課金API・GPU jobは起動しておらず、本タスク由来の稼働中有料資源はない。
