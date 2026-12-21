# Issue #33 第1段階 — K12_READY

> 歴史的資料。以下の起動・再現コマンドは旧実装の検証時点のものです。現在の操作手順はWeb版を参照してください。 [Web Human Quickstart](../../../web/README.md#quickstart)

**K12_READY（K12自動試験合格、実機操作は未検証）**。
最新main `295b6be`を基点に`issue/33-human-vnc`で実装。
Issue #35の起動準備期限修正を維持し、Game Profile／UDS v1／Engine同期／勝敗規則／
Human入力処理／Docker隔離／SF Adapter／Trainingは変更していない。
この記録時点ではmacOS実機での最終確認は未完了。

## 構成と変更

- `battle/scripts/human_vnc.sh`: 公式Ubuntuパッケージをユーザー権限で展開、対話式パスワード設定、前景VNC起動。
- `battle/src/vizdoom_battle/play.py`: 既存公開`evaluate`にMatchConfigを渡す薄いランチャ。引数はAgent image・seed・Profile・DISPLAY・保存先等。
- `results.py`: 既存Human計測を正式MatchResultの既存`resources`辞書に保存する。新しいSchema／設定形式／依存は追加しない。
- [利用手順とmacOS／Windows実機チェックリスト](../../human-vnc.md)。

K12はUbuntu 26.04.1 LTS、CPUのみ。Xvfb・X11／XTestライブラリ・xauth・SSH・Tailscale・Dockerは既存。
初期DISPLAYは未設定。作業開始時RAM available約23 GiB、ディスク空き約66 GiB、swapはほぼ使用済み。
TigerVNCは未導入だった。sudoが対話認証を要求したため、システム変更を避けて
公式Ubuntuパッケージを`battle/artifacts/human-vnc/root`に展開した（約4.1 MiB）。

| パッケージ | 版 | 用途 |
|---|---|---|
| tigervnc-standalone-server | 1.15.0+dfsg-2build1 | 仮想X11とVNC |
| tigervnc-tools | 同上 | 対話式パスワード設定 |
| tigervnc-common | 同上 | 共通ファイル |
| libjpeg-turbo8 | 2.1.5-4ubuntu4 | 未導入だった共有ライブラリ |
| libxcvt0 | 0.1.3-1build1 | 未導入だった共有ライブラリ |

デスクトップ環境・ウィンドウマネージャー・Python依存の追加なし。
Xtigervnc直接起動、800×600／24bit、VncAuth限定、IPv4 `127.0.0.1`限定、X11 TCP無効、X認証あり、systemd常駐なし。
`-noxstartup`は使用せず、xstartup自体を実行しない。試験ごとに空きDISPLAYを選択した。
初回はIPv6の`::1`も待ち受けたためIPv4限定を明示した。外部アドレスへの待受はなかった。

認証なし方式が提示されないこと、誤パスワードが拒否されること、正しい認証でRFB接続できることを実通信で確認した。
自動試験のランダムな一時パスワードは破棄済み。**ユーザー用パスワードの対話設定はユーザーが行う必要があり、設定済みとは報告しない。**
試験終了後VNC待受は残していない。実機用Server／RandomAgentイメージは`:human-vnc`タグでbuild済み。

## 自動検証

| 試験 | 結果 |
|---|---|
| `uv lock --check` | PASS |
| `uv run --locked pytest -q` | **333 passed / 18 skipped** |
| `uv run --locked python scripts/export_contracts.py --check` | PASS、公開Schema変更なし |
| 既存`validate_human.py`（専用Xvfb／XTest／実Docker） | 全6条件PASS |
| TigerVNC／XTest／実Docker | 全9条件確認。初回7条件＋期待値訂正後2条件の追試を合成検証 |
| 実ランチャ、XSetInputFocusによる補助なし | PASS、pygameウィンドウへ初期フォーカスが入る |
| 提供用VNCスクリプト | loopback限定・二重起動拒否・Ctrl-C回収PASS |
| macOS／Windowsの手動操作 | **NOT RUN** |

18 skipは専用環境でのEngine統合試験。skipを成功とみなしていない。
実Engine／Docker／GUIの検証は別途上記の統合試験で実施した。
通常のローカルテストと統合試験にGitHub Actionsは使用していない。

### 操作・描画

- pygame X11、640×480、8,400画像のflipを確認。
- 認証付きRFBクライアントで800×600の画面を取得し、非単色の画像payloadを確認（画像そのものはGit保存しない）。
- WASD各方向、Space／マウス左ボタン攻撃、武器1〜7をXTestで投入し、Serverの公開Action記録で受信を確認。
  武器を所持しているか、実機の体感操作性を示す試験ではない。
- SDLのポインター捕捉を別X接続から確認。左右各3,600 pixel（画面幅超）の連続投入区間で
  右88／左87回の旋回Actionを確認。全試合の正／負旋回は各1,187回。
- フォーカス喪失中の18 Actionはすべて無操作。復帰後に新しい操作と連続左右旋回を受信。
- 同じTigerVNCセッション内で、完走後に次の試合を起動できた。

以上は**K12のX11自動入力**であり、VNC Viewerからの相対マウス入力の保証ではない。
実機での連続旋回、画面端、フォーカス復帰、表示倍率との相性はユーザー確認が必要。

### 正常・異常終了

| 条件 | 結果／Runtime秒 |
|---|---|
| 正常完走 | time_limit、8,400 tic、242.895秒（起動・回収込み） |
| Esc | agent_error、4.461秒 |
| WM_DELETE_WINDOW（ウィンドウ終了要求） | agent_error、4.285秒 |
| Human SIGKILL | agent_error、4.441秒 |
| Human SIGSTOP（プロセス全体停止） | agent_timeout、18.572秒（回収込み） |
| フォーカス5秒超喪失 | agent_error、9.418秒 |
| AI SIGKILL | agent_error、4.323秒 |
| Server SIGKILL | runtime_error／failure_class=server_crash、4.238秒 |
| 公開ランチャ→evaluate→Orchestrator→Human→Esc | 正式aborted結果を保存し回収、PASS |

Server強制終了は結果ファイル作成前で、正式結果は`game_tics=0`、stats空となる。
**実際に0 ticだったという計測ではなく、Serverから最終値を回収できないための既存の既定値**。
強制終了したServerはEngine cleanup報告を出せない。所有コンテナの削除・private IPCの名前空間回収を確認する。
その他の条件ではEngine／Worker／所有IPC残存0も確認した。

Viewer試験はRFBを認証後、画面取得→切断→7秒待機→再接続→再取得→切断した。
ゲームは継続して最終的に8,400 ticを完走した。**Viewer切断を試合終了として扱わない。**
macOS／Windows Viewer自身がフォーカス等へ与える影響は未確認。

最終監査は記録上の所有コンテナ名37個の残存0、ランチャ2試行のWorker／Human生存0・
resourcesディレクトリ（UDSを含む）残存0、試験VNC待受0。
別作業のコンテナは触れていない。小さい所有権journalは障害回収用に`/tmp/vzh-*`へ意図して保持する。
有料資源の起動なし。

## 性能（K12内のみ）

標準Profile、RandomAgent、通常試合1回の値。CPU百分率は1コア=100%。Dockerは48回のサンプル中の最大。
VNC接続は2回のraw画像取得だけで、それ以外はViewer切断状態。
**実際のViewerが継続的に映像を受信する場合のエンコード負荷を代表しない。**

| 指標 | 実測 |
|---|---:|
| ゲーム進行 | 34.99998 tic/s |
| 起動→GUIウィンドウ検出 | 1.268秒 |
| 起動→最初にRFBでゲーム画像を取得した時点 | 4.337秒（真の最初の表示時刻ではない） |
| Human入力取得→Action、平均／p95 | 14.62／27.39 ms |
| Human入力取得→後続画像flip、平均／p95 | 49.94／61.15 ms |
| 観測decode→flip、平均／p95 | 6.91／10.58 ms |
| flip呼出し自体、平均／p95 | 0.86／1.10 ms |
| TigerVNC CPU区間平均／RAM観測最大 | 0.978%／66.05 MiB |
| Server CPU／RAM観測最大 | 54.81%／135.3 MiB |
| RandomAgent CPU／RAM観測最大 | 19.27%／25.48 MiB |

p95は95%の標本が収まる値。計測区間は[既存Humanの定義](../../human-client.md)に従う。
未測定：物理入力→端末画面表示の遅延、遠隔経路の往復遅延、継続Viewer接続の負荷、macOS／Windows操作性。

## 開発中の失敗と保全

1. 初回の待受検査は`::1`も含まれて失敗。外部公開ではなくIPv6 loopbackだった。IPv4限定へ修正して再確認。
2. 予備試験と固定match_idの記録先が衝突し、既存の上書き拒否が作動した。
   試験器だけを一意なIDへ修正。衝突時の記録はSHA-256一致を確認して回収し、当該一時領域だけを削除した。
   既存Runtimeの安全な拒否動作を変更・緩和していない。
3. Server SIGKILLの期待値を試験器が`container_error`としていた。
   実装を確認し既存仕様の`runtime_error / server_crash`へ訂正して、その条件と実ランチャを再実行した。
   初回suiteのstatusはfailedのまま保全し、PASSへ書き換えていない。
   合成検証（`verification.json`）は成功した7条件と追試2条件を照合する。

## 証拠

- `verification.json`: 最終合成検証と実機未検証フラグ。
- initial-suite（`initial-suite/status.json`）／followup（`followup/status.json`）: 初回7条件の成功・期待値誤りと、訂正後2条件。
- Action検査（`initial-suite/action-checks.json`）／操作・使用量サンプル（`initial-suite/normal-evidence.json`）。
- 正式正常結果（`initial-suite/normal-result.json`）: Human計測を`resources.human`に保持。
- `performance.json`、`audit.json`、環境・最終ソースhash（`environment-final.json`）。
- 既存Xvfb全6条件（`xvfb/status.json`）、無補助フォーカス（`focus-observed.json`）、VNCスクリプト回収（`session-checks.json`）。
- Battle単体試験（`battle-tests.txt`）、lock（`battle-lock.txt`）、契約（`contracts.txt`）。
- `development-recording-collision`／`issue33-smoke*`: 開発中の失敗を含む原記録。

ソースは実行時の作業ツリーのSHA-256で特定する。試験器の期待値訂正前後は各environmentに保存。
生のAction全記録とbuildログは`battle/artifacts/issue33-*`へ保持し、画像・WAD・モデル・認証情報はリポジトリに含めない。

## 再実行手順（検証時点）

各SSH端末で作業するリポジトリの絶対パスを `CHECKOUT` に設定する。

```bash
cd "$CHECKOUT/battle"
uv lock --check
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
bash scripts/human_vnc.sh setup
# --outputは存在しない新しいパスを使う
uv run --locked python scripts/validate_vnc.py \
  --assets artifacts/scenario --output artifacts/issue33-vnc-rerun
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' \
  uv run --locked python scripts/validate_human.py \
  --assets artifacts/scenario --output artifacts/issue33-xvfb-rerun \
  --server-image vizdoom-battle:human-vnc --ai-image vizdoom-random-agent:human-vnc \
  --random-image vizdoom-random-agent:human-vnc
uv run --locked python scripts/validation33/focus.py \
  --assets artifacts/scenario --output artifacts/issue33-focus-rerun --modes launcher
# ユーザー用passwdが未作成の場合だけ。一時テスト認証を作って破棄する。
uv run --locked python scripts/validation33/session.py
```

今回の結果収集コマンド（開発中の失敗と追試を保持する専用収集器）：

```bash
uv run --locked python scripts/validation33/collect.py \
  --campaign artifacts/issue33-vnc-run2 --followup artifacts/issue33-vnc-followup \
  --output ../docs/validation/issue33
```

手動で実機確認を行う場合の当時の手順は次のとおり。

```bash
cd "$CHECKOUT/battle"
bash scripts/human_vnc.sh passwd
bash scripts/human_vnc.sh start 91
```

macOSでは `K12_SSH` に操作用ホストのSSH接続先を設定し、[チェックリスト](../../human-vnc.md)に沿って対戦を起動する。

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5901:127.0.0.1:5991 "$K12_SSH"
# 別のmacOS端末
open 'vnc://127.0.0.1:5901'
```

この検証時点ではmacOS実機確認（MACOS_VERIFIED）は未完了。
