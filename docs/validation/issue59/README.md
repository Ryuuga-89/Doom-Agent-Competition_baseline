# Issue #59 K12 検証記録

対象は `ed63d9d`、実行環境はK12のDocker 29.9.2、ViZDoom 1.3.2、Python 3.12.13、Node.js 22.23.4、Playwright 1.66.1、Chromium 161.0.8219.4。信頼済みホストのCLI、試合専用Human Agent、ループバックHTTPS/WSS Ingressを使った。macOS Chrome実機は未検証。

## 再現

[Quickstart](../../../web/README.md#quickstart) の手順で `:issue59` タグの3イメージを用意する。標準シナリオの `ASSET_DIR`、永続出力用の `RUN_DIR`、Playwrightの `PLAYWRIGHT_MODULE`、Chrome実行ファイルの `CHROMIUM_EXECUTABLE` を指定する。

```bash
(cd human/ui && npm ci && npm test && npm run build)
uv run --project human --locked python ingress/scripts/validate_operator.py \
  --fullscreen --assets "$ASSET_DIR" --server-image vizdoom-battle:issue59 \
  --ai-image vizdoom-random-agent:issue59 --human-image vizdoom-human-agent:issue59 \
  --output "$RUN_DIR/fullscreen-full.json"
uv run --project human --locked python ingress/scripts/validate_operator.py \
  --fullscreen --stop --assets "$ASSET_DIR" --server-image vizdoom-battle:issue59 \
  --ai-image vizdoom-random-agent:issue59 --human-image vizdoom-human-agent:issue59 \
  --output "$RUN_DIR/fullscreen-stop.json"
```

## 結果

| 検証 | 結果 |
|---|---|
| 画面の寸法 | 横長1280×720では映像960×720、縦長720×960では映像720×540。中央配置とソース640×480を確認。 |
| 解除・表示同期 | ボタンから入場・解除でき、ブラウザ側で全画面を解除した場合もボタンが「全画面表示」に戻った。 |
| 拒否時 | Chromiumで全画面要求が拒否された場合の表示を検証し、通常表示でエラーが出た後、標準APIの要求で全画面に入れた。API未対応と解除失敗は単体テストでも検証。 |
| 操作・映像 | 全画面でPointer Lockを取得。切替前後にControlの世代が維持され、全画面の操作中にも映像と操作応答を受信。EngineのAction記録でWASD、射撃、旋回、武器2を確認。 |
| 試合と停止 | 8,400 tic完走と途中停止がそれぞれpass。終了後のWSSは0本、試合の所有コンテナとソケットの残存は0。 |
| Esc | ヘッドレスのキーボードイベントはブラウザの既定操作を再現しなかった。K12でXvfbとOpenbox上のウィンドウ付きChromiumにXTestでEscを送った補足試験では、1回で全画面とPointer Lockが解除され、2回目の画面クリックでPointer Lockを再取得した。 |
| Human UI / Backend / Ingress | UI 14 pass、型検査・ビルド成功。Human Backend 26 pass、Ingress 30 pass。 |
| Battle | 366 pass、18 skip。公開契約一致。 |

結果 JSON（`results.json`） に画面寸法、操作、試合結果と回収状況を記録した。
