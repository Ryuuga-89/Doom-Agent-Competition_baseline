# Issue #44 BC から PPO/APPO を開始する

2026-12-20（JST）に K12 で検証。ベースは `5fda71a7637afe9f3b9a2d75b21989e299d4f34f`。Python 3.12.13、uv 0.12.0、Sample Factory 2.1.1、ViZDoom 1.3.2、PyTorch 2.5.1+cpu を使用しました。

## 初期化の境界

SF 2.1.1 の通常のチェックポイント復元は、モデルとともに Optimizer・環境ステップ・学習ステップを復元します。新規実験では、SF の Actor-Critic ファクトリーで標準モデルを組み立てた直後に、BC の方策側テンソルと観測正規化を設定します。その後の Optimizer 作成、学習進行、チェックポイント保存・復元は SF の Learner が担当します。 [SF Learner](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sample_factory/algo/learning/learner.py) · [SF ModelFactory](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sample_factory/model/model_factory.py)

共有構成では Encoder・コア・Decoder と行動出力を引き継ぎます。価値ヘッドとリターン正規化は新規状態です。Actor と Critic を分けた構成では Critic 側の専用 Encoder・コア・Decoder も新規に初期化する設計です。BC の設定と RL の設定の一致に加え、転送するテンソル名・形状・dtype を起動前に検証します。環境は標準 `doom_duel` の入力、7成分の行動、4 tic の frame skip に固定します。

## 実行結果

`training/` で lockfile と軽量・フルテストを確認しました。

```bash
uv lock --check
uv sync --locked --only-group dev
uv run --locked --only-group dev pytest -q
uv sync --locked
uv run --locked pytest -q
```

学習検証は K12 上の Ubuntu 24.04 コンテナで行いました。非 root、`--network none`、Training のソースと依存は読み取り専用、出力は実験専用の書き込み可能なディレクトリです。[#43 の BC 実測](../issue43/README.md) で作成したモデルを今回の検証領域にコピーし、[BC→RL の実行例](../../../training/README.md#bc-の重みから強化学習を始める) の初回起動と再開を実施しました。

| 確認 | 結果 |
| --- | --- |
| lockfile と依存復元 | 成功 |
| 軽量テスト | 3 passed、7 skipped（学習依存を使うモジュール） |
| フルテスト | 53 passed、4 skipped（既存の実対戦テスト） |
| SF Learner の初期化 | BC と行動 logits・RNN 状態が同条件で一致。初期の学習カウンターは 0、Adam は空の状態 |
| APPO の実チェックポイント（更新前） | BC から転送した24テンソルが完全一致。Critic とリターン正規化は同じ RL seed の新規モデルと一致。Adam は空で、両カウンターが 0 |
| 同期 PPO と非同期 APPO の初回 | 両方式とも 2 プレイヤーで更新4回、512環境ステップのチェックポイントを保存。Adam の更新回数は4回 |
| 標準 SF CLI から再開 | 両方式とも更新4回・512ステップを読み込み、更新7回・896ステップで保存。Adam の更新回数も7回。再開時は BC 元ファイルを実行ディレクトリ外に置いた |
| RNN なしの BC から同期 PPO | `--use_rnn=False --recurrence=1` で更新3回・384ステップのチェックポイントを保存 |
| 独立した初回 RL と BC | 標準 SF CLI による PPO と、#43 の BC CLI がそれぞれ学習・保存まで完了 |
| 異常系 | 不整合な正規化・RNN・活性化・frame skip とテンソル dtype を拒否。既存実験の設定を保持 |

同期・非同期の初回は `--train_for_env_steps=256`、再開は同じ実験名で `--train_for_env_steps=640` を指定しました。SF は更新後に終了条件を確認するため、保存時の累計は指定値を超えています。両方式で更新後の方策出力層の重みが BC の値から変化したことを確認しました。元の BC ファイルは初回起動で読み込み、再開は SF の RL チェックポイントを使いました。

検証コンテナは終了後に回収しました。GPU、勝率、長時間の学習性能、Actor と Critic を分けた構成での実対戦は未検証です。
