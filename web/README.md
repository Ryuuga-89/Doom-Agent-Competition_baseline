# ViZDoom Web Human

ブラウザから Human vs AI、Human vs Human に参加します。信頼済みホストの CLI が MatchRuntime を起動し、各ブラウザは試合・slot専用の HTTPS URL と一回限りの招待を使います。結果はホスト側で MatchResult JSON として取得します。

## Quickstart

Linuxのホスト上で、ソースをチェックアウトまたは展開したディレクトリの直下から実行します。Python 3.12、uv、Docker、OpenSSL が必要です。標準シナリオを含むディレクトリを `ASSET_DIR`、永続出力用の新しい run を `RUN_DIR` に絶対パスで設定します。 [Worktreeの入出力](../docs/agent-workflow.md#worktreeの入出力)

```bash
uv sync --project battle --locked
docker build -f battle/docker/Dockerfile --target runtime -t vizdoom-battle:local battle
docker build -f battle/docker/Dockerfile --target random-agent -t vizdoom-random-agent:local battle
docker build -f human/Dockerfile -t vizdoom-human-agent:local .
docker pull nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3
```

Human slot 1 対 RandomAgent の MatchConfig を作ります。実行ごとに試合 ID と状態ディレクトリを新しくします。試合・Ingress の所有台帳と試験用証明書は永続領域の `RUN_DIR/state` に保存します。Human 戦は長い worktree パスでも起動でき、ホスト再起動後も同じ実パスで回収します。

```bash
python3 - "$RUN_DIR/match.json" <<'PY'
import json
from pathlib import Path
import sys
from uuid import uuid4

match = json.loads(Path("docs/examples/match-duel-human-vs-ai.json").read_text())
match["match_id"] = "human-" + uuid4().hex[:12]
match["participants"][0]["image"] = "vizdoom-random-agent:local"
match["sandbox_policy"]["id"] = "default-cpu"
Path(sys.argv[1]).write_text(json.dumps(match) + "\n")
PY

state_root="$RUN_DIR/state"
mkdir -m 700 "$state_root"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
  -addext subjectAltName=IP:127.0.0.1 \
  -keyout "$state_root/key.pem" -out "$state_root/cert.pem"

PYTHONPATH="$PWD/ingress/src" uv run --project battle --locked python ingress/scripts/run_human_match.py run \
  --config "$RUN_DIR/match.json" --assets "$ASSET_DIR" \
  --server-image vizdoom-battle:local --human-image vizdoom-human-agent:local \
  --state-dir "$state_root/match" --ingress-state "$state_root/ingress" \
  --origin https://127.0.0.1:18443 --cert "$state_root/cert.pem" --key "$state_root/key.pem" \
  --prepare-seconds 600 --join-fd 3 3>/dev/tty > "$RUN_DIR/result.json"
```

1. オペレーター端末の参加情報から、各参加者に自分の `url` と `invite` を個別に渡します。参加情報用のFDは端末またはパイプを使い、出力をログやファイルに保存しないでください。
2. テスト用証明書を信頼する同一ホストのブラウザでURLを開き、招待欄に資格を入力して、ゲーム画面をクリックします。全員が準備できると開始します。標準試合は35 tic/sで約4分です。
3. W/Sで前後移動、A/Dで左右移動、マウス左右で旋回、左クリックかSpaceで射撃、Shiftで走行、EでUse、数字キー1〜7で武器を選択します。Escでマウスの捕捉を解除できます。
4. 停止する場合はホスト CLI に Ctrl+C を送ります。終了・回収後に `result.json` の `reason`、`game_tics`、`stats`、`cleanup` を確認します。再戦は新しい試合IDと試合状態で起動します。

Humanをslot 0に置く場合、または人間同士の場合は、対応するMatchConfigの例を使います。人間同士では招待が2件出ます。 [標準Game Profile](../docs/game-profiles.md#ai同士とhumanとの対戦で共通のai契約)

### 強制終了後の回収

元の run を `RUN_DIR` に指定し、試合作成に使ったユーザーで実行します。HTTPS のポートや証明書は不要です。

```bash
PYTHONPATH="$PWD/ingress/src" uv run --project battle --locked python ingress/scripts/run_human_match.py recover \
  --state-dir "$RUN_DIR/state/match" --ingress-state "$RUN_DIR/state/ingress"
```

終了コード 0、JSON の `status: "ok"`、各 `jobs` の `containers_remaining` と `filesystem_remaining` が空であることを確認します。同じ台帳で再実行できます。 [回収結果の確認](../docs/human-operations.md#強制終了後の回収)

### 全画面表示

参加後に **全画面表示** を押すと、640×480の映像が4:3のまま画面内に収まります。全画面でも、ゲーム画面をクリックしてマウスを捕捉できます。戻るには **全画面解除** またはブラウザの Esc を使います。先にマウス捕捉が解除された場合は、続けて Esc を押すか **全画面解除** を押してください。解除直後にマウスを捕捉できない場合は、画面をもう一度クリックしてください。ブラウザが全画面を許可しない場合は画面にエラーが表示され、通常表示で対戦を続けられます。 [Fullscreen API](https://developer.mozilla.org/en-US/docs/Web/API/Element/requestFullscreen) · [Pointer Lock の再取得](https://developer.mozilla.org/en-US/docs/Web/API/Element/requestPointerLock#security)

## 運用と移行

- 試合作成、停止、結果の取得はホスト CLI で行います。ブラウザの入口は招待済み参加者用です。ループバックの試験経路で、参加者側のSSH転送は不要です。
- ホスト強制終了後の回収、資格情報の扱い、検証条件と公開前の判断は [運用・信頼境界](../docs/human-operations.md) を参照してください。
- `web/backend` と `web/frontend` の Gateway は非推奨です。当時の構成と実機記録は [旧 Gateway の仕様](../docs/web-gateway.md) と [品質監査](../docs/validation/issue-51-web-human-audit.md) を参照してください。

## 自動検証

```bash
(cd human/ui && npm ci && npm test && npm run build)
uv run --project human --locked pytest -q human/tests
uv run --project ingress --locked pytest -q ingress/tests
```

PlaywrightとローカルChromiumのパスを `PLAYWRIGHT_MODULE` と `CHROMIUM_EXECUTABLE` に設定して、実Dockerとブラウザを使った試験を実行します。 [実 Docker・ブラウザ検証手順](../docs/validation/issue67/README.md)
