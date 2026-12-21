# Issue #7 Docker隔離の実測

2026-11-11、最新main `1d353ea`（PR #19 / Issue #6マージ）から検証。
K12 Linux x86_64 / Docker Engine 29.9.2 / cgroup v2 / Python 3.12 / ViZDoom 1.3.2。
Serverと参照Agentは独立したイメージで、同一ホストEngineの兄弟コンテナとして実行した。

レビュー用の結果JSON（`issue-7-results.json`）に環境・イメージID・正常系の設定・
各ケースの終了理由・終了状態・残存を記録する。生の結果（診断ログ付き）は
`battle/artifacts/issue7/results.json`と専用CIのartifactに保存する。
WADは従来の固定ssl2素材で、追加の素材・再配布物は含めない。

## 正常系と隔離

- 標準Profile `duel-ai-vs-ai@1.0.0`、seed=42、K=1で8,400 tic / 8,400 decisions完走。
  不正Action数0/0、Engine Worker・Engine PID・所有IPCの残存なし。
- UID 21001/GID 22001とUID 21002/GID 22002が、それぞれread-only bind mountのUDSへ接続した。
  socketのGIDも一致。別AgentのUID/GIDに切り替えた接続はPermissionErrorで拒否された。
- Agent/Server/ホストのnet/PID/IPC/mount名前空間はそれぞれ別。
  Agentのインターフェースはloopbackだけ。ホストと相手Agentへ実TCP待受を作成したうえで、
  自分のloopbackから到達できないことを検査した。外部1.1.1.1とホスト側候補172.17.0.1への
  接続はENETUNREACH（経路なし）。名前空間・interface検査と合わせて隔離を確認した。
- rootfsとUDSディレクトリへの書込みは禁止。Docker socket、他AgentのUDS、
  ホスト秘密情報、素材、MatchConfig、GPUデバイスはAgentへ公開していない。
- 両Agentで`NoNewPrivs=1`、`Seccomp=2`、有効capability=0を確認。
  cgroupはRAM=268435456、追加swap=0、PIDs=32、CPU quota/period=100000/100000。
  実際に子プロセスを起動し、PID上限でEAGAINになること、検査の子を全て回収することも確認した。
- ServerはCPU 2個相当、RAM 1 GiB、PIDs=128、private IPC、共有メモリ64 MiBで
  Host/Join両Engineを実行。Agentは共有メモリ8 MiB。設定は全コンテナのinspectで照合した。

## 正常・異常系の測定値

全ケースでホストRuntimeが報告する所有コンテナ・一時ファイルの残存は空。
kill/pause/Server kill/ホストSIGTERMは、初回の公開観測がAgentへ到達した後に注入した。
exit/OOM/応答timeoutもAgentのact内で注入する。異常系を成功や自動勝者認定として扱わない。

| ケース | 終了理由 | game tics | 回収までの秒数 |
|---|---|---:|---:|
| RandomAgent同士 | `time_limit` | 8400 | 15.155 |
| slot 1の値域外Action | `time_limit` | 8400 | 14.174 |
| Agent応答timeout | `agent_timeout` | 0 | 15.448 |
| 子プロセス起動後exit(23) | `agent_error` | 0 | 3.482 |
| Agentメモリ枯渇 | `agent_error` | 0 | 3.869 |
| Agent kill | `agent_error` | 0 | 3.652 |
| Agent pause | `agent_timeout` | 0 | 15.899 |
| 壁時計2秒上限 | `wall_timeout` | 未取得 | 2.554 |
| Server kill | `runtime_error` | 未取得 | 5.543 |
| ホストRuntimeへSIGTERM | `runtime_error` | 未取得 | 3.517 |
| PID制約欠落による起動拒否 | `runtime_error` | 未取得 | 0.25 |

値域外Actionはslot 1の8,400回全てがNo-opになり、slot 0は不正Actionなし。
OOMはDockerの`OOMKilled=true`を確認した。PID制約欠落は全コンテナが作成済みのまま、
起動される前に拒否された。Server強制停止時は結果ファイルがなく、ホストが失敗結果を返した。
ホストSIGTERMはInterruptedErrorとして失敗結果へ変換し、同じ回収経路を通した。

## 実行コマンドと他の確認

[再実行手順](../docker-sandbox.md#再実行)の2イメージをビルドして次を実行した。

```bash
cd battle
uv run --locked python scripts/validate_sandbox.py \
  --assets artifacts/scenario --output artifacts/issue7/results.json
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
uv lock --check
```

Battleは236 passed / 17 skipped。17件は既存の実Engine用試験で、通常ホストでは実行しない。
新しいDocker受け入れ検証とは別に、既存のEngine専用CIジョブを維持する。
公開スキーマ・設定例とlockfile検証は成功した。
Trainingのlock check・開発依存だけの同期・pytestは2 passed。既存フル環境はその後
`uv sync --locked`で復元した。Trainingや双方のlockfileは変更していない。

## 制約

Docker標準隔離が対象であり、コンテナ脱出耐性の保証ではない。
rootless/user namespace remap/リモートEngine、並列試合、Human、SF Adapter、
Realtime性能と完全な行動系列の再現は未検証・対象外。
ホストRuntimeへのSIGKILLやdaemon/ホスト停止では自己回収を保証できず、
所有ラベルによる運用者の回収が必要になる。有料リソースは使用していない。

## CIで検出した終了判定の競合

初回CIの`battle-sync-poc`で、既存`test_bounded_failure[exit]`が
`engines_alive`に1個を残して失敗した（他5ジョブは成功）。
SIGKILLを送信してもEngine子プロセスの終了は非同期であり、Workerのjoinだけでは
子の終了待ちにならない。共有の終了待ち関数を追加し、PoCとEngineWorkersの両方が
所有Engineの消失を最大1秒待ってからIPC削除・残存判定を行うように修正した。
期限後も残った場合は隠さず返す。遅延終了と期限切れの2件を回帰テストに追加した。
修正後の実Engine入りPoCコンテナテストは242 passedだった。
