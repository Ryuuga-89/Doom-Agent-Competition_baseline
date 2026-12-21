# PR #39 マウス修正 — K12確認済み、macOS再試験待ち

> 歴史的資料。以下の起動・再現コマンドは旧実装の検証時点のものです。現在の操作手順はWeb版を参照してください。 [Web Human Quickstart](../../../../web/README.md#quickstart)

判定は**PARTIAL（修正後のmacOS連続旋回を未確認）**。
ユーザーのmacOS標準「画面共有」＋トラックパッド試験ではGUI・キーボード・試合実行は動作したが、
左右どちらでも右旋回し、画面端で回転入力が止まった。この報告を受けた同じPR #39への追加修正。
この記録時点では修正後のmacOS実機確認は未完了（MACOS_VERIFIEDではない）。

## 原因と切り分け

既存Human Clientは`pygame.MOUSEMOTION.rel[0] * 0.15`を旋回量にする。
`event.set_grab(True)`と`mouse.set_visible(False)`でSDL相対モードは既に有効だった。
ロック済み環境はpygame-ce 2.5.8／SDL 2.32.10／TigerVNC 1.15.0。依存は更新していない。

[SDL #14926](https://github.com/libsdl-org/SDL/issues/14926)に、Xvnc等でraw入力が絶対座標として届く報告がある。
[TigerVNCの入力実装](https://github.com/TigerVNC/tigervnc/blob/v1.15.0/unix/xserver/hw/vnc/vncInput.c)も
VNCポインター位置からX11の絶対座標イベントを投入する。
K12の一時認証付きTigerVNCに標準RFB PointerEventを送り、**rawでは左入力でも正のrelになる症状を再現**した。
同じ画面・同じ処理でもXTestの相対入力は左右とも正しく、前回のXTestだけの操作試験ではこの経路を検出できなかった。

一方、ユーザー端末から届いた実パケット・SDLイベントは未採取。
K12で一致する問題を再現したことと、macOSの不具合の直接原因を実測したことを区別する。
macOS画面共有が送信する実イベントの性質は、下記の短時間診断で確認する必要がある。

## 最小修正

- 遠隔ランチャ`python -m vizdoom_battle.play`の既定を
  `SDL_MOUSE_RELATIVE_MODE_WARP=1`へ変更。SDL初期化前に設定し、Orchestrator／Human子プロセスへ継承する。
  [SDL公式設定](https://wiki.libsdl.org/SDL2/SDL_HINT_MOUSE_RELATIVE_MODE_WARP)が提供する方式で、比較時は`--mouse-mode raw`を使える。
- Actionへの変換式・符号・感度0.15・毎tic上限±15度は変更しない。符号反転による修正はしていない。
- `pygame.mouse.set_relative_mode()`も調査したが、既存のgrab＋非表示ですでに相対モードがtrueと実測された。
  そのため相対モードを重ねて設定する変更は行わない。
- `--mouse-diagnostics PATH`を指定した対戦だけ、最初の30秒・最大4,096行のJSONLを記録。
  既存ファイルの上書きを拒否し、通常の対戦ではマウスイベントログを出さない。
- `python -m vizdoom_battle.mouse_diagnostics`で、Docker／ゲームを起動しない短時間のGUI診断も可能。
  ゲームと同じ`process_events`・grab／非表示設定を使用する。

診断行には、各イベントの`pos`／`rel`、poll時の`get_pos()`／`get_rel()`、仮想デスクトップ座標と端判定、
マウス／キーボードフォーカス、grab、相対モード、表示状態を保存する。キーボードの文字列は記録しない。
イベントごとのpos／relと、同じpoll時点のget_pos／get_relは必ずしも一致しない。
`get_rel()`は前回の診断読取以降の累積値で、ゲームのActionには使用しない。
フォーカス状態はイベント処理直前のスナップショットで、同じ行のfocus_eventsと次の行を合わせて読む。

## 修正前後のイベント比較

以下はmacOS実機ではなく、K12の認証付きRFB絶対座標入力の値。
座標は800×600の仮想画面上、ウィンドウは640×480。raw／warpとも同じ入力列を使用した。

| 入力区間 | raw（旧既定） | warp（新既定） |
|---|---|---|
| 右入力 | rel.xは正、430〜500 | rel.xは正、30〜100 |
| 左入力 | **rel.xも正、300〜370** | **rel.xは負、−100〜−30** |
| 中心から右へ4 pixelを繰り返す | 座標と相対量が不整合 | rel.x=4 |
| 中心から右へ20 pixelを繰り返す | 座標と相対量が不整合 | rel.x=20 |
| 中心を基準に左右へ12 pixelの反復 | 相対量として不適切 | rel.x=+12／−12 |
| 右端座標の反復送信 | 正の絶対座標がrelに現れる | 反復イベントを受信して旋回入力が継続 |
| 端でポインター入力を送らない1秒間 | motionなし | motionなし |
| XTest相対入力±20 pixel | +20／−20 | +20／−20 |

warpは、サーバー側でポインターを中心へ戻す方式。
**入力を送らなくなったViewerから連続旋回量を復元する機能ではない。**
K12試験で端座標の反復送信と、送信停止を区別し、停止中に回転入力を作らないことも確認する。
macOS Viewerが端でイベントを送らなくなる場合、またはサーバーの中心復帰と端末のカーソルが同期しない場合は、
この修正だけでは画面端問題が残る可能性がある。

## K12検証と限界

| 検証 | 結果 |
|---|---|
| `uv lock --check` | PASS |
| `uv run --locked pytest -q` | **336 passed / 18 skipped** |
| `scripts/export_contracts.py --check` | PASS、公開Schema変更なし |
| raw／warp診断＋実対戦・正常異常・ランチャ（TigerVNC） | 全11条件PASS（rawは不具合再現が期待結果） |
| 既存Human統合試験（Xvfb、warp指定） | 全6条件PASS |
| 環境変数の事前設定なしの既定ランチャ | PASS、warp=1と相対モードtrue、診断ファイル作成、Esc回収 |
| 修正後macOS／Windows | 未実施 |

18 skipは専用Engine環境向けテストであり、成功として数えていない。実Engine／Dockerは別の上記統合試験で実行した。
標準8,400 ticは34.99998 tic/sで完走。VNCから送った左右入力区間に、正しい符号のActionを各17回受信した。
WASD・射撃・武器1〜7、ポインター捕捉、フォーカス復帰、Esc／ウィンドウ終了、Humanクラッシュ／停止、
AIクラッシュ、Server強制終了、Viewer切断・再接続、Docker／UDS／VNC回収を確認した。
連続XTest区間は左右各87回の旋回Action、フォーカス喪失中17 Actionはすべて無操作だった。
最終監査は記録上の所有コンテナ名29個の残存0、ランチャ2試行の子プロセス生存0・UDS等のresources残存0。
小さい所有権journalは回収用に保持する。既存のユーザーVNCパスワードは変更せず、試験は別の一時認証を破棄した。

単体試験・正式Schema確認・Xvfb／TigerVNC／Dockerの証拠はこのディレクトリに保存済み。
`verification.json`、RFB／XTest比較（`vnc/mouse_warp-comparison.json`）、
raw不具合再現（`vnc/mouse_raw-comparison.json`）、ゲーム側Action検査（`vnc/action-checks.json`）、
正式結果（`vnc/normal-result.json`）、単体試験（`battle-tests.txt`）、ソースhash（`source.json`）を参照。
macOS実機の成功とは区別し、Viewerが送信を止めた入力の復元は解決済みとしない。

フォーカス復帰後の最初の単発XTestでrel=(0,0)となる例があった。
そのため「最初の単発まで必ず届く」とは主張しない。復帰後の連続入力について、左右の符号・過大な移動がないことを検査する。
フォーカス喪失時のキー解除・5秒の復帰期限、Esc、勝敗規則、UDS、Engine同期、Docker隔離は維持する。
Training・GPU・有料資源・GitHub Actionsは使用しない。Server／Agentイメージの再buildは不要。

開発中の診断では最初に仮想デスクトップ寸法をウィンドウ寸法として記録していたため、
`get_desktop_sizes()`を使うよう訂正した。最終記録は800×600。初期データは`development/issue39-mouse-before`へ区別して保全。
また、フォーカス復帰直後の単発移動を必須とした初期gateは上記rel=(0,0)で失敗し、
継続入力の符号・量と復帰時の無操作を検査するようにした。失敗記録は`development/issue39-mouse-gates`に保持する。
新しい外部サービスは使用していない。

再実行例（リポジトリの`battle/`で、出力は新しいディレクトリを指定）：

```bash
uv lock --check
uv run --locked pytest -q
uv run --locked python scripts/export_contracts.py --check
SDL_MOUSE_RELATIVE_MODE_WARP=1 uv run --locked python scripts/validate_vnc.py \
  --assets artifacts/scenario --output artifacts/mouse-fix-rerun \
  --modes mouse_raw mouse_warp normal escape window_close disconnect freeze focus_timeout ai_crash server_crash launcher
SDL_MOUSE_RELATIVE_MODE_WARP=1 xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' \
  uv run --locked python scripts/validate_human.py \
  --assets artifacts/scenario --output artifacts/mouse-fix-xvfb-rerun \
  --server-image vizdoom-battle:human-vnc --ai-image vizdoom-random-agent:human-vnc \
  --random-image vizdoom-random-agent:human-vnc
```

## macOSでの短時間診断（約20秒）

既存のVNCパスワードは変更しない。いつものVNCセッションとSSHトンネルを起動し、画面共有を接続する。
[通常の接続手順](../../../human-vnc.md)と同じDISPLAY／XAUTHORITYを使用する。

SSH端末で `CHECKOUT` に作業するリポジトリの絶対パスを設定し、新既定のwarpを診断する。

```bash
cd "$CHECKOUT/battle"
export DISPLAY=:91
export XAUTHORITY="$PWD/artifacts/human-vnc/Xauthority-91"
trace_path="artifacts/mac-mouse-warp-$(date +%Y%m%d-%H%M%S).jsonl"
uv run --locked python -m vizdoom_battle.mouse_diagnostics \
  --mouse-mode warp --seconds 20 --output "$trace_path"
```

macOSの画面共有で診断ウィンドウをクリックし、次の順に操作する。

- [ ] 右へゆっくり移動（約3秒）。
- [ ] 左へゆっくり移動（約3秒）。
- [ ] 右端へ動かし、さらに同じ方向へ連続操作（約4秒）。左端も同様に試す。
- [ ] いったん止め、5秒未満で別ウィンドウへフォーカスを移して戻り、左右へ動かす。
- [ ] 20秒経過またはEscで終了する。停止後、`echo "$trace_path"`で記録先を確認する。

可能なら次にrawも同じ順序で比較する（これは旧挙動の再現用）。

```bash
trace_path="artifacts/mac-mouse-raw-$(date +%Y%m%d-%H%M%S).jsonl"
uv run --locked python -m vizdoom_battle.mouse_diagnostics \
  --mouse-mode raw --seconds 20 --output "$trace_path"
```

各操作の概略時刻と2つの記録ファイル名をPRへ報告すれば、K12側でイベントを比較できる。
Mac上にゲーム・Python環境は不要。パスワードやSSH認証情報は添付しない。

## 修正後の実対戦

```bash
uv run --locked python -m vizdoom_battle.play \
  --ai-image vizdoom-random-agent:human-vnc --display :91 \
  --mouse-mode warp \
  --mouse-diagnostics "artifacts/mac-play-mouse-$(date +%Y%m%d-%H%M%S).jsonl" \
  --output "artifacts/mac-play-$(date +%Y%m%d-%H%M%S).json"
```

- [ ] 右入力→右回転、左入力→左回転を個別に判定。
- [ ] 小さな動きと大きな動きで旋回量が変わるか確認。
- [ ] 左右それぞれ複数周連続旋回できるか、画面端で止まるかを判定。
- [ ] フォーカス復帰時に勝手に回り続けないか確認。
- [ ] WASD・射撃・武器変更・Escを再確認し、MatchResultのcleanupを確認。

方向が改善しても画面端で止まる場合は、その点を未解決として報告する。
この場合の比較候補はmacOS用TigerVNC Viewerだが、追加アプリが必要であり、解決を保証しない。
[TigerVNC #619](https://github.com/TigerVNC/tigervnc/issues/619)でもFPS向けのマウス捕捉／中心同期が議論されている。
Viewerのキーボードgrabやフルスクリーンだけで相対マウス対応と判断しない。
比較する場合も同じSSHトンネルの`127.0.0.1::5901`へ接続し、VNC Serverや通信方式は変えない。
今回Viewerの追加インストールや、独自Gateway／入力プロトコルの実装は行っていない。
