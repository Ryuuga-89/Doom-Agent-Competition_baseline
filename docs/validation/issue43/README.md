# Issue #43 Behavior Cloning の学習と推論

2026-12-20（JST）に K12 で検証。ベースは `a2ab331adf68a3fed022ebab76f44b2cdbe0134b`。Python 3.12.13、uv 0.12.0、Sample Factory 2.1.1、ViZDoom 1.3.2、PyTorch 2.5.1+cpu を使用しました。

## 学習の扱い

データセットのエピソード順を保ち、最後のエピソード群を検証用に確保します。BC が読むモデル入力は画像と23次元の補助入力です。Sample Factory の7成分の同時対数尤度から損失を計算します。検証時はモデルを評価モードにし、観測正規化の統計は学習データで更新します。

エピソードの先頭は空の状態から始め、RNN ありの場合はチャンクをまたいで隠れ状態を引き継ぎます。逆伝播の範囲をチャンク内に限定し、短い末尾も実際の件数で損失を計算します。保存した `checkpoint.pth` には SF のモデル重みと観測正規化バッファが入ります。損失の対象は方策で、価値ヘッドの重みは初期値です。

## 検証結果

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
| 軽量テスト | 3 passed、6 skipped（学習依存を使うモジュール） |
| フルテスト | 46 passed、4 skipped（Teacher・Collector の実対戦テストは別実行） |
| BC の系列境界 | エピソードを分割せず、チャンク間の状態引継ぎ・勾配切断・エピソード間のリセットを確認 |
| SF チェックポイント | RNN あり・なしで正規化バッファを含む全テンソルを保存・再読込し、既存 `CheckpointPolicy` の行動と状態を確認 |
| Teacher・Collector の実対戦回帰 | 8 passed |

初回の回帰テストで、無操作側の向きが変化した試行がありました。操作を割り当てたスロットの検証を、角度の結果から各エンジンの `get_last_action()` に切り替え、旋回と無操作がそれぞれ届いたことを確認しました。 [ViZDoom get_last_action](https://vizdoom.farama.org/api/python/doom_game/#vizdoom.DoomGame.get_last_action)

[BC Quickstart](../../../training/README.md#behavior-cloning-で-student-を学習する) の手順で、実 `doom_duel` から44判断を収集しました。11判断ずつの4エピソードのうち、先頭3エピソード（33判断）が学習用、最後の1エピソード（11判断）が検証用です。`--sequence-length 8 --epochs 5 --seed 42` で実行し、非再帰モデルには `--no-rnn` を追加しました。

| モデル | 学習損失（epoch 0 → 5） | 検証損失（epoch 0 → 5） |
| --- | ---: | ---: |
| SF GRU | 9.547870 → 0.685838 | 9.591091 → 0.578336 |
| SF RNN なし | 9.117238 → 0.598094 | 9.127721 → 0.958278 |

同じ保存済みデータと seed で RNN ありを再実行し、`loss.json` が一致することを確認しました。README の独自 PyTorch モデルの例も同じデータで実行しました。

## 保存したモデルで実対戦を進める

収集と実対戦での推論は K12 の Ubuntu 24.04 コンテナで実施しました。コンテナは非 root、`--network none`、ソースと依存を読み取り専用にし、出力は試行専用ディレクトリに限定しました。

Quickstart で生成した `student/` と、同じデータで `--no-rnn` を指定し、出力先を `"$BC_RUN/student-no-rnn"` に変更して生成したモデルを使います。`TRAINING_DIR`、`BC_RUN` は検証環境内の絶対パスに設定し、書き込み可能な試行ディレクトリから実行します。

```bash
uv run --project "$TRAINING_DIR" --locked --no-sync python - "$BC_RUN" <<'PY'
from pathlib import Path
import sys

import torch
from sample_factory.algo.utils.rl_utils import make_dones

from vizdoom_training.sf_adapter import validate_sf_action
from vizdoom_training.sf_policy import CheckpointPolicy
from vizdoom_training.teacher import NO_OP, make_teacher_duel

for name in ("student", "student-no-rnn"):
    model = Path(sys.argv[1]) / name
    policy = CheckpointPolicy(model / "config.json", model / "checkpoint.pth", deterministic=True)
    env = make_teacher_duel(timelimit=0.02)
    try:
        observations, _ = env.reset()
        resets = []
        for step in range(16):
            action = validate_sf_action(policy(observations[1]))
            observations, _, terminated, truncated, _ = env.step([NO_OP, action])
            if all(make_dones(terminated, truncated)):
                policy.reset()
                assert torch.count_nonzero(policy.rnn) == 0
                resets.append(step)
        assert resets == [10]
        print(f"{name}: 16 valid actions, reset at {resets}")
    finally:
        env.close()
PY
```

両モデルで対戦を16判断進め、判断番号10の後にエピソードが切り替わりました。検証コンテナは終了後に回収しました。勝率、長時間学習、GPU、BC→RL の初期化は未検証です。
