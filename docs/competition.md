# 大会用 AI 対 AI

## 対戦条件

大会では `competition-ai-vs-ai@1.0.0`（`fast`、35 tic/秒、4,200 tic、公開観測160×120、4 ticに1回の行動判断）を使う。完走する試合の行動判断は1,050回。エンジンは1 ticずつ進め、各行動を次の観測まで適用する。

`competition-cpu@1.0.0` は Agent 1体につき1 vCPU相当・RAM上限4 GiBを割り当てる。行動の受信期限は各slotで観測送信の直後から100 ms。両者の行動を並行に待つ。開始後の壁時計の試合上限は `ceil(4200 / 4) × 0.1 + バッファ` 秒。バッファ30秒と準備120秒はベンチマーク用の仮定とし、計測後に確定する。試合やAgentの異常は終了理由と失敗slotを結果に記録する。 [評価API](evaluation.md)

試合カードのseedと位置入れ替えは運営側から渡す。日次は固定1 seedで各組2試合、最終は日次と異なる固定3 seedで各組6試合とする。

## 参加者の推論コード

[雛形](../battle/examples/competition/agent.py) の `create_agent(seed)` でモデルなどを準備し、`reset(io)`、`act(observation)`、`close()` を持つAgentを返す。 `act` は `SafeAction` を返す。初期化完了後、配布のRunnerが READY を送信する。ゲームの入力と結果の形式は公開 Game I/O を参照する。Sample Factory の配布Agentは `env_frameskip=4` のチェックポイントを大会Profileで使用できる。 [Game I/O](game-profiles.md) · [Sample Factory](sf-agent-profile.md)

大会提出のZIPは運営側で検証し、用意したCPU Agentイメージにコード・重み・設定を追加する。Dockerfileは運営側のテンプレートを使い、`--build-context submission=/path/to/validated-package` で展開済みのディレクトリを読み込む。入口は `agent.py` の `create_agent(seed)`。重みと設定は `agent.py` からの相対パスで参照できる。参加者コードはネットワークのないAgentコンテナ内で実行する。

## 実環境ベンチマーク

信頼済みホストには `battle/` のuv環境、Docker、運営が準備したシナリオ素材を用意する。Battle Server、RandomAgent、Sample Factory Agent、ResNet-18の推論負荷を持つサンプルAgentは開発側でビルドしたイメージを渡す。ResNet-18の未学習サンプルは性能確認用。

`battle/scripts/benchmark_competition.py` は RandomAgent 1試合、Sample FactoryとResNet-18の1・2・4並列、ResNet-18同士の4並列を順番に計測する。試合別にp50/p95/p99/最大の行動応答時間、準備時間、起動時間、利用可能な場合はcgroup v2のピークRAMを記録する。実行ごとの専用状態ディレクトリはUnixソケットのため短い絶対パスを使う。各ケースの結果JSONには試合設定とイメージの識別情報が含まれる。
