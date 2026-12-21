# Independent Human Agent

試合・slot専用のDocker内で、UI配信、参加認証、WebSocket、映像、入力、AgentRunnerを実行する。
[MatchRuntime](../docs/match-runtime.md) と共有 Ingress で起動し、ブラウザから参加できる。
HumanだけにWeb依存を置く独立uvプロジェクト。標準の人間対AI・人間同士のProfileで、それぞれ指定されたslotを担当する。 [ホスト起動手順](../web/README.md#quickstart)

## ビルド・単体テスト

リポジトリ直下で実行する。

```bash
uv sync --project human --locked
(cd human/ui && npm ci && npm test && npm run build)
uv run --project human --locked pytest -q human/tests
docker build -f human/Dockerfile -t vizdoom-human-agent:issue63 .
```

`human/.venv`と`human/uv.lock`を使用。`vizdoom-battle`をローカルパッケージとして取り込み、既存のPublic I/O実装・入力変換を再利用する。
`human/ui/`のロックファイルでブラウザ画面をビルドし、JavaScript/CSSをHumanイメージに同梱する。
Docker contextは`Dockerfile.dockerignore`の許可リストに限定する。

## 実Docker・ブラウザ検証

PlaywrightとChromiumは[現行の検証手順](../docs/validation/issue67/README.md)で用意し、実際のパスを環境変数で指定する。
検証用に新しい`RUN_DIR`を用意する。 [Worktreeの入出力](../docs/agent-workflow.md#worktreeの入出力)

```bash
export PLAYWRIGHT_MODULE=/path/to/playwright/index.mjs
export CHROMIUM_EXECUTABLE=/path/to/chrome
uv run --project human --locked python human/scripts/validate_local.py \
  --image vizdoom-human-agent:issue63 --output "$RUN_DIR/local.json"
```

ハーネスは今回所有するHumanコンテナだけを起動し、ローカルの公開UDS v1 fixture（既存`ServerSession`）と接続する。
単体試験では自己署名証明書を使う `127.0.0.1` 限定の一時 TLS 中継と、fixture の PublicObservation を用いる。実 Engine との試験手順は [実 Engine 検証記録](../docs/validation/issue65/README.md) を参照。
`--cases browser security prepare_timeout prepare_disconnect invite_expired session_expired readiness_lost idle_timeout terminate`で対象を絞れる。
資格情報は親子プロセスの標準入力とprivate UDSで渡し、出力JSON・コマンド引数には残さない。

コンテナには`SandboxPolicy.flags(21002, 22002)`とRAM 512MiB・64 PIDを適用し、Docker inspectで照合する。
4本の専用mount（WebとJoinの書込可能ディレクトリ、Game I/OとPREPAREの読取専用ディレクトリ）以外は渡さない。
書込先のホスト親ディレクトリは0700、子ディレクトリはこのコンテナと所有ホストだけが到達可能な領域に置く。
ブラウザ中継にJoin用ディレクトリを公開してはいけない。

## 起動契約

通常の起動コマンドは次のとおり。ホストが専用ディレクトリ、PREPAREサーバー、Game I/Oソケット、隔離オプションを設定する。
Dockerを使った具体的な生成・検証・停止・回収は`validate_local.py`を参照。

```text
VIZDOOM_PREPARE_SOCKET=/prepare/control.sock
python -m vizdoom_human \
  --socket /game/agent.sock --web-socket /web/web.sock --join-socket /join/join.sock \
  --match-id <match> --slot 1 --origin https://<exact-browser-origin> --trusted-uid <host-uid>
```

`--origin`は信頼済み設定の完全一致HTTPS Origin。リクエストヘッダーから生成しない。
`--prepare-seconds`（既定120、上限600）、`--invite-seconds`（既定120、上限600）、
`--session-seconds`（既定600、上限3600）を指定できる。実行時入力期限は変更不可。
準備制御がない起動を拒否する。既存公開Game I/OやMatchConfigにWeb設定を追加しない。
詳細は[通信・認証・準備制御](../docs/human-container.md)。
