# 親Issue #1の要件適合マトリクス

対象: main `3daa8c7c02b8e674b4116129c6539f9cfd7d647b`、Issue #26 A〜E。
2026-11-12 JST。行は原文の要旨であり、チェックボックスの状態を判定根拠にしない。
証拠名はこのディレクトリ基準。`unit` は今回再実行したBattle pytestと公開schema照合、
`controller` は今回の隔離コンテナ内12実Engineテストを指す。コマンドとログは[再実行手順](README.md)参照。
`既存`と明記した証拠は今回の新規実測ではない。

| ID | 原文の要旨・対象 | 対応実装（battle/src/vizdoom_battle/基準） | 証拠 | 判定 | 理由・限界 |
|---|---|---|---|---|---|
| ARCH-01 | 学習方式に依存しないCPU 1対1評価基盤 | evaluation.py, match_controller.py | baseline.json | PASS | 標準MAP01を完走し結果取得 |
| ARCH-02 | 学習と独立したuvプロジェクト・Battleへの学習依存禁止 | battle/pyproject.toml, training/pyproject.toml | unit, environment.json | PASS | workspaceなし、禁止import/依存検査 |
| ARCH-03 | Host OrchestratorがDocker Engine APIを操作 | orchestrator.py, sandbox.py:docker | orchestrator.json | PASS | 実装はDocker CLI経由。直接SDK呼出ではない |
| ARCH-04 | DinD禁止、Server 1＋Agent 2の兄弟コンテナ | sandbox.py:run_match | sandbox.json, baseline-usage.json | PASS | 独立namespace、同一Host daemon |
| ARCH-05 | Human参加時は片側をHost Human Clientへ置換 | sandbox.py, human_client.py | human.json | PASS | Server＋AIの2コンテナ、Host GUI |
| ARCH-06 | 2 DoomGame/workerのadvanceを並行実行 | engine_workers.py, match_controller.py | controller, trace.json | PASS | 両要求後に回収、全tic一致 |
| ARCH-07 | Serverを信頼、Agentを未信頼領域として分離 | sandbox.py:verify | sandbox.json | PASS | 隔離probeとmount/権限照合 |
| ARCH-08 | match/role/ownership labelsによる所有管理 | ownership.py, sandbox.py | orchestrator.json | PASS | 無関係ラベルの自作sentinelを保護 |
| CFG-01 | バージョン付きGame Profileでルール・生成・I/Oを確定 | profiles.py | unit, environment.json | PASS | version未指定の暗黙解決なし |
| CFG-02 | scenario/WAD、制限時間、spawn/respawnを束ねる | profiles.py, engine_workers.py | derived.json, controller | PASS | 元素材hash照合、時間/frag上限と復活を実測 |
| CFG-03 | Fast/RealtimeとK、35ticゲーム時間を分離 | pacing.py, profiles.py | pacing.json, derived.json | PASS | K1/2/4、過負荷とtimeoutを検査 |
| CFG-04 | プレイヤー別160×120/640×480描画 | profiles.py, engine_workers.py | human.json, derived.json | PASS | 混在8400tic、高解像度両側350tic |
| CFG-05 | AIの公開I/OとAgent Profileは相手種別に依存しない | profiles.py, human_client.py | human.json, unit | PASS | AI側fingerprint一致、同じSF image |
| CFG-06 | Agent側で任意Policy入出力を変換、Serverは非依存 | agent_runner.py, training/src/vizdoom_training/sf_agent.py | derived.json, human.json | PASS | Custom/SFの準備済みイメージのみ指定 |
| CFG-07 | 128×72画像・23測定・7成分SF Adapter | training/src/vizdoom_training/sf_adapter.py | human.json, 既存 ../issue-8-results.json | PASS | 今回はcheckpoint推論E2E、変換差分は既存証拠 |
| CFG-08 | 接続前に要求I/O/version/fieldを検証 | agent_session.py, profiles.py | unit, human.json | PASS | 完全一致要求、SF K=1 |
| CFG-09 | 特権情報を公開Observationへ漏らさない | game_io.py, engine_workers.py | unit, trace.json | PASS | allowlist投影、位置/depth/labelsなし |
| CFG-10 | MatchConfigにseed・参加者・prepared image・記録・policy参照 | match_config.py | baseline.json, unit | PASS | Profileとは別の設定hashを保持 |
| IO-01 | 各Agent専用UDSと専用bind mount | transport.py, sandbox.py | sandbox.json | PASS | 他Agent/親領域をmountしない |
| IO-02 | network none、Docker socket/内部UDP/相手UDS非公開 | sandbox.py | sandbox.json | PASS | 実Host/peer listenerへの接続拒否 |
| IO-03 | バージョン付き長さ境界付きバイナリ、画像は非JSON | protocol.py, transport.py | unit, trace.json | PASS | 固定36byteヘッダ、画像はwire上binary |
| IO-04 | INIT/RESET/OBSERVATION/ACTION/MATCH_END/ERROR | agent_session.py, agent_runner.py | unit, baseline.json | PASS | 状態遷移・正常終了・切断 |
| IO-05 | step/sequence/長さ/絶対timeoutを検査 | transport.py, agent_session.py | unit, sandbox.json | PASS | 不正/部分受信等も既存テスト再実行 |
| IO-06 | 同tic観測、両Actionを揃えて進行 | match_controller.py | trace.json, reproducibility.json | PASS | 全16800観測/試合と16800Actionを照合 |
| IO-07 | 更新は1tic、中間ticはAction保持 | engine_workers.py, match_controller.py | derived.json, pacing.json | PASS | K2=175、K4=88 decisions/350tic |
| IO-08 | 不正ActionをNo-op、異常時の失格/停止規則 | game_io.py, results.py | sandbox.json, orchestrator.json, unit | PASS | 不正8400回No-op、異常はabortedで相手自動勝利なし |
| IO-09 | Human画面・キーボード/マウスを共通Actionへ変換 | human_client.py | human.json | PASS | Xvfb/XTest自動入力。物理入力ではない |
| SEC-01 | CPU quota/RAM/PIDs/壁時計上限、GPU非公開 | sandbox.py:SandboxPolicy | sandbox.json, baseline-usage.json | PASS | 設定照合、PID枯渇、OOM、壁時計期限 |
| SEC-02 | nonroot/readonly/tmpfs/cap-drop/NNP/seccomp | sandbox.py | sandbox.json | PASS | 実Agentの/proc・mount・書込拒否 |
| SEC-03 | Host秘密・Docker管理socket・他試合領域非公開 | sandbox.py | sandbox.json | PASS | パス不可視と専用mount |
| SEC-04 | 制限適用失敗時は起動拒否 | sandbox.py:verify | sandbox.json | PASS | PID制限欠落をcreated段階で拒否 |
| SEC-05 | Server内localhost接続・private shm容量 | engine_workers.py, sandbox.py | human.json, 既存 ../issue-3-results.json | PASS | 今回64MiBで混在完走。1/16MiB境界は既存証拠 |
| SEC-06 | ready/起動順/終了/異常停止後の回収 | sandbox.py, ownership.py | sandbox.json, orchestrator.json | PASS | コンテナ・UDS・所有IPC残存0 |
| SEC-07 | Docker標準隔離を越える脱出耐性 | Docker境界 | README.md | OUT_OF_SCOPE | 原文にも完全防御保証なし |
| RES-01 | Profile/seed/参加者/終了理由/勝敗/戦績/異常をJSON化 | results.py, evaluation.py | verification.json, baseline.json, derived.json | PASS | 実測JSONを正式Schemaで全件検証 |
| RES-02 | kill/death等の取得可否と勝敗規則を明示 | results.py, match_controller.py | derived.json, unit | PASS | frag/death実測、対人killsはnull |
| RES-03 | Fastは結果中心、任意イベント/Action/観測履歴 | recording.py | baseline.json, unit | PASS | OFF/ON、上限・部分記録・回収hash |
| RES-04 | 任意動画/Doom demoの保存 | match_config.py:Recording | unit, ../evaluation.md | PARTIAL | JSONL履歴あり、video/demos=trueは未実装として拒否 |
| RES-05 | 同設定・seedによる初期公開状態の再現 | match_controller.py | reproducibility.json | PASS | 3seed×2回、画像＋全測定値hash一致 |
| RES-06 | 試合全体のAction/観測/戦績の完全決定性 | match_controller.py, Engine | reproducibility.json | PARTIAL | Action一致、観測系列は発散。原因未特定、原計画の必須条件ではない |
| RES-07 | 一括評価CLI/Python APIと機械可読結果 | evaluation.py | baseline.json, orchestrator.json | PASS | APIは新規試験、CLI経路はunit/既存#12に加えOrchestrator subprocess |
| P0-01 | SF2.1.1/ViZDoom1.3.2、doom_duel素材・起動規則 | uv.lock, engine_workers.py | environment.json, 既存 ../issue-8-results.json | PASS | 元SF素材hashと固定版を維持 |
| P0-02 | Host/Join並行1tic・1container localhost/shm | engine_workers.py | controller, sandbox.json | PASS | 本番Server内2Engine |
| P0-03 | 同seedと異解像度の初期状態・同期 | engine_workers.py, profiles.py | reproducibility.json, human.json | PASS | 低解像度seed反復、同seedの混在でAI側初期hash比較 |
| P0-04 | 両RandomAgentの有限試合・基本スコア | sandbox.py, evaluation.py | baseline.json | PASS | 3seed全8400tic、戦績0もそのまま保存 |
| P1-01 | 2独立RandomプロセスがUDS経由で完走 | agent_runner.py, transport.py | baseline.json | PASS | 実際は独立コンテナとして実施 |
| P2-01 | 単一試合兄弟構成の正常・異常と後処理 | sandbox.py | sandbox.json | PASS | 全11条件を今回再実行 |
| P3-01 | doom_duel Game ProfileとAdapter差分 | profiles.py, training/src/vizdoom_training/sf_adapter.py | 既存 ../issue-8-results.json, human.json | PASS | 差分12096Action・130観測は過去証拠、今回SF E2E |
| P3-02 | 利用可能な学習済みSF Policyの推論 | 準備済みAgent image境界 | human.json | PARTIAL | 未学習checkpoint fixtureで推論。学習済み重み未提供 |
| P3-03 | 互換範囲の明記・相手種別非依存 | ../sf-agent-profile.md, profiles.py | human.json, README.md | PASS | AI/自動Human双方に同じcheckpoint |
| P4-01 | Fast/RealtimeとK/ticrate独立 | pacing.py | pacing.json, human.json, derived.json | PASS | Fast sleep=0、Realtime約35tic/s |
| P4-02 | Human GUI・高解像度・共通I/O | human_client.py | human.json | PASS | 混在8400tic、自動入力と中断4条件 |
| P4-03 | 35tic/s・入力→表示・CPU/RAM計測 | human_client.py, pacing.py | human.json, human-usage.json | PARTIAL | 仮想表示遅延と各container実測。Host GUIのCPU/RAMは未計測 |
| P5-01 | Host起動/監視/停止/回収 | orchestrator.py, ownership.py | orchestrator.json | PASS | CLIを介してDocker Engine API利用 |
| P5-02 | 同時実行/FIFO/CPU/RAM入場制御 | orchestrator.py | orchestrator.json, parallel-measured.json | PASS | 同時2、予算別に直列化 |
| P5-03 | リソース使用量を機械可読出力 | results.py, validation26/sample.py | baseline-usage.json, human-usage.json, parallel-usage.json | PARTIAL | 製品resultはcontainer_usage=null、今回外部samplerで実測補完 |
| P5-04 | 一括CLI/API、1試合障害の分離 | evaluation.py, orchestrator.py | orchestrator.json, baseline.json | PASS | 障害試合aborted、並走試合完走 |
| P5-05 | 低/混在/高解像度、K1/4速度比較 | engine_workers.py, pacing.py | pacing.json, performance.csv | PASS | 今回も12条件＋障害2条件、単一検証container値と本番値を区別 |
| NFR-01 | 既存Python/uv依存維持、大規模更新なし | battle/uv.lock, training/uv.lock | unit, environment.json | PASS | lock/依存変更なし |
| NFR-02 | 成立性→統合→異常→性能、未測定を断定しない | 検証手順 | README.md, commands.sh | PASS | 証拠範囲と過去/今回を明記 |
| NFR-03 | 画像転送/進行/通信を計測、不要な保存を抑制 | recording.py, validation26/fixture.py | performance.json, trace.json | PASS | 本番OFF/ONと計測fixtureを別測定 |
| NFR-04 | プロトコルとtransportの分離 | protocol.py, transport.py | unit | PASS | codecとAF_UNIX処理が独立 |
| NFR-05 | コマンド・条件・実測値・既知制約を保存 | docs/validation/issue26 | README.md, environment.json, commands.sh | PASS | JSON/CSV/再実行手順と外部大容量保存先 |
| MVP-01 | 隔離CPU Random×2/UDS/doom_duel相当/完走/JSON | evaluation.py, sandbox.py | baseline.json | PASS | 3seed×2回、全8400tic、cleanup0 |
| B-01 | 標準MAP01の実試合・Action→Engine→観測 | 本番全経路 | baseline.json, trace.json | PASS | 標準MAP01と専用WADを分離 |
| B-02 | 攻撃・命中・死亡・respawn・非ゼロ戦績・勝敗 | 検証専用対面spawn WAD＋固定射撃 | derived.json | PASS | 専用mapの1対8/8対1、復活8/1。標準mapの証明ではない |
| B-03 | 標準MAP01上の有意な交戦成立 | Random/固定射撃/移動射撃 | baseline.json, trace.json, derived.json | PARTIAL | 正常0fragをバグとしない。探索/照準能力不足等は仮説 |
| B-04 | 引分け/異常/負fragの結果規則 | results.py, match_controller.py | unit, human.json, derived.json | PARTIAL | 引分け・異常・勝利は実測。負fragはunitと既存#10実測、今回再現せず |
| C-01 | 全意思決定ticの対応・欠落・slot取り違え | validation26/run.py, collect.py | trace.json, reproducibility.json | PASS | 6試合計100800観測と同数Action、全tic対応 |
| D-01 | SF fixture/Custom/Human・共通I/O | 準備済みAgent、Human Client | derived.json, human.json, parallel-measured.json | PASS | 学習能力の検証ではない |
| D-02 | Agent timeout/crash/OOM、Server kill、Host TERM/KILL | sandbox.py, orchestrator.py | sandbox.json, orchestrator.json | PASS | OOMKilled=true、異常結果と他試合独立 |
| D-03 | Engine worker kill、Host worker kill、再起動回収 | engine_workers.py, ownership.py | derived.json, orchestrator.json | PASS | 専用fault imageと別プロセスrecover、2回回収で冪等性 |
| E-01 | 実兄弟container Fast/自動Human 8400tic性能 | 本番runtime、外部cgroup sampler | performance.csv, human.json, *-usage.json | PASS | 設定上限と実使用量を区別 |
| E-02 | SF/並列の代表性能ケース | 本番runtime、外部cgroup sampler | parallel-measured.json, parallel-usage.json | PASS | 同時2試合にSFを含む |
| E-03 | 全container最終CPUと厳密な全期間peak | validation26/sample.py | *-usage.json | PARTIAL | 最終生存sampleのCPUは下限、memory.peakも終了直前は未取得 |
| E-04 | #9/#12比較・回数/時間/ディスク量 | validation26/collect.py | performance.json, README.md | PASS | 対象と標本数を区別、普遍的閾値を設定しない |
| E-05 | 長時間連続運用・daemon/OS再起動・ディスク障害 | 運用境界 | README.md | NOT_TESTED | 最長240秒ゲーム時間。数時間soakやホスト再起動なし |
| EXTRA-01 | 実モニター/物理キーボードでの手動Human | Human Client | README.md | OUT_OF_SCOPE | 今回明示的対象外 |
| EXTRA-02 | TrainingのPPO/APPO/BC/Expert開発・学習 | training/ | README.md | OUT_OF_SCOPE | #13着手禁止、変更なし |
| EXTRA-03 | 提出物受付/ビルド/ランキング/参加者管理 | 外部運用 | README.md | OUT_OF_SCOPE | 親Issueの非対象 |
| EXTRA-04 | 遠隔Human Gateway、Human vs Human拡張 | 将来機能 | README.md | OUT_OF_SCOPE | 現時点の必須実装ではない |
| EXTRA-05 | ランダムマップ自動生成 | 将来機能 | README.md | OUT_OF_SCOPE | 親計画MVP外 |

`FAIL` は実際の不具合を確認した最終未解消要件に使用する。今回確認したテストのprocfs競合は修正前FAIL・修正後PASSとして[README](README.md)に両方を保持する。
この表の最終PASSは記載した範囲内の判定であり、PARTIAL/NOT_TESTEDを含めたv1全体の無条件合格を意味しない。
