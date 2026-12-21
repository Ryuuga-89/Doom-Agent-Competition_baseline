# Issue #9 pacing・解像度・性能検証

## 対象と条件

最新main `14e68dd`（Issue #8 / PR #21マージ）から実装。
Issue #9・AGENTS.md・architecture・agent-workflow・PR #21の全レビューを確認した。
依存する#3/#6はmainに含まれる。PR #21の引継ぎのうち、Realtime/K=1と混在解像度の性能、
AI側契約の共通性を検証した。実Human GUI/キー入力はIssue #10の対象であり着手していない。

K12 / Linux 7.0.0-42 / AMD Ryzen 7 H 255 / Python 3.12.13 / uv 0.12.0 / ViZDoom 1.3.2。
Ubuntu 24.04検証コンテナのimage ID:
`sha256:fe81560990fae86dc4743202b2cb4d3df98d0bcf949173cecef15ce1127ef852`。
CPU quota 2コア（`cpu.max=200000 100000`）、RAM 1 GiB、PIDs 64、private IPC 64 MiB、
network none、read-only、非root、cap-drop ALL、no-new-privileges。

各試合は2独立Engine/Workerと2独立クライアントプロセス、専用UDSを使用する。
Human slotは公開640×480観測を受信・検証する自動入力fixtureであり、実GUIではない。
測定Profileのslot 0/1解像度はlow=160×120/160×120、mixed=160×120/640×480、
high=640×480/640×480。mixedのslot 1はHuman種別。

seed=42、元素材ssl2、通常ルール、350 tic/試合（Realtimeで10秒）、K=1/4、Fast/Realtime、各3反復。
計36試合/12,600 ticと、過負荷・期限超過の2ケースを測定した。
初期化・RESET・終了通知・回収を除いた進行区間を対象とする。
他の検証ジョブと重なった予備測定は停止して採用せず、その終了後に本測定を実行した。
同一物理ホストの他プロセスまでは制御していない。

測定プログラム・CPU/通信量/遅延の厳密な定義と再実行コマンドは[pacing仕様](../pacing.md)を参照。
結果JSON（`issue-9-results.json`）にProfile全文/hash、素材hash、実行ソースhash、環境、
全38件の結果とcleanup、遅延の件数/平均/p95/最大を保存した。

## 測定結果

以下は3反復の中央値。tic/sの括弧は最小–最大、CPUは100%=1コア、通信量は両slot双方向合計、
MB=1,000,000 bytes。遅延は各試合で両slotのp95の大きい方を取り、その3反復の中央値。
最大遅れは3反復の全ticでの最大値（待機の超過も含む）。

| 条件 | game tic/s 中央値 (範囲) | CPU % | UDS MB/s | exchange p95 ms | 観測→適用 p95 ms | 最大遅れ ms |
|---|---:|---:|---:|---:|---:|---:|
| low-fast-k1 | 1036.83 (1016.10–1037.99) | 181.3 | 120.14 | 0.29 | 1.28 | 0.00 |
| low-realtime-k1 | 35.00 (35.00–35.00) | 23.0 | 4.06 | 1.45 | 4.40 | 1.04 |
| low-fast-k4 | 2961.22 (2877.84–2970.78) | 184.6 | 86.27 | 0.36 | 0.65 | 0.00 |
| low-realtime-k4 | 35.00 (35.00–35.00) | 11.8 | 1.02 | 1.43 | 2.62 | 0.91 |
| mixed-fast-k1 | 218.46 (208.15–222.18) | 145.2 | 214.06 | 1.22 | 5.59 | 0.00 |
| mixed-realtime-k1 | 35.00 (35.00–35.00) | 40.5 | 34.29 | 2.53 | 9.36 | 0.77 |
| mixed-fast-k4 | 703.88 (648.69–705.86) | 141.2 | 173.41 | 1.61 | 2.14 | 0.00 |
| mixed-realtime-k4 | 35.00 (35.00–35.00) | 17.1 | 8.62 | 2.77 | 4.18 | 0.81 |
| high-fast-k1 | 183.76 (181.61–203.97) | 187.4 | 338.84 | 1.58 | 6.53 | 0.00 |
| high-realtime-k1 | 35.00 (35.00–35.00) | 60.7 | 64.53 | 2.67 | 10.71 | 0.85 |
| high-fast-k4 | 691.43 (683.38–698.24) | 186.9 | 320.55 | 1.63 | 2.18 | 0.00 |
| high-realtime-k4 | 35.00 (35.00–35.00) | 22.2 | 16.23 | 3.21 | 4.14 | 0.82 |

- Realtimeは全条件で約35 tic/sを達成。絶対期限の待機なので終了時刻にsleepの誤差が累積しない。
- Fastには意図的なsleepが全試合で0。今回の最低値でも181.61 tic/sで、35 tic/s制限は受けていない。
- K=4では描画・観測転送・意思決定頻度が減り、RealtimeのCPU/通信量を削減した。
  ただし操作更新間隔はK=1の約28.6 msから約114.3 msへ伸びる。
  350 ticは4で割り切れないため意思決定は88回で、通信量は厳密な1/4より少し大きい。
- 画像バイト数は640×480が160×120の16倍。mixedではHuman側転送が大部分を占める。
  高解像度でFastの速度が低下するのは描画・コピー・転送の負荷を含むためと考えられるが、
  それぞれの内訳を独立に測ったものではない。

全試合で両Engineのticが一致し、終端tic−開始tic=350、不正Action=0、
K=1は350回/K=4は88回の観測・Action交換を確認。
観測の実wireバイト数を`意思決定回数 × (36-byte header + observation_size)`とも照合した。
同じKではlow/mixedおよびFast/RealtimeのAI側fingerprintが一致する。
Agentは既存codec/Runnerを使い、画像長・測定・tic系列を検証する。

## 過負荷と異常終了

mixed / Realtime / K=1の実Engine試験:

| 条件 | 結果 |
|---|---|
| slot 1の毎Actionに50 ms sleep、応答期限2秒 | 35 tic/35決定を欠落なく完走。16.984 tic/s、進行2.061秒、全35 ticで待機を省略、累積遅れ1.061秒 |
| slot 1に200 ms sleep、応答期限50 ms | `agent_timeout`、進行0 tic。例外捕捉まで約51.9 ms。両Actionが揃わずEngineを進めない |

50 msだけで28.6 msの1 tic予算を超えるため、過負荷条件の35 tic/s未達は意図した結果。
追加の描画・転送・検証等により実際の1 tic処理は約58.9 msとなった。
遅れだけでは失格にせず、待機なしで処理を続ける。期限超過では異常停止する。
期限試験で両クライアントのexit code=1はServerの接続終了を検出した結果。
正常・過負荷のクライアントはexit code=0。
全38件でWorker/Engine/Agent/所有IPCの残存0を確認した。

模擬時計の単体テストでは一時的な遅れからの回復、待機の超過が次の期限へ累積しないこと、
永続的な過負荷、K=1/2/4、Agent/Worker期限・クラッシュ、進行しない終端通知を検証した。
既存実Engine統合試験でWorker停止/強制終了/初期化停止とcleanupも再検証した。

## 検証コマンドと結果

`battle/`の独立uv環境。依存追加・lock変更・Trainingコード変更なし。

| コマンド | 結果 |
|---|---|
| `uv sync --locked` / `uv lock --check` | 成功 |
| `uv run --locked pytest -q` | 253 passed / 17 skipped、2.82秒 |
| `uv run --locked python scripts/export_contracts.py --check` | 成功。公開schema/標準Profile/要求I/Oの変更なし |
| `bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue9-integration match-tests` | 11 passed / 31.89秒 |
| `bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue9-regression tests` | 259 passed / 27.35秒 |
| `bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue9-smoke pacing --smoke --ticks 35` | 混在Realtime・過負荷・期限超過の予備検証成功 |
| `POC_TIMEOUT=600 bash scripts/run_sync_container.sh artifacts/scenario artifacts/issue9-verified pacing` | 36正常試合＋異常系2件、`ok=true` |
| 結果JSON照合 | 全38件の結果、ソースhash、観測実wireバイト数、遅延標本件数、cleanupを確認 |
| `bash -n scripts/run_sync_container.sh` / `git diff --check` | 成功 |

初回の通常テストはサンドボックスのUDS作成制限で失敗したため、権限を確保した環境で全件再実行した。
CIに`battle-pacing`を追加し、同じ測定行列を1反復＋異常系2件で継続検証する。
速度の下限やCPU上限を異なるCIホストへ強制しない。Realtime未達時も測定値を保存し、理由を調べられる。

## 制約・未検証

- 測定クライアントは軽量RandomAgent。実SF checkpointの推論を含むRealtime速度や学習済みモデルの成績は未検証。
  既存SF Agent ProfileのK=1要求は維持しており、K=4/高解像度fixtureをSF互換とは扱わない。
- GUI、キーボード、描画表示、実人間の入力から画面反映までの遅延、快適性は未検証（Issue #10）。
- 1専用コンテナ内の信頼されたプロセス測定。兄弟Agentコンテナ構成での性能や複数試合並列性能は未測定。
- 10秒×3反復・固定seedでの基準値。長時間の揺らぎ、最悪遅延、他機種、異なるseedの性能保証ではない。
- 高解像度の描画・コピー・転送それぞれのCPU負荷、瞬間的なCPU/帯域ピーク、GPUは未測定。
- 新しいGame Profile/Agent Profileの運用登録UI、正式評価APIは追加していない。
- protocol v1、標準Profile version、公開GameIO/schemaは不変。結果JSONへのpacing統計の追加のみ。
- 有料リソースは利用していない。
