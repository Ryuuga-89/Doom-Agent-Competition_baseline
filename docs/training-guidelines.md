# Training Platform — 開発方針

学習基盤 v1 は、初めての利用者が `training/` だけで ViZDoom の AI を学習・基本評価できるようにする。利用手順は [Training Quickstart](../training/README.md#quickstart) を参照。

## 研究目的

Sample Factory 標準の `doom_duel` で、ViZDoom の画像と公開補助情報から行動を決める AI を以下の3方式で学習する。環境と PPO/APPO の Trainer・モデル・checkpoint・実験管理には、Sample Factory の既存機能を使う。

1. **RL**：Sample FactoryのPPO/APPOを基準とする。
2. **IL**：privileged informationにアクセスできるExpertを開発し、その行動を教師にBehavior Cloning（BC）。
3. **IL → RL**：BCで初期化した方策をRLでfine-tuning。

Expertのために座標や内部状態等を利用しても、**学習済み方策へ供給する観測・評価時の観測には混入させない**。教師ラベルの生成に用いることと、方策の入力に漏らすことを区別する。

## 環境・依存

- Python 3.12を使い、`training/pyproject.toml`/`training/uv.lock`を正とする。環境は`training/.venv`に作成する。
- 初期固定：`sample-factory[vizdoom]==2.1.1`, `torch==2.5.1`, `vizdoom==1.3.2`。CPU環境ではPyTorch CPU wheelを利用。
- `uv lock`/`uv sync --locked`/`uv run`を原則とする。GPU向け変更は明示的な設計・検証を伴わせる。
- CPU環境では軽量なsmoke test、GPU環境は本学習の候補。課金/長時間の実行は事前条件を確認する。

## 実装順序

1. [RL](validation/issue40/README.md) では標準 `doom_duel` で短い PPO/APPO 学習・保存・再開を確認した。
2. [Teacher](validation/issue41/README.md) では利用できる特権情報と取得時点を確かめた。
3. [教師データ収集](validation/issue42/README.md) ではデータセットの保存・再読込を確認した。
4. [BC](validation/issue43/README.md) では Student を学習し、保存したモデルで推論した。
5. [BC→RL](validation/issue44/README.md) では SF 互換の BC 重みから新しい PPO/APPO 学習を開始した。
6. [基本評価](validation/issue45/README.md) では Training 単独の評価と3方式の Quickstart の再現を確認した。

v1 の上記フェーズは実装済み。合格条件は短い実験の再現と基本評価の成立とした。

## 比較と記録

- RL・BC・BC→RL の基本評価には Training の標準 `doom_duel` 評価 CLI を使える。モデル・相手・スロット・試行条件と結果を JSON に記録する。 [Training Quickstart](../training/README.md#quickstart)
- 学習/評価用seed、マップ、観測・行動仕様、K、報酬とshaping、学習ステップ/計算時間、チェックポイント、実験設定を残す。
- RL単独とBC→RLでは、RL学習ステップだけでなくExpertデータ収集・模倣学習のコストを別途報告する。
- 評価は複数seedで平均・ばらつきを示し、単発の成功例だけを優劣の証拠にしない。
- 技術記事に使える再現コマンドと失敗例・制約を保存する。
- W&BのAPIキー、重み・大量のデータ・学習ログをGit管理しない。
- 長時間ジョブはstdoutを常時追わず、ログ/W&Bと終了コードで監視する。

## コンペティションとBattle

Battle での対戦評価と W&B への記録は任意。Battle を利用する場合は **準備済み Agent（Adapter を含む）** と試合条件を公開 CLI/API に渡す。Sample Factory の内部形式と Battle の公開 Observation/Action を結びつける変換は Agent 側が担当する。
