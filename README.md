# ViZDoom Agent Lab

**Doom Agent Competition** の参加者配布用リポジトリです。ViZDoom（1 対 1 デスマッチ）向けの独立した **対戦・評価基盤（Battle Platform）** と **ゲーム AI 学習基盤（Training Platform）** を提供します。

## Doom Agent Competition に参加する（まずやること）

初見の方は、まず **[大会ガイド（参加者向け）](docs/participant-guide.md)** と **[提出形式と ZIP の作り方](docs/competition.md)** を確認してください。参加から結果閲覧までの手順は次の 4 ステップです。

1. **参加登録する** — 大会の公式案内に記載された登録用 Google Forms から、自分の **traQ ユーザー名**（`@` なし・完全一致）を送信します（登録締切：**2027-01-09(土) 00:00 JST**、開始時刻・フォーム URL は公式案内を参照）。登録後、traQ DM で **個別提出フォルダ** が届き、**別の traQ DM** で **結果サイトの認証情報** が届きます。
2. **Agent を作成し、ローカルで確認する**
   - **Sample Factory で学習して提出する**：[Training Quickstart](training/README.md#quickstart) → [Sample Factory のチェックポイントを提出する](docs/competition.md#sample-factory-のチェックポイントを提出する)
   - **独自 Python Agent を実装して提出する**：[独自 Python Agent を提出する](docs/competition.md#独自-python-agent-を提出する) · [公開 Game I/O・行動仕様](docs/game-profiles.md)
   - **手元で AI 同士・人間対 AI を対戦させる**：[評価 CLI・Python API](docs/evaluation.md)（[大会の正式条件](docs/evaluation.md#大会の正式条件で実行する)） · [Web Human Quickstart](web/README.md#quickstart)
3. **ZIP を提出して 2 段階検証の合格を確認する** — 個別提出フォルダに評価してほしい `.zip` を **1 つだけ** 置きます（毎分確認）。形式検証合格 DM の配送確認から **5 分間の取り下げ猶予** を経て動作検証（1 人 1 評価回あたり最大 5 回）が行われ、受理・不合格の結果が traQ DM で届きます。
4. **日次評価・最終評価の結果を閲覧する** — 評価完了後に参加者向け traQ チャンネルへ届く速報のリンクから結果ページへアクセスし、別 DM で届いた Basic 認証情報で順位表・リーグ戦表・対戦明細を確認します。

### 日程・ルールの要点（すべて JST）

- **提出受付**：2026-12-25(金) 01:00 〜 2027-01-09(土) 22:00 JST（12/25・12/26・1/9 は評価予定なし）。
- **日次評価（全 13 回）**：2026-12-27(日) 〜 2027-01-08(金) の毎日 00:00 開始予定（提出締切は前日 22:00 JST、固定 1 seed・席入れ替え各組 2 試合）。
- **最終評価（1 回）**：2027-01-10(日) 00:00 開始予定（最終 ZIP 締切は **2027-01-09(土) 22:00 JST**、非公開 3 seed・席入れ替え各組 6 試合）。**日次評価の順位・勝点は最終評価に通算されず、最終評価の結果のみで最終順位が決まります。**
- 動作検証回数を消費しない条件、締切採用と前回採用版の引き継ぎ、障害時の日次見送り／最終再開、勝点・タイブレーク・同順位・順位なし、運営担当 `ryuuga89` への連絡方法は **[大会ガイド（参加者向け）](docs/participant-guide.md)** にまとめています。

---

Battleは準備済みAI同士、人間とAI、人間同士の対戦を実行できます。人間はブラウザで操作します。

- **AI 同士の対戦・評価**は、準備済み Agent イメージを指定して実行できます。 [評価 CLI・Python API](docs/evaluation.md)
- **人間が参加する対戦**では、信頼済みホストが試合を起動し、ブラウザは試合・参加枠専用の URL と招待で参加します。 [Web Human Quickstart](web/README.md#quickstart)
- **AI の学習・基本評価**は、Training の標準 `doom_duel` 環境で実行できます。 [Training Quickstart](training/README.md#quickstart)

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

### 大会参加（Doom Agent Competition）
- [大会ガイド（参加者向け）](docs/participant-guide.md) — 大会日程（JST）、参加登録、traQ DM・チャンネル通知、2 段階検証、日次・最終評価、勝敗・順位・結果閲覧
- [提出形式と ZIP の作り方](docs/competition.md) — ZIP 形式、Sample Factory / 独自 Python Agent の梱包例、大会の対戦条件、ベンチマーク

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
