# 後続Issue #35: SF checkpointの起動準備と接続期限

Issue #32の検証で発見し、後続課題（Issue #35）として記録した。

標準MAP01、公開evaluate経路、準備済みSF checkpoint AgentとRandomの2試行で、
初期接続中に `startup_timeout` が発生した。両件ともgame_tics=0、OOMKilled=false。
コンテナ・一時領域・Worker・IPCは回収された。同じ検証のRandom同士100試合は完走した。

Serverは `AgentListener(..., 10.)` で接続を待つ一方、SF AgentはCheckpointPolicy構築後にconnectする。
今回のSFログはモデル構築途中まで進み、RandomはServer終了によるConnectionResetErrorを記録した。
準備処理と接続期限の不整合が疑われるが、各初期化処理の所要時間は直接測定していない。
常に再現するとは主張しない。#32で期限や製品コードを変更せず、失敗を保全した。

Issue #32成果物から参照する証拠:

- `results.json`: SF 2件の正式aborted結果。
- `failure-diagnostics.json`: 初期接続時ログと回収前の終了状態。
- `timeseries.jsonl` / `environment.json`: 負荷・cgroup計測とimage/素材/ソースhash。
- `battle/scripts/validation32/run.py`: 既存条件の再実行コード。

受け入れ条件案:

- 起動準備・接続・INIT・試合中Actionの期限の責務を整理し、SFの初回起動を計測する。
- 有限の安全期限・壁時計上限・隔離を維持した最小対応を検討する。検証の期限だけを緩めない。
- 元条件の失敗を残し、SF初期接続、無応答Agentの有限時間停止、正常/異常回収を回帰検証する。
- Training #13の学習とHuman実利用#33の実装を含めない。

この記録はIssue #32時点の課題整理であり、#35の製品修正は別件として扱った。
