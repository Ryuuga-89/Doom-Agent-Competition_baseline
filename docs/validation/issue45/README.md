# Issue #45 3方式の学習と Training 単独評価

2026-12-20（JST）に K12 で検証。ベースは `640c55d739fe0b3b52a60a25966806065ec648d6`。Python 3.12.13、uv 0.12.0、Sample Factory 2.1.1、ViZDoom 1.3.2、PyTorch 2.5.1+cpu を使用しました。

## 評価の方法

SF の `enjoy_vizdoom` は、実験ディレクトリのポリシーを読み込み、1つのモデルを両スロットに適用して平均報酬などを表示します。3方式共通の比較には、BC のチェックポイントを直接指定し、対戦相手・スロットを固定して各エピソードを記録する必要があります。そのため、同じ SF の `doom_duel`、報酬、終了フラグを使い、既存の `CheckpointPolicy` で推論する薄い評価 CLI を追加しました。 [Sample Factory の ViZDoom 評価](https://www.samplefactory.dev/09-environment-integrations/vizdoom/) · [SF 2.1.1 の評価処理](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sample_factory/enjoy.py)

frag・death は SF のステップ情報を記録します。終了 tic に状態を取得できない場合、SF は以前に取得した値を返します。報酬は SF の shaping を含むステップ報酬の合計です。判断上限で打ち切ると `end_reason` は `decision_limit` になります。 [SF 2.1.1 の ViZDoom ステップ処理](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sf_examples/vizdoom/doom/doom_gym.py)

## 学習から評価までの実測

[Training Quickstart](../../../training/README.md#quickstart) の RL・BC・BC→RL を、新しい出力ディレクトリで順に実行しました。K12 上の Ubuntu 24.04 コンテナは非 root、`--network none`。Training のソース・依存は読み取り専用で、試行専用ディレクトリにログ・データセット・チェックポイント・JSON を保存しました。

| 方式 | 入力と学習結果 |
| --- | --- |
| RL | 標準同期 PPO を seed 42 で開始し、更新4回・512環境ステップの SF チェックポイントを保存 |
| BC | Teacher の44判断を新規収集し、学習33判断・検証11判断で5 epoch。学習損失は 9.554443 → 0.556355、検証損失は 9.495774 → 4.213940。BC チェックポイントを保存 |
| BC→RL | 同じ試行で作成した BC モデルから seed 7 の同期 PPO を開始し、更新4回・512環境ステップの SF チェックポイントを保存 |

3方式で生成したモデルを同じ [評価コマンド](../../../training/README.md#学習済みモデルを同じ条件で評価する) に渡しました。評価対象は slot 0、相手は乱数で行動する slot 1。相手の seed は順に 42、43、試合時間は 0.05 分、判断上限は64です。各方式とも26判断で2エピソードが終了しました。

`[0, 1]` は当時の評価 JSON が `player_seeds` に記録した計算値です。この試行で実際に `DoomGame` に適用された初期 seed は未確認です。 [現行評価の seed の扱い](../../../training/README.md#学習済みモデルを同じ条件で評価する)

| 方式 | slot 0 の SF 報酬（相手 seed 42 / 43） | slot 1 の SF 報酬（相手 seed 42 / 43） |
| --- | ---: | ---: |
| RL | 0.1550 / 0.1442 | 0.1884 / 0.1475 |
| BC | 0.0420 / 0.0420 | 0.1518 / 0.1830 |
| BC→RL | 0.0420 / 0.0420 | 0.1884 / 0.1475 |

この短い試行では両プレイヤーの frag・death はすべて 0 でした。各評価 JSON のモデル設定とチェックポイントの SHA-256 を、生成ファイルと照合しました。追加で BC を slot 1・無操作の相手・上限2判断で2エピソード評価し、両方の打ち切りを確認しました。

## 回帰検証

`training/` で実行しました。

```bash
uv lock --check
uv sync --locked --only-group dev
uv run --locked --only-group dev pytest -q
uv sync --locked
uv run --locked pytest -q
```

| 確認 | 結果 |
| --- | --- |
| lockfile と依存復元 | 成功 |
| 軽量テスト | 3 passed、8 skipped（学習依存を使うモジュール） |
| フルテスト | 56 passed、4 skipped（Teacher・Collector の実対戦は別実行） |
| 実対戦の回帰 | `VIZDOOM_TEST_MULTIPLAYER=1` で Teacher・Collector のテストを実行し、8 passed |
| 評価の境界 | 両役割と終了フラグ、判断上限、反復 seed、既存レポートの保持を確認 |

コンテナは回収済みです。今回の比較は短い CPU 試行です。勝率、長時間の学習性能、GPU、W&B 接続、多数 seed での統計評価は未検証です。
