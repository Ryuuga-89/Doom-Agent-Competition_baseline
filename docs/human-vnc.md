# K12 Human vs AI — TigerVNC + SSH（Issue #33、第1段階）

> 歴史的資料。以下の起動・再現コマンドは旧実装の検証時点のものです。現在の操作手順はWeb版を参照してください。 [Web Human Quickstart](../web/README.md#quickstart)

ゲーム・Human Client・Engine・AIはすべてK12で実行する。端末にはSSHとVNC Viewerだけが必要。
既存のpygame GUI／公開UDS v1／Docker隔離を使用し、Game Profile・勝敗規則・Agent Profileは変更しない。
K12の自動検証結果は[検証記録](validation/issue33/README.md)を参照。
macOS標準「画面共有」＋トラックパッドの実機試験で、GUI・キーボード・試合実行は動作し、
左右入力が右旋回になる不具合と画面端での停止が報告された。
ランチャのSDLマウス方式をwarpへ修正したが、**修正後のmacOS実機操作・Windows操作は未検証**。
[修正根拠・イベント比較・短時間の再診断](validation/issue33/mouse-fix/README.md)を参照。

## K12の初回準備

各SSH端末で、作業するリポジトリの絶対パスを `CHECKOUT` に設定する。

Ubuntu 26.04 amd64で確認。sudo認証が必要だったため、Ubuntu公式パッケージをユーザー権限で
`battle/artifacts/human-vnc/root`へ展開する。aptの管理状態やsystemdサービスは変更しない。
GNOME/KDE・ウィンドウマネージャー・Python追加依存は不要。
既存の`xauth`・`mcookie`・X11ライブラリを使用する。再インストールはVNC停止後に行う。

```bash
cd "$CHECKOUT/battle"
uv sync --locked
bash scripts/human_vnc.sh setup
# 実際の端末で入力。パスワードをコマンド引数やファイル本文に書かない。
bash scripts/human_vnc.sh passwd
```

TigerVNCの質問には操作用パスワードを設定し、view-only passwordは`n`とする。
VncAuthで有効なのは先頭8文字。SSHログインのパスワードを流用しない。
難読化された認証ファイルも秘密情報であり、Git無視対象・所有者のみ読み書き可能な600に保つ。
エージェントの自動試験では毎回破棄するランダムなテスト認証を使うため、
**ユーザー用パスワード設定は未実施であり、上記の対話操作が必要**。

K12には次の準備済みイメージとssl2素材を用意する。この作業時点で同名イメージをbuild済み。
再buildする場合は以下を実行する。素材はGitへ追加しない。

```bash
uv run --locked python scripts/fetch_ssl2.py artifacts/scenario
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:human-vnc .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:human-vnc .
```

## K12チェックリスト

- [ ] 初回準備と対話式パスワード設定を完了する。
- [ ] SSH端末AでVNCを前景起動する（この端末を開いたままにする）。

  ```bash
  cd "$CHECKOUT/battle"
  bash scripts/human_vnc.sh start 91
  ```

  DISPLAY `:91`、800×600、24bit、TCP `127.0.0.1:5991`、VncAuth限定。
  `Xtigervnc`自体を直接起動するためxstartupやデスクトップの実行はない。
  `-noxstartup`はラッパー向けで、この構成では不要。
  X11にも専用cookieによる認証を設定し、X11 TCPは無効。
  既存のX socket／lock／認証ファイルがある番号は拒否し、削除しない。
  番号を変える場合は以下のDISPLAY・XAUTHORITY・転送先ポートもそろえて変える。

- [ ] SSH端末BでDISPLAY・X認証・待受アドレスを確認する。

  ```bash
  cd "$CHECKOUT/battle"
  export DISPLAY=:91
  export XAUTHORITY="$PWD/artifacts/human-vnc/Xauthority-91"
  ss -ltn 'sport = :5991'
  # Local Addressが127.0.0.1:5991であること。0.0.0.0や[::]は不可。
  ```

- [ ] 端末側で後述のSSHトンネルとViewerを接続する。
- [ ] SSH端末Bで対戦を開始する。

  ```bash
  uv run --locked python -m vizdoom_battle.play \
    --ai-image vizdoom-random-agent:human-vnc --display :91 \
    --output "artifacts/human-$(date +%Y%m%d-%H%M%S).json"
  ```

  任意に`--seed 123`、`--profile duel-human-vs-ai@1.0.0`、`--assets artifacts/scenario`、
  `--server-image vizdoom-battle:human-vnc`を指定できる。既存出力への上書きは拒否する。
  マウスは既定でSDLのwarp方式。比較時だけ`--mouse-mode raw`を指定できる。
  対戦中のマウス記録が必要な場合のみ`--mouse-diagnostics artifacts/mouse-new.jsonl`を付ける
  （最初の30秒、最大4,096件。通常は記録しない）。
  Human slot 1=640×480、AI slot 0=160×120、Realtime 35 tic/s（1秒35ゲームステップ）、
  K=1、MAP01、8,400 tic（理想240秒）の既存Profileをそのまま選択する。
  別Agentは同じ公開I/Oに対応した準備済みイメージに限る。学習済みで強いAIを保証しない。

- [ ] 完走後、表示されたMatchResultの保存先、frag/death、winner_slot、outcome、reason、
  completed、game_tics、pacing、resources.human、cleanupを確認する。
  `completed=false / outcome=aborted`は中断を示し、勝利として扱わない。
- [ ] 同じVNCセッションで新しい出力名を指定して再試合する。
- [ ] 中断はGUIでEsc、または**対戦を起動したSSH端末B**でCtrl-C。
  結果保存とcleanupを待つ。通常の中断でも終了コード1となる。
- [ ] 試合停止・回収後、端末AでCtrl-Cを押して自分のVNCだけを終了する。
  `ss -ltn 'sport = :5991'`で待受消滅を確認する。常駐サービスはない。

## macOSチェックリスト（ユーザーによる実機検証）

`K12_SSH` に操作用ホストのSSH接続先（例 `user@host.example`）を設定する。SSHのホスト鍵確認や認証は通常の手順を使う。

- [ ] macOS端末AでSSHトンネルを開始する。エラーが出た場合は先に解決する。

  ```bash
  ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5901:127.0.0.1:5991 "$K12_SSH"
  ```

  トンネルのローカル側もloopback限定。別ネットワークからはTailscale接続を先に確立する。
- [ ] macOS端末Bで標準「画面共有」を開き、K12で対話設定したVNCパスワードを入力する。

  ```bash
  open 'vnc://127.0.0.1:5901'
  ```

- [ ] 最初は黒い800×600画面で正常。デスクトップやメニューはない。
  K12側で対戦を起動して640×480のゲーム表示を確認する。
- [ ] 画面をクリックして入力対象にし、W/S前後・A/D左右・Shift走行・E操作を確認する。
- [ ] マウスを右・左へ連続移動し、両方向に複数周回転できるか確認する。
  Viewer画面端、マウスを持ち上げて戻した後、表示倍率変更時も試す。
  カーソルを捕捉するpygameの動作と、Viewerから届く入力は別である。
- [ ] 左クリック／Space射撃、1〜7武器変更を試す。所持していない武器は切り替わらない場合がある。
- [ ] 5秒未満のフォーカス喪失と復帰後に、押しっぱなしが残らず新しい入力で再開するか確認する。
  Viewerを非アクティブにする操作がK12のX11フォーカス喪失になるかも記録する。
- [ ] Escで試合を中断し、K12端末の結果・回収を確認する。
- [ ] 次の試合では8,400 ticを完走し、正式MatchResultを確認する。
- [ ] Viewerだけを閉じ、再接続する。続行・フォーカス・操作性を記録する。
  K12自動試験ではViewer切断後もゲームが継続した。切断を中断操作に使わない。
- [ ] 終了時にK12の試合→VNC→macOSトンネル端末のCtrl-Cの順に停止する。
- [ ] PRへmacOS／Viewerバージョン、成功項目、操作不具合、MatchResult名を報告する。
  パスワード・秘密鍵・SSH認証情報は貼らない。

標準画面共有からの入力、とくにFPSの連続相対マウス（移動距離を旋回量として扱う操作）は未検証。
問題が出たら方向、画面端、連続移動、フォーカス復帰のどれで起きるか記録する。
自動XTest合格だけでは実機品質は保証できない。現在はVNCの絶対座標入力も自動試験する。
SDLの方式を変更し、Actionへの符号・感度・上限は維持した。画面端でViewerが入力送信を止める場合は、
サーバー側のwarpだけで解決するとは限らない。修正後の実機で再確認する。

## Windowsチェックリスト（未実施）

- [ ] WindowsのOpenSSH Clientと[TigerVNC Viewer](https://tigervnc.org/)を用意する。
  K12以外にPython・ViZDoom・Dockerは不要。
- [ ] PowerShellでトンネルを開始する。

  ```powershell
  $env:K12_SSH = "user@host.example"
  ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5901:127.0.0.1:5991 $env:K12_SSH
  ```

- [ ] TigerVNC Viewerの接続先を`127.0.0.1::5901`にする（`::`はポート番号の指定）。
  K12のアドレスへ直接VNC接続しない。パスワードを対話入力する。
- [ ] K12チェックリストで対戦を起動し、macOS欄と同じ操作・完走・中断・再接続を確認する。
- [ ] Viewerのバージョンと結果をPRへ報告する。今回Windowsの実機試験は未実施。

## 異常時の安全な回収

Viewer切断はpygame終了と同義ではない。SSHトンネルを切っても試合は続き得る。
入力できない場合はK12の対戦起動端末でCtrl-Cを使う。
HumanのX11フォーカス喪失が5秒を超えると中断、プロセスが完全停止した場合は
ServerのAction応答期限10秒で中断する。試合全体のwall上限は既定360秒。
Issue #35の接続準備60秒と接続後の通信10秒の分離は維持している。

起動端末やランチャが異常終了した場合は、表示された`State / recovery: /tmp/vzh-...`を控え、
既存Orchestratorの回収CLIを**そのstateディレクトリだけ**に使う。
別プロセスが使用中ならStateLockで拒否される。次のコマンドはディレクトリ名を実値に置換する。

```bash
uv run --locked python -m vizdoom_battle.orchestrator --recover --state-dir /tmp/vzh-REPLACE
```

成功時は所有コンテナ／UDS／Humanプロセスを回収する。ownership記録を先に削除しない。
`docker rm $(docker ps -aq)`、`pkill`、全VNCセッション停止等の一括操作は使わない。
VNC起動シェル自体をSIGKILLすると自動回収を保証できないため、起動端末のCtrl-Cを使う。
残ったXauthorityファイルは別番号で起動するか、当該VNCのPID・コマンド・終了を確認後に限り
当該ファイルだけを削除する。X socketやlockを存在だけで削除しない。

## 計測の限界と参考資料

MatchResultの`resources.human.metrics`はK12での入力取得→Action／次画像flip等で、
macOS画面の物理表示までの遅延ではない。VNCサーバーCPU/RAMとDocker使用量は
検証器が別途保存する。通常のランチャでは追加サンプリングを行わない。
未測定：端末の物理入力遅延、SSH経路の往復遅延、端末の画面更新速度、体感操作性。

仕様参照：[TigerVNC Xvnc](https://tigervnc.org/doc/Xvnc.html)、
[TigerVNC Viewer（接続先表記）](https://tigervnc.org/doc/vncviewer.html)、
[AppleのVNC互換性説明](https://support.apple.com/en-hk/guide/mac-help/mh11848/27/mac/27)。
実機での組合せの動作は上記チェックリストで別途確認する。
