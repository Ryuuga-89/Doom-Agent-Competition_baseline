# Issue #5 UDS通信の検証

## 環境と結果

- Linux 7.0.0-42-generic / Python 3.12 / uv 0.12.0
- battle/.venv、battle/uv.lockを使用。依存の追加・変更なし。
- Engine・WAD・Docker・GPUを使わないホスト上のAF_UNIX実通信。

`battle/`で実行:

| コマンド | 結果 |
|---|---|
| `uv sync --locked` | 成功、22 packages確認 |
| `uv lock --check` | 成功 |
| `uv run --locked pytest -q --tb=short` | 196 passed, 6 skipped（2.38秒） |
| `uv run --locked python scripts/export_contracts.py --check` | contract schemas and examples verified |
| `git diff --check` | 成功 |

UDSを制限する実行sandboxではsocket操作が拒否されたため、通信テストはsandbox外で再実行した。
初回テストで見つかったJSON深さ制限不足は修正し、深さ32の上限と回帰テストを追加した。

## 検証した範囲

今回追加の70テスト（parametrize展開後）で以下を確認:

- 2つのspawn方式の独立Agentプロセスが、別の専用UDSで各10回の観測・行動を交換する。
  act内の2者barrierにより、両Agentが並列に観測を処理できない実装では失敗する。
  slot別の画像・全24測定値・返送Actionを照合し、終了時のcloseとプロセス終了を確認する。
- RandomAgentの実CLI起動、stdoutを通信に使わないこと、Profile制約に沿う行動生成。
- 両標準Profileの全slotで24測定値・RGB画像をバイナリ往復。
  160×120 / 640×480、負のsentinel値、user2のint32下限、武器/弾薬の上限とboolを検証。
- protocol v1固定ヘッダのgolden bytes、未知version/type/magic、サイズ境界、int64範囲。
- 部分読み込み、ヘッダ/payload途中の切断、巨大lengthをpayload待機前に拒否すること。
- 受信無応答、少量ずつ送る相手にも絶対期限が効くこと、送信先が読まない場合の期限。
- JSON構文、重複キー、非有限数、文字コード、深さ・長さの制限。
- INITのI/O完全一致、解像度不一致の早期拒否、match/step/typeの不一致、ERROR。
- 不正Actionの全成分No-op化、次stepの正常応答、Action再送の拒否。
- RESET前の観測/行動、重複RESET、tic飛び越し、K=4、RESET前のMATCH_END。
- Agent reset/act/close例外、Agentプロセス強制終了、接続と専用ディレクトリのcleanup。
- socket directory 0700 / socket 0600、1接続のみ、既存ディレクトリ非破壊、冪等close。
- 各Agent向けMount設定は自身の専用ディレクトリのみをSourceとし、親や相手のsocketを含まない。

既存の環境境界テストも成功し、Battleのlockfile・インストール済み依存・ソースに
Training / Sample Factory / PyTorch / W&Bの混入がないことを確認した。
既存の公開I/O検証によりReferee情報の混入も拒否する。

## 未検証・範囲外

- 6 skippedはシナリオを指定しない通常実行での既存実Engine試験。
  Issue #3の同期試験をこの変更で再実行していない。
- UDSと実Engine/Match Controllerの統合・実対戦完走は#6。
- Dockerの実mount・別UIDの所有権・他Agentへのアクセス拒否・プロセス強制回収は#7。
  Mount設定の分離テストは、同一UIDホストプロセスに対するセキュリティ隔離の証明ではない。
- SF Adapter・学習済みモデル・Human GUI/Gateway・性能測定・pacingは未検証。
- Trainingの環境と学習実行は変更・検証していない。

wire仕様・APIと接続終了方針は[UDSプロトコル](../uds-protocol.md)を参照。
