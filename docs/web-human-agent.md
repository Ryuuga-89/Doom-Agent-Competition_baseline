# Web Human Agent のローカル IPC

> 旧 Gateway が使ったホストプロセス方式の仕様記録。現在の経路は [独立 Human Agent](human-container.md) を参照。

Web Human Agent は K12 ホストの Human slot 1 で動く。既存の AgentRunner が公開 UDS v1 の INIT、RESET、OBSERVATION、ACTION、MATCH_END を処理する。Gateway との通信は試合専用の AF_UNIX/SOCK_STREAM で行う。

ブラウザ側の認証、接続世代、HTTP/WebSocket API、およびホスト上の起動・回収については [Web Gateway v1](web-gateway.md) を参照してください。

## ホストからの起動

信頼済みホストコードから Human 戦を実行するには `evaluate(..., web_human_socket=path)` で 1 試合分の接続先を渡す。評価 CLI と単一試合 Sandbox CLI のオプションは `--web-human-socket`。Orchestrator のホスト用バッチ設定では各 Job に `web_human_socket` を指定する。Human slot 1 は Web Human Agent で起動し、接続先が未指定なら起動前に拒否する。Runtime は Docker に問い合わせる前にディレクトリとソケットの種別・所有者・権限を検査する。

Gateway は現在のユーザーが所有する、他ユーザーに権限のないディレクトリ（例 `0700`）に、同ユーザー所有の `0600` ソケットを試合ごとに作成し、試合起動前に listen する。ソケットには短い絶対パスを指定する。Agent は接続時にソケットの権限と接続相手の UID を検査する。Gateway は 1 接続を受け付け、その接続を試合終了まで維持する。Gateway が自身のソケットを片付け、Runtime が Battle 用 UDS、子プロセス、Docker コンテナを片付ける。

## Gateway から Agent への入力

各メッセージは 4 バイトの符号なしビッグエンディアン長（1〜1024 バイト）に続く、UTF-8 の JSON オブジェクト。全フィールドを毎回送る。

```json
{"seq":0,"sent_ns":1234567,"active":true,"keys":["w","lshift"],"attack":true,"dx":12,"weapon":3}
```

- `seq` は接続内で単調増加する符号なし 64 ビット整数。途中の欠番は許容する。
- `sent_ns` はホストの単調時計のナノ秒値（Python の `time.monotonic_ns()`）。Gateway が操作を受け付けた時刻を使う。キューからの再送時も時刻を更新しない。
- `keys` は `w`、`s`、`a`、`d`、`space`、`lshift`、`rshift`、`e` の押下状態。重複は不可。反対方向を同時に押すと、その軸の移動は停止する。攻撃は `attack` または `space` の押下中に適用する。
- `dx` は今回の相対マウス移動量（−2048〜2048）。正の値で右旋回し、既定感度は 1 単位あたり 0.15 度。次の Action までの移動量を集約し、現在の Profile では ±15 度に収めて 1 回だけ適用する。
- `weapon` は今回の武器選択（0 は選択なし、1〜7 は武器番号）。次の Action までに複数届いた場合は最後の選択を 1 回適用する。
- `active: false` は押下状態と未適用の操作を即時解除する。空の `keys`、`attack: false`、`dx: 0`、`weapon: 0` を送る。

RESET 前の入力と 250 ms 以上経った入力は適用されない。入力停止から 250 ms で押下状態を解除する。旋回と武器選択には個別の有効期限があり、押下状態の更新だけでは延長されない。

最後に受理した入力の時刻は `active` にかかわらず記録し、時刻が逆行したメッセージを検出する。終了期限は RESET または最後に受理した `active: true` の送信時刻から 5 秒。キーやマウス操作が空の `active: true` も期限を更新する。`active: false` を送り続けても期限はそのままで、期限内に新鮮な `active: true` が届けばその入力から操作を再開する。期限に達すると Agent が Battle 接続を閉じ、試合を中断する。Gateway 未接続、切断、不正メッセージでも試合は中断となる。再接続は新しい試合で行う。

## Agent から Gateway への画像

ヘッダは Python の `struct` 書式 `!4sQHHI`（20 バイト）。順に `WHF1`、ゲーム tic、幅、高さ、画像のバイト数を格納する。後続の画像は公開 Observation の `RGB8_CHW`（R、G、B の順に各色を平面で格納）。標準 Human slot は 640×480、921600 バイト。操作メッセージは画像と逆方向に流れ、画像の受信停止中も処理される。

Agent は送信中の画像 1 枚と次に送る最新画像 1 枚を保持する。受信が追いつかないとフレームの tic に欠番が生じる。試合終了や切断時は送信途中のフレームを破棄できる。Gateway が EOF を受けたら、受信途中のフレームを破棄して接続を閉じる。

## 検証

[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定して実行する。

```bash
cd battle
uv run --locked pytest -q tests/test_web_human_agent.py
uv run --locked python scripts/validate_web_human.py \
  --assets "$ASSET_DIR" --server-image vizdoom-battle:web-human \
  --ai-image vizdoom-random-agent:web-human --output "$RUN_DIR/web-human"
```

Docker 検証では Fake Gateway を使い、標準 Human vs AI の完走と故障時の中断・回収を確認する。起動期限試験では AI の接続を遅らせる。壁時計期限試験では実試合中に Runtime の期限判定用の時刻を進める。 [シナリオとイメージの準備](../web/README.md#quickstart)
