# Issue #11 — 並列Orchestrator検証

## 対象と環境

main `7ad4a77`（PR #23・Issue #10マージ済み）を起点に実装。
戦績・勝者は実測JSONからこの表を生成し、推測で補正していない。

機械可読な実測記録（`issue-11-results.json`）に全11条件、Human回帰6条件、既存Docker隔離回帰11条件、
ソース・WADのSHA-256、DockerイメージID、制限設定、終了状態、回収結果を保存。
冗長なコンテナログだけを省略し、元JSONのSHA-256を併記した。
全ソースhashと最終working tree、検証スクリプトhashを照合済み。

- Linux 7.0.0-42、Python 3.12.13、Docker 29.9.2、ViZDoom 1.3.2。
- 既存ssl2を使用。WAD/モデル/認証情報をコミットしていない。
- 通常予算：同時2試合・CPU 8相当・RAM 6 GiB。
- ServerはCPU 2・RAM 1 GiB、通常AgentはCPU 1・RAM 256 MiB。
  SFを含む正常試合では各AgentのRAMを1 GiBに設定。
- 全コンテナはnetwork none・private IPC・read-only・非root・専用UDS。
  Docker Compose/DinDは使用せず、ホストから兄弟コンテナを作成した。

## 並列完走と独立した結果

| Match | seed | 参加者 | tic | Runtime秒 | winner_slot | frag/death |
|---|---:|---|---:|---:|---|---|
| parallel-1 | 204 | Random / Random | 8400 | 14.597 | null | slot0=0/0, slot1=0/0 |
| parallel-2 | 307 | Random / SF fixture | 8400 | 23.964 | null | slot0=0/0, slot1=0/0 |
| parallel-3 | 410 | Random / Random | 8400 | 15.405 | null | slot0=0/0, slot1=0/0 |

参加者IDは試合ごとにleft-N/right-Nで一意。SFは既存互換性検証用の小さなcheckpoint fixtureであり、学習性能の評価ではない。
最初の2試合のServer稼働区間は**13.976122秒**重複した。
ホスト起動から結果・回収までの区間は14.848932秒重複。
3試合目は先行試合の結果・回収後に受付順で起動し、各試合の結果を別々に回収した。

CPU予算試験は同時実行上限2・CPU予算8に対し試合予約を4/6/4とし、
後続の軽い試合が先頭待ちを追い越さず、1→2→3の順で完走。
RAM予算試験は3 GiBに対し予約を1.5/3/1.5 GiBとし、同じ順で完走。
全開始・終了イベントで同時数・CPU・RAM予約上限を自動照合した。
Docker上の実制限もRuntimeのinspect検査を全コンテナで通過した。

## 障害分離・中断・再起動

| 条件 | 対象試合の分類 | 他試合・回収 |
|---|---|---|
| Agent OOM | oom（Docker OOMKilled=true） | 他試合8,400tic完走 |
| Agent応答停止 | agent_timeout | 他試合8,400tic完走 |
| Agent異常終了 | agent_crash | 他試合8,400tic完走 |
| 最初の観測後にAgent pause | agent_timeout | 他試合8,400tic完走 |
| 最初の観測後にServer kill | server_crash | 他試合8,400tic完走 |
| Orchestrator SIGTERM | interrupted | 起動中の両試合を回収 |
| OrchestratorだけSIGKILL | interrupted | 別プロセスで残存6コンテナを回収 |
| Orchestratorと両workerをSIGKILL | interrupted / orchestrator_restart | 別プロセスで残存6コンテナを回収 |

両方の再起動条件で`--recover`を2回実行し、コンテナ・resourcesの残りが0であることを確認。
前者は生き残ったworkerのPID同一性を照合して停止し、後者はworkerのcleanupが全く動かない状況から回収した。
pause/Server kill/再起動時には2つのServerが同時Runningで、PIDとslot別UDSのbind元が異なることも実測した。

全11条件で、各試合のコンテナ・UDSを含むresourcesが残っていないことをDockerとfilesystemの両方で照合した。
正常試合ではWorker/Engine/所有IPC残存0も確認。強制終了したServerのIPC/shmはprivate namespaceごと破棄される。
全条件を通して、所有外ラベルの監視用コンテナがRunningのまま保たれた。
検証用faultイメージと監視用コンテナは検証後に自分のIDだけを指定して削除した。

タイムアウト時に相手Agentが接続終了でexit 1となるケースを実測し、
それを根本のagent_timeoutからagent_crashへ誤分類しない回帰テストを追加した。
cleanup失敗時に新規起動を止め、他の実行中試合を継続すること、
所有ラベル不一致・Docker利用不能・PID再利用・曖昧なcreate timeoutも単体テストで確認した。

## Human / SF / 隔離の回帰

Xvfb/X11・XTestによる実キー/マウスイベントで、既存Human検証6条件を再実行した。
Human Clientは従来の起動コマンド・UDS v1・GameIOを維持し、親終了時kill設定だけを追加。
正常Human試合は640×480、AIは160×120、Realtimeで8,400ticを完走。
表示枚数・非ゼロ入力・フォーカス復帰・入力時刻計測も既存の検証条件を満たした。

| Human回帰条件 | reason | tic | winner_slot | frag/death |
|---|---|---:|---|---|
| ai_baseline | time_limit | 8400 | null | slot0=0/0, slot1=0/0 |
| normal | time_limit | 8400 | null | slot0=0/0, slot1=0/0 |
| escape | agent_error | 16 | null | slot0=0/0, slot1=0/0 |
| focus_timeout | agent_error | 183 | null | slot0=0/0, slot1=0/0 |
| disconnect | agent_error | 19 | null | slot0=0/0, slot1=0/0 |
| freeze | agent_timeout | 21 | null | slot0=0/0, slot1=0/0 |

全6条件でHuman・Worker・Engine・IPC・コンテナ・UDSの残存0。
SIGSTOPとSIGTERMの注入は、実際に所有Humanプロセスを識別して実施した。
親workerのSIGKILL時にHumanが残らないことは、実子プロセスによるLinuxの親終了通知テストでも検証した。
GUIをコンテナへ持ち込まず、Docker socket・ネットワーク・入力deviceの公開を増やしていない。

既存の`validate_sandbox.py`も最終イメージで再実行し、正常・不正Action・OOM・停止等の11条件が成功。
実際のホスト/相手側リスナーへの接続拒否、異GIDのUDS接続拒否、cgroupのCPU/RAM/PIDs制限、
namespace分離、Docker socket/他Agentパスの非公開、read-onlyも再確認した。

## 実行コマンドと検証結果

以下はbattle/をcwdとして実行。

```bash
uv run --locked pytest -q
# 279 passed, 18 skipped（Engine用環境変数未指定の統合テスト）
uv run --locked python scripts/export_contracts.py --check
# contract schemas and examples verified
uv run --locked python scripts/validate_orchestrator.py \
  --assets artifacts/scenario --sf-image vizdoom-sf-checkpoint:issue8 \
  --output artifacts/issue11-verified
# 全11条件成功
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' \
  env SDL_VIDEODRIVER=x11 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  uv run --locked python scripts/validate_human.py \
  --assets artifacts/scenario --server-image vizdoom-battle:issue11 \
  --random-image vizdoom-random-agent:issue11 --ai-image vizdoom-sf-checkpoint:issue8 \
  --output artifacts/issue11-human-verified
# 全6条件成功
uv run --locked python scripts/validate_sandbox.py \
  --assets artifacts/scenario --image vizdoom-battle:issue11 \
  --agent-image vizdoom-random-agent:issue11 --output artifacts/issue11-isolation.json
# 既存隔離回帰11条件成功
```

training/では`uv lock --check`成功、`uv run --locked --only-group dev pytest -q`は38 passed。
最初のsandbox内テストではUDS送受信が権限不足で失敗したため、許可されたホスト実行で再検証して上記結果を得た。
通常pytestのskipを実Engine検証成功とは数えていない。実Engineは上記Docker試合で別途実行した。
Battle/Trainingの依存・lockfile・Game Profile・公開契約を変更していない。
CIはdaemon不要pytestとDocker必須の専用jobに分離し、Docker権限不足を成功や黙ったskipにしない。
SF jobでも並列の正常3試合を実行する。

## 制約・未検証

- キューは有限バッチ/FIFOであり、評価API・ランキング・動的受付は対象外（Issue #12未着手）。
- クラッシュした試合の途中再開・未起動キューの自動再投入は行わない。state-dir内の実行資源を回収する。
- HumanのCPU/RAM予約は入場制御のみ。ホストGUIへのcgroup強制制限や複数Orchestrator間のホスト全体予算調停は行わない。
- Docker daemon自体の再起動、ホストOSの再起動、ストレージ障害は未実測。今回の再起動検証はホストOrchestratorプロセスの中断・再起動。
- 物理画面/キーボード・Wayland・人間による手動プレイ・遠隔Human Gatewayは未検証。Xvfbの入力時刻は物理表示遅延の保証ではない。
- 課金リソースは作成・変更していない。
