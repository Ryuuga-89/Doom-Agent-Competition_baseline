# Issue #29 — 標準ssl2/MAP01の公開観測Agentによる交戦検証

K12ローカルCPU/Docker、ViZDoom 1.3.2。基準mainはPR #30の `3b78e4f`。
作業ブランチ `issue/29-public-combat`。対象は`#29`、親`#1`。
#26のREADME/derived/traceと#28の非決定性調査、既存Agent Runner・公開I/O・Controller・Runtime・テストを確認した。

## 実測結果: COMBAT_CONFIRMED

公開RGBによる探索/照準を使う3 seed×2反復の**6/6試合で対人戦闘を確認**した。
全24件の正fragイベントで、相手death、公開HP低下とalive→dead、直前の射撃Actionと弾薬減少が対応した。
合計death=34、dead→alive=33。1件は試合終了前に復活しなかった。
正frag以外に負fragもあるため、死亡全件を対人戦闘と解釈しない。
全9本試行の151,200 RGB入力・151,200 Actionを検証し、不正Action=0、記録打ち切り=0。
予備3試行を加えた全12試合を保存し、うち最初の1試行だけ記録上限による部分履歴である。

| 条件 | seed/反復 | slot0 frag/death | slot1 frag/death | 勝者slot | 正frag対応件数 | 復活0/1 |
|---|---|---:|---:|---|---:|---|
| fire | 42/0 | 0/0 | 0/0 | 引分け | 0 | 0/0 |
| explore | 42/0 | 0/0 | 0/0 | 引分け | 0 | 0/0 |
| wall | 42/0 | -1/1 | -2/2 | 0 | 0 | 1/2 |
| visual | 42/0 | 2/3 | 1/4 | 0 | 5 | 3/4 |
| visual | 42/1 | -1/4 | 0/3 | 1 | 3 | 4/2 |
| visual | 123/0 | 2/3 | 2/3 | 引分け | 5 | 3/3 |
| visual | 123/1 | 1/1 | -1/3 | 0 | 2 | 1/3 |
| visual | 2026/0 | 3/3 | 3/3 | 引分け | 6 | 3/3 |
| visual | 2026/1 | 1/2 | 1/2 | 引分け | 3 | 2/2 |

全試合time_limitで終了し、winner_slot/outcomeが最終fragの大小と一致した。killsは全件null。
Refereeの最後の観測値と正式結果のfrag/death差は全件0。
固定射撃/探索のみは交戦未確認。壁回避までの条件は負fragと死亡のみで、対人交戦の証拠にはならない。
対面spawnへ改変した#26の派生WADの結果は今回の件数へ一切含めない。

### 再現性

| seed | 初期公開観測 | 最初の画像差（slot1のtic） | 最初のAction差（slot1のtic） | 反復の勝者slot |
|---|---|---:|---:|---|
| 42 | 一致 | 8 | 10 | [0, 1] |
| 123 | 一致 | 47 | 122 | [None, 0] |
| 2026 | 一致 | 42 | 350 | [None, None] |

全3seedで最終statsと閉ループAction系列が不一致。seed2026は両反復とも引分けだが戦績は異なる。
固定RGB入力を与え直したAgentの再計算は全Actionで一致する。
これはAgent規則の決定性の検証であり、Engineの全軌跡・勝敗の決定性の主張ではない。
#28の固定入力試験とは異なり、本試験では観測に応じてActionも変わる。

### 性能

全9本試行の進行速度は平均 **153.29 tic/s**（143.13〜163.79）。
Controller平均56.655秒、Docker Runtime平均60.241秒。
完全RGB保存を伴う検証Agentの値であり、無計測製品・既存RandomAgentとの速度差を圧縮や視覚処理の個別コストと解釈しない。


27コンテナの実測で、観測memory.peakの最大は367.63MiB、
CPU使用時間の下限合計は662.651秒。役割/試合別値は `container-usage.json` を参照。
全12試合の履歴 **2,352,936,059 bytes** をsize/SHA-256照合付きで長期ローカル保存した。
所有コンテナ・UDS・一時resources・Host ViZDoom IPCは全試験後に残存0。有料リソースの作成は0。

### 失敗条件の切り分け

- 探索: 固定射撃には探索がなく、探索のみでも0frag。旋回/壁回避があっても経路計画がないため、全域探索や敵への最短接近は保証しない。
- 視覚認識: 候補は色と形だけで、アイテム・壁・自分の武器等の誤検出を含む。全候補の適合率・見逃し率は未測定。
- 照準: 複数試合でfragに至る射撃は確認したが、上下照準がなく高低差や遮蔽を解決しない。
- 移動: 画像差を衝突の代用にしており、武器アニメーション等でも差が出る。壁回避成功率や移動距離は未測定。
- 武器/弾薬: 弾切れと武器自動切替が起き、実際のロケット選択中の射撃も記録した。負fragを伴う死亡があり、自滅や環境ダメージの厳密な内訳は未確定。
- 基盤: 本試行の全完走、0 invalid_actions、Engine/Refereeと公開dead/HP/復活の整合を確認。再現可能な製品不具合は確認していない。

## 条件と証拠

標準 `duel-ai-vs-ai@1.0.0`、ssl2/MAP01、K=1、両slot 160×120、Fast、8,400tic（ゲーム内240秒）。
WAD・cfg・Game Profile・Engine・Match Controller・公開Game I/O・Docker隔離・依存は変更しない。
製品Pythonコードの全hashが再利用した基準イメージ内と一致することを `collection.json` に記録する。
WAD/cfg/Profile全文とhash、イメージID、実行時コードhashは `environment.json` と予備試行の `attempts.json` に保存。
素材の出所・再配布条件は[既存#3記録](../issue-3-sync.md)に従い、WADや画像をGitへ含めない。

`all-matches.csv` は予備も含む全12試合・24slotの結果。`matches.csv` は本試行9試合のみ。

全試合は `evaluate → Orchestrator → Docker Server 1個 + Agent 2個 → 専用UDS → 並行Host/Join Engine`。
Agentは既存 `AgentRunner` を使用する。検証用ServerはRecorderのみ交換し、
公開RGBとmeasurement、信頼された検証側だけのEngineFrame.frags/deathsを同じ履歴に保存する。
このReferee欄はAgentへ送らない。敵座標・depth・labels・sector・他Agent状態を取得しない。
Engine由来のkillsは取得していないため、全結果で `null` を維持する。

- `results.json` / `matches.csv`: 事前定義した本試行9試合の全結果とslot別集計。
- `analysis.json`: 全入力の再計算照合、探索/照準/壁回避、被弾候補、死亡/復活、frag/death遷移と射撃文脈。
- `attempts.json`: 別枠の予備3試行。最初の記録打ち切り試行も含め、勝敗を選別しない。
- `verification.json` / `reproducibility.json`: 検証件数・交戦判定・同seed反復の比較。
- `recording-manifest.json`: 全12試合の入力/Action履歴のsize/SHA-256、元の回収先と長期ローカル保管先。
- `container-usage.json`: 本試行27コンテナのcgroup v2 CPU/RAM実測。
- `isolation.json` / `final-cleanup.json`: 実行時隔離設定・試合別回収・全終了後の残存確認。
- [commands.sh](commands.sh) に測定当時のコマンドを記録した。試行コードはGit作業ツリーの `HEAD` を記録し、当時の素材・イメージを使う。各MatchConfigは結果と実行ディレクトリにも保存した。

現在の公開版から評価する場合は [評価 CLI](../../evaluation.md) を参照。

完全な履歴は `battle/artifacts/issue29-archive/` に保存する。Gitには大量のRGB/WADを含めず、
公開JSONのhashで照合する。元履歴はMatchResultの `recording.path` にも残す。

## Agent動作仕様

検証専用 `battle/scripts/validation29/agent.py`。学習・重い画像認識モデル・地図計画はない。
Agent乱数は試合seed+slotで初期化する。固定入力に対して決定的な規則だが、
閉ループの入力はEngineの非決定性で変わるため勝敗の完全再現は仮定しない。

1. **探索**: 原則前進し、110ticの周期のうち18ticだけ毎tic±5度旋回する。方向は固定seedの乱数で選ぶ。
2. **壁回避**: RGB中央領域の前画像との差の絶対値平均が1.4未満で10回続いたら、22ticの後退と毎tic±7度の旋回を行う。
   これは動けない状態の推定であり、壁までの距離や衝突の真値ではない。長期記憶や経路計画はない。
3. **敵候補検出**: RGBの緑/青系画素を4近傍で連結し、大きさ・縦横比で候補を絞る。
   y<20とy≥88を除外し、HUDと自分の武器の大部分を除く。最大画素数の候補だけを追う。
   壁・アイテム・武器の一部も誤検出し得る。`candidate` は敵の正解ラベルではない。
4. **照準/接近**: 候補の中心xと79.5との差×0.55度を±12度に制限して旋回する。
   候補高26px未満なら前進を続ける。上下照準の公開Actionはなく、階段・高低差を特別扱いしない。
5. **射撃**: 中央からの誤差がmax(7px,候補幅×0.7)未満ならATTACKを押す。公開ammo=0なら押さない。
   生存・弾薬・武器保有だけを利用し、`attack_ready` は測定に使う。死んでいる間は移動/射撃/旋回を停止する。
6. **武器**: 公開保有/弾薬から6→4→3→2の順に選択を要求する（プラズマ、連射銃、散弾銃、拳銃）。
   要求は5/7を含まないが、Engine側の拾得・自動切替で実際のselected_weaponは5や1になり得る。
   その瞬間の射撃、弾切れ、負fragを別に数え、爆発による自滅を排除したAgentとは呼ばない。

`fire`: 静止して固定射撃。`explore`: 探索移動＋常時射撃。
`wall`: 探索＋画像変化による壁回避＋常時射撃。
`visual`: 上記の敵候補による接近・照準・条件付き射撃。
切り分け3試合はseed42のみで、各要素の有効性を統計的に証明する比較ではない。
両者のAgentが変わるため、敵との遭遇条件も変わる。

## 交戦判定と限界

攻撃ボタン、画像の敵候補、HP低下だけでは対人命中と判定しない。
Engineの正frag増加に対し、相手slotのdeath増加が±10tic以内にあることを照合し、
その前100ticの射撃Action、公開HP/dead、dead→aliveを合わせて確認する。
各正fragの文脈（前35/15/5/1tic、当該tic、後1/5tic）は `analysis.json` の `paired_frags.context` に残す。
許容幅は両Engineから観測するイベントの対応付け用で、命中のネットワーク遅延の実測値ではない。

HP減少単独、負frag、自分のdeathだけの事象は環境ダメージや自滅を含み得るため対人命中に数えない。
弾薬減少は発砲の証拠になるが命中数ではない。HITCOUNT/DAMAGECOUNTや攻撃者IDは取得しておらず、
全HP減少の原因、正確な命中数、単発弾の寄与、直接弾丸/爆風/間接ダメージの内訳、全候補検出の正誤は未確定。
`kills=null`をdeathやfragから推定値へ書き換えない。

## 記録の失敗と性能測定範囲


| 予備試行 | slot0 frag/death | slot1 frag/death | 勝者slot | 記録打ち切り |
|---|---:|---:|---|---|
| smoke | -1/6 | 3/2 | 1 | True |
| smoke2 | 1/4 | 2/3 | 1 | False |
| smoke3 | 2/2 | -1/5 | 0 | False |

予備1は各RGBをzlib(level=1)で圧縮し、256MiBの記録上限で途中打ち切りになった。
試合自体は完走したが全入力の検証には使わない。結果・部分履歴・hashを保存する。
予備2は前画像とのXORをzlib(level=6)で圧縮し、全入力を保存できた。
予備3と本試行は画像ごとにRGB色表と画素indexを作りzlib(level=6)で可逆圧縮する。
色表はその公開RGBから作り、外部WAD・隠れた素材やラベルを参照しない。
全画像の復号後SHA-256を照合し、同じ入力から再計算した全Actionが受理済みActionと一致することを検証する。

tic/sは進行区間、Controller秒数は初期化/Engine回収を含み、Runtime秒数はDockerの起動/回収も含む。
全RGB記録・圧縮、Agent画像処理、Hostサンプラーの負荷があるため製品の最大速度ではない。
本試行は順次実行だがホスト全体を専有していない。
cgroup CPUは最終生存標本までの下限、RAMはmemory.currentの標本最大とmemory.peakの観測値。
削除直前の未取得区間があり、Host Orchestrator/Docker daemonのCPU/RAMは含まない。
予備試行はcgroup連続計測をしていない。設定上限を実使用量と混同しない。

## 回帰・未検証範囲

本IssueではGame Profile/Controller/UDS/隔離/SF変換/Realtimeを変更しない。
新Agentは標準AI対AIのFastのみで評価する。RealtimeやSFの挙動を今回の実測としては主張しない。
Training #13には着手せず、有料リソースの作成・外部公開は行わない。

ローカル回帰は **306 passed / 18 skipped**（3.37秒）。スキップは専用loopback環境を要するEngine統合テスト。
標準MAP01の実Engine経路は本試行で、既存の隔離・故障時回収は `validate_sandbox.py` で別途実行し成功した。
最初の通常サンドボックス実行ではUDS作成のPermissionErrorで36件失敗したため、
同じテストをローカルIPC権限のある環境で再実行した。実装や隔離規則を緩めていない。
lockfile・公開Schema/設定例の照合、再実行シェルの構文検査も成功。詳細は `checks.json` / `sandbox-regression.json`。
