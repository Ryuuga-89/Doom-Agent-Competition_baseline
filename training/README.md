# Training Platform

Python 3.12 と uv を使う独立プロジェクトです。Sample Factory 標準の `doom_duel` で、RL・Behavior Cloning（BC）・BC→RL の学習と基本評価を実行できます。 [Training の方針](../docs/training-guidelines.md)

## Quickstart

Ubuntu 24.04 では、最初に OS パッケージを導入します。`root` で作業するコンテナでは `sudo` を省いてください。

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  ca-certificates curl libgl1 libglib2.0-0t64 libgomp1 libsdl2-2.0-0 libopenal1
```

uv が未導入の場合は、次のコマンドを Bash で実行します。 [uv 公式インストール手順](https://docs.astral.sh/uv/getting-started/installation/)

```bash
curl -LsSf https://astral.sh/uv/0.12.0/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv --version
```

リポジトリ直下から、同じ Bash で実行します。Python 3.12 が見つからない場合は uv が取得します。

```bash
cd training
TRAINING_DIR="$PWD"
uv sync --locked
```

`training/.venv` に Sample Factory 2.1.1、PyTorch 2.5.1 の CPU 版、ViZDoom 1.3.2 が入ります。同じディレクトリで OpenCV を含む4つのライブラリが読み込めることを確認します。

```bash
uv run --locked python -c "import cv2, sample_factory, vizdoom, torch; print('Training imports OK')"
```

`Training imports OK` が表示されたら、学習手順に進めます。`libGL.so.1` が見つからないというエラーが出た場合は、Ubuntu 24.04 では `sudo apt-get install -y libgl1` を実行して、読み込み確認をやり直してください。

試合には同じホスト内で通信する ViZDoom の UDP ポートを使います。作業用ホストで実行し、ポートを外部に公開する必要はありません。

### 対戦を起動するための ViZDoom を用意する

PPO/APPO、Teacher と教師データ収集、BC→RL、基本評価は、Battle イメージでビルド済みの `vizdoom-battle` を使います。学習済みモデルの読み込み、Agent イメージの作成、収集済みデータからの BC は上の Python 環境で実行できます。

以下は Linux amd64 の例です。既存の Battle runtime イメージのタグまたは ID を `BATTLE_IMAGE` に設定します。作業用 worktree では、その回の `RUN_DIR` 配下に Engine を置きます。 [Battle イメージの準備](../battle/README.md) · [Worktree の入出力](../docs/agent-workflow.md#worktreeの入出力)

```bash
mkdir -p "$TRAINING_DIR/train_dir"
ENGINE_DIR=$(mktemp -d "${RUN_DIR:-$TRAINING_DIR/train_dir}/engine.XXXXXXXX")
(
  set -e
  container=$(docker create --network none "${BATTLE_IMAGE:?set the existing Battle runtime image}")
  trap 'docker rm "$container" >/dev/null' EXIT
  package=/app/.venv/lib/python3.12/site-packages/vizdoom
  docker image inspect "$BATTLE_IMAGE" --format '{{.Id}}' > "$ENGINE_DIR/battle-image.txt"
  docker cp "$container:$package/vizdoom-battle" "$ENGINE_DIR/"
  docker cp "$container:$package/vizdoom.pk3" "$ENGINE_DIR/"
  mkdir "$ENGINE_DIR/lib"
  docker cp -L "$container:/lib/x86_64-linux-gnu/libboost_thread.so.1.74.0" "$ENGINE_DIR/lib/"
  cd "$ENGINE_DIR"
  sha256sum vizdoom-battle vizdoom.pk3 lib/libboost_thread.so.1.74.0 > SHA256SUMS
)
export BATTLE_VIZDOOM_PATH="$ENGINE_DIR/vizdoom-battle"
export LD_LIBRARY_PATH="$ENGINE_DIR/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
ldd "$BATTLE_VIZDOOM_PATH"
```

#### Docker が使えない環境（Colab・GPU サーバーなど）でソースからビルドする

Docker を利用できない Linux x86_64 環境では、`battle/docker/Dockerfile` と同じ手順でパッチ済み `vizdoom-battle` をビルドできます（ルート権限がない環境では OS パッケージの導入を管理者に依頼するか、別の Linux マシンで抽出した `ENGINE_DIR` を持ち込んでください）。

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  cmake curl g++ libboost-chrono-dev libboost-date-time-dev libboost-filesystem-dev \
  libboost-iostreams-dev libboost-regex-dev libboost-system-dev libboost-thread-dev \
  libbz2-dev libopenal-dev libsdl2-dev ninja-build patch pkg-config zlib1g-dev

BASE_DIR="${RUN_DIR:-$TRAINING_DIR/train_dir}"
mkdir -p "$BASE_DIR" && \
ENGINE_DIR=$(mktemp -d "$BASE_DIR/engine.XXXXXXXX") && \
test -n "$ENGINE_DIR" && \
(
  BUILD_DIR=$(mktemp -d "$BASE_DIR/vizdoom-build.XXXXXXXX") && \
  test -n "$BUILD_DIR" || exit 1
  trap 'rm -rf "$BUILD_DIR"' EXIT
  curl -fsSL \
    https://codeload.github.com/Farama-Foundation/ViZDoom/tar.gz/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a \
    -o "$BUILD_DIR/vizdoom.tar.gz" && \
  printf '260cc8fcfa5a0aa2e667d255f1124503a0c05b9fe7560ebb434e02af38d8a3d0  %s\n' "$BUILD_DIR/vizdoom.tar.gz" | sha256sum -c - && \
  mkdir "$BUILD_DIR/source" && \
  tar -xzf "$BUILD_DIR/vizdoom.tar.gz" -C "$BUILD_DIR/source" --strip-components=1 && \
  sed -i 's/\r$//' \
    "$BUILD_DIR/source/src/vizdoom/src/d_net.h" \
    "$BUILD_DIR/source/src/vizdoom/src/g_game.cpp" \
    "$BUILD_DIR/source/src/vizdoom/src/i_net.h" \
    "$BUILD_DIR/source/src/vizdoom/src/p_mobj.cpp" && \
  patch --batch --forward --fuzz=0 -d "$BUILD_DIR/source" -p1 < "$TRAINING_DIR/../battle/docker/vizdoom-1.3.2.patch" && \
  cmake -G Ninja -S "$BUILD_DIR/source" -B "$BUILD_DIR/build" -DBUILD_PYTHON=OFF -DCMAKE_BUILD_TYPE=Release && \
  cmake --build "$BUILD_DIR/build" --target vizdoom --parallel 4 && \
  cp "$BUILD_DIR/build/bin/vizdoom" "$ENGINE_DIR/vizdoom-battle" && \
  pk3=$(uv run --project "$TRAINING_DIR" --locked --no-sync python -c \
    'from pathlib import Path; import vizdoom; print(Path(vizdoom.exe_path).with_name("vizdoom.pk3"))') && \
  test -n "$pk3" && \
  cp "$pk3" "$ENGINE_DIR/vizdoom.pk3" && \
  cd "$ENGINE_DIR" && \
  sha256sum vizdoom-battle vizdoom.pk3 > SHA256SUMS
) && \
export BATTLE_VIZDOOM_PATH="$ENGINE_DIR/vizdoom-battle" && \
ldd "$BATTLE_VIZDOOM_PATH"
```

一時ディレクトリ `"$BUILD_DIR"` はサブシェル終了時に自動削除されます。`vizdoom.pk3` は `vizdoom-battle` と同じディレクトリに置く必要があります。

実行環境は抽出元イメージと同じ CPU アーキテクチャおよび互換のシステムライブラリを用意します。Debian Bookworm では `libboost-thread1.74.0` を OS パッケージで入れる方法もあります。Training の既存 Bookworm Agent イメージには Boost 以外の実行時ライブラリが入っています。コンテナで学習する場合は Engine ディレクトリを読み取り専用でマウントし、2つの環境変数の値にはコンテナ内のパスを使います。起動には `ldd` で表示されるライブラリがすべて必要です。

推論用 Agent イメージには wheel の Python bindings とゲームデータを同梱します。元の wheel 実行ファイルは SHA-256 を記録して削除します。このイメージを学習に流用する場合は、上の手順で取得した Engine をマウントしてください。元の実行ファイルと同一のコピーは、イメージ内に保存した SHA-256 で検出して拒否します。

以下の対戦コマンドは、書き込み可能な専用 run をカレントディレクトリにします。実行ファイルのパスと SHA-256 は起動ログ、run の `doom-duel.*.engine.json` と各出力の `doom_duel_engine` に記録されます。再開時もその回の `BATTLE_VIZDOOM_PATH` を使います。シナリオには Sample Factory 同梱の `ssl2.cfg` と `ssl2.wad` を使い、一時ファイルは終了時に片付けます。

同じシェルで、試したい方式の手順に進みます。それぞれの評価コマンドは [学習済みモデルを同じ条件で評価する](#学習済みモデルを同じ条件で評価する) にあります。下の学習例と評価はローカルのログ・チェックポイント・JSON で完結します。

| 方式 | 学習手順 | 評価に渡すモデルディレクトリ |
| --- | --- | --- |
| RL | [CPU で短い PPO 学習を実行](#cpu-で最初の-rl-学習を実行する) | `$TRAIN_DIR/smoke` |
| BC | [教師データを集めて Student を学習](#behavior-cloning-で-student-を学習する) | `$BC_RUN/student` |
| BC→RL | BC を実行してから [その重みで PPO/APPO を開始](#bc-の重みから強化学習を始める) | `$FINETUNE_RUN/finetune` |

## CPU で最初の RL 学習を実行する

この手順では、標準 `doom_duel` の `ssl2` シナリオで、同じ方策を使う AI 2 体が対戦します。Student の観測は RGB 画像（`uint8[3,72,128]`）と補助入力（`float32[23]`）です。行動は 7 成分の離散値（各選択肢数 `3, 3, 8, 2, 2, 2, 21`）で、4 tic ごとに選びます。シナリオは Sample Factory に同梱されています。

試合時間は既定で **4 分**（8,400 tic・2,100 判断）です。大会本番（`competition-ai-vs-ai@1.0.0`）は **2 分**（4,200 tic・1,050 判断）のため、大会と試合時間を合わせたい場合は `--timelimit=2.0` を指定します。どちらの設定で学習したチェックポイントも、観測・行動契約（`env_frameskip=4` など）が一致していれば `make_submission.py` で提出 ZIP に梱包できます。`--timelimit` に分単位で指定した値は `int(timelimit * 60 * 35)` で `env_frameskip + 1`〜1,073,741,823 tic（既定の `env_frameskip=4` では 5〜1,073,741,823 tic）に収まる必要があります。 [大会の対戦条件](../docs/competition.md#対戦条件)

### 短い PPO 学習を開始する

同じシェルで実行してください。以下は学習更新と保存を確認する小さな設定例です。毎回新しい実行先を用意し、ViZDoom がカレントディレクトリに作るファイルもそこに置きます。開発用 worktree では、[Worktree の入出力](../docs/agent-workflow.md#worktreeの入出力) に従って作った `RUN_DIR` を `TRAIN_DIR` に指定してください。

```bash
mkdir -p "$TRAINING_DIR/train_dir"
TRAIN_DIR=$(mktemp -d "$TRAINING_DIR/train_dir/doom-duel.XXXXXXXX")
printf '%s\n' "$TRAIN_DIR"
cd "$TRAIN_DIR"

OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.train_duel \
    --env=doom_duel --device=cpu --train_dir="$TRAIN_DIR" --experiment=smoke \
    --seed=42 --with_wandb=False --serial_mode=True --async_rl=False \
    --num_workers=1 --num_envs_per_worker=1 --worker_num_splits=1 \
    --rollout=16 --recurrence=16 --batch_size=32 --num_batches_per_epoch=1 --num_epochs=1 \
    --save_every_sec=5 --train_for_env_steps=256
```

この例は1環境で2体 × 16判断分を集め、32サンプルで1回更新します。Sample Factory は2体分のフレームを数え、更新後に終了条件を確認します。実際の終了ステップは指定値を超えることがあります。

ログは `$TRAIN_DIR/smoke/sf_log.txt`、設定は `$TRAIN_DIR/smoke/config.json`、TensorBoard のデータは `$TRAIN_DIR/smoke/.summary/` に保存されます。学習結果は `$TRAIN_DIR/smoke/checkpoint_p0/` 内の `checkpoint_<更新回数>_<環境ステップ>.pth` です。ログの `Collected` とファイル名の更新回数を確認してください。

大会に提出する場合は、同じ学習の `config.json` と選んだ `.pth` を指定します。標準 `doom_duel` の `env_frameskip=4` に対応しています。 [大会提出 ZIP の作成手順](../docs/competition.md#sample-factory-のチェックポイントを提出する)

### 停止と再開

途中で止める場合は端末で **Ctrl+C** を押して、終了を待ちます。再開時は最後に保存されたチェックポイントを使います。チェックポイントがまだなければ、最初から学習します。

同じシェルで、同じ `TRAIN_DIR` と `--experiment=smoke` を使います。別のシェルでは `TRAINING_DIR` と、最初に表示した `TRAIN_DIR` を絶対パスで設定してください。

```bash
cd "$TRAIN_DIR"
OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.train_duel \
    --env=doom_duel --train_dir="$TRAIN_DIR" --experiment=smoke \
    --restart_behavior=resume --train_for_env_steps=640
```

`--train_for_env_steps` は終了判定に使う累計ステップ数です。保存時点より大きい値を指定します。起動ログの `Loaded experiment state` で、読み込んだ更新回数と環境ステップを確認できます。Sample Factory は保存された設定を読み込み、明示した CLI オプションで上書きします。

### APPO や実験設定を試す

非同期の APPO を試す場合は、新しい `TRAIN_DIR` を作り、開始コマンドの `--serial_mode=True --async_rl=False` を `--serial_mode=False --async_rl=True` に変更します。ワーカー数、RNN、報酬、Self-play、W&B などの設定は標準 CLI に渡せます。

```bash
uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.train_duel --env=doom_duel --help
```

[Sample Factory のパラメーター一覧](https://www.samplefactory.dev/02-configuration/cfg-params/) · [実測記録](../docs/validation/issue40/README.md)

`--seed` を指定すると、各 worker・vector・slot の初回 ViZDoom seed を実効設定から導出します。再開時は Sample Factory がチェックポイントと CLI から決めた seed を使います。省略時は Sample Factory の既定動作に従います。

#### GPU（CUDA）で学習する

`training/pyproject.toml` では `torch==2.5.1` を指定し、`[tool.uv.sources]` の `pytorch-cpu` インデックスによって Linux x86_64 向け `training/uv.lock` で `torch==2.5.1+cpu` が選ばれています。公式評価環境も CPU 専用のため、**`training/pyproject.toml`・`training/uv.lock`・提出 ZIP の `requirements.txt` は CPU 版のまま変更しないでください。**

CUDA GPU がある Linux 学習環境だけで GPU 版 PyTorch を使う場合は、`--no-config` でプロジェクトのインデックス設定を外し、`training/.venv` 内の `torch` だけを CUDA wheel に差し替えたうえで、`--no-sync` と `--device=gpu` を付けて実行します（`uv run` で `--no-sync` を省略すると `uv.lock` に従って CPU 版に戻ります）。

```bash
BASE_DIR="${RUN_DIR:-$TRAINING_DIR/train_dir}"
uv pip install --no-config \
  --python "$TRAINING_DIR/.venv/bin/python" \
  --reinstall-package torch \
  --index https://download.pytorch.org/whl/cu124 \
  "torch==2.5.1+cu124" && \
"$TRAINING_DIR/.venv/bin/python" -c \
  'import torch; print(torch.__version__, torch.version.cuda); assert torch.cuda.is_available()' && \
mkdir -p "$BASE_DIR" && \
TRAIN_DIR=$(mktemp -d "$BASE_DIR/doom-duel.XXXXXXXX") && \
test -n "$TRAIN_DIR" && \
printf '%s\n' "$TRAIN_DIR" && \
(
  cd "$TRAIN_DIR" && \
  OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.train_duel \
      --env=doom_duel --device=gpu --timelimit=2.0 --train_dir="$TRAIN_DIR" --experiment=smoke \
      --seed=42 --with_wandb=False --serial_mode=True --async_rl=False \
      --num_workers=1 --num_envs_per_worker=1 --worker_num_splits=1 \
      --rollout=16 --recurrence=16 --batch_size=32 --num_batches_per_epoch=1 --num_epochs=1 \
      --save_every_sec=5 --train_for_env_steps=256
)
```

保存先の `$TRAIN_DIR/smoke`（`RUN_DIR` 設定時はその配下）は、そのまま [学習済みモデルを同じ条件で評価する](#学習済みモデルを同じ条件で評価する) に渡せます。CUDA バージョン（例：`cu124`）は利用環境のドライバに合わせて選んでください。提出時には `training/examples/competition/requirements.txt` の `torch==2.5.1+cpu` を維持して ZIP を作成します。

## Teacher の試作例を実行する

この例は Teacher が自分の向き（`ANGLE`）を使って旋回し、もう一方が無操作で進む短い対戦です。Student の観測は標準の `obs` と `measurements` です。各プレイヤーの内部情報は、同じ意思決定時点で Teacher の `act` に別引数として渡します。

リポジトリ直下から、[ViZDoom を準備](#対戦を起動するための-vizdoom-を用意する)したシェルで実行します。作業用ホストか、ループバックだけを持つコンテナを使用してください。開発用 worktree では [Worktree の入出力](../docs/agent-workflow.md#worktreeの入出力) に従って作った `RUN_DIR` を `TEACHER_RUN` に指定します。

```bash
cd training
TRAINING_DIR="$PWD"
uv sync --locked
mkdir -p "$TRAINING_DIR/train_dir"
TEACHER_RUN=$(mktemp -d "$TRAINING_DIR/train_dir/teacher.XXXXXXXX")
(
  cd "$TEACHER_RUN"
  uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.teacher --slot 1 --steps 16
)
```

Teacher を差し替えるには `reset(self)` と `act(self, observation, player_info, slot)` を実装し、`run_teacher_demo(env, teacher, slot=1, steps=16)` に渡します。`env` は `make_teacher_duel()` で生成し、実行後は呼び出し元で閉じます。`player_info[slot]` は自分、`player_info[1 - slot]` は相手の情報です。`act` は標準の7成分の整数行動を返します。初回とエピソードの自動リセット後に `reset` が呼ばれます。 [Teacher の実装](src/vizdoom_training/teacher.py) · [取得できた情報と実測記録](../docs/validation/issue41/README.md)

## 教師データを収集して読み込む

`training/` の環境を `uv sync --locked` でセットアップし、同じシェルで `TRAINING_DIR` を `training/` の絶対パスに設定します。以下は slot 1 の Teacher から16判断分を収集する例です。`--timelimit 0.02` はエピソード切り替えも確認するための短い試合時間です。開発用 worktree では、[Worktree の入出力](../docs/agent-workflow.md#worktreeの入出力) に従って作った `RUN_DIR` を `DATA_RUN` に指定します。

```bash
mkdir -p "$TRAINING_DIR/train_dir"
DATA_RUN=$(mktemp -d "$TRAINING_DIR/train_dir/teacher-data.XXXXXXXX")
(
  cd "$DATA_RUN"
  uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.collect_teacher \
    --slot 1 --steps 16 --timelimit 0.02 --output "$DATA_RUN/demonstrations.npz"
)
```

出力先に既存のファイルがある場合はエラーで終了します。別の試行は新しい出力先に保存してください。読み込みには NumPy を使います。Game Engine や BC Trainer を起動せずにファイルを読み込めます。

```bash
uv run --project "$TRAINING_DIR" --locked --no-sync python - "$DATA_RUN/demonstrations.npz" <<'PY'
from pathlib import Path
import sys

from vizdoom_training.duel_dataset import DuelDataset

dataset = DuelDataset.load(Path(sys.argv[1]))
print(dataset.metadata)
for key in ("obs", "measurements", "actions"):
    array = dataset.arrays[key]
    print(key, array.shape, array.dtype)
print("episode end rows:", dataset.arrays["episode_end"].nonzero()[0])
PY
```

各行は指定した1スロットの1判断です。画像・補助入力・教師行動の順序を共通に保ち、Teacher が受け取った内部情報は保存対象から除外します。

| 配列 | 内容 |
| --- | --- |
| `obs` | Student の RGB 画像 `uint8[N,3,72,128]` |
| `measurements` | Student の補助入力 `float32[N,23]` |
| `actions` | 同じ判断時点に出した教師行動 `uint8[N,7]` |
| `slot` | 収集したスロット番号 |
| `episode_id`、`step` | ファイル内のエピソード番号と判断順。どちらも0始まり |
| `terminated`、`truncated` | 行動後の、収集スロットの Sample Factory 終了フラグ |
| `episode_end` | 両スロットが終了し、環境が自動リセットした境界 |

最終エピソードは途中で終わることがあります。時系列学習では `episode_id` が変わる箇所とファイル境界で系列を分けます。Teacher と収集の `--game-seed` は slot 0 の初回 seed を指定し、slot 1 はその値に1を加えます。既定値は0です。`player_seeds` には初回リセット後に ViZDoom から取得した値をスロット順に記録します。取得できなかった値は `null` です。

`collect_teacher_dataset(teacher, slot=1, steps=16, opponent=opponent)` を Python から呼び出して、Teacher と対戦相手を差し替えられます。`opponent` は `reset()` と `__call__(observation)` を持ち、標準7成分の整数行動を返します。省略時の対戦相手は無操作です。 [Collector の実装](src/vizdoom_training/collect_teacher.py) · [検証記録](../docs/validation/issue42/README.md)

## Behavior Cloning で Student を学習する

BC では Student の `obs` と `measurements` から、同じ判断時点の教師行動を予測します。標準モデルは Sample Factory の ViZDoom Encoder・Actor-Critic・観測正規化・7成分の行動分布を使います。

前の手順と同様に `training/` の依存を復元し、`TRAINING_DIR` にその絶対パスを設定します。以下は Teacher の44判断を収集し、CPU で5 epoch 学習する例です。エピソードを短くして学習用と検証用の両方を確保します。開発用 worktree では、[Worktree の入出力](../docs/agent-workflow.md#worktreeの入出力) に従って作った `RUN_DIR` を `BC_RUN` に指定します。

```bash
mkdir -p "$TRAINING_DIR/train_dir"
BC_RUN=$(mktemp -d "$TRAINING_DIR/train_dir/bc.XXXXXXXX")
(
  cd "$BC_RUN"
  uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.collect_teacher \
    --slot 1 --steps 44 --timelimit 0.02 --output "$BC_RUN/demonstrations.npz"
  uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.bc \
    --dataset "$BC_RUN/demonstrations.npz" --output "$BC_RUN/student" --epochs 5 --sequence-length 8
)
```

`--dataset` に複数の NPZ を指定できます。合計で2つ以上のエピソードが必要です。入力順の末尾からエピソード単位で検証用に分け、ファイルの切れ目も新しい系列として扱います。同じエピソード内は判断順を保ち、RNN 状態をチャンク間で引き継ぎます。勾配の伝播範囲はチャンク内で、端数のチャンクも実際の長さで処理します。RNN を使わない SF モデルは `--no-rnn` で選べます。

`student/` には `config.json`、`checkpoint.pth`、`loss.json` ができます。学習前（epoch 0）と各 epoch 後の負の対数尤度が `loss.json` に記録されます。BC は学習完了時に保存します。途中で止めた場合は、収集済みの NPZ と新しい出力ディレクトリを指定して実行し直します。

### 学習済み Student を読み込む

```bash
uv run --project "$TRAINING_DIR" --locked --no-sync python - "$BC_RUN" <<'PY'
from pathlib import Path
import sys

from vizdoom_training.duel_dataset import DuelDataset
from vizdoom_training.sf_policy import CheckpointPolicy

run = Path(sys.argv[1])
model = run / "student"
policy = CheckpointPolicy(model / "config.json", model / "checkpoint.pth", deterministic=True)
dataset = DuelDataset.load(run / "demonstrations.npz")
observation = {key: dataset.arrays[key][0] for key in ("obs", "measurements")}
print(policy(observation))
PY
```

### Teacher や PyTorch モデルを差し替える

[収集手順](#教師データを収集して読み込む) の `collect_teacher_dataset` に独自 Teacher を渡せます。独自モデルで BC だけを行う場合は、`fit_bc` にモデル、Optimizer、チャンクの損失関数を渡します。以下は補助入力を使う最小例です。損失関数は標準の観測・教師行動と前チャンクの状態を受け取り、スカラー損失と次の状態を返します。RNN のないモデルの状態には `None` を使います。

```bash
uv run --project "$TRAINING_DIR" --locked --no-sync python - "$BC_RUN/demonstrations.npz" <<'PY'
from pathlib import Path
import sys

import torch
from torch import nn
from torch.nn import functional as F

from vizdoom_training.bc import fit_bc, split_episodes
from vizdoom_training.duel_dataset import DuelDataset
from vizdoom_training.sf_adapter import ACTION_SIZES

train, validation = split_episodes([DuelDataset.load(Path(sys.argv[1]))])
student = nn.Linear(23, sum(ACTION_SIZES))
optimizer = torch.optim.Adam(student.parameters())

def sequence_loss(observations, actions, state):
    logits = student(observations["measurements"]).split(ACTION_SIZES, dim=-1)
    return sum(F.cross_entropy(head, actions[:, i]) for i, head in enumerate(logits)), None

history = fit_bc(student, optimizer, sequence_loss, train, validation, epochs=2)
print(history[-1])
PY
```

SF 互換チェックポイントは標準モデル用です。独自モデルの保存と推論は、そのモデルの実装で扱います。 [検証記録](../docs/validation/issue43/README.md)

## BC の重みから強化学習を始める

前の BC 手順で作成した `$BC_RUN/student/` を初期値にします。SF の方策側の Encoder・RNN・行動出力と観測正規化を引き継ぎます。価値関数側の専用パラメーターとリターン正規化は RL 側で初期化し、Optimizer と学習カウンターも新規に作ります。

以下は同期 PPO の短い CPU 実行です。新規実験ごとに出力先を作ります。開発用 worktree では、[Worktree の入出力](../docs/agent-workflow.md#worktreeの入出力) に従って作った `RUN_DIR` を `FINETUNE_RUN` に指定します。

```bash
mkdir -p "$TRAINING_DIR/train_dir"
FINETUNE_RUN=$(mktemp -d "$TRAINING_DIR/train_dir/finetune.XXXXXXXX")
(
  cd "$FINETUNE_RUN"
  OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.finetune \
      --bc-model-dir="$BC_RUN/student" --env=doom_duel --device=cpu \
      --train_dir="$FINETUNE_RUN" --experiment=finetune --seed=7 \
      --with_wandb=False --serial_mode=True --async_rl=False \
      --num_workers=1 --num_envs_per_worker=1 --worker_num_splits=1 \
      --rollout=16 --recurrence=16 --batch_size=32 --num_batches_per_epoch=1 --num_epochs=1 \
      --keep_checkpoints=3 --save_every_sec=5 --train_for_env_steps=256
)
```

非同期 APPO は新しい出力先で `--serial_mode=False --async_rl=True` を指定します。BC と RL は同じモデル構造、観測正規化設定、行動空間、RNN 構成を使います。RNN なしで作った BC モデルには `--use_rnn=False --recurrence=1` を指定します。設定やテンソルに不一致がある場合は、学習を開始する前に不一致の項目を表示します。

一度開始した実験は、次のコマンドで RL のチェックポイントから再開します。起動時のログに読み込んだ学習ステップが出ます。

```bash
(
  cd "$FINETUNE_RUN"
  OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.train_duel \
      --env=doom_duel --train_dir="$FINETUNE_RUN" --experiment=finetune \
      --restart_behavior=resume --train_for_env_steps=640
)
```

学習の設定とログは `$FINETUNE_RUN/finetune/` に、チェックポイントはその下の `checkpoint_p0/` に保存されます。 [BC→RL の検証記録](../docs/validation/issue44/README.md)

## 学習済みモデルを同じ条件で評価する

評価 CLI は、手元で生成した BC・RL・BC→RL のモデルを標準 `doom_duel` に読み込みます。下の例では、同じ評価対象スロット、ランダム相手、seed と試合時間を使い、各モデルで2エピソードを実行します。実行した学習方式に対応する `evaluate` の行を使います。

```bash
mkdir -p "$TRAINING_DIR/train_dir"
EVAL_RUN=$(mktemp -d "$TRAINING_DIR/train_dir/eval.XXXXXXXX")
(
  cd "$EVAL_RUN"
  evaluate() {
    uv run --project "$TRAINING_DIR" --locked --no-sync python -m vizdoom_training.evaluate_duel \
      --model-dir "$1" --output "$EVAL_RUN/$2.json" \
      --slot 0 --opponent random --game-seed "${3:-0}" --opponent-seed 42 \
      --episodes 2 --timelimit 0.05 --max-decisions 64
  }
  evaluate "$TRAIN_DIR/smoke" rl
  evaluate "$BC_RUN/student" bc
  evaluate "$FINETUNE_RUN/finetune" bc-to-rl
  # 任意の追加試行。同じ BC モデルと相手の seed でゲーム側の seed だけ変える。
  evaluate "$BC_RUN/student" bc-game-seed-100 100
)
```

開発用 worktree では、[Worktree の入出力](../docs/agent-workflow.md#worktreeの入出力) に従って作った `RUN_DIR` を評価出力に使います。BC は `checkpoint.pth`、RL と BC→RL は既定で `checkpoint_p0/` の最新ファイルを選びます。特定のファイルを評価するには `--checkpoint` を指定します。評価 JSON には設定・チェックポイントのパスと SHA-256 が入ります。

`--game-seed` は slot 0 の ViZDoom 初期 seed です。slot 1 はその値に 1 を足した値を使います。範囲は `0`〜`4294967294` で、省略すると `[0, 1]` です。実際に設定された値がスロット順に評価 JSON の `player_seeds` に入ります。

旧版の評価 JSON の `player_seeds` は、worker と vector の番号から計算した報告値であり、実際の `DoomGame` の初期 seed を保証しません。修正前後の JSON に同じ値が記録されていても、その値だけでは同じ初期条件で評価したとは判断できません。

`--opponent-seed` はランダム相手の行動を選ぶ乱数の開始 seed です。既定ではエピソードごとに 42、43 と進み、各値が `episodes[].opponent_seed` に入ります。エンジンの初期 seed と独立して指定できます。`--opponent noop` は無操作で、相手の seed は `null` になります。評価対象のモデルは最大確率の行動を選び、エピソード切り替え時に RNN 状態を初期化します。`--slot 1` は反対側の配置です。

JSON には両スロットの SF 報酬の合計、frag・death、終了フラグが入ります。frag・death は SF が返した直近の計測値で、取得できなければ `null` です。判断回数の上限で打ち切った場合は `decision_limit` と記録します。Seed が同じでもマルチプレイヤーの軌跡は変わり得ます。強さの比較では、両スロットと複数試行の結果を確認してください。 [3方式の実測記録](../docs/validation/issue45/README.md)

## 開発時の検証

以下は `training/` で実行します。軽量チェックでは学習用依存を入れず、lockfile とパッケージ構造を確認します。

```bash
uv lock --check
uv sync --locked --only-group dev
uv run --locked --only-group dev pytest -q
```

フル環境では Sample Factory との比較とチェックポイント推論も検証します。この環境に切り替えるときは以下を実行します。

```bash
uv sync --locked
uv run --locked pytest -q
```

実 Engine のテストは Linux のループバック専用コンテナで実行します。上と同じ Engine 設定を渡し、`VIZDOOM_TEST_MULTIPLAYER=1` を付けて pytest を実行します。通常のフルテストではこの設定を必要とするテストがスキップされます。

依存変更時はこのディレクトリで`uv lock`し、`uv.lock`もコミットする。
学習方針は[training-guidelines.md](../docs/training-guidelines.md)を参照。

## Battle との連携

準備済みモデルを Battle で動かす場合は、公開 CLI/API とプロトコルを使います。

SF Adapterの画像・23次元観測・7成分Action変換、モデル読込、Dockerビルド手順は
[Agent Profile仕様](../docs/sf-agent-profile.md)を参照。
学習済みモデルは運用者が共有入力に用意する。`scripts/make_sf_fixture.py`で未学習の検証用モデルを作る場合は`"$RUN_DIR/model"`を渡す。 [Worktreeの入出力](../docs/agent-workflow.md#worktreeの入出力) · [モデルを指定するビルド例](../docs/sf-agent-profile.md#再実行)
