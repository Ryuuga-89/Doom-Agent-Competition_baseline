# 大会提出 ZIP の作り方

参加登録後に traQ DM で届く個別提出フォルダに、評価してほしい ZIP を 1 つ置きます。版を差し替えるときは古い ZIP をフォルダから外し、今回の候補を取り下げたくない場合は形式合格 DM からの 5 分間の猶予終了後に差し替えてください。受付と検証の連絡は traQ DM に届きます。

参加登録、JST 日程、2 段階検証、日次・最終評価、勝敗と順位、結果閲覧は **[大会ガイド（参加者向け）](participant-guide.md)** を参照してください。

## 提出形式

ZIP 直下に `agent.py` を置きます。補助モジュール、モデル、設定はサブディレクトリに置けます。コードからは `Path(__file__).resolve().parent` を起点に参照してください。

- ZIP の圧縮形式は無圧縮または Deflate です。上限は ZIP が 100 MiB、展開後の合計が 1 GiB、通常ファイル数が 1,000 です。
- 外部ライブラリを使う場合は、ZIP 直下の `requirements.txt` に直接依存を `numpy==1.26.4` のように 1 行ずつ `==` で固定します。依存がなければこのファイルは省略できます。
- Python 3.12 / Linux x86_64 に対応する wheel が必須です。依存は PyPI から取得し、`torch` と `torchvision` は公式 PyTorch CPU インデックスから取得します。Runner とその依存は運営側が用意します。
- 実行時はネットワーク無効で、コンテナのファイルシステムは読み取り専用です。一時ファイルの書き込みが必要な場合は `/tmp` を使ってください。

## まず最小の ZIP を作る（RandomAgent）

初めて提出の流れを試す場合は、依存追加なしの最小例（[RandomAgent の例](../battle/examples/competition/agent.py)）から始めるのが最短です。リポジトリ直下で次を実行すると、直下に `agent.py` だけを含む ZIP を作成して中身を確認できます。

```bash
mkdir -p data/output
OUT=$(mktemp -d "$PWD/data/output/submission.XXXXXXXX")
(
  cd battle/examples/competition
  python3.12 -m zipfile -c "$OUT/minimal.zip" agent.py
)
python3.12 -m zipfile -l "$OUT/minimal.zip"
```

一覧に `agent.py`（パスなし、ZIP 直下）が表示されることを確認してください。

## Sample Factory のチェックポイントを提出する

Sample Factory 2.1.1 の標準 `doom_duel` 用で、学習時に `env_frameskip=4`・`wide_aspect_ratio=false`（標準入力形式 RGB CHW 128×72）のチェックポイントを使います。公開観測は学習時の入力形式に変換して CPU で推論します（補助入力の変換内訳は [SF Agent Profile](sf-agent-profile.md) を参照）。同じ学習の `config.json` と提出したい `.pth`（RL・BC→RL は `checkpoint_p0/` 内、標準モデルの BC は `student/checkpoint.pth`）を指定し、自身が学習したものなど信頼できるファイルを使ってください。 [Training の学習手順](../training/README.md)

提出テンプレートはモデルの行動分布からサンプリングするため、argmax を使う `vizdoom_training.evaluate_duel` と同じチェックポイントでも行動系列や評価結果が変わり得ます。

リポジトリ直下で実行します。`MODEL_DIR` と `CHECKPOINT` は手元のパスに置き換えてください。ZIP の作成には Python 3.12 の標準ライブラリを使います。

```bash
MODEL_DIR=/absolute/path/to/training/run
CHECKPOINT="$MODEL_DIR/checkpoint_p0/checkpoint_000000001_256.pth"
mkdir -p data/output
OUT=$(mktemp -d "$PWD/data/output/submission.XXXXXXXX")

python3.12 training/examples/competition/make_submission.py \
  --config "$MODEL_DIR/config.json" \
  --checkpoint "$CHECKPOINT" \
  --output "$OUT/sample-factory.zip"
python3.12 -m zipfile -l "$OUT/sample-factory.zip"
```

スクリプトは [Agent の入口](../training/examples/competition/agent.py)、[依存ピン](../training/examples/competition/requirements.txt)、学習側の観測・行動 Adapter とチェックポイント読み込みを同梱します。生成された `sample-factory.zip` の構成は次のとおりです。

```text
agent.py
requirements.txt
model/
  config.json
  checkpoint.pth
vizdoom_training/
  __init__.py
  sf_adapter.py
  sf_policy.py
```

## 独自 Python Agent を提出する

自分のモデルで推論する例は [ResNet-18 の Agent](../battle/examples/competition/cnn_agent.py) にあります（未学習の重みを使うため、学習済みモデルを使う場合はロード処理を追加し重みを ZIP に含めます）。依存追加なしの最小例は [まず最小の ZIP を作る（RandomAgent）](#まず最小の-zip-を作るrandomagent) を参照してください。

- `create_agent(seed)` でモデルを読み込み、`reset(io)`、`act(observation)`、`close()` を実装した Agent を返します。Runner は初期化の完了後に READY を送信します。
- `reset(io)` で試合に使う Game I/O を受け取り、必要な状態を初期化します。`act(observation)` には公開画像 `observation.image`（RGB8 CHW、160×120）、`observation.measurements`、`observation.tic` が渡ります。観測の省略があった場合、`tic` の間隔は 4 tic の倍数になります。
- `act` は `vizdoom_battle.game_io.SafeAction` を返します。ボタンの順番、旋回量、武器の範囲は Game I/O の行動仕様に従ってください。終了処理は `close()` に置きます。 [公開 Game I/O と行動仕様](game-profiles.md)

リポジトリ直下から、CNN のコードを `agent.py`、[CNN 用の依存ピン](../battle/examples/competition/cnn-requirements.txt) を `requirements.txt` として梱包できます。

```bash
mkdir -p data/output
OUT=$(mktemp -d "$PWD/data/output/submission.XXXXXXXX")
mkdir "$OUT/custom-cnn"
cp battle/examples/competition/cnn_agent.py "$OUT/custom-cnn/agent.py"
cp battle/examples/competition/cnn-requirements.txt "$OUT/custom-cnn/requirements.txt"
(
  cd "$OUT/custom-cnn"
  python3.12 -m zipfile -c "$OUT/custom-cnn.zip" agent.py requirements.txt
)
python3.12 -m zipfile -l "$OUT/custom-cnn.zip"
```

補助ファイルを追加する場合は、上の CNN 例と同様にステージング用ディレクトリに保存し、`zipfile -c` に `agent.py` と一緒に含めるファイルやディレクトリを列挙します。

## 対戦条件

大会では `competition-ai-vs-ai@1.0.0`（`fast`、35 tic/秒、4,200 tic、公開観測 160×120、4 tic に 1 回・完走時 1,050 回の意思決定）と `competition-cpu@1.0.0`（Agent 1 体あたり 1 vCPU 相当・RAM 上限 4 GiB）を使います。

- **準備期限**：最初の Agent 起動から接続・INIT・RESET を含む準備全体の上限は **120 秒**、INIT・RESET の各応答は送信から **10 秒以内**（かつ準備全体の期限内）です。事前検証も同じ上限を使い、独自 Agent の `create_agent(seed)` は READY 送信前、`reset(io)` は RESET 応答前に実行されます。
- **試合の壁時計上限**：開始後 **135 秒**（`ceil(4200 / 4) × 0.1 + 30`）です。手元で同じ条件を試す手順と結果スキーマの詳細は [正式な評価コマンド](evaluation.md#大会の正式条件で実行する) を参照してください。
- **行動受信期限と無操作**：各 slot の行動受信期限は観測送信完了から **100 ms** です。期限を超えた slot には全成分ゼロの無操作を適用して次の 4 tic を進め、遅延応答が揃うまでその slot の観測送信を省略して無操作で継続します。行動期限超過や観測省略があっても、完走した試合はゲーム内の規則で勝敗を決めます。

日次・最終の対戦形式、勝点、タイブレーク、結果閲覧は [大会ガイド（日次評価と最終評価・試合の勝敗と最終順位）](participant-guide.md#日次評価と最終評価試合の勝敗と最終順位) を参照してください。

## 実環境ベンチマーク

開発・性能確認用の並列計測スクリプトは [benchmark_competition.py](../battle/scripts/benchmark_competition.py) にあります（計測用の並列ケースや実行オプションはスクリプト内を参照してください）。
