# Human HTTPS/WSS Ingress

[独立 Human Agent](human-container.md) の外側に通信転送だけを追加する。
公開URLは`https://<origin>/matches/{match_id}/slots/{slot}/`を保持し、パスを書き換えない。
現実装はローカル検証専用（ループバック限定）で、設定可能なOriginは`https://127.0.0.1:<port>`または`https://localhost:<port>`。
ホスト公開listenは必ず`127.0.0.1`。DNS/ACME/本番証明書・外部公開の設定は含まない。

## 通信と信頼境界

```mermaid
flowchart LR
  B[Browser: untrusted] -->|HTTPS / WSS, loopback test| E[Shared NGINX: TLS termination]
  E -->|route-specific front UDS| P[Per-route NGINX: network none]
  P -->|exact Web UDS inode| H[Human Agent: network none]
  O[Trusted host owner API] -. Docker CLI, register / unregister .-> E
  O -. bounded lease / lifecycle .-> P
  O -. lifecycle inspection only .-> H
  J[Trusted host Join client] -->|separate Join UDS| H
  H -->|separate Game I/O UDS| S[Battle / test fixture]
  R[Trusted PREPARE owner] -->|separate control UDS| H
```

- 共有TLS入口は専用Docker bridgeに1個だけ配置し、コンテナ間IP通信を禁止する。公開ポートはloopbackのTLS 1個のみ。bridgeは`--internal`ではない（検証環境のLinux Dockerではinternal bridgeの公開ポートにホストから接続できないため）。入口の任意外向きTCP通信を遮断する構成ではない。
- TLS入口が見るのは試合専用中継のfront UDSだけ。Human Web UDSにも直接は触れない。
- 試合専用中継は`--network none`、対象HumanのWebソケット**ファイル1個**をread-only bind mountする。Webディレクトリ全体さえ渡さない。Humanがソケットを再作成しても、古いmountから新しいinodeへ接続できない。
- 中継は自身のfrontディレクトリだけ書込可能。設定と監視スクリプトはRO、期限更新ディレクトリは専用。入口に他試合の秘密ディレクトリ、Join、Game I/O、PREPARE、Docker socketをmountしない。
- 全NGINXはホスト実行UID/GIDの非root、read-only rootfs、cap-drop ALL、no-new-privileges、0.5 CPU、128MiB RAM、32 PID、16MiB tmpfs。ホストのDocker権限を持つ管理コードはコンテナに入れない。
- 共有入口の侵害が全試合の転送に及ぼす影響は残る。TLS終端であるためHTTPヘッダーやCookieは通信中に通過するが、資格情報の発行・保管・検証は実装しない。認証の最終判断はHuman。

## 採用技術

公式NGINX `1.30.7-alpine`をdigest固定で使用する。Caddyも候補だが、HTTPの頻度・同時接続制限を外部モジュールなしで設定できるNGINXを採用した。
HTTP/1.1のUpgradeを明示し、TLS 1.2/1.3を使用する。HTTP/2/3は有効化しない。
[公式安定版](https://nginx.org/en/download.html)・[脆弱性修正情報](https://nginx.org/en/security_advisories.html)を選定時に確認した。
[WebSocket転送](https://nginx.org/en/docs/http/websocket.html)、[UDSとURI保持](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)、
[接続・頻度制限](https://docs.nginx.com/nginx/admin-guide/security-controls/controlling-access-proxied-http/)は標準機能を用いる。

試合専用中継を挟む理由は、共有入口のreloadに依存せず、**対象ルートの確立済みWSSだけを即時終了**できるため。
共有NGINXの設定は静的。URLの制限付きMatch ID/slotから`/routes/<match>-<slot>/front.sock`だけを選択する。
URI、Host、転送ヘッダーから任意の接続先を生成しない。正規化が曖昧なencoded path・二重slash・dot segmentは拒否する。

## 登録・失効

`ingress/src/vizdoom_ingress/owner.py`の`Ingress`を、信頼されたホストでcontext managerとして使用する。
管理用のTCP/HTTP/UDSサーバーは作らない。同一stateの複数ownerはflockで拒否する。
stateは専用の0700実ディレクトリ。既存の無関係な非空ディレクトリやsymlinkを拒否する。

1. `register(match_id, slot, web_socket, human_container, lifetime=600)`で宣言されたHumanのID/slot/Origin/Web mount・network none・稼働状態を照合。slotは0または1。Match IDはASCII英数字始まり、英数字・`.`・`_`・`-`、最大64字。
2. 最初の登録で `used/<match_id>` を排他的に作成し、各slotを `used/<match_id>/<slot>` に記録してからルートを公開する。同じ試合のもう一方のslotは、稼働中のルートと同じホスト側の `group` を渡した場合に登録できる。消費済みのslotおよび終了済みの試合IDの再登録は拒否する。旧形式の使用済みIDも有効。
3. Web inodeだけをmountした新しい試合・slot専用NGINXを作成する。front UDSの待受後、通常ファイル`active`を置いて公開する。未登録/失効ルートは404。
4. `Route`は世代付きハンドルと公開可能URLだけを持つ。参加資格は含まない。
5. `unregister(route)`は公開マーカーを除去してから対象中継を強制回収し、確立済みWSSも閉じる。他試合の中継・WSSは変更しない。同じハンドルの再取消は無害、改変ハンドルは拒否。
6. ホスト監督スレッドは約200ms間隔（Docker呼出し時間を加算）でHuman/中継の稼働・起動世代・Web inode・期限を検査する。終了、削除、再起動、inode交換、期限超過で失効する。最大32ルート、寿命は既定600秒・最大3600秒、延長APIなし。
7. 各NGINXはホストが更新する8秒期限を独立したPID 1スクリプトで検査する。ホストSIGKILL/監督停止/長いDocker障害でも、最後の更新から約8〜9秒で通信を終了する。Docker自動再起動は無効。永続one-shot開始マーカーにより、手動`docker restart`でも同じ中継を復活させない。
8. 入口の停止・再起動・Docker管理障害は`failed=True`とし、所有中継全体を回収する。復旧時は同じstateの新しい`Ingress`を作る。起動時にそのowner labelの旧コンテナ・専用network・一時routeを回収し、**使用済みIDだけを保持**する。ルートの自動復元は一切しない。

Docker管理不能の間、コンテナ/ファイルの即時削除までは保証しない。独立期限が転送を停止し、次回owner起動で回収する。
ホスト停止後の状態を正常稼働として報告してはいけない。stateの削除・別stateへの切替によるID台帳のリセットも禁止する。
本実装は複数ホスト・共有分散台帳には対応しない。ホスト再起動時も同じ専用stateを保持すること。

## ヘッダー・Cookie・資格情報

- Hostは`$http_host`、Originは`$http_origin`をそのまま渡す。設定値に置換して不正な入力を正当化しない。Hostは入口と中継でも完全一致、OriginはHumanの既存完全一致検証を使用。
- `Forwarded`、`X-Forwarded-For`、`X-Forwarded-Host`、`X-Forwarded-Proto`、`X-Real-IP`は除去する。Humanは引き続き`proxy_headers=False`。これらのヘッダーを認証根拠にしない。
- Human発行の`Secure / HttpOnly / SameSite=Strict`と`Path=/matches/<match>/slots/<slot>/`をそのまま返す。Cookie PathやLocationを書き換えない。
- UIの接続先URLは公開可能。資格情報はホストのUID検査付きJoin UDSから取得し、別の安全な経路で本人に渡す。ブラウザは既存フォームからAuthorizationヘッダーで一度だけ交換する。
- query付き要求は入口で403。資格情報はquery・Referer・引数・ログ・結果に残さない。NGINXのaccess/errorログとDockerログ保存は無効。設定/台帳に資格情報はない。
- 未認証UI配信のみ許可。操作・映像・状態の認証はHumanに保持する。他試合のCookieを手動転用してもHumanが拒否する。

## 制限

| 対象 | 上限 |
| --- | --- |
| 入口の要求頻度 | クライアントIPごと30/s + burst 30、入口全体300/s + burst 100。超過429 |
| 同時要求/WS | IPごと16、全体128。超過429。IP判定は実TCP peerのみ |
| プロセス接続枠 | 各NGINX worker_connections 256（upstreamを含む）。不完全HTTP/TLSも有限 |
| HTTP | body 1KiB、通常header buffer 1KiB / large buffer 2×4KiB、header/body待機2秒、keepalive2秒・100要求 |
| upstream | connect1秒、write2秒、readは通常HTTP15秒・操作/映像WS1020秒、downstream write2秒、buffering/一時保存/再転送なし |
| Human既存制限 | WS 1024byte・120入力/s、操作/映像各1本、250ms入力失効などを維持 |

NGINXの時間制限は原則I/O間の待機時間であり、試合全体の絶対期限ではない。絶対期限はownerのルート寿命とHumanが保持する。
不明パス等のrewrite段階での早期拒否はNGINX rate計数より前に行うため、その要求は頻度計数に入らない。上流には転送せず、接続枠・header期限で資源を制限する。
WSのメッセージ解析・認証・入力頻度はHumanの責務であり、Ingressに重複実装しない。

## MatchRuntime からの利用

- [MatchRuntime](match-runtime.md#独立-human-agent-を使う-human-vs-ai) は Container Human の Web UDS を登録してから Join 情報を取得できる状態にする。
- 終了時は `unregister` で対象ルートを失効させ、回収を確認してから Orchestrator が試合資源を削除する。
- 呼出元は単一の永続 state と owner を試合群で共有する。セッションとルートの期限は参加者準備・Server 起動・対戦実行の設定から決める。

## READY待機中のWSS設定

初期構成ではHTTP/WS両方に`proxy_read_timeout 15s`を使っていた。Framesは最初のObservationまでデータを送らないため、
READY後にAIの準備を待つだけでNGINXが切断し、HumanのREADYを失う問題があった。
クライアントからControlへ送るheartbeat（定期入力）は、Framesの上流read待機時間をリセットしない。

両段とも通常HTTPのreadは15秒のまま、正確な`/ws/control`・`/ws/frames`のlocationだけ**1020秒**へ上書きした。
TLS入口は一般ルートより先の終端一致regex、試合専用中継はexact locationで選択する。
共通のHost/Origin・Upgrade・Forwarded除去設定はserver階層で全転送locationへ継承する。
Human、公開Game I/O、ブラウザの製品コードは変更しない。WS pingへの依存も追加しない。

上限の計算は`600 + 6×60 + 60 = 1020秒`。
600秒はMatchRuntime/Humanの最大準備期限、60秒はHuman CLIのGame I/O操作timeout上限。
START後のconnect、INIT受信/送信、RESET受信/送信、最初のObservation受信を保守的に各1操作と数える。
最後の60秒はスケジューリング・JPEG化・両段の転送の余裕であり、実測した最大処理時間の保証ではない。
両段は同じ無通信期間を監視するので1020秒を2倍して待てる契約にはしない。
これはI/O間の無通信上限で、試合や準備を無期限化するものではない。
[NGINXのread timeout仕様](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_read_timeout)に従う。

600秒の準備設定を使う呼出元は、**ルート寿命とHumanのsession期限も準備＋開始＋プレイ時間を収める値で明示**する必要がある。
既定ルート寿命600秒やHumanの既定session600秒のままで、600秒の待機とその後のプレイを保証してはいけない。
新しい回帰試験はprepare=600秒、route/session=1200秒を設定し、各26秒の実待機とSTART後3秒のObservation遅延を検証する。
600秒全体の実待機と6操作それぞれの60秒遅延を合成した最悪ケースは実測していない。

セキュリティ上は、認証済みの無通信WSが接続枠を長く保持できる点が変わる。
接続枠（IPごと16・全体128）、要求頻度、header/body/書込/connect期限、Humanの認証・Cookie期限・入力失効は維持する。
未認証WSの拒否もHumanが引き続き担当する。`unregister()`の対象中継強制終了、Human終了監視、owner停止、
所有ホスト停止後の独立8秒leaseはread timeoutを待たずに失効させるため、この変更で遅らせない。
