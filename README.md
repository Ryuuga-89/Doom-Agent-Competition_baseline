# ViZDoom Agent Lab

ViZDoomを題材に、独立した**対戦・評価基盤（Battle Platform）**と**ゲームAI学習基盤（Training Platform）**を開発するプロジェクト。

Battleは準備済みAI同士、人間とAI、人間同士の対戦を実行できます。人間はブラウザで操作します。

- **AI 同士の対戦・評価**は、準備済み Agent イメージを指定して実行できます。 [評価 CLI・Python API](docs/evaluation.md)
- **人間が参加する対戦**では、信頼済みホストが試合を起動し、ブラウザは試合・参加枠専用の URL と招待で参加します。 [Web Human Quickstart](web/README.md#quickstart)
- **AI の学習・基本評価**は、Training の標準 `doom_duel` 環境で実行できます。 [Training Quickstart](training/README.md#quickstart)
- **大会提出 ZIP**は、学習済み Sample Factory チェックポイントまたは独自 Python Agent から作成できます。 [提出形式と作成手順](docs/competition.md)

## アーキテクチャと責務

```text
ViZDoom-Agent-Lab/
├── battle/          # 独立した対戦エンジン（ViZDoom / UDS / Docker / Orchestrator）
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── src/vizdoom_battle/
│   └── tests/
├── training/        # 学習・Agent生成（Sample Factory / PyTorch / RL / BC / W&B）
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── src/vizdoom_training/
│   └── tests/
├── human/           # 試合・slot専用Human Agentとブラウザ画面（ui/のnpm環境）
├── ingress/         # ホストCLIとHTTPS/WSSの入口
├── web/             # 旧Gateway互換コードと移行案内
├── docs/            # アーキテクチャ・公開プロトコル・検証
├── .github/         # PRテンプレートなどGitHub管理ファイル
└── AGENTS.md        # AIコーディングエージェント向け開発ルール
```

Battle、Training、Human、Ingressは独立したuvプロジェクトです。Humanの単体ビルド・検証は [Human README](human/README.md) を参照してください。

- **Battle Platform**：準備済みAgentを1対1で対戦させ、Fast / Realtime、Human vs AI / Human vs Human、Game Profile・MatchConfig、Docker隔離実行、記録・評価を提供します。**Sample Factory / PyTorch / W&Bに依存しません。**
- **Training Platform**：標準 `doom_duel` で PPO/APPO、教師データ収集、Behavior Cloning、BC→RL と学習済みモデルの基本評価を実行できます。Battle での対戦評価と W&B は任意です。 [Training の方針](docs/training-guidelines.md)
- **独立 Agent 実行**：各 Agent コンテナ内に推論依存と **Agent Profile（観測/行動 Adapter）** を収めます。Battle Server から Agent 固有の実装へは依存しません。
- **対象外**：事前準備されていない外部提出物の受付・ビルド・ランキング運用は対象外です。

設計の詳細は [アーキテクチャ](docs/architecture.md) を参照してください。

## セットアップと検証（Python 3.12 / uv）

以下はそれぞれリポジトリ直下から実行します。Human 戦のセットアップは [Web Human Quickstart](web/README.md#quickstart) を参照してください。

```bash
cd battle
uv sync --locked
uv run python -c "import vizdoom_battle"
uv run pytest
```

```bash
cd training
uv sync --locked
uv run python -c "import vizdoom_training, sample_factory, torch"
uv run pytest
```

それぞれの依存は別々に管理します。**リポジトリ直下で `uv sync` しないでください。** ローカルで Battle を試すためだけに PyTorch や Sample Factory を導入する必要はありません。

- 環境は `battle/.venv` と `training/.venv` に作成されます。旧ルート直下の `.venv` が残っていても利用しません。
- Python は各プロジェクトとも `>=3.12,<3.13` に固定しています。依存を変更する場合は対象ディレクトリで `uv lock` を実行し、各 `uv.lock` を更新します。
- Training の軽量テスト（`uv sync --locked --only-group dev`）では PyTorch を入れず、フル環境の import や学習動作は検証しません。
- 実 Engine の統合テストは Linux の専用 `network=none` コンテナで実行し、通常の軽量テストと分離しています。

詳細は [Battle README](battle/README.md) と [Training README](training/README.md) を参照してください。

## 主なドキュメント

### 対戦基盤（Battle）
- [Battle README](battle/README.md) — セットアップ、実 Engine 同期検証、テスト実行手順
- [Game Profile・公開 I/O 仕様](docs/game-profiles.md) — Profile・MatchConfig・公開 Observation/Action と JSON Schema（AI 同士と Human 参加で AI 側の公開 I/O を共通化）
- [UDS プロトコル仕様](docs/uds-protocol.md) — 専用 Unix Domain Socket・バイナリ観測転送・Agent Runner
- [Match Controller](docs/match-controller.md) — 実 ViZDoom 2 Engine 並行進行・試合結果・異常停止
- [Docker 隔離 Runtime](docs/docker-sandbox.md) — 兄弟コンテナ起動・資源制限・異 UID の UDS 接続・回収
- [pacing 仕様](docs/pacing.md) / [実測記録](docs/validation/issue-9-pacing.md) — Fast/Realtime、K と解像度の独立設定、遅延時の方針
- [MatchRuntime](docs/match-runtime.md) — AI 同士・Human vs AI・Human 同士の 1 試合起動・準備制御・回収（[Human vs AI Python API](docs/match-runtime.md#独立-human-agent-を使う-human-vs-ai)）
- [Host Orchestrator](docs/orchestrator.md) — 複数試合の同時実行・CPU/RAM 予算・再起動回収
- [評価 API・結果契約](docs/evaluation.md) — 正式 `MatchResult` スキーマ、単一/反復評価 CLI・Python API、任意履歴

### 人間参加（Human / Ingress）
- [Web Human Quickstart](web/README.md#quickstart) — ホスト CLI 起動、ブラウザ参加、強制終了後の回収、旧 Gateway からの移行案内
- [運用・信頼境界](docs/human-operations.md) — 現行 Web Human のループバック運用条件と公開前の確認項目
- [Human README](human/README.md) / [試合固有 Human Agent 仕様](docs/human-container.md) — コンテナ内 UI・認証・入力制御
- [Ingress README](ingress/README.md) / [Human Ingress 仕様](docs/human-ingress.md) — ローカル HTTPS/WSS 経路・試合別ルートの登録と失効
- [旧 Gateway の検証記録](docs/validation/issue-51-web-human-audit.md) — 非推奨となった旧 Gateway 経路の監査記録

### 学習基盤（Training）と検証記録
- [Training Quickstart](training/README.md#quickstart) / [Training の方針](docs/training-guidelines.md) — 標準 `doom_duel` の RL / BC / BC→RL と基本評価
- [SF Agent Profile](docs/sf-agent-profile.md) — Sample Factory 2.1.1 `doom_duel` の Agent Profile・独立 Agent イメージ・CPU checkpoint 推論
- 主な検証記録：[2 Engine 同期](docs/validation/issue-3-sync.md) · [Training v1 評価](docs/validation/issue45/README.md) · [Web Human 統合検証](docs/validation/issue67/README.md)

## 開発参加・コントリビューション

- 動作環境：Python 3.12 / uv（学習側の固定版：Sample Factory 2.1.1 / PyTorch 2.5.1 / ViZDoom 1.3.2）
- 検証・実験時の入出力パスは、共有入力（`data/input/`）を読み取り専用とし、実行ごとの出力を独立した `RUN_DIR` に保存する運用を推奨します。 [パスの設定と実行例](docs/agent-workflow.md#worktreeの入出力)
- 開発時の境界ルール、PR 手順、AI コーディングエージェント向けの規則は [`AGENTS.md`](AGENTS.md) と [`docs/agent-workflow.md`](docs/agent-workflow.md) にまとめています。
