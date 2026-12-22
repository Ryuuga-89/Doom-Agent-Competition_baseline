# Server–Agent protocol v1

ServerとAgentは、Agentごとに専用の`AF_UNIX/SOCK_STREAM`を1接続だけ使う。
stdout/stderrはログ専用であり、画像・行動の通信に使わない。
この通信層はEngine非依存の部品と参考Agentを提供する。試合進行は[Match Controller](match-controller.md)、コンテナ隔離は[Docker隔離Runtime](docker-sandbox.md)、SF向け変換は[SF Agent Profile](sf-agent-profile.md)が担当する。

## 固定ヘッダと互換性

すべてnetwork byte order（big endian）。ヘッダは36 bytes、Python表記`!4sHH16sQI`。

| offset | bytes | 内容 |
|---|---:|---|
| 0 | 4 | magic `VZBP`（hex `565a4250`） |
| 4 | 2 | protocol version、現在は`1` |
| 6 | 2 | type: INIT=1 / RESET=2 / OBSERVATION=3 / ACTION=4 / MATCH_END=5 / ERROR=6 |
| 8 | 16 | UTF-8 match IDのSHA-256の先頭16 bytes |
| 24 | 8 | unsigned step ID |
| 32 | 4 | unsigned payload length（ヘッダを含まない） |

match IDは1～256 UTF-8 bytes。接続前に両側へ同じIDを渡し、INITでも文字列を照合する。
ハッシュは振り分け・取り違え検出用で、認証用ではない。
各フレームのmatch keyとstep IDを照合し、別試合・古いstep・飛び越しを拒否する。
protocol versionは完全一致のみ対応する。GameIO.versionおよびGame Profile.versionは
別の契約バージョンであり、protocol versionの代用にはしない。
未知のmagic/version/type、サイズ上限超過はpayload受信前に接続を閉じる。

OBSERVATIONのpayload上限は4 MiB、それ以外は64 KiB。
部分readを繰り返して正確な長さを読み、EOF（読み込み途中の切断を含む）は失敗とする。
受信はヘッダからpayload末尾まで共通の絶対期限を使い、1 byteずつ送る相手でも期限を延長しない。
送信もヘッダ＋payload全体で期限を共有する。既定は各操作5秒、正の有限値で変更可能。
connect/acceptにも期限を設ける。送信と受信は別々の期限なので、exchange全体は最大で両者の合計。
ERRORのbest effort送信には追加で最大1送信分の期限がある。
受信領域は検査済みlengthに限定し、無制限な確保や受信待機を行わない。

OBSERVATION以外のpayloadはUTF-8 JSON。最大ネスト深さ32、重複キー・NaN・Infinity・
有限範囲を超える小数・不正UTF-8・末尾の余分なデータを拒否する。
構造を保ったJSONとして解釈できるがAction契約に違反する値は、後述のNo-op規則を使う。
画像をJSON/base64へ入れない。

ヘッダの互換性fixture（ACTION / key=`00..0f` / step=`0102030405060708` / payload=`{}`）:

```text
565a4250 0001 0004 000102030405060708090a0b0c0d0e0f 0102030405060708 00000002
```

## 状態とメッセージ

1接続は1試合。stepは0から始まり、OBSERVATION/ACTION交換ごとに1増える。
stepは接続上の観測番号。初回観測のticは0以上で、次からは通常、前回tic＋GameIO.decision_interval（K）となる。
RESETはstepを消費しない。再接続・同一接続での2試合目・2回目のRESETはサポートしない。

```text
Server                         Agent
  INIT offer (step 0) --------> NEW
  <--------------------------- INIT AgentRequirements
  READY                        READY
  RESET {} ------------------> reset(io)
  <--------------------------- RESET {} (ack)
  ACTIVE                       ACTIVE
  OBSERVATION (step n) -------> act(observation)
  <--------------------------- ACTION (step n)
  step := n+1                  step := n+1
  ...
  MATCH_END {reason} ---------> close()、接続close
  接続close
```

| type | 方向・状態 | payloadと動作 |
|---|---|---|
| INIT offer | Server→Agent、NEW | `match_id`, `slot`（0/1）, `profile_id`, `profile_version`, `io`, `fingerprint`の6キー。`io`はGame Profile.io_for(slot)の完全なGameIO。fingerprintは既存のcanonical JSON SHA-256 |
| INIT response | Agent→Server、NEW | 既存のAgentRequirements JSON。`agent_profile_id`, `agent_profile_version`, `required_io`。Serverはrequire_compatibleで完全一致を検証。AgentもofferのGameIOとfingerprintを要求と照合 |
| RESET | Server→Agent、READY | 空object。Agent.reset(io)が成功したら空objectをRESETで応答。両側ACTIVEへ移る |
| OBSERVATION | Server→Agent、ACTIVE | 下記のバイナリ。Agentは1つのACTIONで応答する |
| ACTION | Agent→Server、ACTIVEで応答待ち | 既存の`buttons`, `turn_delta`, `weapon` JSON。Profileの順序・型・値域・同時押し制約に従う |
| MATCH_END | Server→Agent、READY/ACTIVE | `{"reason":"completed"}`等のreason文字列のみ。Agentはcloseし、ACKは返さない |
| ERROR | 双方向、終了前の任意状態 | 本実装の送信値は`{"code":"SESSION_FAILED"}`。受信側はpayloadの診断情報を信頼せず接続終了。入力や例外全文を送り返さない |

ServerSession.initialize()の戻り時点では互換性検証済み。
RESET前にEngine初期化を行えるようREADYを設けているが、Engine呼び出し自体は実装しない。
READY状態でのMATCH_ENDにより、ゲーム開始前の中止も通知できる。
通常、finish()は未応答のActionがない時に呼ぶ。1つのSessionに対する操作は直列に行い、
同一Connectionで複数threadからsend/receiveしない。異なるAgentのSessionは並列実行できる。

不正Action値は既存のvalidate_actionで**全成分No-op**とし、ActionResult.accepted=falseと
安全なreasonを呼び出し側へ返す。stepは進む。構文エラー、状態・match/step不一致、
不正Observation、切断、Agent例外は接続全体の失敗とする。以下の大会の行動受信を除き、timeoutも接続全体の失敗とする。
失敗時は可能ならERRORを送り、必ず接続を閉じる。transportが既に閉じていたらERRORは届かない。
失格・猶予回数・対戦全体の中止判断は[Match Controller](match-controller.md)側の責務で、この通信層では決めない。

### 大会の行動受信期限

行動期限が設定された `competition-ai-vs-ai@1.0.0` では、観測送信完了から100 ms以内にACTIONフレーム全体が揃わない場合、そのslotに当該意思決定のNo-opを適用する。Serverはそのstepを期限切れにし、次の意思決定の冒頭で、届いている範囲だけ非ブロッキングで読む。部分フレームの続きは接続ごとに保持し、揃った期限切れACTIONは同じmatch・stepのフレームとして検証して捨てる。

前の応答がまだ揃わないslotには観測を送らず、その意思決定にもNo-opを適用する。省略した観測はwireのstepを消費しない。Agent上ではstepが連続し、観測のtic差はKの正の倍数になる。新しい観測へのACTIONはその観測のstepで返す。最終意思決定が期限切れでも、Serverは最後に送信した観測の次のstepでMATCH_ENDを送れる。その場合、配布Runnerは期限切れACTIONの書き込みが切断で失敗しても、正しいMATCH_ENDを読めれば通常終了する。

ヘッダ・ペイロード・Game I/Oの形式はv1のまま。大会以外は従来のtic順序と期限処理を使う。独自の大会クライアントは観測のticの飛びと、推論中に届くMATCH_ENDに対応する。

## Observationのバイナリ形式

GameIOが画像サイズ・項目の並び・値域を決定する。payload中に項目名・画像メタデータを
重複して持たせず、接続時に完全一致した契約を使う。

| 順序 | 形式 | 内容 |
|---|---|---|
| 1 | uint64 | tic |
| 2 | GameIO.observation.measurementsの順 | int項目はsigned int64、boolはuint8（0/1だけ） |
| 3 | uint8列 | RGB8_CHW。R plane、G plane、B plane各height×width。圧縮なし、行間paddingなし |

int64に収まらない測定値域のGameIOは接続設定時に拒否する。
標準Profileは23個のint＋deadのbool、合計24項目で、順序は
health / armor / ammo / dead / selected_weapon / user2 / attack_ready / player_count /
weapon0..7 / ammo0..7。負のhealth・ammo/selected_weaponの-1・負のuser2も契約範囲内なら保持する。
SF用の23次元配列や正規化には変換しない。

標準AI 160×120ではpayloadは57,793 bytes、高解像度640×480では921,793 bytes。
ヘッダを含むフレームはそれぞれ57,829 / 921,829 bytes。
受信後はProfile由来の正確な長さ・bool・型・値域を検証する。
Serverへ渡す観測はproject_observationまたはvalidate_observationを通したPublicObservationとし、
送信時にも再検証する。RefereeFrame全体・座標・敵情報・depth・labelsはシリアライズしない。

## 専用ディレクトリと接続の分離

```text
trusted-match-root/           # Agentへmountしない
  agent-a/agent.sock          # agent-a/だけをAgent Aの/run/vizdoomへmount
  agent-b/agent.sock          # agent-b/だけをAgent Bの/run/vizdoomへmount
```

AgentListenerは**まだ存在しないディレクトリ**をmode 0700で作り、socketを0600で作る。
既存ディレクトリ・stale socketを勝手に削除しない。acceptは1回限りで、受け付けたら
listening socketを閉じる。再接続を許さず、追加接続から試合へ参加できない。
context終了時には自分のsocketとディレクトリを削除する。
受け付けたConnectionはServerSession.close()/finish()/失敗経路で個別に閉じる。

`AgentListener.accept(timeout=...)`は接続受付だけに別の有限期限を指定できる。
省略時は従来どおりlistenerのtimeoutを使い、返すConnectionは常にlistener本来のframe期限を持つ。
Docker Serverの両slot共通の起動準備期限と、接続後の10秒期限の関係は
[SandboxPolicy](docker-sandbox.md)を参照。新しいメッセージや状態は追加しない。

別Agentには**親ディレクトリも相手のディレクトリも渡さない**。コンテナごとに
対応するディレクトリだけをmountし、Agentは`--network none`で実行する。
AgentListener.agent_mount()はDocker Engine Mount形式で、その専用ディレクトリだけを
`/run/vizdoom`へread-onlyで渡す設定を返す。read-onlyでもUDSへの接続・通信は可能。
テストではA/BのMount sourceがそれぞれ自身の専用ディレクトリだけを指し、
親や相手のsocketを含まないことを確認する。Dockerの起動自体は行わない。
Docker管理ソケット・Engine通信ポートは渡さない。
0700/0600は同一UIDでの利用を前提とする。別UIDのコンテナへの所有者割当・実際のmount分離・
アクセス拒否確認は[Docker隔離Runtime](docker-sandbox.md)で行う。ホスト上の同一UIDプロセス試験だけでは
悪意あるAgentのファイルシステム隔離を保証しない。

## 利用と再検証

Battle環境で、呼び出し側はAgentごとにAgentListener(directory)を用意し、
acceptしたConnectionからServerSession(connection, match_id, profile, slot)を作る。
initialize → reset → exchange(observation)を繰り返し → finishの順に呼ぶ。
両Agentのexchangeは別thread等で並列に呼べる。実例はtest_two_processes_parallelを参照。

Agentの最小インターフェースはreset(io), act(PublicObservation)→SafeAction, close()。
AgentRunner.run()は正常終了・接続失敗・reset/act例外でもclose()を1回呼び、
close()が例外を出しても接続を閉じる。Agentの計算自体を強制停止するwatchdogは持たない。
停止しないAgentプロセスの回収は[Docker隔離Runtime](docker-sandbox.md)が行う。
RandomAgentはProfileの同時押し制約と値域を守る参考実装。

```bash
cd battle
uv sync --locked
# Serverが専用socketをlistenしてから起動する。slotとProfileはServer設定に合わせる。
uv run --locked python -m vizdoom_battle.agent_runner \
  --socket /run/vizdoom/agent.sock --match-id match-001 --slot 0 \
  --profile duel-ai-vs-ai --profile-version 1.0.0 --seed 123 --timeout 5
# Engine、Docker、学習framework不要の実UDSテスト
uv run --locked pytest tests/test_protocol.py tests/test_transport.py tests/test_agent_session.py
```

codec（protocol.py）はsocketやEngineを扱わず、transport.pyはGameIO・状態遷移を扱わない。
状態遷移はagent_session.py / agent_runner.pyに置く。[独立 Human Agent](human-container.md)や[SF Agent Profile](sf-agent-profile.md)も
同じGameIO・wire codecを使用する。この通信層はTrainingに依存せず、
独立配布のAgentクライアントパッケージは切り出していない。
