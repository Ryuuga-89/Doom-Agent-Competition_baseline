# Human HTTPS/WSS Ingress

NGINXによる通信転送と、信頼されたホスト内Python APIによるルート所有・失効。
Humanが認証・操作・映像処理を担当する。[MatchRuntime](../docs/match-runtime.md) から同じ owner を共有できる。
接続先はloopback HTTPS Originで、Humanのslot 0と1を扱う。

オペレーターは [ホスト CLI とブラウザのQuickstart](../web/README.md#quickstart) を参照。起動、停止、再起動後の回収は [運用・信頼境界](../docs/human-operations.md) に記載する。

```bash
uv sync --project ingress --locked
uv run --project ingress --locked pytest -q ingress/tests
docker pull nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3
```

独立した`ingress/.venv` / `pyproject.toml` / `uv.lock`を使用し、実行依存はPython標準ライブラリのみ。
Docker CLIとLinuxを必要とする。ホストは非root UIDで実行する。

```python
from pathlib import Path
from vizdoom_ingress import Ingress

# stateは再起動後も保持する専用0700ディレクトリ。空から作成する。
with Ingress(Path('/path/to/persistent/run/ingress'), 'https://127.0.0.1:18443',
             Path('/path/to/test-cert.pem'), Path('/path/to/test-key.pem')) as ingress:
    route = ingress.register('match-unique-id', 1, Path('/private/match/web/web.sock'),
                             'owned-human-container', lifetime=600)
    print(route.url)  # 公開可能な接続先だけ。資格情報を含まない。
    # 呼出元がHumanを起動・監督する。参加資格は別の信頼済みJoin経路で渡す。
    # ...
    ingress.unregister(route)  # Humanやそのディレクトリを削除する前に呼ぶ。
```

`register`は既存Humanの設定・Web mount・稼働状態・network noneを照合する。
同一試合の2ルートは、同じMatchRuntimeからグループとして登録する。消費済みslotと終了済み試合IDの再登録は拒否する。`unregister`は同じハンドルで何度呼んでもよい。
`routes()`は現在のハンドル、`failed`は監督失敗を示す。例外/failedを呼出元で正常試合として扱わない。
`Ingress`オブジェクトは一度だけ使用し、再起動は同じstateを使う新しいオブジェクトで行う。
APIに参加トークンやCookieを渡す必要はない。公開ルート登録HTTP API、公開管理ポートは存在しない。
上の`state`は稼働中の所有・回収に使う永続領域の実パスで、シンボリックリンクは使えない。保存する検証結果には下記の`--output`を使う。

実Docker + HTTPS/WSS + Headless Chromiumの再現はリポジトリ直下で行う。各実行に新しい`RUN_DIR`を用意する。 [Worktreeの入出力](../docs/agent-workflow.md#worktreeの入出力)

```bash
export PLAYWRIGHT_MODULE=/path/to/playwright/index.mjs
export CHROMIUM_EXECUTABLE=/path/to/chrome
uv run --project human --locked python ingress/scripts/validate_local.py \
  --image vizdoom-human-agent:issue63 --output "$RUN_DIR/local.json"
```

統合ハーネスだけはHumanのlocked環境と既存Public I/O fixtureを使用する。
Humanイメージの作成方法は[Human README](../human/README.md)。証明書はハーネスが一時生成する。
ブラウザは自己署名証明書の警告を無視するが、Python HTTP/WSSクライアントはSAN付きテスト証明書を信頼ストアに登録して検証する。
資格情報はJoin UDSと子ブラウザの標準入力だけに渡し、出力には残さない。

構成・制約と MatchRuntime からの利用は [Ingress 仕様](../docs/human-ingress.md) を参照。
実測結果：[検証記録](../docs/validation/issue64/README.md)。

READY待機中のWSS維持を検証する回帰試験（4ケース、各26秒。実Docker/NGINX/Chromium）：

```bash
uv run --project human --locked python ingress/scripts/validate_waiting.py \
  --output "$RUN_DIR/waiting.json"
```

START遅延後のcanvas/操作に加え、待機中の取消・Human SIGKILL・owner停止と別試合のREADY維持を照合する。
Control/Framesは同じ2本・同じ世代の維持を検査し、自動再接続で切断が隠れることを防ぐ。
両段のWS readは1020秒、通常HTTPは15秒。上限計算・期限設定の注意は[READY待機中のWSS設定](../docs/human-ingress.md#ready待機中のwss設定)。
