# Issue #40 標準 doom_duel の CPU 学習と再開

2026-12-20（JST）に K12 で実施。検証したランタイムと lockfile はベースコミット `d3da2b04527f501a76985132f61feb8a58431f3d` のものです。Python 3.12.13、uv 0.12.0、Sample Factory 2.1.1、PyTorch 2.5.1+cpu、ViZDoom 1.3.2 を使用しました。

## 軽量チェックとフルテスト

`training/` で実行しました。フルテストの一時ファイルは検証用ディレクトリに出力しました。

```bash
uv lock --check
uv sync --locked --only-group dev
uv run --locked --only-group dev pytest -q
uv sync --locked
OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 uv run --locked pytest -q
```

lockfile チェックと依存復元は成功。軽量チェックは **3 passed、3 skipped**（学習依存を必要とする3モジュール）、フルテストは **38 passed、skip なし**。

## PPO/APPO の開始と再開

[RL Quickstart](../../../training/README.md#cpu-で最初の-rl-学習を実行する) の開始・再開コマンドを使いました。PPO と APPO は別の新規実行ディレクトリで開始し、それぞれ同じディレクトリと実験名を使って再開しました。APPO では開始時の `--serial_mode=False --async_rl=True` を指定しました。

実行環境は K12 上の Ubuntu 24.04 コンテナ（Docker Engine 29.9.2）です。OpenCV が使うシステムライブラリ `libgl1`、`libglib2.0-0t64`、`libgomp1` を入れ、ホストで復元済みの Training 環境を読み取り専用でマウントしました。各実験専用の出力を `/run-output` にマウントし、作業ディレクトリと `--train_dir` に使いました。`TMPDIR` は `/run-output/tmp` です。

コンテナは `--network none`、非 root、ルートファイルシステム読み取り専用、CPU 上限 2 コア、メモリ上限 2 GiB で実行しました。コンテナ内のインターフェースはループバックのみでした。両プレイヤーが初期化され、ログに `Total players: 2` が出ました。Sample Factory が報告した空間と設定は以下のとおりです。

| 項目 | 実測値 |
| --- | --- |
| 画像 | RGB `uint8[3,72,128]` |
| 補助入力 | `float32[23]` |
| 行動 | `Tuple(Discrete(3), Discrete(3), Discrete(8), Discrete(2), Discrete(2), Discrete(2), Discrete(21))` |
| frame skip | 4 tic |

| 実行 | 終了コード | 保存時の更新回数 | 保存時の累計環境ステップ |
| --- | ---: | ---: | ---: |
| 同期 PPO 開始（目標 256） | 0 | 4 | 512 |
| 同期 PPO 再開（目標 640） | 0 | 7 | 896 |
| 非同期 APPO 開始（目標 256） | 0 | 4 | 512 |
| 非同期 APPO 再開（目標 640） | 0 | 7 | 896 |

両方の再開ログに `Loaded experiment state at self.train_step=4, self.env_steps=512` が出ました。開始・再開後の checkpoint を CPU で読み込み、Adam の更新回数が 4 から 7 に進み、方策の `action_parameterization.distribution_linear.weight` が変わったことを確認しました。APPO の初回学習では同じ実験の更新前 checkpoint とも比較し、初回保存までに方策の重みが変わったことを確認しました。両実験で設定・ログ・TensorBoard イベントを確認しました。

## 途中停止と回収

別の同期 PPO 実験を `--train_for_env_steps=100000 --train_for_seconds=20` で起動し、5 秒間隔の保存を1回確認してから `docker kill --signal=INT <検証コンテナ名>` で SIGINT を送りました。Sample Factory は割り込みを記録して終了コード 2 を返しました。Python のスレッド終了時にも `KeyboardInterrupt` が出ました。停止時の表示は 1,920 ステップで、最後の保存は 1,152 ステップ（更新9回）でした。

同じ実験を `--restart_behavior=resume --train_for_env_steps=1280` で再開し、更新9回・1,152ステップを読み込みました。更新12回・1,536ステップで保存し、終了コード 0 を確認しました。`docker ps -a` で対象の実行コンテナが残っていないことを確認しました。

初回の検証環境では、長い `TMPDIR` で PyTorch の共有メモリ初期化が失敗し、読み取り専用の作業ディレクトリでは ViZDoom が `_vizdoom/` を作れませんでした。専用の出力を短いパスにマウントして作業ディレクトリに指定し、再実行しました。

検証範囲は短い CPU 学習、保存、再開です。長時間の学習性能、GPU、W&B 接続、学習したモデルの勝率は未検証です。
