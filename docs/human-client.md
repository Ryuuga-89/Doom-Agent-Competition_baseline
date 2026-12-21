# Human Client（Issue #10）

> 歴史的資料。以下の起動・再現コマンドは旧実装の検証時点のものです。現在の操作手順はWeb版を参照してください。 [Web Human Quickstart](../web/README.md#quickstart)

## 起動

同一ホスト上の信頼されたpygame GUIが、AIと同じ公開UDS v1に接続する。
Humanはslot 1（640×480）、AIはslot 0（160×120）。標準Profileは
`duel-human-vs-ai@1.0.0`、Realtime 35 tic/s、K=1で、毎tic新しい入力を送る。
AIのGameIO fingerprintは`duel-ai-vs-ai@1.0.0`のslot 0と一致し、同じ
Prepared image、Agent Profile、checkpointを利用できる。

```bash
cd battle
uv sync --locked
# 既存の手順でssl2を取得し、Server/AIイメージを準備する
uv run --locked python scripts/fetch_ssl2.py artifacts/scenario
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue10 .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:issue10 .
# docs/examples/match-duel-human-vs-ai.jsonをコピーし、AI imageと
# sandbox_policy.idをそれぞれ準備済みimageとdefault-cpuに設定する
uv run --locked python -m vizdoom_battle.sandbox \
  --match artifacts/human-match.json --assets artifacts/scenario \
  --server-image vizdoom-battle:issue10 --output artifacts/human-result.json
```

ローカルのX11/Wayland等、pygameのGUIが使えるセッションで起動する。
DockerへDISPLAY、X11/Wayland socket、入力デバイスをmountしない。
ServerとAIは従来どおり兄弟コンテナで、`network=none`・専用UDS・異UID/GID・
read-only filesystem・CPU/RAM/PID制限を維持する。Humanだけがホストプロセス。
Humanが取得するのは自身の公開画像と許可された測定値のみ。
GUIは既存のViZDoom推移依存pygame-ce 2.5.8を再利用し、新しい依存を追加しない。
Trainingへの依存・importを追加しない。

遠隔起動用`python -m vizdoom_battle.play`はSDLのwarp方式を既定とする。
Xvnc上のraw入力で絶対座標が相対量として届くケースを避けるためで、
比較用に`--mouse-mode raw`を指定できる。`run_gui`の直接起動では従来どおりSDL環境設定に従う。
明示的な診断と実機での再確認は[マウス修正記録](validation/issue33/mouse-fix/README.md)を参照。

Runtimeの既定wall_secondsは360秒。標準8,400 ticの理想240秒に120秒の余裕がある。
Realtimeでは「試合tic数÷35＋60秒」未満の設定をコンテナ作成前に拒否する。
過負荷でも35 tic/sを保証するものではなく、上限超過時は試合を中断・回収する。

## 操作と停止

| 入力 | Game Action |
|---|---|
| W/S | 前進/後退 |
| A/D | 左右移動 |
| マウス左右 | 水平回転（1 pixel=0.15度、毎tic -15〜15度に制限） |
| 左クリック / Space | 攻撃 |
| Shift | 走る |
| E | Use（ドア等の操作） |
| 1〜7 | 武器変更（単発） |
| Esc / ウィンドウを閉じる | 接続を閉じて試合中断 |

上下マウス移動を無視し、freelook（上下視点変更）・ジャンプ・しゃがみを追加しない。
前後/左右の相反する同時押しは双方解除する。押下状態は次のticにも維持し、
マウス回転と武器変更は送信するActionごとに消費する。長いマウス移動の超過分は捨て、
後続ticに入力を残さない。

フォーカスを失うと即座に押下・マウス状態を解除し、No-op（全成分ゼロのAction）を送る。
5秒以内の復帰では新しい入力だけを受け付け、過去のキー押下は復元しない。
5秒を超えると終了する。GUIイベント処理が1秒以上止まった場合も通信側で終了する。
操作せず画面を見ている正常な状態は終了条件にしない。
プロセス全体の停止ではServer既存のAction応答期限10秒で終了する。
RuntimeはHuman子プロセスをwaitし、必要ならterminate→killし、Dockerコンテナ・
専用UDS・Engine/workerを回収する。通信スレッドの待機中もGUIは入力処理を続け、
Escで受信待機を解除できる。

## 測定の定義

MatchResultに既存の戦績・終了理由・pacingと`human`を保存する。
タイミングは同一ホストのmonotonic clockで測り、最大10,000標本を保持し、
件数・平均・p95（95%の標本が収まる値）・最大値をmsで出力する。

| 項目 | 測定区間 |
|---|---|
| input_poll_to_action | GUIが入力イベントを取得してから、通信側がActionを生成するまで |
| observation_payload_receive | UDSヘッダ36 byteの受信完了から画像payload全体の受信完了まで |
| observation_decode_to_flip | 観測をdecodeしてactへ渡してから、その画像のdisplay.flip完了まで |
| display_flip_call | pygame.display.flip呼出し自体 |
| input_poll_to_following_flip | 取得した入力をActionに採用してから次のtic以降の画像を表示するまで（起点は入力取得） |

最後の指標には次のEngine進行・Realtime待機・転送・描画を含むが、画像中の
特定pixelがその入力で変化したことや、GPU/モニターの物理的表示完了は保証しない。
OS入力キュー投入からGUI取得まで、物理デバイスの入力遅延、液晶の応答は含まない。
画像はGUI側に最新1枚だけ保持するため、表示が遅いと古い表示を置き換える。
公開プロトコル上の観測受信・Action返答・ゲームticは省略しない。

## 再検証

```bash
cd battle
uv run --locked pytest
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' \
  uv run --locked python scripts/validate_human.py \
  --assets artifacts/scenario --output artifacts/issue10 \
  --ai-image vizdoom-sf-checkpoint:issue8
```

`libX11`・`libXtst`・Xvfb・xauthとDockerが必要。専用仮想画面に本物のX11イベントを
XTestで投入する。通常試合、フォーカスの停止/復帰、Esc、フォーカス長期喪失、
Humanプロセス切断/停止を検証する。同じAIイメージでAI対AIも完走する。
入力・描画の単体テストのSDL dummyイベントとは分けて扱う。
実測結果・環境・実際の人間による未検証事項は[検証記録](validation/issue-10-human.md)を参照。

## 遠隔接続

Issue #33の第1段階は、K12上の既存GUIをTigerVNCとSSHトンネルで操作する。
独自Gatewayは追加しない。[セットアップ・起動CLI・実機チェックリスト](human-vnc.md)を参照。

### 将来のHuman Gateway（設計のみ）

Human Gatewayが認証・接続の所有権・帯域/入力制限・切断期限を管理し、認証済みの
接続だけを該当HumanのUDSに変換する。公開GameIOは維持し、Docker管理APIや
Referee情報は公開しない。初期版にネットワーク待受・遠隔操作・認証設定を追加しない。
