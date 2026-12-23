# 大会 Battle の ticcmd とスポーンの検証

K12 の Linux x86_64、Docker 29.9.2、Python 3.12.13 で検証した。起点は baseline の `origin/main` `8f4e911`。運営固定 `9035a7aa` との間で `engine_workers.py`、`match_controller.py`、`profiles.py` に差分はなかった。大会設定は `competition-ai-vs-ai@1.0.0`、Sample Factory 2.1.1 の標準 `ssl2.wad` MAP01、Fast、4,200 tic、K=4、行動応答期限100 ms。 [baseline #1](https://github.com/Ryuuga-89/Doom-Agent-Competition_baseline/issues/1) · [baseline #3](https://github.com/Ryuuga-89/Doom-Agent-Competition_baseline/issues/3)

## ticcmd

予測を停止した診断試験で seed 42 と同じ固定旋回を3回、各4,200 tic再生した。全試行で両 Engine の map tic は一致し、毎回1増えた。Host の角度系列は一致した。Join の試行間で最初の差は観測 tic 13 と257に出た。観測 tic 13 の角度は158.010864°と166.008911°だった。この試験は EngineWorkers を直接駆動したため、Agent の応答期限に由来する No-op は介在しない。

ViZDoom 1.3.2 の `NetUpdate` は同期 PLAYER でも Join の時計を調整していた。ネイティブ計測では、内部 map tic 5 で `skiptics` が設定された後、同じ旋回を渡した消費 tic 6・7・8 の yaw が順に `-1456, -2912, -1456` になった。別の時計補正後は消費 tic 10 の yaw が0になった。両 Engine は同じコマンド列を消費しており、差はローカルの ticcmd 生成で発生した。共有メモリの入力キャッシュは適用判定に使用していない。 [NetUpdate](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/d_net.cpp#L947) · [G_Ticker](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/g_game.cpp#L1053)

`fd72b3f` で ViZDoom の同期制御時に時計補正を止めた。計測版で seed 42・43・44 各3回を完走し、各試合の8,400件の入力に対して量子化誤差内で yaw が一致した。Host と Join の消費列も試行ごとの同 seed 反復も一致した。実 Engine 統合では本番バイナリを使用し、K=4 の固定入力を2回完走させ、レベル開始の移動凍結後に各手4 tic分の角度変化を確認した。UDP の実際のパケット欠損や長時間アイドル後の再送待ちは今回の試験対象外。 [上流 #417](https://github.com/Farama-Foundation/ViZDoom/issues/417)

## 初期配置と復活

- 標準 WAD の seed 43・44 は map tic 0 で slot 1 が slot 0 と同じ開始点を引き、`P_PlayerStartStomp` で slot 0 を倒した。両 Engine の記録位置はそれぞれ `(-608,-528)` と `(-1312,-672)`。tic 1 の Host は HP -999900、dead、frag/death は0だった。開始点が型0で登録されるため空き判定が候補を全て無効とし、20回後のフォールバックが占有点を選んでいた。`fd72b3f` で実際の開始点の型を保持した。修正後の両 seed は tic 1 に別地点で両者 HP 100。修正により、同じ seed でも修正前と開始位置が変わり得る。 [開始点の登録](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/p_mobj.cpp#L4720) · [初期 frag の扱い](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/p_interaction.cpp#L444)
- 標準 WAD の診断用同時死亡では両者が自動復活し、直後の再死亡は再現しなかった。試合中の報告に対応する元ログはない。合成 WAD では型修正だけを適用した seed 44 が tic 18 に両者死亡し、内部 map tic 88 に昇順で復活した。slot 0 が `(-1248,-608)` に復活した直後、slot 1 は空いていた `(-1212,-608)` より距離評価の大きい `(-1217,-577)` を選んだ。31ずつの斜め差は衝突箱内で、同一 tic に slot 0 が再死亡した。slot 1 に1 frag入り、slot 0 の DEATHCOUNT は1のままだった。`fd72b3f` で遠方選択も空き判定を通し、計測版3回で両者が復活後に生存した。 [遠方選択](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/g_game.cpp#L1534) · [P_PlayerStartStomp](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/p_map.cpp#L513)
- 同じ合成 WAD の seed 49 は初期配置でも空き点がある状態で斜め重なりを起こした。`f48d6de` で、クラスが確定できる同一セクター内の通常の床上デスマッチ配置に、Stomp と同じ XY と Z の重なり判定を加えた。3D床、傾斜、特殊な開始高さ、天井に収まらない場合は従来の判定を使う。クラス決定用の乱数は追加していない。追加前のバイナリで回帰は死亡により失敗し、追加後は `(-1248,-608)` と `(-1212,-608)` で両者 HP 100。標準 WAD の8カ所は編集していない。 [ViZDoom の初期空き判定](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/g_game.cpp#L1458)
- 空きがない場合の既存フォールバックは維持した。開始点1カ所の合成 WAD では初期および復活時の telefrag が残る。ViZDoom の DEATHCOUNT は API ステップ間の alive→dead に基づくため、同じ tic に復活して再死亡したケースの計数には使えない。公開カウンターの定義は維持した。 [ViZDoom の死亡計数](https://github.com/Farama-Foundation/ViZDoom/blob/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a/src/vizdoom/src/viz_game.cpp#L393)

## K12 の最終確認

正式評価は公開 CLI から別コンテナの固定旋回 Agent を使い、同じ大会設定で4並列を実行した。3試合は通常応答、1試合は slot 0 の一手を175 ms遅延させた。両版とも全試合が4,200 tic・1,050判断を完走した。`elapsed_seconds` は Controller 全体、tic/s は pacing 統計の値。

| Server | 完走 | Controller 経過秒 | game tic/s | 遅延試合の slot 0 |
|---|---:|---:|---:|---|
| `8f4e911` | 4/4 | 4.52～4.72 | 1,388～1,453 | 期限超過1、観測省略32、復帰 |
| `f48d6de` の Engine | 4/4 | 5.51～5.63 | 1,387～1,455 | 期限超過1、観測省略29、復帰 |

通常3試合の受理 Action digest は修正前後で一致した。最終版の意図的遅延は tic 81 の slot 0 だけに発生した。slot 0 は tic 197 まで観測省略時にも No-op が適用され、tic 201 で受理に復帰した。slot 1 は全判断で受理された。両版ともコンテナや試合資源の残存はなかった。固定入力の実 Engine 試験は0.5 vCPU制限でも2回完走し、角度系列が一致した。Realtime は `fd72b3f` 相当の Engine で420 ticの pacing 診断を完走した。

| 実行 | 結果 |
|---|---|
| `uv lock --check` | 成功 |
| `uv run --locked pytest -q` | 444 pass、24 skip。実 Engine と環境依存の試験は個別に確認 |
| `uv run --locked python scripts/export_contracts.py --check` | 成功 |
| `run_sync_container.sh … match-engine-patch-tests` | 19 pass。K=1/K=4、異解像度、通常復活、標準と合成の同時復活、初期スポーン、異常時回収を含む |
| `validate_sandbox.py` | 隔離、期限、異常終了、OOM、Server 強制終了、割り込み、資源回収に成功 |
| 未修正画像を修正済みハーネスとして選択 | 実行ファイル未指定を明示して拒否 |

Docker `runtime` は上流 `53d758a64f113ef3ef8f67bea5b4b717e51e1c0a` にパッチを適用し、明示パスで実行する。正式評価、最終隔離試験、19件の Engine 回帰に使ったイメージは `f48d6de` のバイナリを含む `sha256:4c43dc9a45ee3e7c196c7c302146ca95dd6d8537cf20c1b0e2a197487be6c17c`。Python wheel、Agent I/O、WAD、復活待ち時間および得点規則は従来の設定を維持した。ランチャーの UUID を uv 管理 Python で生成する `bcec260` は、同じイメージで `bash -n` と近接初期スポーン試験の並行2回を通した。 [実機回帰の起動手順](../../battle/README.md#match-controller)

ログと計測スクリプトは `data/output/battle-tic-respawn/run.fd4Uwe7A/` に保存した。大会の全結果と回収証拠は `official-8f4e911.json`、`official-complete.json`、`official-state-*/`、比較集計は `verified-summary.json`、隔離検証は `complete-sandbox.json`。準備段階の PID 名前空間、試験 Agent の属性、UDS パス長、検証用コンテナ名の衝突による失敗ログも保存し、該当試験を修正後に再実行した。
