# Human 対戦の運用と信頼境界

現在の対象は **ローカルホストのループバック HTTPS/WSS**。検証では同じホスト上の Chrome が、SSH 転送を使わずに試合・slotのURLにアクセスする。公開環境への変更は別途の承認と検証を必要とする。 [Quickstart](../web/README.md#quickstart)

## 運用

- **起動** — 試合を作成するのはDocker操作権限を持つホストオペレーター。MatchConfig、ローカルの準備済みイメージ、試合と Ingress の専用状態パスを渡す。`run_human_match.py run` は招待を端末またはパイプに分離し、標準出力には終了時のMatchResultを返す。試合作成の権限をブラウザに渡さない。
- **参加** — URLと一回限りの招待は対象slotの参加者に個別に伝える。URLに招待を含めず、ログや結果へ転記しない。試合結果はホスト側のJSONを参照する。 [JoinとCookieの仕様](human-container.md#認証join情報)
- **停止・再戦** — CLIにSIGINTまたはSIGTERMを送り、MatchResultの回収結果と対象ルートの失効を確認する。再戦では新しい試合IDと試合状態を使う。共有IngressをPython APIから運用している場合は、対象試合だけを停止できる。 [MatchRuntime](match-runtime.md)

### 強制終了後の回収

試合と Ingress の台帳は各実行の永続出力ディレクトリ（例: `$RUN_DIR/state/`、開発用 worktree では `data/output/<worktree-name>/<run>/state/`）に作る。元の run、絶対パス、実行ユーザーを維持する。ホスト側 PREPARE/Join のソケット操作は Linux の `/proc/self/fd` で短いアドレスを使い、Docker には元の実パスを渡す。 [Worktreeの入出力](agent-workflow.md#worktreeの入出力)

```bash
PYTHONPATH="$PWD/ingress/src" uv run --project battle --locked python ingress/scripts/run_human_match.py recover \
  --state-dir "$RUN_DIR/state/match" --ingress-state "$RUN_DIR/state/ingress"
```

所有者の CLI が終了してから実行する。回収は元の台帳、所有ラベル、Docker が保持する `/front` と `/human.sock` の bind 元を照合し、対象の中継を停止・確認してから試合コンテナ、ソケットを回収する。HTTPS の待受も TLS ファイルも使わない。試合の台帳と使用済みのルート ID は保持する。 [MatchRuntime の回収仕様](match-runtime.md#所有と再起動回収)

- 終了コード 0 と JSON の `status: "ok"` を確認する。`ingress.routes_revoked` は照合したルート、`recovered_jobs` は回収を確認した試行数、`jobs` は試行別の残存コンテナとファイルを示す。各試行の `state/match/jobs/<id>/recovery.json` にも詳細が残る。
- 終了コード 1 の場合は `stage`、`error`、`jobs` を確認する。Ingress の `step` と `targets` には、確認できなかった操作、コンテナ ID またはパスが表示される。元の台帳や Docker へのアクセスを復旧して同じコマンドを再実行する。
- 別試合と確認できたルートと中継は保持する。逆引きが残っていても、対象中継の元のジョブ・slot を確認できない場合は失効前に止まる。保存済みの元の台帳を照合できる状態に戻してから再実行する。

#### Docker 作成の完了を確認できない場合

Ingress は各 `docker network create` / `docker create` の前に `docker-creation.json` を同期書き込みし、作成操作固有のラベルを付ける。Docker CLI 子が所有ロックを引き継ぐ。作成の正常応答、または元の名前・所有ラベル・操作ラベルと一致する Docker オブジェクトと、その不変 ID の daemon `create` イベントが完了条件になる。開始は固定コンテナ ID に対する別操作で、ID の削除と不在確認で回収を確定できる。 [Docker events](https://docs.docker.com/reference/cli/docker/system/events/)

`ingress.step` が `creation` の場合は台帳を保持して再試行する。CLI の終了、タイムアウト、Docker の一覧だけでは、要求を受理した daemon 側の作成が終了したか確認できない。Docker のイベント履歴から該当イベントが失われた場合も回収を保留する。Docker 管理者が元の要求の終了と対象オブジェクトの状態を確認した場合は、同じ Ingress の所有ロック下で作成台帳を別名で保全してから再試行できる。

#### 旧台帳で試合と Ingress の関連付けが欠ける場合

`match-state` のない旧台帳では、試合側の `jobs/<id>/ingress.json` と、元ジョブの slot 固有の Web UDS に一致する中継の `/human.sock` の実 bind 元が必要になる。既存中継がこの照合を通った場合だけ対象ルートを失効する。共有入口と network は旧台帳の回収で保持する。

旧版が `ingress.json` の書き込み前に中断した場合は、試合・Ingress の元の専用状態パス、所有者、match ID と Human slot を起動記録から特定する。元の CLI と Docker 側の作成操作が終了し、対象ルートディレクトリや対象ジョブの slot の Web UDS を bind した中継が、停止済みを含む Docker 一覧にも存在しないことを確認する。旧版は試合側の関連付けを同期した後にだけ中継を作り始める。この順序と未登録を確認できた場合は、試合と Ingress の両所有ロック下で、確認した元の `state`、`match_id`、`slots` を `ingress.json` に同期記録し、Human の `recover` を実行する。登録済み台帳の消失や作成が未確定の場合は保留する。

旧版で `ingress.json` が同期済みの状態でルートディレクトリだけが作られた場合は、元の試合・slot と Ingress の関連付けを照合し、CLI 子と daemon 側の作成要求の終了を確認する。同じ Ingress 所有者の停止済みを含む Docker 一覧と bind 情報を調べ、対象の `/front` または元ジョブの Web UDS を bind した中継が存在しないことを確認する。その確認ができた場合に限り、同じ Ingress 所有ロック下で対象の空ディレクトリを `rmdir -- "$INGRESS_STATE/routes/$MATCH_ID-$SLOT"` で取り除き、上記の `recover` を再実行する。公開マーカーやソケットが残る場合と、同一性や作成完了が未確認の場合は保留する。

Battle の準備では slot ごとと Server の `docker create` 前に試合別の作成台帳を同期する。worker が終了しても、Docker CLI 子のロックまたは未確認の作成を示す台帳があれば Battle の削除を保留する。元の操作ラベル・対象 ID・daemon `create` イベントを確認後に再試行できる。所有ラベルは作業ルートの owner、元の request の match、試行ディレクトリ由来の runtime と照合する。Human 回収では `jobs.<id>.step` と `unverified`、Battle の直接回収では `stage` と `jobs` に保留理由が出る。

#### 試合の段階と回収条件

| 段階 | 回収条件 |
| --- | --- |
| 試行の公開前 | 新版は request・所有ラベル・起動台帳を `.admitting-<id>` で同期してから公開する。ここで中断した試行には worker の起動権限がない。 |
| 公開後・起動前 | 起動台帳が `admitted` で、worker のライフサイクルロックを取得できる場合は、回収側が台帳を `closed` にしてから進む。Human の台帳はこの時点では `unregistered`。 |
| 起動後・登録前 | 新版の Human ルートは `unregistered` の間に元の関連付けを `ingress.json` へ同期する。この直後に中断した場合は、両台帳の一致と対象ルートの不在を確認して回収できる。 |
| 登録開始・失効前 | 元の関連付けを同期した後、`registering` を同期してから中継の作成を開始する。直接回収は Ingress が `revoked` を記録するまで保留する。 |
| 終了・失効後 | `closed`・`revoked` と元の所有台帳を使って再回収できる。Docker 作成台帳が未確定なら引き続き保留する。 |

新版の `worker.json` が失われても、PID・UID・開始時刻・boot ID を同期した `worker-lifecycle.json` が残れば照合に使える。停止を確認し、起動から終了まで worker が使うロックを取得してから Battle を回収する。両方の起動情報が欠ける場合や、旧版で `worker.log` など起動の痕跡があり元 worker を確認できない場合は、`worker` 段階で保留する。登録の意図や失効を照合できない場合は `ingress` 段階で保留する。

両台帳が食い違う場合や、`registering` または `revoked` で `ingress.json` が欠ける場合は、元の関連付けを照合できるまで保留する。

#### 旧版で request だけが残る場合

旧版は request を同期した後、所有台帳の公開前に中断する場合がある。試合一覧に `request.json` がある場合でも、所有台帳がなければ自動回収は `ownership` 段階で保留する。管理者が元のバッチの owner・request・試行 ID を照合し、開始痕跡も Docker の作成要求もなく、該当 owner・match・runtime に関連する Docker 資源が停止済み一覧にも存在しないことを確認した場合は、元の `StateLock` と同じバッチロック下で `jobs/<id>` を同一バッチの `.unadmitted-<id>` に移して保全する。移動先が存在する場合は保留する。保全後に元のバッチを再回収できる。試行の所有や未起動を確認できない場合は、元の記録と資源を保持する。

## 境界と制約

| 境界 | 現在の防御と検証範囲 |
|---|---|
| TLSとルーティング | 入口はループバックのTLS 1.2/1.3。試合IDとslotは固定形式で、専用Web UDSの所有者・コンテナ設定・inodeを照合する。試合用ルートだけを中継し、HostとOriginをHumanでも照合する。転送ヘッダーから認証情報や送信者を決めない。 [Ingress仕様](human-ingress.md) |
| 認証とブラウザ | 一回限りの招待をHTTPSでCookieに交換。CookieはSecure / HttpOnly / SameSite=Strictで試合・slotパスに限定し、各WebSocketのOriginと認証を確認する。操作の送信者は有効な接続世代と連続seqで管理する。HTTP応答にはCSP、キャッシュ抑止、nosniff、Referrer-Policyを設定する。 [Human認証仕様](human-container.md#認証join情報) · [OWASP WebSocket Security](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html) |
| 過負荷 | 入口のHTTP要求・同時接続・ヘッダーに上限を設け、Human側でWebSocket入力の長さ・頻度・有効期限と映像の待ち行列を制限する。公衆回線の帯域容量と分散負荷への容量評価は未実施。 [Ingressの制限](human-ingress.md#制限) |
| ホストとコンテナ | Agentはnetwork none、非root、read-only rootfs、権限削除、標準seccomp、CPU/RAM/PID上限。Agentへのマウントはその試合・slotの専用先に限定する。Docker管理は信頼済みホストのみに置き、カーネルとDockerを共有する範囲を信頼境界とする。 [Docker隔離](docker-sandbox.md) · [Docker Engine security](https://docs.docker.com/engine/security/) |
| 秘密と失効 | JoinはWeb中継と別ソケットでホストUIDを照合する。認証情報はJoinソケット、分離したオペレーター端末またはパイプ、認証通信で扱う。所有台帳とリースを使って異常終了後も通信を失効させる。 [Ingress仕様](human-ingress.md#登録失効) |

## 公開前の判断

外部利用者を受け入れる場合は、対戦用に分離したVMか専用ホストを前提にする。Docker管理権限とホストカーネルの共有範囲を意味のある単位に限定するため。実際の公開前に、その環境で証明書・エッジの接続上限と帯域・公開URLのルーティング・認証の失効・秘密を含まない障害ログ・緊急停止と回収を検証し、運用責任者が結果を確認する。 [Docker Engine security](https://docs.docker.com/engine/security/) · [OWASP TLS guidance](https://cheatsheetseries.owasp.org/cheatsheets/Transport_Layer_Security_Cheat_Sheet.html)
