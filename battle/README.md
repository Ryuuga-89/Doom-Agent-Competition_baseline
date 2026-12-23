# Battle Platform

人間が参加する対戦は、独立Human Agentと [MatchRuntime](../docs/match-runtime.md) から実行できます。ホストの起動、ブラウザ参加、試合結果の確認は [Web Human Quickstart](../web/README.md#quickstart) を参照してください。

Python 3.12 / uv を使う独立プロジェクトです。Game Profile・MatchConfig・公開 I/O、専用 UDS 通信と Agent Runner、2 Engine 並行進行の Match Controller、兄弟 Docker コンテナ隔離 Runtime、pacing、並列 Orchestrator、評価 CLI/API、および 2 Engine 同期検証 PoC を含みます。

リポジトリ直下から:

```bash
cd battle
uv sync --locked
uv run python -c "import vizdoom_battle, vizdoom"
uv run pytest
```

`battle/.venv`と`battle/uv.lock`を使用する。Trainingのセットアップは不要。
実行依存はViZDoom 1.3.2とPydantic。pytestとJSON Schema検証用jsonschemaは開発用依存。
Sample Factory / PyTorch / W&BおよびTrainingを依存に追加しない。
Agent固有の推論依存はAgent側イメージで管理する。

依存変更時はこのディレクトリで`uv lock`し、`uv.lock`もレビュー・コミットする。
テストはCPUのみで実行でき、Dockerやゲーム起動を要求しない。

## Game Profileと公開I/O

Profile ID/versionからゲーム設定とslot別の公開I/Oを確定する。
`duel-ai-vs-ai@1.0.0`と`duel-human-vs-ai@1.0.0`のAI側契約は同じ。
両方K=1でHumanも毎tic新規操作可能とし、SFの23次元補助入力に必要な生変数を公開する。
SF向けの正規化・ベクトル生成はAgent側に置く。
試合固有のseed・参加者・イメージ・記録設定・SandboxPolicy参照はMatchConfigに置く。
Agent固有の観測/行動変換はBattle側には実装せず、Agentイメージ側に置く。
詳細とPython利用例は[Game Profile・公開I/O仕様](../docs/game-profiles.md)を参照。

このディレクトリでの検証:

```bash
uv run --locked pytest
uv run --locked python scripts/export_contracts.py --check
```

設定例・JSON Schemaは実装から生成し、ローカルテストで整合性を確認する。

## 専用UDSとAgent Runner

Agentごとに専用ディレクトリと1接続を使い、INITでGame Profile由来のI/Oを完全一致検証する。
24項目の公開測定値とRGB8_CHW画像をバイナリで送り、step・長さ・期限を検証する。
状態遷移・wire形式・RandomAgent起動方法は[UDSプロトコル仕様](../docs/uds-protocol.md)を参照。

```bash
uv run --locked pytest tests/test_protocol.py tests/test_transport.py tests/test_agent_session.py
```

このテストは2独立プロセスの並列通信と異常系を含む。Engine・Dockerは不要。
実際のコンテナ間のmount分離・別UIDの権限設定は[Docker隔離の検証記録](../docs/validation/issue-7-sandbox.md)を参照。

## Match Controller

Game Profileの設定をEngineへ適用し、独立Agentの両Actionが揃ってから
両Workerを毎tic並行進行する。Kの途中はActionを保持する。
終了理由・seed・進行tic数・frag/deathと異常をMatchResultで返す。

各例は[Worktreeの入出力](../docs/agent-workflow.md#worktreeの入出力)で設定した`ASSET_DIR`と、その実行用の`RUN_DIR`を使う。
Battle Server の Docker `runtime` は ViZDoom 1.3.2 の固定ソースに同期入力とデスマッチ開始点の修正を適用し、
wheel の実行ファイルと同じディレクトリへ `vizdoom-battle` を配置する。通常の Battle はこの修正版を既定で選ぶ。

`battle/` でイメージをビルドしてから、実 Engine 統合と固定入力・初期スポーン・自動復活の回帰を実行する。

```bash
docker build --target runtime -t vizdoom-battle:local -f docker/Dockerfile .
export BATTLE_TEST_IMAGE=vizdoom-battle:local
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/engine-patch-tests" match-engine-patch-tests
# 新しいrunを作成してRUN_DIRを更新してから実行
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/controller" controller
```

配布用の `runtime` と派生イメージには、修正版の実行ファイル `vizdoom-battle`、wheel の Python bindings とゲームデータを同梱する。元の wheel 実行ファイルはインストール時に SHA-256 を記録して削除するため、`vizdoom.exe_path` が示すファイルはイメージ内に存在しない。Battle は `BATTLE_VIZDOOM_PATH` または既定の隣接 `vizdoom-battle` を使い、元の実行ファイルと同一のコピーを拒否する。

`match-engine-patch-tests` は実Engine統合と異常系テストを、`controller` は標準Profileの8400 tics試合を実行する。
素材の準備は下記PoCと共通。Agentは同じ検証container内の別プロセスで動く。
設計・制約・直接CLIは[Match Controller](../docs/match-controller.md)、
戦闘とcleanupの実測は[検証記録](../docs/validation/issue-6-match.md)を参照。

ループバック専用名前空間でローカルハーネスを直接使う場合は、同版の `vizdoom.pk3` と
実行時ライブラリを利用できる修正済みバイナリの絶対パスを `BATTLE_VIZDOOM_PATH` に指定できる。
この指定は同梱の修正版より優先する。修正版が見つからないとき、指定先を実行できないとき、
または実行ファイルの内容が wheel 同梱の上流版と一致するときは、対象パスと利用手順を示して試合開始前に停止する。
正式評価では起動失敗の詳細を `state-dir/jobs/<id>/result.json` の `runtime.logs` にある Server ログで確認できる。 [評価の結果ファイル](../docs/evaluation.md#matchconfigと呼び出し)

## 2 Engine同期の技術検証

通常の`uv run pytest`は、シナリオ未指定なら実Engineテストをskipする。
実Engine試験はLinux / Docker / uv管理Python 3.12を使い、専用の
`network=none`名前空間で行う。通常のホストネットワークではPoCの起動を拒否する。
標準のDocker Engineはホスト側で動作させ、Docker-in-Dockerは使わない。

以下はリポジトリrootから実行する（ネット接続は素材取得とイメージ取得時のみ）:

```bash
cd battle
uv sync --locked
# 各コマンドの前に、その実行用の新しいRUN_DIRを用意する
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/tests" tests
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/measurements" measure
# 異解像度の単一試合
bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/container"
```

ローカルの既存`ssl2.cfg`/`ssl2.wad`を含むディレクトリも第1引数に指定できる。
外部WADはGitに含めず、素材取得元・SHA-256は検証記録を参照。
シナリオは信頼された入力として扱う。Battleへ学習用依存を入れる必要はない。

比較用の同期 PoC は wheel 同梱の上流版を明示して起動する。
コンテナはUbuntu 24.04、非root、read-only、private IPC、loopbackのみ、
64 MiB共有メモリを使う。PoC用にホストのuv PythonとBattle環境をread-onlyで参照する。
移植可能な製品用イメージの実装ではなく、Linuxのuv管理Python配置を前提とする。
`POC_SHM_SIZE=16m`などで共有メモリ容量を変更できる。
コンテナがなくてもloopbackのみのLinux network namespace内なら、次で直接実行可能:

```bash
uv run --locked python -m vizdoom_battle.sync_poc \
  --scenario "$ASSET_DIR/ssl2.cfg" --resolutions 160x120 640x480 \
  --ticks 2100 --output "$RUN_DIR/result.json"
```

`--fault stall` / `exit` / `init-stall`で期限付き終了を検証する。
異常系はJSONへ`ok=false`・原因・cleanup結果を記録し、終了コード1を返す。
位置・体力等の内部値は検証専用の記録であり、Agent向け公開観測の定義ではない。
実測結果・制約は[同期検証記録](../docs/validation/issue-3-sync.md)を参照。

## Human 参加と関連仕様

- **Human 参加**：Human（640×480）対 AI（160×120）、または人間同士を Realtime 35 tic/s・K=1 で実行します。MatchRuntime が各 Human slot のコンテナを起動し、共有 Ingress が各 slot の Web UDS に中継します。標準 8,400 tic の試合用に Runtime の `wall_seconds` は既定 360 秒です。 [起動と検証](../web/README.md#quickstart)
- **Docker 隔離 Runtime**：起動・SandboxPolicy・実機検証の手順は [Docker 隔離 Runtime](../docs/docker-sandbox.md) を参照してください。
- **pacing と解像度**：Fast/Realtime・K・個別解像度の仕様は [pacing 仕様](../docs/pacing.md)、性能測定と制約は [実測記録](../docs/validation/issue-9-pacing.md) を参照してください。
- **Sample Factory Agent 連携**：Training 側の独立イメージを準備して参加できます。Battle 環境への SF/PyTorch の追加は不要です。 [Agent Profile 仕様](../docs/sf-agent-profile.md) · [検証結果](../docs/validation/issue-8-sf.md)
- **MatchRuntime**：AI vs AI や Human 戦の 1 試合を準備・実行・停止するホスト向け CLI と Python API は [MatchRuntime](../docs/match-runtime.md) を参照してください。
- **Host Orchestrator**：複数試合の同時実行・CPU/RAM 予算・再起動回収は [Host Orchestrator](../docs/orchestrator.md) を参照してください。
- **評価 API**：試合結果の正式スキーマ、単一/反復評価 CLI・Python 公開 API と任意履歴は [評価 API](../docs/evaluation.md) を参照してください。
- **ルールベース Agent の実交戦検証**：標準 ssl2/MAP01 で公開 RGB と許可 measurement のみを使う検証記録は [実交戦検証記録](../docs/validation/issue29/README.md) を参照してください。
