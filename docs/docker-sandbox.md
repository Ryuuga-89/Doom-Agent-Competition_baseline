# 単一試合Docker Runtime

ホストの`vizdoom_battle.sandbox`が既存のDocker Engineを操作する。1試合につき
Server 1個とAgent 2個を兄弟コンテナとして作成し、全コンテナの設定をinspectで検証してから起動する。
Docker-in-Docker、コンテナへのDockerソケット公開、Trainingへの依存はない。
対象はLinuxのローカルDocker Engineと、非rootでDockerを操作できるホストユーザー。
rootless Docker、user namespace remap、リモートEngineは未検証である。

## 構成と境界

- Serverは信頼されたイメージ。既存MatchControllerがHost/Joinの2 Worker/Engineを並行実行する。
  `network=none`のloopback内だけでUDP通信し、private IPCと64 MiBの共有メモリを使用する。
- Agentは別々のnetwork/PID/IPC/mount名前空間（OS資源の独立した見え方）を持つ。
  両Agentとも`network=none`。TCP/UDPポートを公開せず、追加デバイス/GPUを要求しない。
- ServerのUID/GIDは起動ユーザーと同じ。AgentのUIDは21001/21002、専用GIDは22001/22002。
  Serverにだけ両GIDを追加する。専用ディレクトリは0710、socketは0660とし、
  別UIDのAgentにも自分のGIDだけで接続を許可する。別AgentのGIDには接続を許可しない。
- Agentのbind mountは自分の専用UDSディレクトリ1個のみでread-only。
  既存UDSへの接続にディレクトリの書込権限は不要。socketの差替え・削除・ファイル作成は禁止する。
  相手のsocket、ホストのソース/環境/秘密情報、素材、試合設定、結果ディレクトリは渡さない。
- Serverにだけ、素材とMatchConfigをread-only、専用UDS 2個と専用結果ディレクトリをread-writeで渡す。
  結果は信頼されたServerだけが書き、ホストは通常ファイル・サイズを確認して回収する。
  Agentのログは信頼しない診断情報であり、結果として解釈しない。
- 全コンテナはnon-root、read-only rootfs、`cap-drop ALL`、`no-new-privileges`、
  Docker標準seccomp（システム呼出しの制限）を使用する。`/tmp`は128 MiBの
  noexec/nosuid/nodev tmpfs（メモリ上の一時領域）。core dumpを禁止し、open file数を256に制限する。
  ログはlocal driverで1 MiB×2ファイルに制限する。

## 設定の責務

`SandboxPolicy`はGame Profileから独立する。既定のAgent上限はCPU 1個相当、
RAM 256 MiB、swap追加不可、32 PIDs（プロセス/スレッド数）、共有メモリ8 MiB。
信頼されたServerはCPU 2個相当、RAM 1 GiB、128 PIDs、共有メモリ64 MiB。
ホストは試合全体を既定360秒で打ち切る。Docker操作と回収にも個別の期限があるため、
回収完了までの時間は360秒に含まれるとは限らない。

`startup_seconds`は接続前のAgent準備の上限で、既定60秒、正の有限値かつ300秒以下。
Serverは両UDSをlistenしてreadyを示す直前から、両slot共通の絶対期限を計る。
各acceptには残り時間だけを与え、slotごとに60秒を追加しない。
Serverへ渡す値は`min(startup_seconds, wall_seconds)`で、ホスト側のwall deadlineも継続する。
モデル/import等の準備はAgentが接続する前に終える。接続は通信可能になったことを示し、
接続後のINIT・RESET・各Actionを含むframe期限は従来どおり10秒。
Agentが接続後に無応答となっても、準備用の60秒は適用しない。

MatchConfigはイメージ参照、seed、参加者、SandboxPolicyのid/versionを持つ。
Game Profileはゲームルール・公開I/Oを決める。Agent固有の変換やモデルは準備済みAgentイメージの責務。
RuntimeはAgentイメージのENTRYPOINTへ次の引数を渡す。ENTRYPOINTはこの公開CLIとUDS契約を実装する。

```text
--socket /run/vizdoom/uds/agent.sock --match-id ID --slot 0|1
--seed SEED --profile ID --profile-version VERSION --timeout SECONDS
```

`SECONDS`は`startup_seconds + 40`（既定100）。先に接続したAgentが相手の準備、INIT、
Engine起動を待てるようにするクライアント側受信期限であり、Server側のAction応答期限ではない。
Web Human Agentにも同じ受信待ちを渡す。
Serverイメージは`--startup-timeout`を扱う版へ更新する。古いServerイメージはこの引数を処理しないため、
新Runtimeの準備期限を適用できない。

参照RandomAgentはPythonモジュールをENTRYPOINTにするが、RuntimeはAgent内部の実装をimportしない。
起動前にイメージタグをimmutableなimage IDへ解決し、その実行中に別のイメージへ差し替わらないようにする。
イメージのビルド・公開提出物の受付・ブラウザ接続の管理・複数試合のスケジューリングはこのCLIの対象外。

## 再実行

リポジトリ直下で[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定し、各実行に専用のrunを使う。

```bash
cd battle
uv sync --locked
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue7 .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:issue7 .
uv run --locked python scripts/validate_sandbox.py \
  --assets "$ASSET_DIR" --output "$RUN_DIR/results.json"
# 単一試合だけ実行する場合は新しいRUN_DIRを用意する
uv run --locked python -m vizdoom_battle.sandbox \
  --match ../docs/examples/match-docker-random.json \
  --assets "$ASSET_DIR" --server-image vizdoom-battle:issue7 \
  --policy ../docs/examples/sandbox-policy.json --output "$RUN_DIR/match.json"
```

`.dockerignore`はコード・lockfile・必要メタデータだけをbuild contextへ渡す。
ホストのvenv・キャッシュ・資格情報やWADをイメージへ持ち込まない。
WADの出典・ライセンス確認は既存の[取得手順と検証記録](validation/issue-3-sync.md)を継続利用する。
Battleの環境だけで完結し、Trainingへの依存は不要。

## 失敗と回収

Docker daemonが必要な制約・標準seccompを提供しない場合、または作成したコンテナの
CPU/RAM/PID/権限/mount等がポリシーと異なる場合は、試合を開始しない。
Dockerが制約を捨てた旨のWARNINGもエラーとして扱う。

Agent timeout/EOF/不正プロトコルは既存Controllerで停止する。値域外Actionは既存契約どおり全No-op。
OOM、非ゼロ終了、正常終了しないコンテナは成功扱いにしない。
ホストのSIGINT/SIGTERMも回収経路へ入る。名前にランダムUUIDと所有ラベルを付け、
createの応答が不明な場合も所有を照合し、所有コンテナだけを`rm --force --volumes`で回収する。
pause状態や子プロセスもコンテナごと回収し、その後にホストの一時ファイルとUDSを削除する。
残存を再確認し、回収できなかった資源は`cleanup_error`と残存一覧で報告する。

Docker標準隔離までが脅威モデルであり、コンテナ脱出耐性は保証しない。
ホストRuntimeへのSIGKILL、ホスト/daemon停止ではそのプロセス自身による回収を保証できない。
運用者は`vizdoom.runtime`ラベルで残存を確認する必要がある。権限や隔離を弱めて復旧しない。
単一試合の検証を、並列OrchestratorやRealtime性能の保証と解釈しない。
実測値は[Issue #7の検証記録](validation/issue-7-sandbox.md)を参照する。

## Human参加

人間が参加する場合は、Game Profileで指定されたslotにMatchRuntimeが独立Human Agentを起動する。Humanには試合・slot専用のWeb、Join、準備制御とGame I/Oのソケットを渡す。既定wall_seconds=360。Realtimeは試合の理想所要時間＋60秒以上を要求する。 `--web-human-socket` は旧Gatewayの非推奨オプション。 [MatchRuntime](match-runtime.md) · [Web Human Quickstart](../web/README.md#quickstart)
