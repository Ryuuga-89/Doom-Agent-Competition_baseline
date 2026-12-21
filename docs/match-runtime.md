# MatchRuntime

信頼済みホストの呼び出し元が、`vizdoom_battle.match_runtime.MatchRuntime` で AI 同士、人間と AI、人間同士の1試合を管理する。`MatchConfig`、対応する `SandboxPolicy`、ローカルに用意済みの Server / Agent イメージ、Game Profile が指定するシナリオ素材を渡す。各インスタンスは専用の短い `state-dir` を使用し、起動と回収を既存 Orchestrator の1件実行に委ねる。 [Docker 隔離 Runtime](docker-sandbox.md)

## CLI

以下では、このリビジョンの Server と RandomAgent をローカルでビルドする。[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定し、CLIとPython APIの各実行で専用のrunを使う。

```bash
cd battle
docker build -f docker/Dockerfile --target runtime -t vizdoom-battle:ready .
docker build -f docker/Dockerfile --target random-agent -t vizdoom-random-agent:ready .
config_file="$RUN_DIR/match.json"
sed 's/vizdoom-random-agent:issue7/vizdoom-random-agent:ready/g' \
  ../docs/examples/match-docker-random.json > "$config_file"
uv run --locked python -m vizdoom_battle.match_runtime \
  --config "$config_file" --assets "$ASSET_DIR" --server-image vizdoom-battle:ready \
  --state-dir "$STATE_DIR" > "$RUN_DIR/result.json"
```

標準出力は単一の `MatchResult` JSON。完走時は終了コード0、中断・失敗時は1。ホストの入力検証や実行処理で例外が出た場合は非ゼロで終了する。CLIの SIGINT / SIGTERM は停止要求として処理する。

## Python API と状態

```python
from pathlib import Path
from os import environ

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.match_runtime import MatchRuntime
from vizdoom_battle.participant_control import PreparationPolicy

example = Path("../docs/examples/match-docker-random.json").read_text()
match = MatchConfig.model_validate_json(example.replace("vizdoom-random-agent:issue7", "vizdoom-random-agent:ready"))
runtime = MatchRuntime(match, assets=Path(environ["ASSET_DIR"]),
                       server_image="vizdoom-battle:ready", state_dir=Path(environ["STATE_DIR"]),
                       preparation=PreparationPolicy(seconds=120))
runtime.prepare()
result = runtime.run()
```

| 操作・状態 | 契約 |
| --- | --- |
| `CREATED` | 構築時に MatchConfig、Profile の参加枠、SandboxPolicy 参照を検証する。 |
| `prepare()` → `PREPARING` → `WAITING_READY` | 素材・イメージ・パスを検証し、専用 worker が Agent を起動する。Human がいる場合は Web と Join のソケットが揃った時点で Ingress ルートを登録する。ブラウザの認証と READY は `run()` で待つ。 |
| `get_join_info(slot=1)` | `WAITING_READY` の間に、信頼済みホスト UID で Human の Join UDS に問い合わせる。招待が使用済み・失効済み、または経路が失効済みなら例外になる。 |
| `run()` → `STARTING` | 開始を許可して、各参加者の READY と結果を待つ。通常は両者の READY 後に初めて Battle Server を作成・起動する。 |
| `RUNNING` | 公開 Game I/O の INIT と RESET が両方成立し、worker が対戦の進行を許可した段階。 |
| `CLEANUP` → `COMPLETED` / `ABORTED` / `CLEANUP_ERROR` | 所有資源の回収を確認して結果を確定する。回収を確認できなければ `CLEANUP_ERROR` とする。 |
| `stop()` | 停止を要求し、すぐ戻る。`run()` の呼び出し前でも worker が回収する。回収後は `result()` で結果を参照できる。完走結果が確定済みの場合はその結果を返す。 |
| `status()` / `participant_states()` / `result()` | 別スレッドから参照できる。準備開始後の参加者状態は slot 順。結果は終端まで `None`。 |

`prepare()` と `run()` は各1回。入力検証時の例外は `prepare()` が送出する。worker 起動以降の異常は、準備中に終了した場合も `run()` から結果を取得できる。ホスト監視処理の例外は失敗を記録して `run()` で再送出する。

準備期限は `PreparationPolicy.seconds`（CLI `--prepare-seconds`）で指定する。既定120秒、上限600秒で、参加者資源の作成と READY 待機を含む。呼び出し元が `run()` を呼ばないまま期限に達した場合も回収する。Server 起動から RESET 成立までは別の `SandboxPolicy.startup_seconds`、RESET 成立後は `SandboxPolicy.wall_seconds` を使用する。

## 参加者の準備制御

| 状態 | 遷移 |
| --- | --- |
| `PREPARING` | Agent 固有の初期化中。制御接続が切れた場合、コンテナが生存していれば期限内に再接続できる。 |
| `READY` | 現在の接続が READY を送信済み。同じ接続からの重複 READY は同じ状態に留まる。 |
| `FAILED` | 初期化失敗、READY 未達、プロトコル違反、または READY から両 RESET 後の進行許可までの接続喪失。試合を中断し、両参加者を回収する。READY 確定後の再接続は認めない。 |
| `STOPPING` | 停止・終了処理中。`FAILED` の参加者は失敗状態を保持する。 |

試合・slot ごとに、非公開ディレクトリに Linux の Unix Domain Socket（`SOCK_SEQPACKET`）を作成する。各 Agent は自分のソケットだけを読み取り専用マウントで受け取り、接続先を `VIZDOOM_PREPARE_SOCKET` から取得する。worker は接続元の UID/GID を Linux の `SO_PEERCRED` で検査し、各 slot の Sandbox UID/GID に一致する接続を1本だけ採用する。各起動でソケットと接続を作り直すため、古い接続の通知は新しい試合・接続の状態に引き継がれない。

メッセージは改行を含まない固定長の ASCII パケット。数値はプロトコルの版で、試合IDや秘密情報は送らない。

1. worker が採用した接続に `PREPARE 1` を送る。
2. Agent は固有の初期化が完了した時点で `READY 1`、失敗した場合は `FAILED 1` を返す。通知前にプロセスが終了した場合も worker が検出する。
3. `run()` の許可と全員の準備完了を確認して Battle Server を起動する。Server が Game I/O の待受を開始したら worker が `START 1` を返し、Agent が従来どおり Game I/O に接続する。
4. Agent は少なくとも最初の OBSERVATION まで制御接続を維持する。worker は Server が両 RESET の成立を記録した後に全参加者を再確認し、最初のゲーム tic の進行を許可する。

この制御は `AgentRunner` の `reset` / `act` / `close` と分離する。Game Profile、MatchConfig、公開 Game I/O UDS v1、MatchResult の既存契約を使用する。対戦開始後の入力期限は従来どおり。 [UDS仕様](uds-protocol.md) [評価API](evaluation.md)

## 既存 AI の互換起動

通常の RandomAgent は公開 I/O の要求と乱数器を構築した後に READY を通知する。同梱の [Sample Factory Agent](sf-agent-profile.md) はモデルと方策の初期化を終えてから READY を通知する。準備制御に対応していない旧イメージを AI 同士の試合で使う場合は、該当 slot に `--legacy-slot 0` / `--legacy-slot 1`（Python では `PreparationPolicy(legacy_slots=(1,))`）を指定する。

互換 slot のコンテナは `prepare()` で作成し、Battle Server が Game I/O の待受を始めてから起動する。この slot は Server 起動前の READY 条件から明示的に除外し、状態は RESET 成立まで PREPARING のまま。コンテナ起動をモデル準備完了と見なさない。既存の Sample Factory Agent はチェックポイントをロードしてから Game I/O に接続するため、INIT が成立した時点でロードは完了している。任意の旧 Agent については INIT/RESET の成立だけを確認する。従来の評価 API と Sandbox の起動方法はそのまま利用できる。

## 所有と再起動回収

独立 Human Agent を使うホスト CLI の回収は、元の試合・Ingress 台帳を使ってルートを先に失効させる。 [Human 対戦の運用](human-operations.md#強制終了後の回収)

起動前に試合別の request と所有ラベルを記録し、worker の PID・起動時刻・UID・boot ID を記録してから起動を許可する。イメージは準備時に解決した不変の Docker ID で起動する。素材は Engine 起動前にも既存処理で再検証する。

ホストの呼び出し元や worker を強制終了した場合は、同じ state-dir に対して既存の回収コマンドを実行する。Orchestrator は記録済みの PID と3つの所有ラベルを再照合し、対象資源の不在を確認する。試行の記録と回収結果は `jobs/<id>/result.json` に残る。回収結果を再確認するために同じコマンドを繰り返せる。次の試合には新しい state-dir を使う。 [Host Orchestrator](orchestrator.md#所有と再起動後の回収)

```bash
uv run --locked python -m vizdoom_battle.orchestrator --state-dir "$STATE_DIR" --recover
```

## 独立 Human Agent を使う Human vs AI

対戦を起動するオペレーターは [ホスト CLI とブラウザのQuickstart](../web/README.md#quickstart) を参照。以下は同じ構成を Python から扱う場合の例。

```mermaid
flowchart LR
    Caller[信頼済みホスト] --> Runtime[MatchRuntime]
    Runtime --> Worker[Orchestrator worker]
    Worker --> Server[Battle Server / ViZDoom Engine × 2]
    Worker --> AI[AI Agent / slot 0]
    Worker --> Human[Human Agent / slot 1]
    Server <-->|専用 Game I/O UDS v1| AI
    Server <-->|専用 Game I/O UDS v1| Human
    Browser <-->|HTTPS / WSS| Ingress[共有 Ingress]
    Ingress <-->|試合専用 Web UDS| Human
    Runtime -->|ルート登録・失効| Ingress
    Runtime -->|UID 検査付き Join UDS| Human
```

`duel-human-vs-ai@1.0.0` と MatchConfig v1 の例を使う。AI イメージは slot 0 の `image`、Human イメージは信頼済み Python 呼出元の `human_image` にローカルタグまたは Docker イメージ ID を指定する。両イメージとも PREPARE / READY / START に対応していることが必要。Human イメージは repo root から `docker build -f human/Dockerfile -t vizdoom-human-agent:local .` で作る。Ingress は Battle 環境と独立しており、ホストの呼出元で両パッケージを利用する（例として repo root で `PYTHONPATH="$PWD/ingress/src" uv run --project battle --locked python …`）。[Human の Docker 制限](human-container.md)と [Ingress の起動設定](human-ingress.md)を適用する。

```python
import os
from pathlib import Path

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.match_runtime import MatchRuntime
from vizdoom_battle.participant_control import PreparationPolicy
from vizdoom_ingress import Ingress

match = MatchConfig.model_validate_json(Path("trusted-match.json").read_text())
state_root = Path(os.environ["RUN_DIR"]) / "state"
with Ingress(state_root / "ingress", "https://127.0.0.1:18443",
             Path("test-cert.pem"), Path("test-key.pem")) as ingress:
    runtime = MatchRuntime(match, assets=Path(os.environ["ASSET_DIR"]),
                           server_image="vizdoom-battle:local", human_image="vizdoom-human-agent:local",
                           ingress=ingress, state_dir=state_root / "match",
                           preparation=PreparationPolicy(seconds=600))
    try:
        runtime.prepare()
        join = runtime.get_join_info(slot=1)
        # 呼出元から join.url と join.invite を本人へ個別に渡す。
        # ブラウザで URL を開き、招待欄に資格情報を入力して canvas をクリックする。
        result = runtime.run()
    finally:
        runtime.stop()
```

招待の発行・消費・セッション検証は Human に委ねる。ホストは Join UDS で必要時に読み、ブラウザは招待欄から Authorization ヘッダーで一度だけ交換する。Ingress が受け取るのは Web UDS とルーティングに必要な試合情報。ログ・試合結果・URL query には招待もセッション資格も記録しない。同じ Ingress owner を複数の MatchRuntime で共有でき、試合ごとに新しい試合 ID と state-dir を使う。試合途中の中立化と再接続は既存の250msの入力失効・約5秒の操作中断期限に従う。Human は、両 WSS・認証済み入力という READY 条件から RESET まで同じ操作世代を要求する。

Human を slot 0 に置く場合は [`duel-ai-vs-human@1.0.0`](examples/match-duel-ai-vs-human.json)、人間同士の場合は [`duel-human-vs-human@1.0.0`](examples/match-duel-human-vs-human.json) を選ぶ。標準 SandboxPolicy で実行するときは例の `sandbox_policy.id` を `default-cpu` に設定する。各 Human の slot について `get_join_info(slot)` を呼び、その人のブラウザに URL と招待を渡す。人間同士でも Server は1コンテナで、同じ `human_image` から独立した2つの Agent を起動する。各 Agent に専用の Game I/O・準備制御・Web・Join UDS を渡し、両者の READY を確認してから試合を開始する。

標準の人間同士の対戦は 640×480 を2本、K=1、Realtime 35 tic/s で進行する。Orchestrator の予約は Server が CPU 2・1 GiB、各 Human が CPU 1・512 MiB、試合全体で CPU 4・2 GiB。ブラウザおよび共有 Ingress はこの予約に含まれない。

| 期限 | 適用範囲と標準設定 |
| --- | --- |
| 参加者準備 | worker が設定・起動・READY・開始要求を待つ。既定120秒、上限600秒。 |
| 招待 | Human 起動時から準備設定と同じ秒数で、上限600秒。より先に worker の準備期限が来れば試合を回収する。 |
| Server 起動 | 全 READY と開始要求の確認後、作成から INIT / RESET まで。既定60秒、上限300秒。 |
| 対戦実行 | RESET 後の進行許可から既定360秒。標準8,400 ticは35 tic/sで240秒。 |
| セッションとルート | セッション交換時、ルート登録時からそれぞれ `準備 + Server起動 + 対戦実行 + 60秒`。準備600秒・起動60秒・対戦実行360秒では1,080秒。各上限3,600秒を超える設定は起動前に拒否する。 |
| WSS read | 両中継の無通信上限は各1,020秒。準備600秒と最大起動300秒の後も、最初のフレームまで120秒の余裕がある。対戦中は映像・制御応答で継続する。 |

正常完走時、Human Agent は MATCH_END の受信を記録してホスト回収を待つ。正常完走・停止・worker 強制終了時、Orchestrator は対象ルートと接続済み WSS の失効を確認し、既存の所有ラベル・不変 Docker ID・PID identity でコンテナと試合資源を回収する。Ingress 自体は呼出元が閉じる。回収を確認できない場合は `cleanup_error` となる。ホストごと強制終了した場合は、永続台帳を引き継ぐため同じ Ingress state で owner を先に起動し、その後で試合 state-dir に対して上記 `--recover` を実行する。Ingress の再起動で旧ルートは復元されず、消費済み試合 ID は保持される。
