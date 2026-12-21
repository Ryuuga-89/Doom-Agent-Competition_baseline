# AGENTS.md — ViZDoom Agent Lab

このリポジトリで動作するAIコーディングエージェント向けの最上位指示。**既存ファイル・GitHub Issue・実際のコード/テストを確認してから作業すること。** 未実装のパスや機能を存在すると推定しないこと。

## 開発の進め方

1. Battle・Training・Web関連の独立uvプロジェクトへの分離を前提に作業する。
2. 対象Issueと作業範囲を合意する。**1 Issue = 1 PR**とし、Issue本文のDepends onを満たすものだけ実装する。
3. Paseo Workerは`git status`、対象Issueの全文、`README.md`、`docs/architecture.md`、既存テストを確認し、`main`をベースとする指定worktreeの作業ブランチで実装・検証する。
4. Paseo Workerは`main`向けのPRを作成し、`Closes #<issue-number>`、再現手順、結果、未検証事項、設計判断を記載してレビューに提出する。
5. PRはレビュー後にマージする。Paseo Workerはレビューで依頼された修正を同じPRに反映して再検証する。
6. ユーザーの変更を勝手に破棄しない。指示のないforce push、reset、branch削除、大規模パッケージ更新、課金リソース起動をしない。

## Worktreeのデータ境界

- checkoutと同じ階層の`data/input/`を共有入力として読み取り専用で使う。素材の生成・取得先には作業worktreeのrunディレクトリを使う。
- 永続出力は`data/output/<worktree-name>/<run>/`に置く。実行ごとに新しいrunを作り、既存のCLI引数や設定で入出力の絶対パスを明示する。
- コンテナに渡す共有入力は読み取り専用とし、永続出力の書き込み先は今回のrunに限定する。別worktreeの出力や`main`のcheckoutには書き込まない。
- PR引き継ぎ前に、作業で作った一時ファイルや環境をcheckoutから片付ける。パスの設定例は[Worktreeの入出力](docs/agent-workflow.md#worktreeの入出力)を参照する。

## アーキテクチャの絶対境界

Battle・Training・Human・Ingressは独立したPythonプロジェクトとする。各プロジェクトは独立した`pyproject.toml`・`uv.lock`・`.venv`を持つ。Humanブラウザ画面のnpm環境は`human/ui/`に置く。

```text
battle/      # ViZDoom対戦・評価・Docker/UDS・Orchestrator。学習基盤から独立。
training/    # Sample Factory / PyTorch / Expert / BC / RL / W&B
human/       # 試合・slot専用Human Agentとブラウザ画面
ingress/     # ホストの試合起動とHTTPS/WSSの入口
web/         # 旧Gateway互換コードと移行案内
docs/        # 公開契約・設計・検証記録
.github/     # PR・CI
```

- **battle → trainingのimport・パッケージ依存は禁止。**
- **battle → Human / Ingress / 旧Web Backend・Frontendの依存は禁止。** 信頼済みホストのCLIがBattleのMatchRuntimeとIngressを組み合わせる。
- Battle Server/Orchestratorに`sample_factory`、`torch`、`wandb`を導入しない。
- Sample FactoryモデルやAgent固有の推論依存は**Agent側実行イメージ/Adapter**に閉じ込める。Agentが通信するのは公開Game I/Oのみ。
- trainingからbattleの評価機能へは**公開CLI/API/プロトコル**を通じて接続する。Battle内部モジュールへの密結合は禁止。
- 共通Pythonライブラリを初めから作らない。契約は公開スキーマ・プロトコル文書で定義し、必要が生じてから軽量クライアントを検討する。
- Expertのprivileged情報をBattleの公開Observationへ混入させない。Referee情報は別管理。

## Battle Platformの確定要件

- Parent Issue: **#1**。実装ロードマップ：#3〜#12。
- Hostの**Match Orchestrator**がDocker Engineを操作する。**Docker-in-Docker禁止**。試合ごとにBattle Serverコンテナ1個＋独立Agentコンテナ2個を兄弟コンテナとして起動（Human参加時は該当AgentをHuman Clientに置換）。
- Humanの正式経路はMatchRuntimeが起動する試合・slot専用Human Agent。ブラウザはHTTPS/WSS Ingress経由で参加する。試合作成は信頼済みホストに限定し、Ingressの検証はループバックで行う。公開環境への接続は別途承認を得る。Web固有の設定はGame Profile・MatchConfig・公開UDS v1に入れない。
- ViZDoom 1v1：Host/Joinの2つの`DoomGame` / Doomエンジンを並行進行。1つを`advance_action`してからもう1つを逐次進める設計は禁止。
- Server↔Agentは**専用Unix Domain Socket**。Agentは`--network none`。Docker管理ソケット、他AgentのUDS、ゲーム内部通信ポートをAgentへ公開しない。
- **Game Profile**はゲームルール・実行設定・公開Observation/Action仕様を一括で確定させる。**Agent Profile**はAgent側の観測/行動Adapter。試合固有のseed等は**MatchConfig**に置く。
- 1 tic単位でゲームを進める。意思決定・観測更新はK ticごと。**Fast/Realtimeの壁時計pacingとDoomのticrate（原則35）は別概念。**
- プレイヤー別解像度：AI側は低解像度、人間側は高解像度のGame Profileを選択。相手がHuman/AIで**AI側の公開観測/行動契約を変えない**。
- 1試合の結果は機械可読で、学習基盤に非依存。初期状態のseed再現性を検証するが、Agent行動系列の完全再現は不要。
- 対戦基盤は学習を実行せず、提出物受付・環境ビルド・ランキング管理も担当しない。

## ツール・バージョン

- Python 3.12を基準とし、**各プロジェクトの**`pyproject.toml`/`uv.lock`を正とする。
- 学習側ピンは`training/`の`sample-factory[vizdoom]==2.1.1`、`torch==2.5.1`、`vizdoom==1.3.2`。PyTorch CPU indexを維持する。両プロジェクトともPython `>=3.12,<3.13`。
- uvの`uv lock`、`uv sync --locked`、`uv run`で管理し、依存を変更したらlockfileも更新・検証する。
- rootをcwdとしてBattleは`cd battle && uv sync --locked && uv run pytest`、Trainingは`cd training && uv sync --locked && uv run pytest`。rootの旧環境は使わず、各`.venv`を使用する。各READMEに詳細手順を記載。
- Trainingのローカル軽量テストは`training/`で`uv lock --check`、`uv sync --locked --only-group dev`、`uv run --locked --only-group dev pytest`。これはTorch/Sample Factoryのimportや学習実行の確認を代替しない。
- GPUを必須にせず、BattleはCPU実行。重い学習ジョブをBattleの検証に混在させない。Dockerを必要とするテストはK12で別途実行し、実行できなかった場合は未検証と明記する。
- WAD/ゲームデータを持ち込む場合はライセンスと再配布条件を確認する。

## ローカル検証方針（GitHub Actions廃止）

- GitHub ActionsのCIは使用しない。**K12ローカルテストの証拠とレビュー**をPRのマージ基準とする。
- Battle: `cd battle && uv lock --check && uv run --locked pytest -q && uv run --locked python scripts/export_contracts.py --check`。
- Trainingの軽量確認: `cd training && uv lock --check && uv run --locked --only-group dev pytest -q`。SF/Torchの実推論・モデル互換性は必要時にフル環境で別途検証する。
- 実Engine、Docker、Web Humanが関わるPRは、K12上で対応する統合試験を実施して証拠を保存する。Web Humanの変更はHumanのBackend・UI、Ingress、Headless Chromiumの実Docker試験を確認し、macOS Chromeの実機結果は対象コミットを明記する。skip/未実行を成功とみなさず、既存の隔離条件を維持する。
- PR本文にはGit SHA、試験条件・実行コマンド・pass/fail/skip、異常/回収の結果、未検証事項を記載する。

## PR提出基準

- 実装Issueの受け入れ条件とテストを満たす。
- 型・入力値・異常/タイムアウト・終了時cleanupを考慮する。
- 実測していない性能・同期・seed再現性・SF完全互換を「確認済み」と書かない。
- テスト結果（実行コマンド、pass/fail/skip）、実行環境、Git SHA、保留点をPR本文に記載する。
- 迷った場合は新しい抽象化を増やさず、Issueに必要な最小実装に留める。

詳細は [設計](docs/architecture.md)、[開発フロー](docs/agent-workflow.md)、[Trainingの方針](docs/training-guidelines.md)を参照。
