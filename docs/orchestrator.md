# Host Match Orchestrator

有限バッチ実行CLI。ホストのDocker CLI経由でEngineを操作し、ComposeやDinDを使わない。
外部評価向けの正式結果・CLI/APIは[評価API](evaluation.md)を使う。
このCLIは内部診断と回収用。ランキング管理は担当しない。

## 実行

Battleの環境だけで実行できる。既存Docker Runtimeと同じprepared image・Game Profile・MatchConfigを使う。
リポジトリ直下で[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定してから実行する。WADのライセンスは[Docker Runtime](docker-sandbox.md)を参照する。

```bash
cd battle
uv sync --locked
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue11 .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:issue11 .
uv run --locked python -m vizdoom_battle.orchestrator \
  --batch ../docs/examples/parallel-batch.json \
  --limits ../docs/examples/orchestrator-limits.json \
  --assets "$ASSET_DIR" --server-image vizdoom-battle:issue11 \
  --state-dir "$STATE_DIR"
```

`--batch`は`{"match": MatchConfig, "policy": SandboxPolicy}`の配列。policy省略時はdefault-cpu。現行のHuman戦は[MatchRuntime](match-runtime.md)経由で[独立 Human Agent](human-container.md)を起動する。非推奨の旧Gateway経路では、試合専用のGateway IPCを `web_human_socket` として指定する。 [旧Web Human Agent仕様](web-human-agent.md)
同一バッチ内のmatch_idは一意でなければならない。policy参照、Profile、Realtime期限と予算を起動前に検証する。
state-dirは同一ユーザー所有・permission 0700であること。存在しなければ作成する。
UDSのパス長制約のため短いパスを使用する。rootユーザーでの実行は禁止。
再起動回収までstate-dirを保持し、共有・編集しない。ホスト再起動をまたぐ運用では一時領域の自動消去にも注意する。

## 予算・待ち行列・状態

- `max_concurrent`、`cpus`、`memory`（bytes）は同時に予約できる上限。
- Serverは常にCPU 2、RAM 1 GiBを予約し、Dockerにも同じ上限を適用する。
- AIは各policyのCPU/RAMを予約し、同じ上限を独立コンテナへ適用する。CPUはコア相当の時間割当であり、専有コアではない。
- コンテナ版Human Agent（[MatchRuntime](match-runtime.md)経由）はCPU 1/RAM 512 MiBを予約し、独立コンテナへ上限を適用する。非推奨の旧Gateway経路（ホスト子プロセス）も入場制御用にCPU 1/RAM 512 MiBを予約し、cgroupによる強制制限は試合コンテナに適用する。
- FIFO（受付順）で起動する。先頭が予算待ちなら後続の軽い試合も追い越さない。単独でも予算を超える試合はバッチ全体の起動前に拒否する。
- 予算は起動準備から結果・cleanup確認まで保持する。回収を確認できないときは新規受付分を失敗扱いにし、他の実行中試合は継続する。
- `queued → starting → running → cleaning → succeeded/failed`。中断時の待機試合は`cancelled`。
  runningはServerのUDS準備と参加プロセスの起動を表す。Engine初期化・Agent handshakeの成功保証ではない。
- 各試合は独立ホストworkerプロセス。Server readiness、Server終了、wall期限を監視し、Agent応答期限は既存Match Controllerが管理する。
  worker自体が停止した場合にも、policyのwall期限＋120秒でkillして回収する。追加120秒はDocker操作・終了処理の猶予。

資源制限は試合コンテナの割当を対象とし、Docker daemonやOrchestrator自身のホスト使用量は含めない。
物理CPU/RAMの自動検出・ホスト全体の予約調停は行わない。複数のstate-dirを運用する場合、合計予算は運用者が配分する。

`status.json`は現在の待ち/実行/終了一覧、`events.jsonl`は追記式の状態遷移、`batch.json`は今回の結果一覧。
試合ごとの`jobs/<random-id>/request.json`、`result.json`、`worker.log`も保持する。
結果にはmatch_id・seed・参加者、既存MatchResult、Docker設定・状態と回収結果を含む。
`failure_class`は`oom`、`server_crash`、`agent_timeout`、`agent_crash`、`wall_timeout`、
`server_timeout`、`interrupted`、`worker_crash`、`cleanup_error`等。元の`reason`と失敗slotも保持する。
OOMはDockerの`OOMKilled`で判断し、単なるexit 137と区別する。
タイムアウトに伴って正常な相手Agentが接続終了でexit 1となっても、原因分類はagent_timeoutを保持する。
CLIの終了コードは全試合成功時0、失敗を含む場合1。Docker利用不能・権限不足も成功にはしない。

## 所有と再起動後の回収

全コンテナに`vizdoom.owner`（state-dir固有）、`vizdoom.match`、`vizdoom.runtime`（試行固有）のラベルを付与。
Docker createより前に所有記録を原子的に保存する。ServerとAgentは兄弟コンテナで、各Agentは自分のUDSしかmountしない。
試合固有の`resources/`配下に設定、slot別UDS、Server出力を置く。Dockerのprivate IPC/shmはコンテナ単位。
正常終了時は既存EngineのIPC回収を検証し、強制終了時はprivate IPC namespaceをコンテナとともに破棄する。

```bash
uv run --locked python -m vizdoom_battle.orchestrator --state-dir "$STATE_DIR" --recover
```

同一state-dirの二重実行はOSのファイルロックで拒否する。新しいバッチの開始前にも自動回収する。
回収は記録されたホストworker/Humanを停止し、3ラベルすべてを満たすコンテナだけを再照合して削除する。
削除対象は不変のDocker ID。名前の再利用や他試合のラベルには依存せず、ホスト全体のpruneは行わない。
PIDは起動時刻・UID・OS boot IDまで照合し、再利用されたPIDを停止しない。
Web Human AgentにはLinuxの親終了時killも設定し、PIDを記録する前にworkerがSIGKILLされた場合もAgentを終了させる。

Docker daemonから不在を確認できなければ、回収成功とは扱わずbind元を保持する。
コンテナの不在を確認してからその試合のresourcesだけを削除する。
再実行しても安全に同じ記録を確認する。成果物と所有記録は削除しない。
中断された実行試合には`orchestrator_restart`の失敗結果を記録する。試合の再実行・途中再開は行わない。
クラッシュ時に未起動だったキューの自動再投入は行わず、再実行は元バッチを運用者が指定する。

## 検証

```bash
uv run --locked pytest
uv run --locked python scripts/validate_orchestrator.py \
  --assets "$ASSET_DIR" --output "$RUN_DIR/orchestrator"
# 既存SF prepared imageがある場合は --sf-image vizdoom-sf-checkpoint:issue8 を追加
```

検証スクリプトはDocker infoで利用可否を検査し、利用不可・権限不足を失敗にする。
通常pytestはdaemon不要。Docker統合はDocker Engineが利用可能なLinuxホストで上記スクリプトを実行する。
全条件で所有外の監視用コンテナを稼働させ、削除・停止されていないことを確認する。
実測と未検証事項は[Issue #11検証記録](validation/issue-11-orchestrator.md)を参照。
