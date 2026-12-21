# Web Gateway v1

> 旧 Gateway の仕様記録。現在の運用は [Human 対戦 Quickstart](../web/README.md#quickstart) を参照。

Gateway は一人のオペレーターが、準備済み AI を相手に Human vs AI を 1 試合ずつ実行するための窓口です。標準の `duel-human-vs-ai@1.0.0`（35 tic/s、8,400 tic、K=1）を使います。

## 当時の実行環境

旧 Gateway はループバックで起動し、ブラウザを別端末で使う場合は SSH 越しに接続しました。準備済みの対戦イメージ、オペレーター鍵、Agent の許可リストを使い、ビルド済みの `web/frontend/dist/` を同じ Origin で配信しました。 [旧環境の検証記録](validation/issue-51-web-human-audit.md)

既定の状態ディレクトリは `~/.vzweb` です。別の場所を指定するときは、短いパスでオペレーター自身が所有する専用ディレクトリを使います。Gateway は直下の試合記録とその配下の Battle 所有記録を使って再起動時に回収します。状態ディレクトリは再起動をまたいで保持してください。

## HTTP

| メソッドとパス | 要求・応答 |
| --- | --- |
| `POST /api/session` | `Authorization: Bearer <operator key>`。201 と `expires_in_seconds`、HttpOnly・SameSite=Strict のセッション Cookie |
| `GET /api/agents` | 200 と `{"agents":[{"id":"random"}]}` |
| `POST /api/matches` | `{"agent_id":"random","seed":42}`。202 と試合 ID、状態、メディア計数 |
| `GET /api/matches/{id}` | 200 と `id`、`status`、`stop_reason`、`result`、`media` |
| `POST /api/matches/{id}/stop` | 202。停止要求後は GET で回収の完了を確認する |

ホスト名・ポート・スキームを含む完全一致の Origin を検査します。ブラウザの同一 Origin GET が Origin ヘッダーを省略した場合は `Sec-Fetch-Site: same-origin` を要求します。セッション Cookie の有効期間は 1 時間で、失効すると進行中の試合も停止します。試合がないときにオペレーター認証をやり直すと直前の Cookie が失効し、Gateway 再起動では全 Cookie が失効します。再認証後は同じオペレーターが過去の結果を取得できます。

状態は `starting`、`running`、`stopping`、`completed`、`aborted`、`cleanup_error` のいずれかです。開始要求の JSON は 1 KiB までで、許可された Agent ID と 0〜2³²−1 の整数 seed を受け付けます。同時開始や試合中のセッション再発行は 409 です。回収を確認できない場合は 503 で次の試合を拒否します。

`result` は終了後の MatchResult v1 です。Gateway の応答には試合結果、Human の操作・フレーム計数、回収の成否を載せます。ファイルパス、Docker の詳細、スタックトレースなどを含む元の検証記録はホストの状態ディレクトリ内に保存します。

## WebSocket

Cookie と完全一致の Origin が必要です。1 試合につき操作接続 1 本、映像接続 1 本を受け付けます。

- **`/ws/matches/{id}/control`** は、接続時に `{"generation":1}` を返します。再接続するたびに世代を更新します。クライアントは接続ごとに `seq:1` から連続する整数で、毎回すべてのフィールドを送ります。

  ```json
  {"generation":1,"seq":1,"active":true,"keys":["w","lshift"],"attack":false,"dx":12,"weapon":0}
  ```

  キー、攻撃、旋回量、武器選択の値は [Web Human Agent の入力仕様](web-human-agent.md) と同じです。`dx` と `weapon` はそのメッセージ限りです。フォーカス喪失・Pointer Lock 解除時は `active:false` と空のキー、攻撃なし、`dx:0`、`weapon:0` を送ります。通常は操作がなくても `active:true` の空入力を 250 ms 未満の間隔で送信します。返信は `seq`、`forwarded`、`process_ms` です。`forwarded` は IPC へ書き込んだことを表します。試合起動中に IPC が未接続なら `false` を返し、その操作は破棄します。

  テキスト JSON は 1 KiB、頻度は試合全体で直近 1 秒間に最大 120 通です。操作が途切れて 250 ms が経つと接続を閉じ、受信途中の旧世代の入力を破棄します。切断・拒否時は操作権限を手放す前に中立入力を送ります。

- **`/ws/matches/{id}/frames`** は、最初のテキスト `next -1` に対して最新フレームを返します。受信後は `next <前に受信したtic>` を送ります。バイナリ応答は先頭 8 バイトがビッグエンディアンの符号なし tic、残りが 640×480 の JPEG（画質 80、最大 256 KiB）です。映像接続に操作 JSON を送ると接続を閉じます。送信・変換中のフレームに加えて、待機中のフレームは最新 1 枚だけ保持します。JPEG 変換は別スレッドで行います。

## 起動・停止・回収

1. Gateway が状態ディレクトリの排他ロックを取得します。試合ごとの所有ディレクトリを `0700` で作り、MatchConfig を記録してから `0600` の AF_UNIX ソケットで待ち受けます。
2. Gateway が Battle の uv 環境の Python でホストワーカーを起動します。ホストワーカーが既存の `evaluate()` を呼び、Orchestrator が所有記録を作成してから Battle ワーカーを起動します。Battle ワーカーが Server・AI コンテナと Web Human Agent を起動・管理します。
3. Web Human Agent は同じ UID の Gateway に一度だけ接続します。Gateway から Agent へ、4 バイトの長さと入力 JSON を送ります。Gateway が IPC 用連番とホスト単調時刻を付けます。逆方向は `WHF1` ヘッダーと公開 RGB のみです。ブラウザの再接続でも、この IPC は同じものを使います。
4. Agent が RESET または最後の有効な `active:true` を起点に 5 秒の期限を適用します。`active:false` はその期限を延長しません。切断後に操作を再開する場合は、残りの猶予内に新世代の入力を送ります。250 ms を過ぎた入力は Agent 側でも失効します。この期限が標準 Human の Battle 側 Action タイムアウトに先行します。
5. 停止要求・Gateway 終了時は IPC を閉じ、ホストワーカーの標準入力パイプを閉じます。Gateway が強制終了した場合も、OS が両方を閉じます。ホストワーカーはパイプの EOF を検出すると既存 Orchestrator にキャンセルを通知します。Agent は IPC 切断時に操作を消去して Battle 接続を終了します。
6. Battle の回収は既存の所有ラベル、コンテナ ID、プロセスの所有記録を使います。ホストワーカーが強制終了した場合は Gateway が別プロセスでその試合を回収します。両方が落ちた場合は、Gateway が次回起動時に未回収の試合を処理します。実行中・回収中は別 Gateway が同じ状態ディレクトリを取得できません。

## 再現用テスト

リポジトリ直下で[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定し、`cd web/backend` して実行します。

```bash
uv lock --check
uv run --locked python -m unittest discover -s tests -v
PYTHONPATH=. uv run --locked python tests/validate_gateway.py \
  --assets "$ASSET_DIR" \
  --server-image vizdoom-battle:web-human --ai-image vizdoom-random-agent:web-human \
  --output "$RUN_DIR/gateway"
```

Docker 検証用クライアントはループバックへ接続し、各試合の結果、回収証拠、JPEG と操作の計測を出力します。通常完走は約 4 分です。短い再確認には `--mode stop`、個別の障害試験には `--mode gateway_kill` などを指定します。
