# Issue #12 評価API・記録・再現性の検証

測定日: 2026-11-12 JST。実装ソース: `182e2688283d9909d57831bbfbadb7956e4691fa`。
[公開API・CLI仕様](../evaluation.md)、全試合JSON（`issue12/benchmark-results.json`）、
グラフ化用CSV（`issue12/measurements.csv`）、回帰試験の条件・結果（`issue12/regressions.json`）。
JSONは未集約の12試行と、外部CLIの2試合・観測記録上限の1試合を含む。
全15試合を正式JSON Schemaで検証し、記録7ファイルのサイズ/SHA-256も照合した。

## 条件と実測

- K12、AMD Ryzen 7 H 255 w/ Radeon 780M Graphics、論理CPU 16。
  Python 3.12.13、ViZDoom 1.3.2、Docker 29.9.2。
- duel-ai-vs-ai@1.0.0、ssl2/MAP01、Fast、K=1、両slot 160×120 RGB8_CHW。
  各試合8400 tics（ゲーム内240秒）。独立Docker Random Agent 2個。
- Server CPU上限2/RAM 1 GiB、Agent各CPU上限1/RAM 256 MiB、network none。
  CPUは専有コアではない。準備済みイメージID・Profile/設定・入力素材とソースのSHA-256はJSONに保存。
- seed 42/123/2026 × 2反復 × OFF/ON = 12試行。各試行は単独実行。
  反復1はOFF→ON、反復2はON→OFF。ONはイベント＋Action、観測履歴はOFF。
  負荷を伴う他の検証ジョブの完了後に測定した。ホスト全体を専有した測定ではない。

各モード6試行の算術平均:

| 指標 | 記録OFF | 記録ON |
|---|---:|---:|
| Controller所要秒（初期化・回収・記録close含む） | 11.217 | 11.464 |
| 進行区間のgame tics/秒 | 850.66 | 834.47 |
| Controller＋子Worker/Engine CPU秒 | 17.144 | 17.386 |
| Controller最大RSS（MiB） | 42.84 | 45.15 |
| 最大の子のRSS（MiB） | 55.63 | 55.71 |
| 履歴bytes/試合 | 0 | 2584309 |

Controller所要時間はONで平均比 **2.20%増**、
CPU時間は **1.42%増**。
これはこの条件・標本での観測であり、一般的な性能保証や統計的有意差の主張ではない。
CPUには独立Agent・Host Orchestrator・Docker daemonを含めない。RSSを試合全体の合計RAMと解釈しない。
CSVは全12行を保持し、JSONのpairsは同seed・同反復の所要時間/CPUの比を保持する。

## 再現性・上限・外部連携

3 seedそれぞれで4試行（OFF/ON各2）の**初期公開画像＋measurement**のSHA-256が一致。
両slotの検証後Action系列（不正時はNo-op置換後）も同seedで一致した。
初期ticと進行数を結果に保存しており、tic=0から始まるとは仮定しない。
これはRandom Agentと固定Engine/Profile/imageでの公開状態・Actionの一致であり、
Engine内部状態全体、学習済みSF方策、GPU推論、Human操作、別CPU/OS/versionの完全な決定性を証明しない。
初期ハッシュだけから試合全体の画像系列の一致を主張しない。

観測履歴をONにした別試行では、16 MiB上限に対し
**16,708,204 bytes / 433レコード**で
truncated=trueとなり、8400 ticsを正常完走した。
デモ・動画の収録はv1では未実装で、trueを指定すると設定検証で拒否する。
JSONLイベント・Action・公開観測を実装した。録画性能やデモ再生の互換性は未検証。

Training側のstdlibプログラムから別の軽量uv環境を使ってBattle CLIを呼び出し、
2試合をMatch IDで識別して正式JSONへ取り込んだ。同時実行の重なりは
**14.241秒**。
BattleにTorch/Sample Factory/W&Bを追加していない。

## 回帰試験

| 試験 | 結果 |
|---|---|
| Battle Host unit | 296成功、実Engine関連18 skip（専用コンテナで別途実行） |
| 公開スキーマ生成/照合 | 成功 |
| 実Engine統合 | 12成功 |
| コンテナ内PoC/通信回帰 | 300成功。最後の保存先名の境界条件2ケースは追加後のHost unitで成功 |
| pacing（Fast/Realtime、K、解像度、過負荷、timeout） | 14条件成功 |
| 同期PoC（seed/解像度/異常停止） | 15条件成功、tic不一致0 |
| Docker隔離 | 通信遮断・UID/権限・CPU/RAM/PID制限、不正Action、timeout、exit、OOM、kill、pause、wall期限、Server kill、中断を確認 |
| 並列Orchestrator | 全11条件成功。最終イメージでもnormal/OOM/timeout/exit/restartの5条件を再実行して成功 |
| SF checkpoint vs Custom Random | 8400 tics完走。最終イメージの並列normalでもSFを含めて成功 |
| Human vs SF / Xvfbの自動入力 | baseline/normal/escape/focus_timeout/disconnect/freezeの全6条件成功。最終イメージでもescape成功 |
| Training軽量CI相当 | lockチェック成功、38テスト成功 |
| 評価ベンチマーク/外部CLI/観測上限 | 15試合成功、正式Schemaと記録回収を検証 |

Humanの検証は仮想画面と入力イベントの自動注入であり、人間の体感評価や物理画面の入力遅延の測定ではない。
DockerのOOMKilledを確認し、exit 137だけからOOMと推定しない。
途中timeout・クラッシュはabortedで、相手を自動勝者にはしない。
全検証で所有するコンテナ・一時資源の回収を確認。所有外の監視用コンテナを停止/削除しないことも既存検証で確認。
探索測定中にソース更新による親子プロセスのスキーマ差が出たため、その測定は採用しなかった。
ここに収録した確定データはソース固定後の再実行結果のみ。

## 再実行

測定時のソースは `182e2688283d9909d57831bbfbadb7956e4691fa`。以下は当時の作業ツリーで、リポジトリ直下から使った手順です。現行版の評価は [評価 CLI](../evaluation.md) を参照してください。

```bash
cd battle
uv sync --locked
uv run --locked python scripts/fetch_ssl2.py artifacts/scenario
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue12 .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:issue12 .
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
uv run --locked python scripts/validate_evaluation.py \
  --assets artifacts/scenario --output artifacts/issue12-rerun \
  --seeds 42 123 2026 --repeats 2
```

既存成果物と衝突しない新しいoutput先を選ぶ。完全な履歴は
`battle/artifacts/issue12-final/recordings/`に保持し、大容量履歴をGitには格納しない。
当時のGitHub CIでは、battle-evaluationジョブでも再実行してJSON/CSVを保存した。原本は開発リポジトリで保管する。
既存の隔離・SF・Human・Orchestrator回帰の再実行コマンドは各仕様文書を参照。回帰の原記録は `issue12/regressions.json` に保存した。
有料計算資源は起動していない。
