# Issue #6 Match Controllerの実測

## 実行環境と検証結果

K12 / Linux 7.0.0-42-generic / uv 0.12.0 / Python 3.12.13 / ViZDoom 1.3.2。
Battleのlocked環境を使用し、依存・lockfile・Trainingは変更していない。
実Engineは既存のUbuntu 24.04検証container（network none、非root、read-only、CPU 2、RAM 1 GiB、
private IPC、共有メモリ64 MiB）内で動かした。Agentはその中の独立spawnプロセス2つ。

`battle/`で実行した最終検証:

| コマンド | 結果 |
|---|---|
| `uv sync --locked` / `uv lock --check` | 成功 |
| `uv run --locked pytest -q --tb=short` | **217 passed, 17 skipped**, 2.72秒 |
| `uv run --locked python scripts/export_contracts.py --check` | 公開スキーマ・例と一致 |
| `bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue6-final match-tests` | **11 passed**, 31.07秒 |
| `bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue6-final-standard controller` | 標準Profileの8400 tics完走 |
| `bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue6-final-regression tests` | **223 passed**, 27.05秒 |
| `git diff --check` | 成功 |

通常実行の17 skipsは既存実Engine試験6件とController統合試験11件。
上記2つのDocker試験でそれぞれ実行した。通常テストには既存の依存境界テストとController単体21件を含む。
当時はCIに専用のbattle-match-controllerを追加し、統合試験・標準試合・JSON/log artifact保存を行っていた。

## 実測値

時間は1回の最終測定であり、性能保証や複数seedの統計ではない。
Controller秒はINIT・Engine初期化・試合・Worker回収を含み、全体秒はAgent起動・回収も含む。

| 条件 | 実進行tics | 意思決定回数 | frag（slot 0/1） | death（slot 0/1） | Controller秒 / 全体秒 |
|---|---:|---:|---|---|---|
| 標準duel-ai-vs-ai@1.0.0、seed 42、RandomAgent 2つ | 8400 | 8400 | 0 / 0 | 0 / 0 | 9.315 / 9.413 |
| テスト用対面spawn、射撃Agent、時間上限1050 | 1050 | 1050 | 1 / 8 | 8 / 1 | 2.203 / 2.336 |
| 同じ対面spawn、frag上限2 | 247 | 247 | 0 / 2 | 2 / 0 | 1.683 / 1.818 |

標準試合は初期tic=1、終了tic=8401、stats_tic=8401。正確に8400回の1 tic進行を行った。
K=4の70 tics試験は意思決定18回で終了し、K途中ではActionを保持する。
160×120同士に加え、160×120と640×480の異解像度でも完走した。

戦闘fixtureではAgentは公開観測だけを受け取り、攻撃ボタンを保持する。
元WADを一時ディレクトリへコピーし、THINGS内の開始地点だけを対面配置に変えた。
テスト用Profileに派生WADのSHA-256を登録し、spawn保護を無効にすることも明示した。
標準Profile・元素材は変更していない。座標や敵位置をAgentへ渡したり、戦績を直接書き換えたり、
killコマンドで死亡させたりはしていない。
時間上限の試験では、公開観測で両者の被弾・弾薬消費・死亡を確認し、
死亡から生存への遷移をslot別に8回/1回確認した。frag上限でも復帰を確認した。
frag上限へ到達した同じticでControllerが終了し、終了後に余分な進行要求を出さない。

派生WADのSHA-256は`c5492477eb8d287ea72c334d1e82572e16901a78fd0af6effc02122f83157685`。
生成処理はtest_match_integration.pyのcombat_assetsで再実行できる。
取得元・素材の扱いは[Issue #3の記録](issue-3-sync.md)と既存のfetch_ssl2.pyに従う。
今回WAD/画像/モデル重みはGitへ追加せず、派生素材も実行時の一時領域にのみ生成する。

## 異常系と後処理

| 故障条件 | 結果 | 回収までの全体秒 |
|---|---|---:|
| 片側Agentのactが60秒停止（Server応答期限1秒） | agent_timeout、進行0 tics | 4.267 |
| 片側Agentがos._exit(23) | agent_error、進行0 tics | 1.287 |
| 両Agentが全成分不正なActionを返す | 12回ずつNo-op、12 tics完走 | 1.414 |
| 片側WorkerをSIGSTOP（Worker期限2秒） | worker_timeout | 5.398 |
| 片側Workerを強制終了 | worker_timeout、Engineがpipeを保持する場合も期限で停止 | 5.492 |
| 片側Workerが初期化前に停止 | worker_timeout | 4.114 |

全ケースでWorker・Engine・Agentの残存と所有IPCの残存は0。
SIGKILLが必要なケースでは、自分のEngine instance IDに対応するIPCだけを削除した。
Controller単体試験では、Agentの遅い側を入れ替えても両Actionを揃えてから同じ順序で適用すること、
tic/終了状態の不一致、K途中の失敗時stats_tic、初期状態不整合、cleanup失敗も検証した。

機械可読な測定結果と元素材のhashは`issue-6-results.json`に記録した。
入力の生値・一時パス・長いログはこの記録へ含めていない。

## 未検証・制約

- 同じ検証container内のプロセス試験。別UID・別Agentコンテナ・mountの相互隔離は#7。
- Realtimeは待機責務を分離した基本実装のみ。35 tics/秒の安定性、遅延、Human GUIは未検証。
- respawn遅延はEngineが整数秒のため35の倍数のみ対応し、それ以外は拒否する。
- 設定適用は単体検証も行うが、全ルールの組合せの実ゲーム挙動を網羅したわけではない。
  実測は時間上限・frag上限・respawn・K・異解像度・異常停止を中心とする。
- 標準RandomAgentの戦績はゼロで、非ゼロ戦績は明記したテストfixtureでの結果。
- この変更で行動系列の完全再現性、複数seedの勝率・性能、SF Adapter互換、学習実行は検証していない。
- 参考harnessはPrepared image・SandboxPolicy・詳細履歴の保存を実装しない。正式評価APIは#12。
- 有料リソースは起動していない。

設計・結果フィールド・停止方針は[Match Controller](../match-controller.md)を参照。
