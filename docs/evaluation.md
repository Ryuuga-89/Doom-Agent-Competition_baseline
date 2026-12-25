# 評価API・結果契約 v1

Battleのみで動作し、Training依存を追加しない。Host上の公開入口は
`vizdoom_battle.evaluation.evaluate` と `python -m vizdoom_battle.evaluation`。
既存Orchestrator → Docker Runtime → Match Controller → 2 Engineをそのまま使う。
準備済みイメージを指定する。Agentのビルド、学習、順位表の運用は担当しない。

## MatchConfigと呼び出し

[MatchConfigスキーマ](schemas/match-config.schema.json)は単一・複数で共通。
CLIは1個のJSON objectまたはその配列を受け付ける。1回の呼び出し内でmatch_idを一意にする。
同条件の反復ではseed/Profile/参加者を維持し、match_idだけ変更する。
バッチをまたぐIDの一意性と結果の集約は呼び出し側が管理する。

リポジトリ直下で[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定し、各実行用の`ASSET_DIR`、`RUN_DIR`、`STATE_DIR`を指定する。

```bash
cd battle
uv sync --locked
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue12 .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:issue12 .
# docs/examples/evaluation-match.json をそのまま利用可能
uv run --locked python -m vizdoom_battle.evaluation \
  --config ../docs/examples/evaluation-match.json --assets "$ASSET_DIR" \
  --server-image vizdoom-battle:issue12 --state-dir "$STATE_DIR" \
  --output "$RUN_DIR/evaluation.json"
```

### 大会の正式条件で実行する

リポジトリ直下から実行します。次の例では、大会用 MatchConfig の参加者 ID とイメージを、評価対象カードの値と検証済みの固定イメージ ID に置き換えたファイルを `$RUN_DIR/match-config.json` に用意します。`SERVER_IMAGE` には採用 Runner のコミットでビルドした Battle Server の固定イメージ ID を設定します。 [大会用 MatchConfig の例](examples/match-competition-ai-vs-ai.json)

```bash
uv run --project battle --locked python -m vizdoom_battle.evaluation \
  --config "$RUN_DIR/match-config.json" --assets "$ASSET_DIR" \
  --server-image "$SERVER_IMAGE" --state-dir "$STATE_DIR" \
  --policy "$PWD/docs/examples/competition-sandbox.json" \
  --limits "$PWD/docs/examples/competition-limits.json" --prepare-seconds 120 \
  --output "$RUN_DIR/evaluation.json"
```

Python（Battle環境のHostのメインスレッドで実行。signal handlerを使用する）:

```python
from vizdoom_battle.evaluation import evaluate, MatchConfig, Limits
from pathlib import Path
from os import environ

match = MatchConfig.model_validate_json(Path('../docs/examples/evaluation-match.json').read_text())
results = evaluate(match, assets=Path(environ['ASSET_DIR']),
                   server_image='vizdoom-battle:issue12', state_dir=Path(environ['STATE_DIR']),
                   limits=Limits(max_concurrent=2, cpus=8, memory=4 * 1024**3))
print(results[match.match_id].model_dump_json())
# evaluate([match1, match2], ...) も同じ形式
```

`policy=SandboxPolicy(...)` / `--policy policy.json`で既存Runtimeの資源上限を指定できる。
全MatchConfigのsandbox_policy参照と一致させる。limits / `--limits`は並列入場予算。
Human戦は信頼済みホストのCLIでMatchRuntimeを起動し、結果を同じ `MatchResult` 形式で取得する。`web_human_socket` / `--web-human-socket` は旧Gatewayの非推奨オプション。 [Human対戦 Quickstart](../web/README.md#quickstart)
state-dirは短い絶対パスを推奨し、所有者のみアクセスできる0700とする。
Dockerが使えない、予算超過、重複ID、不正設定等の起動前エラーは例外/非0終了。
実行開始後の異常は試合別のaborted結果。他試合への自動的な失格連鎖はない。

CLIのstdoutは`{"schema_version":1,"results":{"<match_id>": MatchResult}}`。
同じJSONをstate-dir/evaluation.jsonと任意の--outputにも保存する。
全試合completedなら終了コード0、abortedを含むなら1。入力検証等の例外ではJSONが返らない場合がある。
内部診断のbatch.jsonとjobs/*/result.jsonは公開契約ではない。
途中でHostが停止した場合は、リポジトリ直下から同じ `state-dir` に対し `uv run --project battle --locked python -m vizdoom_battle.orchestrator --state-dir "$STATE_DIR" --recover`（`battle/` 内からは `uv run --locked python -m vizdoom_battle.orchestrator --state-dir "$STATE_DIR" --recover`）を実行する。大会の1カード専用 `state-dir` では、完走、確認済みの参加者責任、開始が確認できた未完走を `state-dir/evaluation.json` に復元できる。開始が確認できた未完走は停止確認と結果の最終照合後に `outcome=aborted`、`resources.execution.match_started=true` で保存する。worker の停止後、Docker の回収前と Server の停止確認後に Server の結果を照合し、確定した情報を job の `result.json` に保存してから資源ディレクトリを削除する。

ジョブ一覧、大会結果の照合、資源回収のいずれかを確認できないときは CLI が非ゼロで終了し、同じ `state-dir` を使って回収を再試行する。`--recover` が非ゼロの間に読めた完走結果は保持し、回収成功後に照合する。既存の `state-dir/evaluation.json` と `--output` の出力ファイルは `--recover` が維持する。VMを置換する場合、旧VMの停止と同じ専用ディスクの再接続は運営が確認する。worker の PID 照合は boot ID を含む。Docker 作成操作の証跡が未確定の場合は元の daemon の証跡が必要になる。

Training側からはBattleをimportせずCLIを呼べる。stdlibのみの実例:

```bash
# repository root
uv run --project training --locked --only-group dev python training/scripts/evaluate_battle.py \
  --battle-project "$PWD/battle" --config "$PWD/docs/examples/evaluation-match.json" \
  --assets "$ASSET_DIR" --server-image vizdoom-battle:issue12 \
  --state-dir "$STATE_DIR"
```

## 正式MatchResult

[JSON Schema](schemas/match-result.schema.json) / `evaluation.MatchResult`が公開契約。
schema_version=1。内部Controllerの従来のdataclass出力を公開結果に投影する。
不明値はnull/空リスト。観測されていない戦績・資源量をゼロで補完しない。

| フィールド | 意味・取得時点 |
|---|---|
| match_id / game_profile / seed / participants | 入力設定。参加者のslot、ID、kind、prepared imageを保持 |
| agent_profiles | INITで検証済みのAgent申告Profile ID/version。INIT以前の失敗では未取得 |
| provenance | 解決済みイメージID（`resolved_images`）、設定/ProfileのSHA-256、scenarioのmap・Engine version・素材ハッシュ |
| reason / completed / outcome / winner_slot | 終了理由、処理の正常性、win/draw/aborted、勝者slot |
| stats | Referee側のFRAGCOUNT→frags、DEATHCOUNT→deaths。killsはnull。公開観測とは別 |
| start_tic / end_tic / game_tics | 初期tic、最後に両Engineが一致したtic、実進行tic数 |
| stats_tic | 両Engineの戦績を最後に更新したtic。K途中の停止ではend_ticより古い場合がある |
| decisions / invalid_actions | 両Actionが揃った意思決定の回数、slot別の無効Action回数 |
| elapsed_seconds | Controller開始からEngine回収・記録closeまでの壁時計秒 |
| pacing | 進行区間の壁時計秒、tic/s、待機秒、遅延tic数・最大遅延。初期化・回収は除く |
| failure / failure_class | フェーズ・slot・例外型、RuntimeによるOOM/クラッシュ等の分類。未取得はnull |
| resources.controller | Controller自身と回収済み子Worker/EngineのCPU時間差分、RSS最大値（使用RAMの指標）。単位は秒/bytes |
| resources | Runtimeの所要秒とDocker設定上限。container_exit_statesは削除直前のOOMKilled・終了コード・稼働状態 |
| cleanup | Engine停止/IPC回収、Runtimeと再照合後の残存資源。測定フェーズを明記 |
| recording / reproducibility | 記録manifest、初期公開観測と受理済み行動系列のSHA-256 |
| competition | 大会の試合でControllerが取得した行動結果。`action_timeouts` は100 ms内にACTIONが揃わなかった観測数、`observations_skipped` は未応答で省略した観測数。どちらもslot順 |

`competition.applied_actions` は実際に進んだ意思決定を適用前の `tic` とslot順の `actions` で記録する。各slotの `action` は適用した値、`status` は `accepted`、`invalid`、`action_timeout`、`observation_skipped` のいずれか。`pending_action_slots` は終了時に期限切れ応答の残りが未受信だったslot。`competition` は省略可能なv1の追加フィールドで、旧結果も読み込める。未知キーを拒否する大会結果の利用側は最新スキーマに更新する。

大会用 Profile の `resources.execution` は次の3項目を持つ。正式結果は既存の `state-dir/evaluation.json` と `--output` の両方に同じ内容で保存する。

| 項目 | 記録条件 |
|---|---|
| `match_started` | 両 slot の RESET が完了し、Server がホストの開始許可を確認した直後、最初の OBSERVATION を送る前に `true`。 |
| `game_completed` | ホストの開始許可から135秒以内に、両 Engine の時間切れ、4,200 tic、1,050 判断、最終 tic の戦績を Server が確認して `true`。この時点の `completed`、`outcome`、`winner_slot`、`reason` を終了通知・終了処理・回収に異常があっても保持する。異常は `failure`、`failure_class`、`cleanup`、コンテナ終了状態等に残す。 |
| `participant_failures` | slot ごとの責任を確認できた場合に `{"slot":0,"phase":"prepare","reason":"prepare_timeout"}` の形式で記録する。phase は `prepare`、`startup`、`running` のいずれか。配列は slot 順で、完走時や責任を確認できない場合は空。 |

責任の根拠となる `reason` は、準備中の明示失敗 `participant_prepare_failed`、相手から受信したプロトコル違反 `participant_protocol_error`、PREPARE を送信できた slot の準備期限超過または INIT・RESET の個別応答期限超過 `prepare_timeout`、停止処理前に確認した Docker OOM `oom`、Game I/O での参加者の明示エラー `participant_reported_error`、進行中の専用ソケット切断 `participant_disconnected`。準備期限と Docker 監視が重なり READY の受信時刻が確かめられない場合や、INIT・RESET を待つ途中で全体期限が先に切れた場合は、待機の終了だけで slot の責任を確定しない。対戦相手の終了コードと Docker の状態取得失敗は診断に使う。

`provenance.resolved_images` は **Battle Server、slot 0、slot 1** の順で、Docker が解決した各イメージの ID を保持する。Runtime からイメージ解決情報を取得できなかった場合は `[]` になる。

- MatchRuntime のコンテナ Human では、ホストが指定する `human_image`（CLI の `--human-image`）の解決済み ID が各 Human slot に入る。Human の `participants[slot].image` は入力設定どおり `null`。 [コンテナ Human の正式結果と Docker 検証](validation/issue65/README.md)
- 旧 Gateway 経路（`web_human_socket` / `--web-human-socket`）は Human slot 1 をホストプロセスで実行する。イメージ解決情報がある場合、正式 `MatchResult` の slot 1 の要素は `null` になる。旧 Gateway がブラウザ向けに返す結果では `provenance` 全体が空オブジェクトになる。 [旧 Gateway の仕様記録](web-gateway.md)

LinuxのRSSはプロセス生存期間の最大値。largest_child_max_rss_bytesは最大の子の値であり、
同時使用RAMの合計ではない。CPUはControllerのtime.process_timeとRUSAGE_CHILDRENの差分。
独立Agent・Docker daemon・Orchestrator・Web Gateway・Web Human AgentのCPU/RAMは含まない。
コンテナ終了後にはlive cgroup使用量を取得しないためcontainer_usage=null。
Dockerのmemory/cpusは設定上限であり、実測使用量ではない。
生ログや任意のAgent入力は公開結果へ転記せず、必要な診断はprivate state-dir内に残す。

## 勝敗・異常の規則

| 条件 | 規則 |
|---|---|
| time_limit / frag_limit / episode_endで正常終了 | FRAGCOUNTの多いslotがwin。同値はdraw。負のfragもそのまま比較 |
| ゲーム内時間上限 | 正常終了。最終のfragを比較する。Agent応答期限とは別 |
| 不正Action | 全成分No-opへ置換して継続。回数による途中失格は設けない |
| 大会のACTION受信期限超過・観測省略 | その意思決定とslotに全成分No-opを適用して継続。`invalid_actions` とは別途集計 |
| その他のAgent応答timeout、EOF、クラッシュ、OOM、Worker障害、wall期限 | aborted、winner_slot=null。相手の自動勝利・途中失格による勝者認定・自動再試合を行わない |
| 正常終了後のMATCH_END通知が失敗 | 戦績と勝敗を維持し、failure.phase=finishを記録。通常 Profile で Runtime が異常exitを検出した場合はaborted |
| cleanup未完了/記録回収失敗 | 大会の完走確定後は戦績と勝敗を維持する。それ以外はcompleted=false、aborted。残存資源の情報を保持 |

fragは自滅等で減点される対人戦の得点でありkillではない。
現行Adapterは対人killを正確に取得しないためkills=nullとする。FRAGCOUNT+death等から推定しない。
異常終了のstatsはstats_tic時点の参考値で、勝敗判定に使わない。
Engine初期化前ならstats=[]、tic=null。drawとabortedはoutcomeで区別する。

## 任意の対戦記録

Fast/Realtime共通で既定は結果・最小統計のみ。recording.actions/observations/eventsはすべてfalse。
指定例: `"recording":{"events":true,"actions":true,"observations":false,"max_bytes":16777216}`。

- UTF-8 JSONL v1、1行1レコード。eventsは初期化/終了、actionsはslot・適用前tic・受理可否・検証後Action。
  大会のactions行は `status` も含む。
  observationsはslot・tic・公開measurement・RGB8_CHWのbase64。画像寸法は参照Profileから得る。
  K途中の同一Action再適用は重複記録せず、ticとdecision_intervalから解釈する。
- Agentが受け取る公開観測のみ。Refereeの特権情報は送信・履歴化しない。
  referee/demos/videoはv1ではfalseのみ許可し、trueは設定検証で拒否する。
  実Engineのデモ・動画エンコーダは未実装。記録形式の拡張点は結果のformat/manifestで確保する。
- max_bytesは試合の履歴全体に対する上限。既定16 MiB、指定可能範囲1 KiB〜256 MiB。
  上限を超える行は書かずtruncated=trueとして以後の記録を止める。ゲーム進行は継続する。
  JSON結果・Orchestratorの診断ログはこの上限に含まない。Dockerログには既存の別の上限がある。
- Serverのprivate `/results/recordings/history.jsonl`だけへ書く。Agentへmountしない。
  Hostは資源削除前に回収しサイズ/SHA-256を検証する。
  公開evaluateでは`state-dir/jobs/<attempt>/recordings/recording.directory/<match_id>/history.jsonl`へ保存。
  Runtimeを直接使いstate_dirを省略するとcwd基準。同じ保存先に異なる内容があれば上書きせず失敗とする。
- 正常/異常終了とも取得済みの行を保持。partialは異常停止、truncatedは容量上限、errorは記録I/O異常。
  書き込み失敗自体は試合を止めず、記録回収失敗では元の一時領域を残しcleanup未完了とする。
  Host/Workerの強制停止後も--recoverが履歴を回収する。強制停止直前の不完全な末尾行は読み手が除外する。
  flushはプロセス停止時の利用を想定し、電源断やディスク障害への耐久性は保証しない。
- 保存先とformat、bytes、records、上限、部分記録フラグ、SHA-256、取得フェーズをmanifestに保存する。
  初期状態と行動系列のハッシュは記録OFFでも最小統計に含む。

## 実測と再現性

[Issue #12検証記録](validation/issue-12-evaluation.md)と添付JSON/CSVを参照。
検証スクリプトは同じProfile/Agent/seedでOFFとONを比較し、3 seedを2反復する。
ONはイベント＋Actionの全履歴。観測記録は別ケースで容量上限も確認する。
OFF/ONの順序を反復ごとに逆転し、Docker隔離・8400 tics・回収完了を毎回確認する。
外部Training CLIから2試合を並列実行してJSONを取り込む試験も含む。
初期公開画像+measurementとAction系列をハッシュ比較するが、Engine内部状態全体の一致の証明ではない。
Random Agent以外のモデル、Human、異なるCPU/OS/Engine/描画設定での完全な決定性は保証しない。
