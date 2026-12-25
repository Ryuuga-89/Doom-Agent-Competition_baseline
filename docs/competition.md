# 大会提出 ZIP の作り方

参加登録後に traQ DM で届く個別提出フォルダに、評価してほしい ZIP を 1 つ置きます。版を差し替えるときは、古い ZIP をフォルダから外してください。受付と検証の連絡は traQ DM に届きます。

参加登録、JST 日程、2 段階検証、日次・最終評価、勝敗と順位、結果閲覧は **[大会ガイド（参加者向け）](participant-guide.md)** を参照してください。

## 提出形式

ZIP 直下に `agent.py` を置きます。補助モジュール、モデル、設定はサブディレクトリに置けます。コードからは `Path(__file__).resolve().parent` を起点に参照してください。

- ZIP の圧縮形式は無圧縮または Deflate です。上限は ZIP が 100 MiB、展開後の合計が 1 GiB、通常ファイル数が 1,000 です。
- 外部ライブラリを使う場合は、ZIP 直下の `requirements.txt` に直接依存を `numpy==1.26.4` のように 1 行ずつ `==` で固定します。依存がなければこのファイルは省略できます。
- Python 3.12 / Linux x86_64 に対応する wheel が必須です。依存は PyPI から取得し、`torch` と `torchvision` は公式 PyTorch CPU インデックスから取得します（後述の `+cpu` 指定は確認済みの例であり、PyTorch CPU インデックスに一致する指定が使えます）。Runner とその依存は運営側が用意します。
- 実行時はネットワーク無効で、コンテナのファイルシステムは読み取り専用です。一時ファイルの書き込みが必要な場合は `/tmp` を使ってください。

参加者は ZIP を提出します。運営側の Agent Builder が ZIP を検査し、依存を解決して、Runner を含む固定イメージを作ります。大会の評価はそのイメージ ID を `MatchConfig` v1 に渡します。 [評価 API](evaluation.md)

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

出力に `agent.py`（パスなし、ZIP 直下）が表示されれば提出できます。

## Sample Factory のチェックポイントを提出する

Sample Factory 2.1.1 の標準 `doom_duel` 用で、学習時の `env_frameskip` が `4` のチェックポイントを使います。公開観測を、学習時の RGB CHW 128×72 と 23 次元の補助入力（`wide_aspect_ratio=false`）に変換して CPU で推論します。学習時に保存された `config.json` と、同じ学習の提出したい `.pth` を指定します。RL と BC→RL の重みは `checkpoint_p0/` 内、標準モデルの BC の重みは `student/checkpoint.pth` です。チェックポイントには自身が学習したものなど、信頼できるファイルを使ってください。 [Training の学習手順](../training/README.md) · [SF Agent Profile](sf-agent-profile.md)

提出テンプレートは試合から渡された Agent seed を PyTorch に設定し、モデルの行動分布からサンプリングします。Training の基本評価 `vizdoom_training.evaluate_duel` は最大確率の行動（argmax）を使います。同じチェックポイントでも行動系列や評価結果は変わり得ます。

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

[依存追加なしの最小例](../battle/examples/competition/agent.py) は Runner が提供する RandomAgent を返します。自分のモデルで推論する例は [ResNet-18 の Agent](../battle/examples/competition/cnn_agent.py) にあります。この例は未学習の重みを使うので、学習済みのモデルを使う場合はロード処理を追加し、重みを ZIP に含めます。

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

依存追加なしの最小例は [まず最小の ZIP を作る（RandomAgent）](#まず最小の-zip-を作るrandomagent) を参照してください。補助ファイルを追加する場合は、上の CNN 例と同様にステージング用ディレクトリに保存し、`zipfile -c` に `agent.py` と一緒に含めるファイルやディレクトリを列挙します。

## 対戦条件

大会では `competition-ai-vs-ai@1.0.0`（`fast`、35 tic/秒、4,200 tic、公開観測160×120、4 ticに1回の行動判断）を使う。完走する試合の行動判断は1,050回。エンジンは1 ticずつ進め、各行動を次の観測まで適用する。

`competition-cpu@1.0.0` は Agent 1体につき1 vCPU相当・RAM上限4 GiBを割り当てる。最初の Agent を起動する時点から、初期化・接続・INIT・RESET を含む準備全体の上限は120秒。INIT の応答と RESET の応答は、Server が各フレームを送信してからそれぞれ10秒以内、かつ準備の絶対期限内に返す。事前検証も同じ上限を使う。独自 Agent の `create_agent(seed)` は READY 送信前、`reset(io)` は RESET 応答前に実行される。

事前検証では、初期化後に最大4回の判断を試し、100 ms以内の有効行動が1件以上あれば応答時間の条件を満たします。期限超過があった場合は検証結果のDMで通知します。

開始後の壁時計上限は `ceil(4200 / 4) × 0.1 + 30` の135秒。上限までに Server が最終 tic の戦績と完走条件を確認した試合が成立する。 [正式な評価コマンド](evaluation.md#大会の正式条件で実行する)

各slotの行動受信期限は観測フレームの送信完了から100 ms。両slotで並行に待ち、期限内の有効な行動と期限を超えたslotの全成分ゼロの無操作を次の4 ticに適用する。両slotが超過した場合は両方に無操作を適用する。未応答の観測は各slotで最大1件とし、期限切れの応答が揃うまではそのslotの観測送信を省略して無操作で進める。遅延分を破棄できた次の意思決定から新しい観測を送り、期限内に受信した行動を採用する。

行動期限超過やその後の観測省略が続いても、完走した試合はゲーム内の規則で勝敗を決める。結果の `competition` に slot 別の行動期限超過回数・観測省略回数と各意思決定で適用した行動を記録する。通信エラー・切断・クラッシュ・OOM・運営側障害は診断に残す。大会の裁定には、完走が確定した試合の戦績と、未完走で責任が確認できた slot を `resources.execution` で渡す。 [評価API](evaluation.md)

試合カードのseedと位置入れ替えは運営側から渡す。日次は固定1 seedで各組2試合、最終は日次と異なる固定3 seedで各組6試合とする。勝点・タイブレーク・同順位・結果閲覧の詳細は [大会ガイド（日次評価と最終評価・試合の勝敗と最終順位）](participant-guide.md#日次評価と最終評価試合の勝敗と最終順位) を参照してください。

## 実環境ベンチマーク

信頼済みホストには `battle/` のuv環境、Docker、運営が準備したシナリオ素材を用意する。Battle Server、RandomAgent、Sample Factory Agent、ResNet-18の推論負荷を持つサンプルAgentは開発側でビルドしたイメージを渡す。ResNet-18の未学習サンプルは性能確認用。

`battle/scripts/benchmark_competition.py` は RandomAgent 1試合、Sample FactoryとResNet-18の1・2・4並列、ResNet-18同士の4並列を順番に計測する。試合別にp50/p95/p99/最大の行動応答時間、準備時間、起動時間、利用可能な場合はcgroup v2のピークRAMを記録する。実行ごとの専用状態ディレクトリはUnixソケットのため短い絶対パスを使う。各ケースの結果JSONには試合設定とイメージの識別情報が含まれる。
