# Paseo Workerの開発フロー

> この文書はリポジトリ開発者および自動コーディングエージェント（Paseo Worker）向けの作業規則です。利用者は [README](../README.md) と各サブプロジェクトの Quickstart を参照してください。実行時の入出力パス設定例は [Worktreeの入出力](#worktreeの入出力) にあります。

## 対象

- 対象は[対戦・評価基盤と学習基盤](architecture.md)。独立uvプロジェクトへの分離は完了済み。
- 各Issueの`Depends on`は、着手前に対象PRがmainへマージ済みであることを意味する。

## エージェントへの標準手順

1. 対象Issueと作業範囲を合意する。
2. Paseo WorkerはGitの状態、Issueの全文とParent/Depends on、`AGENTS.md`、`README.md`、`docs/architecture.md`、対象ソースと既存テストを確認する。`main`をベースとする指定worktreeと作業ブランチを使う。
3. Paseo Workerは合意した範囲で実装・検証する。設計判断と、Docker・GPU・実機・WAD等がなく確認できなかった項目を記録する。
4. Paseo Workerは作業で作った一時ファイルや環境をcheckoutから片付け、`main`向けに**1 Issue = 1 PR**を作成する。本文に`Closes #<issue>`、再現手順、結果、制限を記載してレビューに提出する。
5. PRはレビュー後にマージする。レビューで修正の依頼を受けたPaseo Workerは、同じPRに反映して再検証する。

## Worktreeの入出力

ソースをチェックアウトまたは展開したディレクトリの直下（`README.md` と `battle/` がある場所）で実行します。入出力パスの指定がある場合は、そのパスを使います。後続の実行例はこのシェルの変数を参照します。実験をやり直すときは新しいrunを用意します。

```bash
checkout=$(pwd -P)
data_dir="$(dirname "$checkout")/data"
export INPUT_DIR="$data_dir/input"
output_dir="$data_dir/output/$(basename "$checkout")"
mkdir -p "$output_dir"
export RUN_DIR
RUN_DIR=$(mktemp -d "$output_dir/run.XXXXXXXX")
```

`INPUT_DIR`は読み取り専用です。共有の学習済みモデルは`"$INPUT_DIR/training/model"`を参照します。共有済みのシナリオを使う場合は、`ssl2.cfg`と`ssl2.wad`を含むディレクトリの絶対パスを`ASSET_DIR`に設定してexportします。シナリオが用意されていなければ、そのrunの中に取得します。

```bash
export ASSET_DIR="$RUN_DIR/scenario"
(cd "$checkout/battle" && uv run --locked python scripts/fetch_ssl2.py "$ASSET_DIR")
```

各コマンドには既存のパス引数を渡します。例えばBattleの同期検証では第1引数が入力、第2引数が永続出力です。スクリプトはシナリオを読み取り専用、出力を今回のrun配下に限定してマウントします。

```bash
(cd "$checkout/battle" && bash scripts/run_sync_container.sh "$ASSET_DIR" "$RUN_DIR/sync")
```

Human のホスト CLI は元の実パスを使い、試合と Ingress の状態を永続 run に保持します。回収が済むまで元の状態ディレクトリを保持し、再起動後の回収にも同じパスを渡します。 [Human Quickstart](../web/README.md#quickstart)

従来の評価CLIとOrchestratorの状態には、Unixソケットのパス長制限に合わせて短いパスを使います。

```bash
state_ref=$(mktemp -d /tmp/v.XXXXXX)
ln -s "$RUN_DIR" "$state_ref/r"
export STATE_DIR="$state_ref/r/s"
```

テスト用キャッシュなどの一時生成物と過去の検証記録に出てくる`artifacts/`は、当時の再現手順に従います。

## ローカルテスト運用（GitHub Actions廃止）

GitHub Actions CIの自動ジョブは運用しない。**PRのマージ判断はK12ローカルテストの証拠とコードレビュー**による。

- Battle: `cd battle && uv lock --check && uv run --locked pytest -q && uv run --locked python scripts/export_contracts.py --check`。
- Training軽量: `cd training && uv lock --check && uv run --locked --only-group dev pytest -q`。SF/Torchのimportや推論は別途フル環境で確認する。
- 実Engine・Dockerが対象ならK12上で対応する`validate_*.py`や`run_sync_container.sh`を実施する。Web Humanが対象ならHuman Backend、UI、Ingress、Headless Chromiumと実Dockerを検証し、macOS Chrome実機は対象コミットと結果を別途記録する。 [Web Humanの自動検証](../web/README.md#自動検証)
- 各PRにGit SHA、実行環境、全コマンドとpass/fail/skip、異常系・cleanup・未検証事項を残す。skipや実行不能を成功扱いしない。
- 過去のActions実測結果は履歴資料として保持する。古い必須チェックがbranch protection/rulesetに残る場合はGitHub設定を別途変更する必要がある。

## PRレビュー観点

- Issueの受け入れ条件を満たすか。
- `battle/`から`training/`へのimport・依存がなく、Torch/SF/W&BがBattle側へ混入していないか。
- Game Profile / MatchConfig / Agent Profileの責務が混在していないか。
- Agentに余分なネットワーク・デバイス・ファイル・Dockerソケットへのアクセスを与えていないか。
- Host/Join worker同期がデッドロックしないか。異常系とtimeoutを扱っているか。
- ドキュメントに実行コマンド・テスト結果・未検証事項があるか。
- 過剰実装・無関係の依存更新・生成物/認証情報のコミットがないか。

## 初期ロードマップの経緯

初期ロードマップでは構造分離から着手し、対戦と評価の機能を実装した。Training v1 は別トラックで完了した。現行の入口は [ルート README](../README.md) を参照。

各プロジェクトのディレクトリで、それぞれの `uv.lock` を使って `uv sync --locked` を実行する。

## 公開用スナップショット

公開するコミットを指定して、空のディレクトリに書き出す。

```bash
git archive --format=tar "$SOURCE_COMMIT" | tar -xf - -C "$EXPORT_DIR"
```

`SOURCE_COMMIT` は承認済みのコミット、`EXPORT_DIR` は作成済みの空ディレクトリ。ルートの [`.gitattributes`](../.gitattributes) で、検証結果の要約、再現スクリプト、テストに必要なデータを収録する。生ログやテストに使わない測定ファイルは開発リポジトリで保管する。展開時に検証用の区分を記録し、開発側では全原本のmanifest、公開側では同梱データのmanifestをテストで照合する。

展開先から現行版を試す場合は [Battle](../battle/README.md)、[Web Human](../web/README.md#quickstart)、[Training](../training/README.md#quickstart) を参照する。過去の検証レポートの `commands.sh` は測定時の手順を記録した資料。取り組みによって当時のコミット履歴・参照ブランチ、保存済みの試行データ、準備済みのイメージを使う。

書き出し先で文書のリンク、公開範囲、各テスト、UIビルド、公開契約を確認する。新しい公開リポジトリを作る場合は、検証済みの書き出し先を新規Gitリポジトリとして初期化する。
