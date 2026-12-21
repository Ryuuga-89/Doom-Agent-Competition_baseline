# Architecture — Battle / Trainingの分離

> この文書は設計方針を示します。利用できる機能と操作手順は [README](../README.md) と各プロジェクトの実装を参照してください。

## 1. リポジトリ境界

```text
Training Platform (training/)
  ├── Sample Factory 2.1.1 / PyTorch 2.5.1
  ├── PPO/APPO / privileged Expert / Behavior Cloning / BC→RL
  ├── W&B・学習指標・checkpoint
  ├── 学習と基本評価はTraining内で完結（v1の要件）
  └── Battle対戦評価は公開CLI/APIで任意に連携
                  ↓ (公開契約)
Battle Platform (battle/)
  ├── Game Profile / MatchConfig / 公開Observation・Action
  ├── Match Controller / ViZDoom 1.3.2 / Referee
  ├── UDS protocol / Agent Runner
  ├── Docker sandbox（Agentを独立隔離）
  └── Host Match Orchestrator / result・metrics
```

**禁止依存：Battle → Training**。Battle ServerとMatch OrchestratorにSample Factory、PyTorch、W&Bを依存させない。学習済みモデル・推論フレームワーク・Agent-specific Adapterは**Agentコンテナ内部**に入れる。TrainingはBattleの内部実装を直接importせず、バージョン付きの公開CLI/API・Observation/Actionプロトコルを通じて利用する。UDS codec・transport・Agent RunnerはBattle内に実装しており、独立配布の軽量クライアントパッケージは切り出していない。

各パッケージは独立した`pyproject.toml` / `uv.lock` / `.venv`を持つ。同一repoのuv workspaceにはしない。
Human Agent は `human/` のuv環境と `human/ui/` のnpm環境を持つ。Ingressは独立した `ingress/` のPythonプロジェクトで、信頼済みホストの CLI が Battle の MatchRuntime と組み合わせる。HumanイメージはUIを内包する。 [Human Quickstart](../web/README.md#quickstart)

ルート直下にはPythonプロジェクトを置かず、各サブプロジェクトのディレクトリで `uv sync --locked` / `uv run pytest` を実行する。BattleはViZDoomとPydanticを実行依存とし、Trainingは学習依存とPyTorch CPU indexを保持する。Pythonはいずれも3.12に固定している。評価CLI/APIとバージョン付きMatchResult、勝敗規則・測定範囲は[評価API](evaluation.md)を参照。

## 2. 実行環境と信頼境界

```text
Host: Match Orchestrator → Docker Engine API
  ├── Match 1:
  │   ├── Trusted Battle Server container
  │   │   ├── ViZDoom Host worker/engine
  │   │   └── ViZDoom Join worker/engine
  │   ├── Untrusted Agent A container ── dedicated UDS A
  │   └── Untrusted Agent B container ── dedicated UDS B
  └── Match 2 ... N（分離したコンテナ・UDS・資源上限）
```

- Docker-in-Docker禁止。コンテナはDocker Engineが直接起動する兄弟コンテナ。
- ViZDoomの2 Engineはゲーム入力を同期するため、workerを並行進行させる。Serverが単一のゲーム状態を持つものではない。
- Agentは`--network none`、専用UDSのみ共有。CPU/RAM/PIDs・実行時間・権限・ファイルアクセスを制限。Docker管理ソケット/ホスト秘密情報を渡さない。
- MatchRuntime は Game Profile の各 Human slot を独立した Human Agent コンテナで実行する。ブラウザは共有 HTTPS Ingress を通じて試合・slot専用の Web UDS に接続し、Human Agent は公開 Game I/O UDS v1 で Battle に接続する。試合作成と回収の権限は信頼済みホストに限定する。 [MatchRuntime](match-runtime.md) · [運用・信頼境界](human-operations.md)
- 脅威モデルはDocker標準隔離まで。コンテナ脱出を完全に防ぐという保証は置かない。

## 3. 設定体系

**Game Profile（Battle Server側）**にはシナリオ/WAD、ルール、spawn/respawn、時間制限、Fast/Realtime、Decision Interval K、プレイヤーごとの描画解像度、**公開Observation/Actionのスキーマと許可範囲**を束ねる。観測/行動定義を内部コンポーネントに分けても利用者はGame Profileだけ選ぶ。

**MatchConfig（試合ごと）**には試合ID、Game Profile ID/バージョン、seed、参加者、Prepared Agent実行仕様、記録設定、SandboxPolicy参照を置く。

**Agent Profile（Agent側）**はGame Observation→Policy Input、Policy Output→Game Actionの変換。SFの画像128×72、23次元測定、7成分離散Actionなどはここで扱う。AgentのProfileは相手がAIかHumanかで変わらないよう、AI側のGame I/O契約を両Match Profileで同じにする。

Referee情報とAgent公開観測は別に扱う。Agentへ敵位置・depth・labels等の特権情報を公開しない。

バージョン付きProfileとMatchConfig、Profileから導出する公開I/O、接続要求の完全一致検証、許可リストによるReferee観測の投影、不正Actionの全成分No-op化を提供する。
標準ProfileはAI同士、Human slot 0または1とAI、人間同士で、AIのGame I/Oはslotや相手によらず共通。全標準ProfileはK=1（毎ticの観測・意思決定・新規行動更新）で、Human側も毎tic操作できる。
公開観測はSF v2.1.1の23次元補助入力の元変数23個と`dead`を含み、SF向け変換はAgent側に置く。仕様・JSON Schema・設定例は[Game Profileの文書](game-profiles.md)、Engineへの設定適用と進行は[Match Controller](match-controller.md)、Training側の独立したSF Agent Profile・Adapter・checkpoint推論（公開UDSのみを使用しBattle内部をimportしない）は[SF Agent Profile](sf-agent-profile.md)を参照。

## 4. 進行・描画

- Doomのゲーム内ticrate（通常35）と、現実時間におけるpacing（Fast/Realtime）を区別。
- K ticごとに新規観測と行動を交換し、途中は前回Actionを毎ticに適用する。
- `fast`は最大速度を目指す。`realtime`は35 game tics/壁時計秒を目標にする。
- ViZDoom描画解像度はプレイヤー別：AIの標準候補160×120（Agent内部で128×72）、Humanの標準候補640×480。
- 35 tic/sの絶対期限によるpacing統計とK・解像度別の挙動を提供する。遅れた場合は待機を省いて追いつき、tic・観測・Actionを欠落させない。Kとpacing、Agent応答期限は独立している。[仕様と測定方法](pacing.md)を参照。
- 2 Engineの1 tic並行進行、異解像度同期、初期観測のseed再現、単一`network=none`コンテナでの接続は、同期PoCで実測した。[結果と制約](validation/issue-3-sync.md)を参照。これは製品全体の成立性・行動系列の完全再現の証明ではない。
- ViZDoom 1.3.2はUDP受信ソケットを`INADDR_ANY`へbindするため、PoCはloopbackのみのnetwork namespaceを要求する。Agentの`--network none`だけでなく、Battle側Engineの内部通信も外部へ公開しない配置が必要。

## 5. Battle公開I/Oと成果物

- Agentごとに専用UDS。`INIT`/`RESET`/`OBSERVATION`/`ACTION`/`MATCH_END`/`ERROR`等のバージョン付きバイナリメッセージ。
- ServerがAction型・範囲・順序・応答期限を検証し、不正操作にNo-op等の規則を適用。
- Agentは公開されたObservation/Actionだけで対戦し、他AgentやViZDoom内部のメモリにアクセスしない。
- MatchResultは結果（勝敗/frag/death等）、終了理由、seed、設定/バージョン、統計・異常を機械可読に出力。
- 評価結果はTrainingが取り込む。Training側に属する報酬整形・損失・チェックポイント選択・W&BはBattleの責務ではない。

固定36-byteヘッダ・protocol v1のバイナリ転送とAgent Runner/RandomAgentは[UDS仕様](uds-protocol.md)、両AgentのActionを揃えて2つのViZDoom Workerを1 ticずつ並行進行させる進行制御は[Match Controller](match-controller.md)、ホストからServer 1個とAgent 2個を兄弟コンテナとして起動・隔離・回収する実行基盤は[単一試合Docker Runtime](docker-sandbox.md)、CPU/RAM予算・FIFO待ち行列・所有ラベルによる再起動回収は[並列Orchestrator](orchestrator.md)を参照。

[MatchRuntime](match-runtime.md) は信頼済みホストから AI同士、人間とAI、人間同士の1試合を管理し、既存 Orchestrator の1件実行で起動・停止・回収する。参加者ごとの内部制御ソケットで事前準備し、READY・INIT・RESET に基づいて開始する。

[独立 Human Agent](human-container.md) は、専用Docker内でWeb UI・参加認証・操作と映像・PREPARE/READYを処理する。`human/ui/`でビルドした画面を各Humanイメージに同梱する。ブラウザを唯一の正式なHuman Clientとし、旧 Gateway 経路は非推奨とする。 [切替手順](../web/README.md#運用と移行)

## 6. Human Ingressと接続境界

[Human Ingress](human-ingress.md)は共有NGINX TLS入口と試合専用NGINX中継を提供する。
中継は`network none`で対象HumanのWeb UDS inodeだけを参照し、Join/Game I/O/PREPAREとは分離する。
ホスト専用APIが登録・失効・再起動回収を所有し、認証・操作はHumanに保持する。
MatchRuntime は信頼済みの Ingress owner に Web UDS を試合単位で登録し、終了時にルートを失効させてから Human の資源を回収する。現行実装の検証・接続対象はローカルホストのループバック HTTPS/WSS に限定している。 [運用・信頼境界](human-operations.md)

## 7. スコープ外

- 公開提出物の受付・ビルド・ランキング運用は対象外。
- 外部ネットワークへの公開運用は現行の検証範囲外であり、公開前に別途の環境分離・検証・承認を必要とする。
