# Issue #41 doom_duel の Teacher と内部情報

2026-12-20（JST）に K12 で検証。ベースは `1b7dab3c1352103851e08e5d2742da1b266f2efd`。Python 3.12.13、uv 0.12.0、Sample Factory 2.1.1、ViZDoom 1.3.2 を使用しました。

## 標準設定で取得できた情報

各判断の直前に Sample Factory の `MultiAgentEnv.info()` を呼ぶと、各スロットの `VizdoomEnv.get_info_all()` が呼ばれます。これは ViZDoom の `DoomGame.get_state()` を使う Sample Factory 側のメソッドです。`PLAYER_NUMBER` はこの構成では 0、1 で、`reset()` と `step()` の観測配列と同じ順序でした。 [MultiAgentEnv](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sf_examples/vizdoom/doom/multiplayer/doom_multiagent_wrapper.py) · [VizdoomEnv](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sf_examples/vizdoom/doom/doom_gym.py)

| 情報 | 標準 `doom_duel` での結果 |
| --- | --- |
| 自分・相手の座標と向き | 両スロットから `POSITION_X`、`POSITION_Y`、`ANGLE` を取得。実エンジンの同スロットの変数と一致 |
| スロットと試合情報 | `PLAYER_NUMBER`、`PLAYER_COUNT`、`FRAGCOUNT`、`DEATHCOUNT` などを取得 |
| Depth・Labels | 標準設定では無効。`depth_buffer`、`labels_buffer`、`labels` は `None` |
| オブジェクト・セクター | 標準設定の `objects`、`sectors` は `None` |

座標と向きは付属の `ssl2.cfg` で宣言された変数です。相手の値は、同時点に相手側エンジンから得たスロット別の情報です。Depth・Labels、オブジェクト・セクターを有効化した場合のマルチプレイヤーでの取得可否は未検証です。 [標準 ssl2.cfg](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sf_examples/vizdoom/doom/scenarios/ssl2.cfg)

標準 Student 観測のキー・形状・型は `obs`（RGB `uint8[3,72,128]`）と `measurements`（`float32[23]`）です。行動は、選択肢数 `(3,3,8,2,2,2,21)` の7成分整数で、環境は4 tic ごとに判断します。追加情報は Teacher 用引数として渡します。エピソード終了時は Sample Factory が返す次エピソードの観測を使い、Teacher の状態もリセットします。

## 再現と結果

軽量チェックとフルテストは `training/` で実行しました。

```bash
uv lock --check
uv sync --locked --only-group dev
uv run --locked --only-group dev pytest -q
uv sync --locked
uv run --locked pytest -q
```

実エンジンのテストは、Ubuntu 24.04 の K12 検証コンテナで、非 root・`--network none`・読み取り専用のソースと環境・書き込み可能な実行ディレクトリの条件で実行しました。依存を復元済みの `training/` を指す `TRAINING_DIR` を用いて、ループバックだけを持つ名前空間内から以下を実行します。テスト用のファイルは実行ディレクトリに出力します。

```bash
uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.teacher --slot 1 --steps 16

VIZDOOM_TEST_MULTIPLAYER=1 \
  uv run --project "$TRAINING_DIR" --locked --no-sync pytest -q -s -p no:cacheprovider \
  --basetemp "$PWD/pytest" "$TRAINING_DIR/tests/test_teacher.py"
```

| 検証 | 結果 |
| --- | --- |
| lockfile と依存復元 | 成功 |
| 軽量チェック | 3 passed、4 skipped（学習依存を使うモジュール） |
| フルテスト | 40 passed、2 skipped（実マルチプレイヤーは別実行） |
| 標準設定の CLI | Teacher が slot 1 で16判断を実行、終了コード 0 |
| 実マルチプレイヤー | 4 passed。差し替え Teacher を slot 0 と slot 1 に置く2ケースを含む |

実マルチプレイヤーのテストでは、エピソード境界を短時間で通すため、標準 CLI と同じ `timelimit` 設定項目だけを `0.02` 分（42 tic）に変更しました。両スロットで、差し替え Teacher の操作が選んだ側だけに作用し、16判断分すべての Student 観測が同じスロット・tic のエンジン観測から再構成した値と一致しました。判断時の tic は両ケースとも `1, 5, …, 41, 1, 5, 9, 13, 17` でした。Teacher の `reset` は判断番号 0 と 11 の直前に呼ばれました。

初回の統合テストではテストコードが初期化前のエンジン参照を保持していたため失敗しました。初期化後に取得するよう修正し、両ケースを再実行しました。検証コンテナは終了後に回収しました。対戦結果による Teacher の強さは評価していません。
