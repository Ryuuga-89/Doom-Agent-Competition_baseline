# Issue #42 教師データの収集・保存・再読込

2026-12-20（JST）に K12 で検証。ベースは `259e6ede80499e61b6c1511322aba2d453204f93`。Python 3.12.13、uv 0.12.0、Sample Factory 2.1.1、ViZDoom 1.3.2、NumPy 1.26.4 を使用しました。

## 保存方式

画像・測定・行動と時系列情報を、名前付きの型付き配列として、圧縮 NumPy アーカイブ `.npz` 1ファイルに保存します。JSON を使うのは、版・環境・試合条件を記録するスカラーのメタデータだけです。既存の NumPy で配列の形状と型を保って保存・読込でき、データ保存用の依存を追加せずに済みます。1ファイルは1スロット・1回の収集分で、配列はファイル単位でメモリに載せます。 [NumPy の圧縮アーカイブ仕様](https://numpy.org/doc/1.26/reference/generated/numpy.savez_compressed.html)

Collector は、再利用される Sample Factory の観測バッファを決定時点でコピーします。Teacher がその時点で返し、実際に環境に渡した7成分行動を同じ行に保存します。Teacher 専用のスロット情報は、観測配列やメタデータに記録しません。`episode_end` は Sample Factory と同じ両スロット終了条件で立ち、その次の行があれば新しいエピソードの step 0 になります。

Sample Factory 2.1.1 の worker 生成時の規則に従い、今回の設定でエンジンに渡る seed を slot 0、1 の順で `[0, 1]` と記録します。 [Sample Factory の初期化コード](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sf_examples/vizdoom/doom/multiplayer/doom_multiagent_wrapper.py)

## 実行と結果

`training/` で lockfile、軽量テスト、フル環境を確認しました。

```bash
uv lock --check
uv sync --locked --only-group dev
uv run --locked --only-group dev pytest -q
uv sync --locked
uv run --locked pytest -q
```

実対戦は、K12 上の Ubuntu 24.04 コンテナで実施しました。ループバック専用の `--network none`、非 root、Training のソース・依存は読み取り専用、出力は試行専用ディレクトリです。依存を復元済みの `training/` を指す `TRAINING_DIR` を用い、書き込み可能な試行ディレクトリで次を実行しました。

```bash
uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.collect_teacher \
  --slot 1 --steps 16 --timelimit 0.02 --output "$PWD/demonstrations.npz"

VIZDOOM_TEST_MULTIPLAYER=1 \
  uv run --project "$TRAINING_DIR" --locked --no-sync pytest -q -s -p no:cacheprovider \
  --basetemp "$PWD/pytest" "$TRAINING_DIR/tests/test_teacher_dataset.py" "$TRAINING_DIR/tests/test_teacher.py"
```

| 検証 | 結果 |
| --- | --- |
| lockfile と依存復元 | 成功 |
| 軽量テスト | 3 passed、5 skipped（学習依存を使うモジュール） |
| フルテスト | 42 passed、4 skipped（実マルチプレイヤーは別実行） |
| 実マルチプレイヤーと Teacher 回帰 | 8 passed。新しい実対戦ケース2件を含む |
| CLI から収集・別プロセスで再読込 | slot 1 の16判断を保存。画像 `(16,3,72,128)`、測定 `(16,23)`、行動 `(16,7)` を確認。読込プロセスでは Sample Factory と ViZDoom を import せずに完了 |
| 既存出力と書き込み失敗 | 同名で再実行すると終了コード 2 で、既存ファイルに変化なし。書き込み失敗を模擬したテストでも完成ファイルと一時ファイルは残らなかった |

実対戦では Teacher を slot 0、slot 1 に置いた各試行で、各16判断の画像と補助入力が Teacher に渡った値に一致し、行動ラベルがエンジンに渡した同じスロットの行動と一致しました。対戦相手を移動する実装に差し替え、Teacher と対戦相手の初回リセットとエピソード切り替えを確認しました。両試行の境界は行番号10で、次の行から新しいエピソードの step 0 です。再読込した全配列とメタデータは保存前と一致しました。

検証コンテナは終了後に回収しました。大量データの処理性能、長時間学習、複数試合間の軌跡再現性は未検証です。
