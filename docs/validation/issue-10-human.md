# Issue #10 — Human GUI・入力・Realtimeの検証

> 歴史的資料。以下の起動・再現コマンドは旧実装の検証時点のものです。現在の操作手順はWeb版を参照してください。 [Web Human Quickstart](../../web/README.md#quickstart)

## 対象と環境

2026-11-11、main `002861a`（PR #22マージ済み）から実装。
Human Client・Runtimeの最終ソースSHA-256を計測前に記録し、完了後のコードと全件照合した。
機械可読な実測記録（`issue-10-results.json`）にソース・シナリオのhash、イメージID、
全6条件のMatchResult・Human計測・Docker制約・cleanupを保存した。

- OS: Linux-7.0.0-42-generic-x86_64-with-glibc2.43
- CPU: AMD Ryzen 7 H 255 w/ Radeon 780M Graphics
- Python 3.12.13 / ViZDoom 1.3.2 / pygame-ce 2.5.8 / SDL 2.32.10 / Docker 29.9.2。
- 専用Xvfb 1024×768×24、SDL x11。XTestで本物のX11キー押下/解放・マウス移動/クリックを投入。
- Server: CPU 2相当・RAM 1 GiB・128 PIDs。AI: CPU 1相当・RAM 1 GiB・64 PIDs。
- 両コンテナはnetwork=none、private IPC、read-only、専用UDS、異UID/GID。
  GUIは信頼された同一ホストプロセス。DISPLAY/socket/入力deviceをコンテナへ渡していない。
- seed=42、標準Game Profile、K=1。Human 640×480、AI 160×120。
- SFは既存互換性検証用checkpoint fixture。学習済み方策の強さ・通常の重いモデルの性能を代表しない。

## 正常試合

同じ`vizdoom-sf-checkpoint:issue8`イメージとSF Agent Profileをslot 0に使用し、
AI vs AI（相手RandomAgent、Fast）とHuman vs AI（Realtime）の両方を8,400 tic完走した。
Battle/Trainingの依存・lockfile、標準Profile、UDS v1、AIのGameIO契約は変更していない。

AI slot 0の共通fingerprint: `718ab22cc672aa3ecef7bb6d8bb2f5dcdf2fae1837b489649785481592134fe1`。

| 条件 | tic / 意思決定 | 進行秒 | tic/s | Runtime秒 | 結果 |
|---|---:|---:|---:|---:|---|
| ai_baseline | 8400 / 8400 | 15.929348 | 527.32854 | 20.471 | time_limit |
| normal | 8400 / 8400 | 240.000450 | 34.99993 | 244.308 | time_limit |

両試合のinvalid_actions=[0,0]。HumanはAction 8400回、表示8400枚、
非ゼロAction 5392回。標準試合のRuntime既定上限360秒以内で完了した。
Realtimeのlate_tics=0、最大lag=1.541 ms。
途中で移動キーを押したままフォーカスを外し、0.5秒後に復帰して新規入力を再開した。
フォーカス中の押下解除/復帰の状態遷移はSDLイベントの単体テストでも検証した。

実測JSONに記録された戦績・勝敗は次のとおり。

| 条件 | slot 0（AI）のfrag / death | slot 1のfrag / death | winner_slot | 勝敗 |
|---|---:|---:|---|---|
| ai_baseline（AI vs AI） | 0 / 0 | 0 / 0（RandomAgent） | null | 引き分け |
| normal（Human vs AI） | -1 / 1 | 0 / 0（Human） | 1 | Human側の勝利 |

勝敗・戦績が結果JSONへ保存されることを確認した。
Human vs AIでAI側のfragが-1となった原因は、この検証では特定していない。

## 遅延（最終版のHuman vs SF、1試合）

起点と終点の定義は[Human Client仕様](../human-client.md#測定の定義)を参照。
p95は95%の標本が収まる値。いずれも同一ホストのmonotonic clockで集計する。

| 区間 | 標本数 | 平均ms | p95 ms | 最大ms |
|---|---:|---:|---:|---:|
| GUI入力取得→Action生成 | 2386 | 14.801 | 27.563 | 31.141 |
| UDSヘッダ受信完了→画像payload受信完了 | 8400 | 1.112 | 2.005 | 3.867 |
| 観測decode後→画像flip完了 | 8400 | 6.710 | 10.402 | 12.311 |
| display.flip呼出し | 8400 | 0.858 | 1.098 | 4.210 |
| GUI入力取得→次tic以降の画像flip完了 | 2386 | 49.960 | 61.114 | 70.317 |

入力取得→次tic以降の表示にはAction生成待ち・Engine進行・Realtime待機・転送・描画が入る。
OS入力キューへの投入→GUI取得、物理デバイスの遅延、モニターの応答は含まない。
特定pixelの変化を追跡した因果的な測定ではなく、入力を採用した次tic以降の画像表示までの時間。
Xvfbのflipは仮想画面への描画完了であり、実モニター上で人間が見た時刻ではない。
この環境・単一試合の実測であり、一般的な性能保証や並列試合の評価には使わない。

## 異常系と回収

| 条件 | 終了理由 | 終了までの進行tic | Human exitcode | Runtime秒 |
|---|---|---:|---:|---:|
| escape | agent_error | 20 | 1 | 4.910 |
| focus_timeout | agent_error | 195 | 1 | 10.124 |
| disconnect | agent_error | 20 | 1 | 4.902 |
| freeze | agent_timeout | 20 | -9 | 18.965 |

- escape: 実X11 Escイベントで受信待機を解除し、試合中断。
- focus_timeout: 実フォーカス喪失が5秒を超えたらHumanStoppedとして接続終了。
- disconnect: 所有Human子プロセスへSIGTERMし、切断を検出。
- freeze: 所有Human子プロセスへSIGSTOPし、ServerのAction応答期限10秒で中断。
  Runtimeがterminate→killで停止プロセスを回収。
- GUIイベント処理だけの1秒以上停止は単体テストでHumanStoppedを確認した。
  実GUIを部分的に停止させる統合注入は未実施。

全6条件でworkers_alive=[]、engines_alive={}、owned_ipc_remaining=[]、
containers_remaining=[]、filesystem_remaining=[]、Human alive=false（Human条件）を確認。
停止信号の注入先はmatch-idと親PIDの両方で自Runtimeの子プロセスに限定し、
この所有確認を追加した後にdisconnect/freezeの2条件を再実行して成功した。
通常終了時はprotocol_thread_alive=false。意図的な無操作はNo-opとして受け付け、
フォーカス喪失・GUI処理停止・接続停止とは区別する。

## 検証コマンド

```bash
cd battle
uv sync --locked
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
uv lock --check
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' \
  env SDL_VIDEODRIVER=x11 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  uv run --locked python scripts/validate_human.py \
  --assets artifacts/scenario --ai-image vizdoom-sf-checkpoint:issue8 \
  --output artifacts/issue10-final
bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue10-controller-regression match-tests
uv run --locked python scripts/validate_sandbox.py \
  --assets artifacts/scenario --image vizdoom-battle:issue10 \
  --agent-image vizdoom-random-agent:issue10 --output artifacts/issue10-sandbox-regression.json
```

Battle通常テストは**262 passed / 18 skipped**。公開契約export・Battle/Training lockチェック成功。
Training既存環境の`uv run --locked --no-sync pytest -q`は**38 passed**。
通常sandboxではUDS操作がPermissionErrorとなるため、許可された実行環境で再実行して成功した。
実Engine専用コンテナは**12 passed**（マウス右回転とTURN_RIGHTの方向照合を含む）。
既存Docker隔離回帰は**全11条件成功**。正常/不正Action、timeout、異常exit、OOM、kill、
pause、壁時計上限、Server kill、Runtime中断、制約拒否を検証し、全条件でコンテナ・
所有ファイルの残存なし。実ホスト/他Agentの待受ポートへの接続拒否、異GIDのUDS拒否、
資源制限・namespace分離・read-only mount等の既存probeも成功した。
これらの要約も実測JSONのregressionに記録した。

CIには既存SF互換性ジョブのprepared checkpointを再利用する全6条件のGUI統合検証を追加した。

## 未検証・範囲

実際の人間によるプレイ、物理入力から実モニターまでの遅延、Wayland実機、
遠隔Human Gateway、並列Orchestratorは未検証/対象外。課金リソースは使用していない。

初回GitHub ActionsのSF/GUI統合では、SDL準備中の一時X11ウィンドウを選び、
フォーカス要求がBadWindowで失敗した。テスト側を640×480のウィンドウ選択と
消滅済みウィンドウの検出・再試行に修正した。一時helperと消滅済みwindowを
明示的に作る決定的probe、およびGUI異常系4条件をローカルで再実行して成功した。
GUI本体と240秒の性能測定対象コードは変更していない。
