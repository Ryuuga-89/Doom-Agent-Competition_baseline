# 試合固有Human Agent

独立した[`human/`](../human/README.md)がWeb処理を内包する。旧Gateway経路は非推奨（[移行案内](../web/README.md#運用と移行)）。
本書は単体コンテナの契約を扱う。実試合では [MatchRuntime](match-runtime.md) が起動と Join 取得を、[Human Ingress](human-ingress.md) が HTTPS/WSS 中継を担当する。

```mermaid
flowchart LR
  B[Browser] -->|local test TLS relay / Human Ingress| W
  H[Trusted host UID] -->|private Join UDS| J
  P[ParticipantControl] -->|PREPARE / READY / START UDS| L
  G[Battle Server / local public I/O fixture] <-->|unchanged Game I/O UDS v1| R
  subgraph Human Docker - nonroot / network none
    W[Human Web Server - static UI / auth / control WS / frames WS]
    J[Join information server - SO_PEERCRED]
    L[Participant lifecycle]
    R[AgentRunner]
    C[Human Controller - expiring input / SafeAction]
    F[Frame Streamer - latest observation / JPEG]
    J --> W
    W --> C
    W --> L
    L --> R
    R <--> C
    C --> F
    F --> W
  end
```

## 再利用と依存

- `vizdoom_battle.human_input`で入力の型、排他キー、中立化、250ms失効、マウス/武器の一度だけの適用、SafeAction生成、最新Observation保持を実装する。
- `AgentRunner`、PublicObservation/SafeAction、AgentRequirements、既存INIT/RESET/OBSERVATION/ACTION/MATCH_ENDをそのまま利用。公開Game I/O v1・Game Profile・MatchConfigを変更しない。
- `human/ui/`が `bindInput`、`Control`、`readFrame/drawFrame` を管理し、同ディレクトリのnpm環境で画面をビルドする。
- Gatewayの認証・generation/seq・入力レート・JPEG/credit方式を、Human内の試合固有処理として移設。新しいフレームワークは導入せず、既存と同じFastAPI/Uvicorn/Pillow/WebSocketを独立uv環境に置く。BattleからHumanやWebへの依存は追加しない。

## 認証・Join情報

Humanが起動ごとに32 random bytes由来の招待資格を生成する。サーバー自身に設定された試合とslotのパス `/matches/{match_id}/slots/{slot}/` だけを処理する。資格は120秒で失効（設定可能）。一度だけCookieに交換でき、再利用は禁止。秘密をURL query/ログ/MatchResultへ出さない。

信頼済みホストはWeb UDSとは別の**Join UDS**へ`JOIN <slot>\n`（例: `JOIN 1\n`）を送り、`{match_id, slot, url, invite, expires_in_seconds}`のJSONを1行受け取る。
Human側が`--trusted-uid`に一致するLinux `SO_PEERCRED`の接続UIDを検査し、一致する接続だけを採用する。償還済み・失効・終了後は`{"available": false}`を返す。
これは信頼されたローカル呼出元への受け渡しであり、公開HTTP管理APIではない。[MatchRuntime](match-runtime.md) の `get_join_info(slot)` は、対象slot・`WAITING_READY`状態・未停止・対象Ingressルートの有効性を確認した上でJoin UDSから招待情報を取得するAPIである。取得したURLと招待の配布は信頼済み呼出元が担い、秘密を出力・永続化せず安全な別経路で本人へ渡す。

ブラウザは`POST {base}/api/session`の`Authorization: Bearer <invite>`で交換する。応答Cookieは`__Secure-vizdoom-human`、`Secure; HttpOnly; SameSite=Strict`、Pathは当該試合/slotのみ、有効期限600秒（設定可能）。認証ヘッダーはサーバーの固定資格と定時間比較し、OriginとHostの単一・完全一致を必須とする。クロスサイト要求、重複Origin/Host、query付リクエストを拒否する。ログイン試行は毎秒10件以下。未認証でも安全な静的UIは配信するが、状態・映像・操作を取得できない。

再接続では有効Cookieを再利用できるが、操作権限は最大1本、framesも最大1本。所有接続ごとにgenerationを増やし、seqは1から連続。旧generation、重複/欠落seq、未知キー、重複キー、非有限数、不正な非active操作を拒否する。切断時は保持キーと未消費マウス/武器を即時クリア。映像だけの切断でも操作接続を解放する。ブラウザも入力をリセットし、再接続後はPointer Lockを再取得する。

## Web通信

| 経路 | 内容 |
| --- | --- |
| `{base}/` | 招待入力とCanvas。HTML/CSS/JSはHumanイメージ内。 |
| `POST {base}/api/session` | 上記の一度だけの認証。試合作成APIはない。 |
| `GET {base}/api/status` | 認証済みのみ。Web起動/ready/starting/runningと操作接続状態。秘密は含まない。 |
| `{base}/ws/control` | Cookie + 正確なOrigin/Host。開始時`{generation}`、入力`{generation,seq,active,keys,attack,dx,weapon}`、応答`{seq,forwarded,process_ms}`。準備中の入力はREADY判定にのみ使い、RESETで破棄。 |
| `{base}/ws/frames` | 同じ認証。`next -1`、以降`next <last_tic>`で1枚ずつ要求。big-endian uint64 tic + JPEG。先読み/二重creditは禁止。 |

WSメッセージは1024 byte以下、入力は毎秒120件以下（再接続しても計数を維持）。操作/映像各1本、認証前を含むHTTP/WS接続は16本以下・listen backlog 8、初回HTTPヘッダーとkeepaliveは各2秒。Uvicornのリクエスト同時数制限だけではUpgrade前を制限できないため、H11の接続受付でも上限を検査する。WS圧縮を無効化。Cookie期限は待機中にも検査する。

RGB planar画像をPillowでquality 80のJPEG（最大256KiB）にし、要求された1枚だけ送信。未送信Observationは1枚だけ保持し、新着で置換する。JPEG処理は別スレッド。送信の待機上限1秒、要求受信上限10秒。遅い表示でGame I/Oや入力スレッドを塞がない。

## 準備と実行

Web待受を開始してもREADYではない。PREPARE後、認証成功・control接続・frames接続・250ms以内のactive入力が揃ったときだけ`READY 1`。
ブラウザの`active`は既存`bindInput`でPointer Lock・フォーカス・可視状態が揃った場合のみ送る。READY通知後からSTART/RESETまで準備を監視し、失われれば制御接続を閉じて失敗させる。ブラウザが申告する状態は信頼性の保証ではなく、操作準備の確認である。

`START 1`後に初めてGame I/Oへ接続する。準備制御接続は最終終了まで保持。RESETで準備中の入力を消去し、以降はAgentRunnerを通常運転する。準備期限と実行時期限は別で、RESET後は入力が250msで失効し、最後のactive入力から約5秒でGame I/Oを閉じて中断する。inactive heartbeatは5秒期限を延長しない。

単体コンテナは終了時に Cookie・招待・入力・Observation を失効し、control / frames / Join 接続・Runner・ソケットを回収する。MatchRuntime 管理下では正常な MATCH_END の受信をホストに通知して待機し、ホストが対象ルートを失効させてからコンテナと専用ディレクトリを回収する。SIGKILL 時もホストの所有記録から回収する。

## 隔離と関連仕様

非rootで実行し、slot 0 は 21001:22001、slot 1 は 21002:22002 を使う。各コンテナは `--network none`、read-only rootfs、cap-drop ALL、no-new-privileges、CPU 1、RAM 512 MiB、64 PID、bounded tmpfs。Docker socket・他slot・他試合・ホスト秘密ファイルはマウントしない。Web UDS、Join UDS、準備制御、Game I/Oは別の専用ディレクトリに分離。ポート公開なし。Web/Join socketのmode 0666はprivateホスト親ディレクトリと専用mountの内側でのみ使用する。Join側では追加のUID認証を行う。

HTTPS/WSS の試合・slot別の転送と失効は [Human Ingress](human-ingress.md) を参照。Human イメージの起動設定、Join 取得、準備期限・READY 喪失時の扱いと所有回収は [MatchRuntime](match-runtime.md) を参照。
